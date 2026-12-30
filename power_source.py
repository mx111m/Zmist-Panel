"""The photo comes from the site's rendered official-style block."""
from dataclasses import dataclass
from datetime import date
import os
import re

from playwright.async_api import Error as BrowserError, TimeoutError as BrowserTimeout, async_playwright

SOURCE = "https://poe-energy.pages.dev/"
QUEUES = {f"{group}.{part}" for group in range(1, 7) for part in (1, 2)}


@dataclass(frozen=True)
class SchedulePhoto:
    image: bytes
    windows: dict[str, list[list[int]]]


def read_windows(report: str) -> dict[str, list[list[int]]]:
    windows = {}
    for line in report.splitlines():
        queue = re.fullmatch(r"([1-6]\.[12]) черга (.+)", line.strip())
        if not queue:
            continue
        name, times = queue.groups()
        if name in windows:
            raise RuntimeError("Сайт повернув одну чергу двічі.")
        windows[name] = []
        if times == "без відключень":
            continue
        previous_end = 0
        for interval in times.split("; "):
            match = re.fullmatch(r"(\d{2}):([03]0)-(\d{2}):([03]0)", interval)
            if not match:
                raise RuntimeError("Сайт змінив формат часу відключень.")
            start_hour, start_minute, end_hour, end_minute = map(int, match.groups())
            start = start_hour * 60 + start_minute
            end = end_hour * 60 + end_minute
            if not previous_end <= start < end <= 1440:
                raise RuntimeError("Сайт повернув некоректний проміжок відключення.")
            windows[name].append([start, end])
            previous_end = end
    if windows.keys() != QUEUES:
        raise RuntimeError("На сайті не вдалося прочитати всі 12 черг.")
    return windows


async def schedule_photo(day: date, *, tomorrow: bool) -> SchedulePhoto | None:
    url = SOURCE + ("?tomorrow" if tomorrow else "")
    async with async_playwright() as playwright:
        channel = os.getenv("ZMIST_BROWSER_CHANNEL")
        try:
            browser = await playwright.chromium.launch(**({"channel": channel} if channel else {}))
        except BrowserError as exc:
            if channel or os.name != "nt" or "Executable doesn't exist" not in str(exc):
                raise
            browser = await playwright.chromium.launch(channel="msedge")
        try:
            page = await browser.new_page(viewport={"width": 1500, "height": 1000}, timezone_id="Europe/Kyiv")
            response = await page.goto(url, wait_until="domcontentloaded", timeout=20_000)
            if response is None or not response.ok:
                raise RuntimeError(f"Сайт графіків відповів HTTP {response.status if response else '?'}")
            block = page.locator("#spirale")
            date_label = day.strftime("%d.%m.%Y")
            try:
                await page.wait_for_function(
                    """([iso, label]) => {
                        const table = document.querySelector('#spirale');
                        const input = document.querySelector('input[type=date]');
                        const images = [...(table?.querySelectorAll('svg') ?? [])];
                        return input?.value === iso && images.length === 12 &&
                            images.every(image => image.textContent.includes(label));
                    }""",
                    arg=[day.isoformat(), date_label], timeout=12_000,
                )
            except BrowserTimeout:
                return None
            summaries = await block.locator("svg").all_text_contents()
            # The page draws twelve fully green queues even when a date is unconfirmed.
            if all("".join(summary.split()).endswith("-00+24") for summary in summaries):
                return None
            report_element = page.locator("pre").filter(has_text="Години відсутності електропостачання")
            report = await report_element.inner_text(timeout=8_000)
            windows = read_windows(report)
            # перевіряємо, що фото й проміжки зняті з однієї версії сторінки
            image = await block.screenshot(timeout=8_000, animations="disabled")
            if report != await report_element.inner_text(timeout=8_000):
                raise RuntimeError("Графік змінився під час знімка. Спробуйте ще раз.")
            if summaries != await block.locator("svg").all_text_contents():
                raise RuntimeError("Зображення графіка змінилося під час знімка.")
            return SchedulePhoto(image, windows)
        finally:
            await browser.close()
