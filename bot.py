import argparse
import asyncio
import logging
import os
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import Message

from access import AccessStore


MENU = "Головне меню ZMIST Control\n\nДоступ підтверджено."


class Login(StatesGroup):
    waiting_for_code = State()


def create_dispatcher(store: AccessStore) -> Dispatcher:
    router = Router()
    router.message.filter(F.chat.type == "private")

    @router.message(CommandStart())
    async def start(message: Message, state: FSMContext) -> None:
        if message.from_user is None:
            return
        if store.has_access(message.from_user.id):
            await state.clear()
            await message.answer(MENU)
            return
        await state.set_state(Login.waiting_for_code)
        await message.answer("Введіть одноразовий код, який вам надав адміністратор.")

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
        await message.answer(MENU)

    dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())
    dispatcher.include_router(router)
    return dispatcher


async def run(token: str, store: AccessStore) -> None:
    async with Bot(token) as bot:
        await create_dispatcher(store).start_polling(bot, close_bot_session=False)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run", "issue-code"))
    args = parser.parse_args()
    path = Path(os.environ.get("ZMIST_DB_PATH") or Path(__file__).parent / "data" / "access.sqlite3")
    if args.command == "issue-code":
        print(AccessStore(path).issue_code())
        return
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        parser.error("Задайте BOT_TOKEN у змінних середовища.")
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run(token, AccessStore(path)))


if __name__ == "__main__":
    main()

