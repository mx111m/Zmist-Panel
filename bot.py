import argparse
import asyncio
import logging
import re
from contextlib import suppress
import os
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import CallbackQuery, Message

from access import AccessStore
from alerts import Alerts
from bot_settings import BotSettings
from power import Power
from menu import ACTION_PREFIX, HOME, MENU_PREFIX, PAGES, menu_content


class Grant(StatesGroup):
    waiting_for_account = State()


def create_dispatcher(store: AccessStore, settings: BotSettings, power: Power | None = None,
                      alerts: Alerts | None = None) -> Dispatcher:
    router = Router()
    router.message.filter(F.chat.type == "private")

    @router.message(Command("id"))
    async def show_id(message: Message) -> None:
        if message.from_user is not None:
            store.remember_username(message.from_user.id, message.from_user.username)
            await message.answer(f"Ваш Telegram ID: {message.from_user.id}")

    @router.message(CommandStart())
    async def start(message: Message, state: FSMContext) -> None:
        if message.from_user is None:
            return
        store.remember_username(message.from_user.id, message.from_user.username)
        if settings.can_manage(message.from_user.id):
            await state.clear()
            title, keyboard = menu_content(HOME)
            await message.answer(title, reply_markup=keyboard)
            return
        await message.answer("Доступ закрито. Передайте адміністратору свій Telegram ID з команди /id.")

    async def grant_member(message: Message, bot: Bot, state: FSMContext, value: str):
        if not message.from_user or not settings.can_manage(message.from_user.id):
            await message.answer("Ця дія доступна лише тим, хто вже має доступ до бота.")
            return
        if re.fullmatch(r"[1-9][0-9]{0,15}", value) and int(value) < 2**52:
            telegram_id = int(value)
            label = str(telegram_id)
        elif re.fullmatch(r"@[A-Za-z0-9_]{1,32}", value):
            username = value[1:]
            telegram_id = store.id_for_username(username)
            if telegram_id is None:
                await message.answer("Я ще не знаю цей нік. Нехай людина надішле /start цьому боту або передасть свій Telegram ID.")
                return
            try:
                chat = await bot.get_chat(telegram_id)
            except TelegramAPIError:
                await message.answer("Не вдалося звірити нік у Telegram. Нехай людина надішле /start або передасть свій ID.")
                return
            # нік може змінитися, тому звіряємо його перед записом доступу
            if chat.id != telegram_id or chat.type != "private" or (chat.username or "").casefold() != username.casefold():
                await message.answer("Цей нік не збігається з обліковим записом. Нехай людина надішле /start ще раз.")
                return
            label = f"@{chat.username} (ID {telegram_id})"
        else:
            await message.answer("Введіть Telegram ID цифрами або нік у форматі @username.")
            return
        await state.clear()
        try:
            added = settings.add_admin(telegram_id)
        except (OSError, ValueError):
            logging.exception("Не вдалося записати ID у .env")
            await message.answer("Не вдалося зберегти ID у файлі .env.")
            return
        if added:
            await message.answer(f"Доступ надано: {label}. Тепер ця людина може надіслати /start.")
        else:
            await message.answer(f"{label} уже має доступ.")

    @router.message(Command("add_member"))
    async def add_member(message: Message, bot: Bot, state: FSMContext):
        value = (message.text or "").split(maxsplit=1)
        await grant_member(message, bot, state, value[1].strip() if len(value) == 2 else "")

    @router.message(Grant.waiting_for_account, F.text, ~F.text.startswith("/"))
    async def grant_from_menu(message: Message, bot: Bot, state: FSMContext):
        await grant_member(message, bot, state, message.text.strip())

    @router.callback_query(F.data.startswith(MENU_PREFIX) | F.data.startswith(ACTION_PREFIX))
    async def handle_menu(callback: CallbackQuery, state: FSMContext) -> None:
        message = callback.message
        if not isinstance(message, Message) or message.chat.type != "private":
            await callback.answer()
            return
        if not settings.can_manage(callback.from_user.id):
            await callback.answer("Спочатку увійдіть через /start.", show_alert=True)
            return
        if callback.data is None:
            await callback.answer()
            return
        if callback.data == "action:access_grant":
            await state.set_state(Grant.waiting_for_account)
            await callback.answer()
            await message.answer("Надішліть Telegram ID або @нік учасника. Щоб скасувати, надішліть /start.")
            return
        if power is not None and await power.menu_action(callback, message):
            return
        if alerts is not None and await alerts.menu_action(callback, message):
            return
        if callback.data.startswith(ACTION_PREFIX):
            await callback.answer("Поки не підключено.", show_alert=True)
            return
        page = callback.data.removeprefix(MENU_PREFIX)
        if page not in PAGES:
            await callback.answer("Відкрийте головне меню через /start.", show_alert=True)
            return
        await callback.answer()
        title, keyboard = power.menu_content(page) if power is not None else menu_content(page)
        # Telegram rejects an edit when a repeated click leaves the message unchanged.
        if message.text != title or message.reply_markup != keyboard:
            await message.edit_text(title, reply_markup=keyboard)

    dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())
    dispatcher.include_router(router)
    if power is not None:
        dispatcher.include_router(power.router())
    return dispatcher


async def run(settings: BotSettings, store: AccessStore) -> None:
    primary = settings.admin_ids[0] if settings.admin_ids else None
    power = Power(store, primary, can_manage=settings.can_manage)
    alerts = Alerts(store, power, lambda: settings.admin_ids)
    async with Bot(settings.token) as bot:
        monitor = asyncio.create_task(power.monitor(bot))
        alerts_monitor = asyncio.create_task(alerts.monitor(bot))
        try:
            await create_dispatcher(store, settings, power, alerts).start_polling(bot, close_bot_session=False)
        finally:
            monitor.cancel()
            alerts_monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor
            with suppress(asyncio.CancelledError):
                await alerts_monitor


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run",))
    parser.parse_args()
    directory = Path(__file__).parent
    try:
        settings = BotSettings(directory / ".env")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not settings.token:
        parser.error("Запишіть токен від BotFather у BOT_TOKEN у файлі .env.")
    path = Path(os.environ.get("ZMIST_DB_PATH") or directory / "data" / "access.sqlite3")
    logging.basicConfig(level=logging.INFO)
    if not settings.admin_ids:
        logging.warning("Адмінів ще немає. Дізнайтеся ID через /id, додайте його в .env і перезапустіть бота.")
    asyncio.run(run(settings, AccessStore(path)))


if __name__ == "__main__":
    main()

