"""The photo comes from the site's rendered official-style block."""
from datetime import date
import os

from playwright.async_api import TimeoutError as BrowserTimeout, async_playwright

SOURCE = "https://poe-energy.pages.dev/"


async def schedule_photo(day: date, *, tomorrow: bool) -> bytes | None:
    url = SOURCE + ("?tomorrow" if tomorrow else "")
    async with async_playwright() as playwright:
        channel = os.getenv("ZMIST_BROWSER_CHANNEL")
        browser = await playwright.chromium.launch(**({"channel": channel} if channel else {}))
        try:
            page = await browser.new_page(viewport={"width": 1500, "height": 1000})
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
            return await block.screenshot(timeout=8_000, animations="disabled")
        finally:
            await browser.close()
