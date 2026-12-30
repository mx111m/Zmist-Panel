import asyncio
import logging
import os
import re
import time
from contextlib import closing

from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from alerts_source import fetch_posts

KEYWORDS = (
    "полтав", "кременчу", "кременчц", "миргород", "лубн", "лубен", "гадяч", "гадяц",
    "горішні плавні", "горішніх плавн", "лохвиц", "пирятин", "хорол", "глобин",
    "кобеляк", "карлівк", "карлівц", "решетилів", "диканьк", "зіньк", "котельв",
    "гребінк", "чутов", "шишак", "санжар",
)
MAX_AGE = 10 * 60
PAUSE = 20


LEAVING = r"\b(?:з|із)\s+(?:(?:півночі|півдня|сходу|заходу)\s+)?полтавщини"


def relevant_text(text):
    return "\n".join(
        line.strip() for line in text.splitlines()
        if any(word in re.sub(LEAVING, "", line.lower()) for word in KEYWORDS)
    )


def format_post(text):
    return text.rstrip(" .,;") + ", – ПС."


class Alerts:
    def __init__(self, store, power, admins=lambda: ()):
        self.admins = admins
        self.store = store
        self.power = power
        self.lock = asyncio.Lock()
        self.failures = 0
        with closing(store.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS alerts_posts (
                    post_id INTEGER PRIMARY KEY, sent_at INTEGER NOT NULL,
                    text TEXT NOT NULL, message_id INTEGER
                );
                CREATE TABLE IF NOT EXISTS alerts_offered (post_id INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS alerts_settings (
                    name TEXT PRIMARY KEY, value INTEGER NOT NULL
                );
            """)

    @property
    def channel(self):
        return os.getenv("ZMIST_ALERTS_CHANNEL", "").strip() or self.power.channel

    def autopost_since(self):
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT value FROM alerts_settings WHERE name = 'auto'").fetchone()
        return row[0] if row else 0

    def set_autopost(self, enabled):
        value = int(time.time()) if enabled else 0
        with closing(self.store.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO alerts_settings VALUES ('auto', ?)", (value,))

    def latest(self, limit):
        with closing(self.store.connect()) as db:
            return db.execute(
                "SELECT text FROM alerts_posts ORDER BY post_id DESC LIMIT ?",
                (limit,),
            ).fetchall()

    async def check(self, bot):
        async with self.lock:
            posts = await fetch_posts()
            with closing(self.store.connect()) as db, db:
                for post_id, sent_at, text in posts:
                    text = relevant_text(text)
                    if text:
                        db.execute(
                            "INSERT OR IGNORE INTO alerts_posts (post_id, sent_at, text) "
                            "VALUES (?, ?, ?)", (post_id, sent_at, text),
                        )
            since = self.autopost_since()
            if not since:
                await self.offer(bot)
                return
            if not self.channel:
                return
            with closing(self.store.connect()) as db:
                waiting = db.execute(
                    "SELECT post_id, text FROM alerts_posts WHERE message_id IS NULL "
                    "AND sent_at >= ? ORDER BY post_id",
                    (max(since, int(time.time()) - MAX_AGE),),
                ).fetchall()
            for post_id, text in waiting:
                await self.publish(bot, post_id, text)

    async def publish(self, bot, post_id, text):
        message = await bot.send_message(
            self.channel, format_post(text),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        with closing(self.store.connect()) as db, db:
            db.execute(
                "UPDATE alerts_posts SET message_id = ? WHERE post_id = ?",
                (message.message_id, post_id),
            )

    async def offer(self, bot):
        with closing(self.store.connect()) as db:
            waiting = db.execute(
                "SELECT post_id, text FROM alerts_posts WHERE message_id IS NULL AND sent_at >= ? "
                "AND post_id NOT IN (SELECT post_id FROM alerts_offered) ORDER BY post_id",
                (int(time.time()) - MAX_AGE,),
            ).fetchall()
        for post_id, text in waiting:
            keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                text="Опублікувати", callback_data=f"action:alerts_publish_{post_id}")]])
            sent = False
            for admin_id in self.admins():
                try:
                    await bot.send_message(admin_id, format_post(text), reply_markup=keyboard)
                    sent = True
                except TelegramAPIError:
                    logging.warning("Не вдалося надіслати загрозу адміну %s", admin_id)
            if sent:
                with closing(self.store.connect()) as db, db:
                    db.execute("INSERT INTO alerts_offered VALUES (?)", (post_id,))

    async def publish_button(self, callback, post_id):
        async with self.lock:
            with closing(self.store.connect()) as db:
                row = db.execute(
                    "SELECT text, sent_at, message_id FROM alerts_posts WHERE post_id = ?",
                    (post_id,),
                ).fetchone()
            if not row or row[2]:
                result = "Уже опубліковано або не знайдено."
            elif time.time() - row[1] > MAX_AGE:
                result = "Повідомлення старше 10 хвилин, не публікую."
            elif not self.channel:
                result = "Не задано канал для публікацій."
            else:
                try:
                    await self.publish(callback.bot, post_id, row[0])
                    result = "Опубліковано."
                except TelegramAPIError:
                    logging.exception("Не вдалося опублікувати загрозу")
                    result = "Не вдалося опублікувати. Перевірте права бота в каналі."
        await callback.answer(result, show_alert=True)

    async def monitor(self, bot):
        while True:
            try:
                await self.check(bot)
                self.failures = 0
            except Exception:
                logging.exception("Перевірка загроз не вдалася")
                self.failures += 1
                if self.failures == 6 and self.power.admin_id is not None:
                    try:
                        await bot.send_message(
                            self.power.admin_id,
                            "⚠️ Модуль загроз не працює вже 6 перевірок поспіль. "
                            "Стежте за каналом ПС вручну.",
                        )
                    except TelegramAPIError:
                        logging.warning("Не вдалося попередити адміністратора")
            await asyncio.sleep(PAUSE)

    async def menu_action(self, callback, message):
        action = callback.data
        if not action.startswith("action:alerts_"):
            return False
        if action.startswith("action:alerts_publish_"):
            await self.publish_button(callback, int(action.rsplit("_", 1)[1]))
            return True
        if action.startswith("action:alerts_autopost_"):
            enabled = action.endswith("_on")
            if enabled and not self.channel:
                await callback.answer("Не задано канал для публікацій.", show_alert=True)
                return True
            async with self.lock:
                self.set_autopost(enabled)
            state = "увімкнено" if enabled else "вимкнено"
            await callback.answer(f"Автопублікацію {state}.", show_alert=True)
            return True
        await callback.answer()
        if action == "action:alerts_check":
            try:
                await self.check(callback.bot)
            except Exception:
                logging.exception("Ручна перевірка загроз не вдалася")
                await message.answer("Перевірка не вдалася. Дивіться журнал запуску.")
                return True
        rows = self.latest(10 if action == "action:alerts_history" else 3)
        if not rows:
            await message.answer("Збережених повідомлень по Полтавщині ще немає.")
            return True
        parts = [format_post(text) for (text,) in reversed(rows)]
        await message.answer("\n\n".join(parts)[-4000:])
        return True
