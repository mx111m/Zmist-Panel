import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.methods import GetChat
from aiogram.types import ForceReply, ReplyParameters

from access import AccessStore
from bot import create_dispatcher
from bot_settings import BotSettings
from power import Power, change_message
from power_source import QUEUES, SchedulePhoto, read_windows


class ScheduleTextTests(unittest.TestCase):
    def test_text_report(self):
        lines = [f"{q} черга без відключень" for q in sorted(QUEUES - {"1.1"})]
        lines.append("1.1 черга 07:30-09:00; 22:30-24:00")
        result = read_windows("\n".join(lines))
        self.assertEqual(result["1.1"], [[450, 540], [1350, 1440]])
        self.assertEqual(result["6.2"], [])
        with self.assertRaises(RuntimeError):
            read_windows("\n".join(lines[:-1]))

    def test_grouping_and_same_duration(self):
        old = {"1.1": [[0, 180]], "1.2": [[0, 120]], "6.2": [[60, 180]], "3.1": []}
        new = {"1.1": [[0, 120]], "1.2": [[0, 60]], "6.2": [[90, 210]], "3.1": [[0, 30]]}
        self.assertEqual(change_message(old, new),
            "🔴 Збільшили час відключень для черги 3.1. Для черг 1.1, 1.2 зменшили. Для черги 6.2 змінили години відключень.")
        self.assertEqual(change_message({"1.1": [[0, 30]]}, {"1.1": []}),
                         "🟢 Зменшили відключення для черги 1.1.")
        self.assertEqual(change_message(old, old), "")


class PublicationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = AccessStore(Path(directory.name) / "test.sqlite")
        self.power = Power(self.store, 101)
        self.power.channel = "@test_schedule"
        self.day = date(2026, 12, 28)
        self.chat = SimpleNamespace(id=-100123, username="test_schedule", type="channel")
        self.bot = AsyncMock()
        self.bot.get_chat.return_value = self.chat
        self.before = SchedulePhoto(b"old image", {"1.1": [[0, 60]]})
        self.after = SchedulePhoto(b"new image", {"1.1": [[0, 120]]})

    async def test_bound_post_edit_publishes_notice_once(self):
        self.power.save_post(self.day, self.chat.id, 55)
        await self.power.update(self.bot, self.day, self.before)
        self.bot.send_message.assert_not_awaited()
        self.bot.edit_message_media.reset_mock()
        await self.power.update(self.bot, self.day, self.after)
        await self.power.update(self.bot, self.day, self.after)
        self.bot.edit_message_media.assert_awaited_once()
        self.assertEqual(self.bot.edit_message_media.await_args.kwargs["message_id"], 55)
        self.bot.send_message.assert_awaited_once_with(
            self.chat.id, "🔴 Збільшили час відключень для черги 1.1.",
            reply_parameters=ReplyParameters(message_id=55, allow_sending_without_reply=False),
        )
        self.assertEqual(Power(self.store, 101).published_windows(self.day), self.after.windows)

    async def test_retry_notice_after_telegram_failure(self):
        self.power.save_post(self.day, self.chat.id, 55)
        await self.power.update(self.bot, self.day, self.before)
        self.bot.edit_message_media.reset_mock()
        self.bot.send_message.side_effect = [TimeoutError("connection"), None]
        with self.assertRaises(TimeoutError):
            await self.power.update(self.bot, self.day, self.after)
        await self.power.update(self.bot, self.day, self.after)
        self.bot.edit_message_media.assert_awaited_once()
        self.assertEqual(self.bot.send_message.await_count, 2)
        await self.power.update(self.bot, self.day, self.after)
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_bind_rejects_other_channel_and_same_post_for_another_day(self):
        with patch("power.kyiv_day", return_value=self.day):
            with self.assertRaisesRegex(ValueError, "інший канал"):
                await self.power.bind_post(self.bot, self.day, "https://t.me/other/55")
            await self.power.bind_post(self.bot, self.day, "https://t.me/c/123/55")
            with self.assertRaisesRegex(ValueError, "іншу дату"):
                await self.power.bind_post(self.bot, self.day + timedelta(days=1), "https://t.me/test_schedule/55")
        self.assertEqual(self.power.stored_post(self.day), (self.chat.id, 55, None))

    async def test_admin_selects_tomorrow_and_replies_with_link(self):
        admin = 101
        config = self.store.path.with_name(".env")
        config.write_text(f"ZMIST_ADMIN_IDS={admin}\n",encoding="utf-8")
        dispatcher = create_dispatcher(self.store, BotSettings(config), self.power)
        self.addAsyncCleanup(dispatcher.storage.close)
        user = {"id": admin, "is_bot": False, "first_name": "Admin"}
        bot_user = {"id": 42, "is_bot": True, "first_name": "Bot"}
        chat = {"id": admin, "type": "private"}
        base = {"date": 1700000000, "chat": chat}
        async with Bot("42:local_test_only") as bot:
            with patch("power.kyiv_day", return_value=self.day):
                with patch.object(bot.session, "make_request", side_effect=lambda bot, method, **kw:
                                  self.chat if isinstance(method, GetChat) else True) as api:
                    async def button(number, data):
                        await dispatcher.feed_raw_update(bot, {"update_id": number, "callback_query": {
                            "id": str(number), "from": user, "chat_instance": "test", "data": data,
                            "message": dict(base, message_id=1, text="Меню", **{"from": bot_user}),
                        }})
                    await button(1, "action:power_new")
                    menu = api.await_args_list[-1].args[1]
                    tomorrow = menu.reply_markup.inline_keyboard[1][0].callback_data
                    self.assertEqual(tomorrow, "power:help:2026-12-29")
                    await button(2, tomorrow)
                    prompt = api.await_args_list[-1].args[1]
                    self.assertIsInstance(prompt.reply_markup, ForceReply)
                    await dispatcher.feed_raw_update(bot, {"update_id": 3, "message": dict(
                        base, message_id=3, text="https://t.me/test_schedule/55",
                        reply_to_message=dict(base, message_id=2, text=prompt.text, **{"from": bot_user}),
                        **{"from": user},
                    )})
        self.assertEqual(self.power.stored_post(self.day + timedelta(days=1)), (self.chat.id, 55, None))
