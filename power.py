import asyncio
import logging
import os
import re
from contextlib import closing
from datetime import date, datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
    InputMediaPhoto, Message,
)
from playwright.async_api import Error as BrowserError, TimeoutError as BrowserTimeout

from power_source import schedule_photo

MONTHS = (
    "січня", "лютого", "березня", "квітня", "травня", "червня",
    "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
)


def kyiv_day():
    return datetime.now(ZoneInfo("Europe/Kyiv")).date()


def caption(day):
    return f"💡Графік відключень світла на {day.day} {MONTHS[day.month - 1]}"


def post_link(chat, message_id):
    if chat.username:
        return f"https://t.me/{chat.username}/{message_id}"
    return f"https://t.me/c/{str(chat.id).removeprefix('-100')}/{message_id}"


class Power:
    def __init__(self, store, admin_id):
        self.store = store
        self.admin_id = admin_id
        self.channel = os.getenv("ZMIST_POWER_CHANNEL", "").strip()
        if re.fullmatch(r"-100[0-9]+", self.channel):
            self.channel = int(self.channel)
        self.lock = asyncio.Lock()
        with closing(store.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS power_settings (
                    name TEXT PRIMARY KEY, enabled INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS power_posts (
                    day TEXT PRIMARY KEY, chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL, published_hash TEXT
                );
                CREATE TABLE IF NOT EXISTS power_previews (
                    day TEXT PRIMARY KEY, notified_hash TEXT NOT NULL
                );
            """)

    def enabled(self, name):
        with closing(self.store.connect()) as db:
            row = db.execute(
                "SELECT enabled FROM power_settings WHERE name = ?", (name,)
            ).fetchone()
        return bool(row and row[0])

    def set_enabled(self, name, value):
        with closing(self.store.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO power_settings VALUES (?, ?)", (name, value))

    def stored_post(self, day):
        with closing(self.store.connect()) as db:
            return db.execute(
                "SELECT chat_id, message_id, published_hash FROM power_posts WHERE day = ?",
                (day.isoformat(),),
            ).fetchone()

    def save_post(self, day, chat_id, message_id, digest=None):
        with closing(self.store.connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO power_posts VALUES (?, ?, ?, ?)",
                (day.isoformat(), chat_id, message_id, digest),
            )

    async def channel_chat(self, bot):
        if not self.channel:
            raise ValueError("Вкажіть ZMIST_POWER_CHANNEL у налаштуваннях запуску.")
        chat = await bot.get_chat(self.channel)
        if chat.type != "channel":
            raise ValueError("ZMIST_POWER_CHANNEL має вказувати на канал.")
        return chat

    async def photo(self, day):
        gap = (day - kyiv_day()).days
        if gap not in (0, 1):
            return None
        try:
            return await schedule_photo(day, tomorrow=gap == 1)
        except BrowserTimeout:
            return None
        except BrowserError as exc:
            raise RuntimeError("Помилка браузера. Перевірте встановлення Chromium і доступ до сайту.") from exc

    async def update(self, bot, day, photo, *, publish=False):
        # The date is the key. A message published for tomorrow keeps its ID after midnight.
        target = self.stored_post(day)
        digest = sha256(photo).hexdigest()
        chat = await self.channel_chat(bot)
        if target:
            chat_id, message_id, published_hash = target
            if chat_id != chat.id:
                raise ValueError("Пост прив’язаний до іншого каналу. Прив’яжіть його повторно.")
            if digest == published_hash:
                return f"Графік без змін\n{post_link(chat, message_id)}"
            try:
                await bot.edit_message_media(
                    chat_id=chat_id, message_id=message_id,
                    media=InputMediaPhoto(
                        media=BufferedInputFile(photo, "grafik.png"), caption=caption(day),
                    ),
                )
            except TelegramBadRequest as exc:
                if "message is not modified" not in str(exc).lower():
                    raise
            self.save_post(day, chat_id, message_id, digest)
            return f"Фото оновлено\n{post_link(chat, message_id)}"
        if not publish:
            raise ValueError("На цю дату ще немає прив’язаного поста.")
        post = await bot.send_photo(
            chat.id, BufferedInputFile(photo, "grafik.png"), caption=caption(day)
        )
        self.save_post(day, chat.id, post.message_id, digest)
        return f"Графік опубліковано\n{post_link(chat, post.message_id)}"

    async def preview(self, bot, chat_id, day, photo):
        key = day.isoformat()
        existing = self.stored_post(day)
        action = "Оновити фото в каналі" if existing else "Опублікувати в каналі"
        buttons = [[InlineKeyboardButton(text=action, callback_data=f"power:apply:{key}")]]
        if not existing:
            buttons.append([InlineKeyboardButton(
                text="Опублікуємо самі", callback_data=f"power:help:{key}",
            )])
        await bot.send_photo(
            chat_id, BufferedInputFile(photo, "grafik.png"), caption=caption(day),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )

    async def check(self, bot):
        async with self.lock:
            if not self.enabled("monitor") or self.admin_id is None or not self.channel:
                return
            today = kyiv_day()
            for day in (today, today + timedelta(days=1)):
                try:
                    photo = await self.photo(day)
                    if photo is None:
                        continue
                    digest = sha256(photo).hexdigest()
                    existing = self.stored_post(day)
                    if existing and existing[2] == digest:
                        continue
                    if existing and self.enabled("auto"):
                        await self.update(bot, day, photo)
                        continue
                    with closing(self.store.connect()) as db:
                        row = db.execute(
                            "SELECT notified_hash FROM power_previews WHERE day = ?",
                            (day.isoformat(),),
                        ).fetchone()
                    if not row or row[0] != digest:
                        await self.preview(bot, self.admin_id, day, photo)
                        with closing(self.store.connect()) as db, db:
                            db.execute(
                                "INSERT OR REPLACE INTO power_previews VALUES (?, ?)",
                                (day.isoformat(), digest),
                            )
                except (RuntimeError, ValueError, TelegramAPIError):
                    logging.exception("Перевірка графіка на %s не вдалася", day)

    async def monitor(self, bot):
        while True:
            await self.check(bot)
            await asyncio.sleep(300)

    def router(self):
        router = Router()

        @router.message(Command("power_link"), F.chat.type == "private")
        async def link(message: Message, bot: Bot):
            if not message.from_user or message.from_user.id != self.admin_id:
                return
            try:
                _, date_text, url = (message.text or "").split()
                day = date.fromisoformat(date_text)
                match = re.fullmatch(r"https://t\.me/(?:c/([0-9]+)|([A-Za-z0-9_]+))/([1-9][0-9]*)/?", url)
                if not match or (day - kyiv_day()).days not in (0, 1):
                    raise ValueError("Вкажіть дату на сьогодні або завтра й посилання на пост.")
                async with self.lock:
                    chat = await self.channel_chat(bot)
                    internal, username, message_id = match.groups()
                    matches = (
                        str(chat.id) == f"-100{internal}" if internal
                        else bool(chat.username and chat.username.lower() == username.lower())
                    )
                    if not matches:
                        raise ValueError("Посилання веде в інший канал.")
                    self.save_post(day, chat.id, int(message_id))
                    # Telegram verifies the target message on the first actual edit.
                await message.answer(f"Збережено пост на {day:%d.%m.%Y}.")
            except (ValueError, TelegramAPIError):
                await message.answer(
                    "Прив’язка: /power_link РРРР-ММ-ДД https://t.me/канал/123\n"
                    "Використайте сьогоднішню або завтрашню дату та налаштований канал."
                )

        @router.callback_query(F.data.regexp(r"^power:(apply|help):[0-9-]{10}$"))
        async def apply(callback: CallbackQuery, bot: Bot):
            message = callback.message
            if (callback.from_user.id != self.admin_id or not isinstance(message, Message)
                    or message.chat.type != "private"):
                await callback.answer("Ця дія доступна адміністратору.", show_alert=True)
                return
            _, action, day_text = callback.data.split(":")
            await callback.answer()
            if action == "help":
                await message.answer(f"Після публікації надішліть /power_link {day_text} ПОСИЛАННЯ")
                return
            try:
                async with self.lock:
                    if not self.enabled("monitor"):
                        raise ValueError("Спочатку увімкніть функцію графіків.")
                    day = date.fromisoformat(day_text)
                    photo = await self.photo(day)
                    if photo is None:
                        raise ValueError("На цю дату немає підтвердженого фото.")
                    result = await self.update(bot, day, photo, publish=True)
                await message.answer(result)
            except (ValueError, RuntimeError) as exc:
                await message.answer(str(exc))
            except TelegramAPIError:
                logging.exception("Telegram відхилив публікацію або заміну фото")
                await message.answer("Telegram не прийняв дію. Перевірте канал, пост і права бота.")

        return router

    async def menu_action(self, callback, message):
        action = callback.data
        if action not in {
            "action:power_current", "action:power_tomorrow", "action:power_check",
            "action:power_status", "action:power_monitor_on", "action:power_monitor_off",
            "action:power_autopost_on", "action:power_autopost_off",
        }:
            return False
        if action == "action:power_status":
            await callback.answer()
            monitor = "увімкнено" if self.enabled("monitor") else "вимкнено"
            auto = "увімкнено" if self.enabled("auto") else "вимкнено"
            await message.answer(f"Функція графіків: {monitor}\nАвтооновлення постів: {auto}")
            return True
        if action.endswith(("_on", "_off")):
            if callback.from_user.id != self.admin_id:
                await callback.answer("Лише для адміністратора.", show_alert=True)
                return True
            name = "auto" if "autopost" in action else "monitor"
            async with self.lock:
                self.set_enabled(name, action.endswith("_on"))
            await callback.answer("Налаштування збережено.", show_alert=True)
            return True
        await callback.answer("Перевіряю джерело…")
        async with self.lock:
            if not self.enabled("monitor"):
                await message.answer("Функцію графіків вимкнено.")
                return True
            day = kyiv_day() + timedelta(days=action == "action:power_tomorrow")
            try:
                photo = await self.photo(day)
                if photo is None:
                    await message.answer(f"На {day:%d.%m.%Y} сайт ще не показав підтверджений графік.")
                else:
                    await self.preview(callback.bot, message.chat.id, day, photo)
            except (RuntimeError, TelegramAPIError) as exc:
                logging.exception("Не вдалося показати графік")
                await message.answer(str(exc) if isinstance(exc, RuntimeError) else "Не вдалося надіслати фото.")
        return True
