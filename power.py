import asyncio
import json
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
    BufferedInputFile, CallbackQuery, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup,
    InputMediaPhoto, KeyboardButton, KeyboardButtonRequestChat, Message,
    ReplyKeyboardMarkup, ReplyKeyboardRemove, ReplyParameters,
)
from playwright.async_api import Error as BrowserError, TimeoutError as BrowserTimeout

from menu import menu_content
from power_source import schedule_photo

CHECK_INTERVAL_SECONDS = 45
CHANNEL_PICKER_ID = 1701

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


def change_message(previous, current):
    if previous is None or previous.keys() != current.keys():
        return ""
    increased, decreased, moved = [], [], []
    for queue in sorted(current):
        if previous[queue] == current[queue]:
            continue
        old_total = sum(end - start for start, end in previous[queue])
        new_total = sum(end - start for start, end in current[queue])
        if new_total > old_total:
            increased.append(queue)
        elif new_total < old_total:
            decreased.append(queue)
        else:
            moved.append(queue)

    def targets(queues):
        word = "черги" if len(queues) == 1 else "черг"
        return f"{word} {', '.join(queues)}"

    lines = []
    if increased:
        lines.append(f"🔴 Збільшили час відключень для {targets(increased)}.")
    if decreased:
        if increased:
            lines.append(f"Для {targets(decreased)} зменшили.")
        else:
            lines.append(f"🟢 Зменшили відключення для {targets(decreased)}.")
    if moved:
        if lines:
            lines.append(f"Для {targets(moved)} змінили години відключень.")
        else:
            lines.append(f"🟡 Змінили години відключень для {targets(moved)}.")
    return " ".join(lines)


LINK_PROMPT_PREFIX = "Надішліть посилання на допис із графіком на "
LINK_PATTERN = r"https://t\.me/(?:c/([0-9]{1,13})|([A-Za-z0-9_]+))/([1-9][0-9]{0,9})/?"


class Power:
    def __init__(self, store, admin_id, *, can_manage=None):
        self.store = store
        self.admin_id = admin_id
        self.can_manage = can_manage or (lambda telegram_id: telegram_id == self.admin_id)
        self.channel = os.getenv("ZMIST_POWER_CHANNEL", "").strip()
        if re.fullmatch(r"-100[0-9]+", self.channel):
            self.channel = int(self.channel)
        self.lock = asyncio.Lock()
        with closing(store.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS power_channel (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    chat_id INTEGER NOT NULL,
                    title TEXT NOT NULL
                );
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
                CREATE TABLE IF NOT EXISTS power_schedule_windows (
                    day TEXT PRIMARY KEY, windows TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS power_pending_changes (
                    day TEXT PRIMARY KEY, message TEXT NOT NULL
                );
            """)
            configured = db.execute("SELECT chat_id, title FROM power_channel").fetchone()
        self.channel_title = ""
        if configured:
            self.channel, self.channel_title = configured

    def menu_content(self, page):
        title, keyboard = menu_content(page)
        if page == "power_channels":
            current = self.channel_title or self.channel or "канал ще не підключено"
            return f"{title}\n\nКанал графіків: {current}", keyboard
        names = {"power_settings": ("monitor", "power_monitor"), "power_autopost": ("auto", "power_autopost")}
        if page not in names:
            return title, keyboard
        name, action = names[page]
        enabled = self.enabled(name)
        selected = f"action:{action}_{'on' if enabled else 'off'}"
        marker = "🟢" if enabled else "🔴"
        for row in keyboard.inline_keyboard:
            for button in row:
                if button.callback_data == selected:
                    button.text = f"{marker} {button.text}"
        return title, keyboard

    async def connect_channel(self, bot, reference):
        chat = await bot.get_chat(reference)
        if chat.type != "channel":
            raise ValueError("Виберіть саме канал Telegram.")
        rights = await bot.get_chat_member(chat.id, bot.id)
        if rights.status != "creator" and not (
            rights.status == "administrator" and rights.can_post_messages and rights.can_edit_messages
        ):
            raise ValueError("Надайте боту права адміністратора на публікацію й редагування дописів.")
        async with self.lock:
            title = chat.title or str(chat.id)
            with closing(self.store.connect()) as db, db:
                db.execute("INSERT OR REPLACE INTO power_channel VALUES (1, ?, ?)", (chat.id, title))
                if self.channel != chat.id:
                    db.execute("DELETE FROM power_previews")
            self.channel, self.channel_title = chat.id, title
        return title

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
            row = db.execute(
                "SELECT chat_id, message_id, published_hash FROM power_posts WHERE day = ?",
                (day.isoformat(),),
            ).fetchone()
        if row and isinstance(self.channel, int) and row[0] != self.channel:
            return None
        return row

    def save_post(self, day, chat_id, message_id, digest=None, windows=None, notice=""):
        key = day.isoformat()
        with closing(self.store.connect()) as db, db:
            prior = db.execute("SELECT chat_id, message_id FROM power_posts WHERE day = ?", (key,)).fetchone()
            if prior != (chat_id, message_id):
                db.execute("DELETE FROM power_pending_changes WHERE day = ?", (key,))
            db.execute(
                "INSERT OR REPLACE INTO power_posts VALUES (?, ?, ?, ?)",
                (key, chat_id, message_id, digest),
            )
            if windows is None:
                db.execute("DELETE FROM power_schedule_windows WHERE day = ?", (key,))
                db.execute("DELETE FROM power_pending_changes WHERE day = ?", (key,))
                db.execute("DELETE FROM power_previews WHERE day = ?", (key,))
            else:
                db.execute("INSERT OR REPLACE INTO power_schedule_windows VALUES (?, ?)",
                           (key, json.dumps(windows)))
            if notice:
                db.execute("INSERT OR REPLACE INTO power_pending_changes VALUES (?, ?)", (key, notice))

    def published_windows(self, day):
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT windows FROM power_schedule_windows WHERE day = ?",
                             (day.isoformat(),)).fetchone()
        return json.loads(row[0]) if row else None

    async def send_pending(self, bot, day, chat_id, message_id):
        key = day.isoformat()
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT message FROM power_pending_changes WHERE day = ?", (key,)).fetchone()
        if row:
            await bot.send_message(
                chat_id, row[0],
                reply_parameters=ReplyParameters(message_id=message_id, allow_sending_without_reply=False),
            )
            with closing(self.store.connect()) as db, db:
                db.execute("DELETE FROM power_pending_changes WHERE day = ?", (key,))

    async def bind_post(self, bot, day, url):
        match = re.fullmatch(LINK_PATTERN, url)
        if not match or (day - kyiv_day()).days not in (0, 1):
            raise ValueError("Потрібне посилання Telegram на допис і дата на сьогодні або завтра.")
        async with self.lock:
            chat = await self.channel_chat(bot)
            internal, username, message_id_text = match.groups()
            if internal:
                matches = str(chat.id) == f"-100{internal}"
            else:
                matches = bool(chat.username and chat.username.casefold() == username.casefold())
            if not matches:
                raise ValueError("Посилання веде в інший канал.")
            message_id = int(message_id_text)
            current = self.stored_post(day)
            if current and current[:2] == (chat.id, message_id):
                return
            with closing(self.store.connect()) as db:
                other_day = db.execute(
                    "SELECT day FROM power_posts WHERE chat_id = ? AND message_id = ? AND day != ?",
                    (chat.id, message_id, day.isoformat()),
                ).fetchone()
            if other_day:
                raise ValueError("Цей допис уже прив’язано до графіка на іншу дату.")
            # існування допису Telegram перевірить під час першої заміни фото
            self.save_post(day, chat.id, message_id)

    async def channel_chat(self, bot):
        if not self.channel:
            raise ValueError("Підключіть канал у меню «Налаштування».")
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
        digest = sha256(photo.image).hexdigest()
        chat = await self.channel_chat(bot)
        if target:
            chat_id, message_id, published_hash = target
            if chat_id != chat.id:
                raise ValueError("Пост прив’язаний до іншого каналу. Прив’яжіть його повторно.")
            await self.send_pending(bot, day, chat_id, message_id)
            previous = self.published_windows(day)
            if digest == published_hash and previous == photo.windows:
                return f"Графік без змін\n{post_link(chat, message_id)}"
            notice = change_message(previous, photo.windows)
            if digest != published_hash:
                try:
                    await bot.edit_message_media(
                        chat_id=chat_id, message_id=message_id,
                        media=InputMediaPhoto(
                            media=BufferedInputFile(photo.image, "grafik.png"), caption=caption(day),
                        ),
                    )
                except TelegramBadRequest as exc:
                    if "message is not modified" not in str(exc).lower():
                        raise
            # спочатку зберігаємо зміну, щоб повідомлення можна було повторити після збою
            self.save_post(day, chat_id, message_id, digest, photo.windows, notice)
            await self.send_pending(bot, day, chat_id, message_id)
            return f"Версію графіка збережено\n{post_link(chat, message_id)}"
        if not publish:
            raise ValueError("На цю дату ще немає прив’язаного поста.")
        post = await bot.send_photo(
            chat.id, BufferedInputFile(photo.image, "grafik.png"), caption=caption(day)
        )
        self.save_post(day, chat.id, post.message_id, digest, photo.windows)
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
        notice = change_message(self.published_windows(day), photo.windows) if existing else ""
        preview_caption = f"{caption(day)}\n\n{notice}" if notice else caption(day)
        await bot.send_photo(
            chat_id, BufferedInputFile(photo.image, "grafik.png"), caption=preview_caption,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )

    async def check(self, bot):
        async with self.lock:
            if not self.enabled("monitor") or self.admin_id is None or not self.channel:
                return
            today = kyiv_day()
            for day in (today, today + timedelta(days=1)):
                try:
                    existing = self.stored_post(day)
                    if existing:
                        with closing(self.store.connect()) as db:
                            pending = db.execute("SELECT 1 FROM power_pending_changes WHERE day = ?",
                                                 (day.isoformat(),)).fetchone()
                        if pending:
                            chat = await self.channel_chat(bot)
                            if chat.id == existing[0]:
                                await self.send_pending(bot, day, chat.id, existing[1])
                    photo = await self.photo(day)
                    if photo is None:
                        continue
                    digest = sha256(photo.image).hexdigest()
                    previous = self.published_windows(day)
                    if existing and existing[2] == digest:
                        if previous is None:
                            self.save_post(day, *existing, windows=photo.windows)
                            continue
                        if previous == photo.windows:
                            continue
                    if existing and self.enabled("auto"):
                        await self.update(bot, day, photo)
                        continue
                    with closing(self.store.connect()) as db:
                        row = db.execute(
                            "SELECT notified_hash FROM power_previews WHERE day = ?",
                            (day.isoformat(),),
                        ).fetchone()
                    version = sha256(photo.image + json.dumps(photo.windows, sort_keys=True).encode()).hexdigest()
                    if not row or row[0] != version:
                        await self.preview(bot, self.admin_id, day, photo)
                        with closing(self.store.connect()) as db, db:
                            db.execute(
                                "INSERT OR REPLACE INTO power_previews VALUES (?, ?)",
                                (day.isoformat(), version),
                            )
                except (RuntimeError, ValueError, TelegramAPIError):
                    logging.exception("Перевірка графіка на %s не вдалася", day)

    async def monitor(self, bot):
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            await self.check(bot)
            await asyncio.sleep(max(1, CHECK_INTERVAL_SECONDS - (loop.time() - started)))

    def router(self):
        router = Router()

        @router.message(F.chat.type == "private", F.chat_shared.request_id == CHANNEL_PICKER_ID)
        async def channel_shared(message: Message, bot: Bot):
            if message.from_user and self.can_manage(message.from_user.id):
                await self.channel_reply(message, bot, message.chat_shared.chat_id)

        @router.message(Command("power_channel"), F.chat.type == "private")
        async def channel_by_id(message: Message, bot: Bot):
            if not message.from_user or not self.can_manage(message.from_user.id):
                return
            values = (message.text or "").split(maxsplit=1)
            value = values[1].strip() if len(values) == 2 else ""
            if re.fullmatch(r"-100[0-9]{1,13}", value):
                reference = int(value)
            elif re.fullmatch(r"@[A-Za-z0-9_]{1,32}", value):
                reference = value
            else:
                await message.answer("Вкажіть @нік або ID каналу. Наприклад /power_channel @my_channel")
                return
            await self.channel_reply(message, bot, reference)

        @router.message(Command("power_link"), F.chat.type == "private")
        async def link(message: Message, bot: Bot):
            if not message.from_user or not self.can_manage(message.from_user.id):
                return
            fields = (message.text or "").split()
            if len(fields) != 3:
                await message.answer("Прив’язка: /power_link РРРР-ММ-ДД https://t.me/канал/123")
                return
            try:
                day = date.fromisoformat(fields[1])
            except ValueError:
                await message.answer("Вкажіть дату у форматі РРРР-ММ-ДД.")
                return
            await self.link_reply(message, bot, day, fields[2])

        @router.message(F.chat.type == "private", F.reply_to_message.text.startswith(LINK_PROMPT_PREFIX), F.text)
        async def link_from_reply(message: Message, bot: Bot):
            if not message.from_user or not self.can_manage(message.from_user.id):
                return
            prompt = message.reply_to_message
            if not prompt or not prompt.from_user or prompt.from_user.id != bot.id:
                return
            date_text = (prompt.text or "").removeprefix(LINK_PROMPT_PREFIX).removesuffix(".")
            try:
                day = date.fromisoformat(date_text)
            except ValueError:
                return
            await self.link_reply(message, bot, day, message.text.strip())

        @router.callback_query(F.data.regexp(r"^power:(apply|help):[0-9-]{10}$"))
        async def apply(callback: CallbackQuery, bot: Bot):
            message = callback.message
            if (not self.can_manage(callback.from_user.id) or not isinstance(message, Message)
                    or message.chat.type != "private"):
                await callback.answer("Спочатку увійдіть через /start.", show_alert=True)
                return
            _, action, day_text = callback.data.split(":")
            await callback.answer()
            if action == "help":
                await message.answer(f"{LINK_PROMPT_PREFIX}{day_text}.", reply_markup=ForceReply(
                    input_field_placeholder="https://t.me/канал/123",
                ))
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

    async def channel_reply(self, message, bot, reference):
        try:
            title = await self.connect_channel(bot, reference)
        except ValueError as exc:
            await message.answer(str(exc), reply_markup=ReplyKeyboardRemove())
        except TelegramAPIError:
            await message.answer("Telegram не відкрив канал. Перевірте, чи додано бота як адміністратора.",
                                 reply_markup=ReplyKeyboardRemove())
        else:
            await message.answer(f"Підключено канал «{title}». Тепер можна прив’язати допис із графіком.",
                                 reply_markup=ReplyKeyboardRemove())

    async def link_reply(self, message, bot, day, url):
        try:
            await self.bind_post(bot, day, url)
        except ValueError as exc:
            await message.answer(str(exc))
        except TelegramAPIError:
            logging.exception("Не вдалося перевірити канал графіків")
            await message.answer("Не вдалося перевірити канал у Telegram.")
        else:
            await message.answer(f"Збережено допис на {day:%d.%m.%Y}. Бот оновлюватиме його за цією датою.")

    async def menu_action(self, callback, message):
        action = callback.data
        if action not in {
            "action:power_current", "action:power_tomorrow", "action:power_check",
            "action:power_status", "action:power_monitor_on", "action:power_monitor_off",
            "action:power_new", "action:power_channel_connect",
            "action:power_autopost_on", "action:power_autopost_off",
        }:
            return False
        if action == "action:power_channel_connect":
            if not self.can_manage(callback.from_user.id):
                await callback.answer("Спочатку увійдіть через /start.", show_alert=True)
                return True
            await callback.answer()
            keyboard = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(
                text="Вибрати канал",
                request_chat=KeyboardButtonRequestChat(
                    request_id=CHANNEL_PICKER_ID, chat_is_channel=True, bot_is_member=True,
                ),
            )]], resize_keyboard=True, one_time_keyboard=True)
            await message.answer(
                "Увага! Якщо бота ще немає в каналі, додайте його як адміністратора. "
                "Дозвольте йому публікувати й редагувати дописи. "
                "Потім натисніть «Вибрати канал» і виберіть потрібний канал.",
                reply_markup=keyboard,
            )
            return True
        if action == "action:power_new":
            if not self.can_manage(callback.from_user.id):
                await callback.answer("Спочатку увійдіть через /start.", show_alert=True)
                return True
            await callback.answer()
            today = kyiv_day()
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Сьогодні", callback_data=f"power:help:{today.isoformat()}")],
                [InlineKeyboardButton(text="Завтра", callback_data=f"power:help:{(today + timedelta(days=1)).isoformat()}")],
            ])
            await message.answer("На яку дату опубліковано новий графік?", reply_markup=keyboard)
            return True
        if action == "action:power_status":
            await callback.answer()
            monitor = "увімкнено" if self.enabled("monitor") else "вимкнено"
            auto = "увімкнено" if self.enabled("auto") else "вимкнено"
            await message.answer(f"Функція графіків: {monitor}\nАвтооновлення постів: {auto}")
            return True
        if action.endswith(("_on", "_off")):
            if not self.can_manage(callback.from_user.id):
                await callback.answer("Спочатку увійдіть через /start.", show_alert=True)
                return True
            name = "auto" if "autopost" in action else "monitor"
            async with self.lock:
                self.set_enabled(name, action.endswith("_on"))
            await callback.answer("Налаштування збережено.")
            page = "power_autopost" if name == "auto" else "power_settings"
            _, keyboard = self.menu_content(page)
            if message.reply_markup != keyboard:
                try:
                    await message.edit_reply_markup(reply_markup=keyboard)
                except TelegramBadRequest as exc:
                    if "message is not modified" not in str(exc).lower():
                        raise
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
