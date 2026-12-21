import argparse
import asyncio
import logging
from contextlib import suppress
import os
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from access import AccessStore
from power import Power
from menu import ACTION_PREFIX, HOME, MENU_PREFIX, PAGES, menu_content


class Login(StatesGroup):
    waiting_for_code = State()


def access_button(text: str, action: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=action)]],
    )


def create_dispatcher(store: AccessStore, admin_id: int | None, power: Power | None = None) -> Dispatcher:
    router = Router()
    router.message.filter(F.chat.type == "private")

    @router.message(Command("id"))
    async def show_id(message: Message) -> None:
        if message.from_user is not None:
            await message.answer(f"Ваш Telegram ID: {message.from_user.id}")

    @router.message(CommandStart())
    async def start(message: Message, state: FSMContext) -> None:
        if message.from_user is None:
            return
        if store.has_access(message.from_user.id):
            await state.clear()
            title, keyboard = menu_content(HOME)
            await message.answer(title, reply_markup=keyboard)
            return
        await state.set_state(Login.waiting_for_code)
        await message.answer(
            "Введіть одноразовий код від адміністратора або надішліть запит на доступ.",
            reply_markup=access_button("Запросити доступ", "access:request"),
        )

    @router.callback_query(F.data == "access:request")
    async def request_access(callback: CallbackQuery, bot: Bot) -> None:
        message = callback.message
        user = callback.from_user
        if not isinstance(message, Message) or message.chat.id != user.id:
            await callback.answer()
            return
        if store.has_access(user.id):
            await callback.answer("Доступ уже є. Натисніть /start.", show_alert=True)
            return
        username = f"@{user.username}" if user.username else "без нікнейму"
        description = f"{user.full_name} ({username}), ID {user.id}"
        logging.info("Запит на доступ: %s", description)
        if admin_id is None:
            await callback.answer("Зверніться до адміністратора по код.", show_alert=True)
            return
        try:
            await bot.send_message(
                admin_id,
                f"Запит на доступ: {description}",
                reply_markup=access_button("Створити код", f"access:issue:{user.id}"),
            )
        except TelegramAPIError:
            logging.warning("Не вдалося надіслати запит адміністратору")
            await callback.answer("Запит не надіслано. Зверніться до адміністратора.", show_alert=True)
            return
        await callback.answer("Запит надіслано.")

    @router.callback_query(F.data.regexp(r"^access:issue:[1-9][0-9]{0,15}$"))
    async def issue_access(callback: CallbackQuery) -> None:
        message = callback.message
        if (
            callback.from_user.id != admin_id
            or not isinstance(message, Message)
            or message.chat.id != admin_id
            or message.reply_markup is None
            or callback.data is None
        ):
            await callback.answer()
            return
        telegram_id = int(callback.data.rsplit(":", 1)[1])
        if store.has_access(telegram_id):
            await callback.answer("Ця людина вже має доступ.", show_alert=True)
            return
        code = store.issue_code(telegram_id)
        await callback.answer()
        await message.edit_text(
            f"{message.text}\n\nОдноразовий код на 24 години:\n{code}\n"
            "Надішліть його цій людині в особисті.",
        )

    @router.message(Login.waiting_for_code, F.text, ~F.text.startswith("/"))
    async def login(message: Message, state: FSMContext) -> None:
        if message.from_user is None or message.text is None:
            return
        code = message.text.strip()
        try:
            await message.delete()
        except TelegramAPIError:
            pass
        if not store.redeem(code, message.from_user.id):
            await message.answer("Код недійсний, прострочений або вже використаний.")
            return
        await state.clear()
        title, keyboard = menu_content(HOME)
        await message.answer(title, reply_markup=keyboard)

    @router.callback_query(F.data.startswith(MENU_PREFIX) | F.data.startswith(ACTION_PREFIX))
    async def handle_menu(callback: CallbackQuery) -> None:
        message = callback.message
        if not isinstance(message, Message) or message.chat.type != "private":
            await callback.answer()
            return
        if not store.has_access(callback.from_user.id):
            await callback.answer("Спочатку увійдіть через /start.", show_alert=True)
            return
        if callback.data is None:
            await callback.answer()
            return
        if power is not None and await power.menu_action(callback, message):
            return
        if callback.data.startswith(ACTION_PREFIX):
            await callback.answer("Поки не підключено.", show_alert=True)
            return
        page = callback.data.removeprefix(MENU_PREFIX)
        if page not in PAGES:
            await callback.answer("Відкрийте головне меню через /start.", show_alert=True)
            return
        await callback.answer()
        title, keyboard = menu_content(page)
        # Telegram rejects an edit when a repeated click leaves the message unchanged.
        if message.text != title or message.reply_markup != keyboard:
            await message.edit_text(title, reply_markup=keyboard)

    dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())
    dispatcher.include_router(router)
    if power is not None:
        dispatcher.include_router(power.router())
    return dispatcher


async def run(token: str, store: AccessStore, admin_id: int | None) -> None:
    power = Power(store, admin_id)
    async with Bot(token) as bot:
        monitor = asyncio.create_task(power.monitor(bot))
        try:
            await create_dispatcher(store, admin_id, power).start_polling(bot, close_bot_session=False)
        finally:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run", "issue-code"))
    parser.add_argument("telegram_id", nargs="?", type=int)
    args = parser.parse_args()
    path = Path(os.environ.get("ZMIST_DB_PATH") or Path(__file__).parent / "data" / "access.sqlite3")
    if args.command == "issue-code":
        if args.telegram_id is None or not 0 < args.telegram_id < 2**52:
            parser.error("Вкажіть Telegram ID отримувача: issue-code TELEGRAM_ID")
        print(AccessStore(path).issue_code(args.telegram_id))
        return
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        parser.error("Задайте BOT_TOKEN у змінних середовища.")
    logging.basicConfig(level=logging.INFO)
    raw_admin_id = os.environ.get("ZMIST_ADMIN_ID", "").strip()
    if raw_admin_id and (not raw_admin_id.isascii() or not raw_admin_id.isdecimal()
                         or len(raw_admin_id) > 16 or not 0 < int(raw_admin_id) < 2**52):
        parser.error("ZMIST_ADMIN_ID має містити ваш числовий Telegram ID.")
    admin_id = int(raw_admin_id) if raw_admin_id else None
    asyncio.run(run(token, AccessStore(path), admin_id))


if __name__ == "__main__":
    main()

