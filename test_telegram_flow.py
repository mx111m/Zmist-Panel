import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto

from access import AccessStore
from bot import create_dispatcher
from power import Power
from power_source import SchedulePhoto


class TelegramFlowTests(unittest.IsolatedAsyncioTestCase):
    editor = 101
    admin = 201

    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = AccessStore(Path(directory.name) / "test.sqlite")
        self.bot = Bot("42:local_test_only")
        self.addAsyncCleanup(self.bot.session.close)
        self.power = Power(self.store, self.admin)
        self.dispatcher = create_dispatcher(self.store, self.admin, self.power)
        self.update_id = 0
        self.api = self.enterContext(
            patch.object(self.bot.session, "make_request", return_value=True)
        )

    def user(self, user_id):
        return {"id": user_id, "is_bot": False, "first_name": "Test", "username": "editor_test"}

    def message(self, user_id, text):
        return {
            "message_id": 10,
            "date": 1700000000,
            "chat": {"id": user_id, "type": "private"},
            "from": self.user(user_id),
            "text": text,
        }

    async def feed(self, **payload):
        self.update_id += 1
        self.api.reset_mock()
        await self.dispatcher.feed_raw_update(self.bot, {"update_id": self.update_id, **payload})
        return [call.args[1] for call in self.api.await_args_list]

    async def click(self, user_id, data, text="Меню"):
        message = self.message(user_id, text)
        message["reply_markup"] = {"inline_keyboard": [[{"text": "Дія", "callback_data": data}]]}
        return await self.feed(callback_query={
            "id": str(self.update_id + 1),
            "from": self.user(user_id),
            "chat_instance": "local-chat",
            "message": message,
            "data": data,
        })

    async def test_start_requests_access_and_blocks_menu(self):
        [message] = await self.feed(message=self.message(self.editor, "/start"))
        self.assertIsInstance(message, SendMessage)
        self.assertEqual(message.reply_markup.inline_keyboard[0][0].callback_data, "access:request")
        [answer] = await self.click(self.editor, "menu:home")
        self.assertIsInstance(answer, AnswerCallbackQuery)
        self.assertTrue(answer.show_alert)
        self.assertFalse(self.store.has_access(self.editor))

    async def test_request_approval_code_and_restart(self):
        await self.feed(message=self.message(self.editor, "/start"))
        notice, answer = await self.click(self.editor, "access:request")
        self.assertIsInstance(notice, SendMessage)
        self.assertEqual(notice.chat_id, self.admin)
        self.assertIn("@editor_test", notice.text)
        self.assertEqual(answer.text, "Запит надіслано.")

        action = notice.reply_markup.inline_keyboard[0][0].callback_data
        rejected = await self.click(self.editor, action)
        self.assertEqual(len(rejected), 1)
        self.assertIsInstance(rejected[0], AnswerCallbackQuery)
        _, issued = await self.click(self.admin, action, notice.text)
        self.assertIsInstance(issued, EditMessageText)
        code = issued.text.splitlines()[-2]

        incorrect = await self.feed(message=self.message(self.editor, "wrong"))
        self.assertIn("Код недійсний", incorrect[-1].text)
        self.assertFalse(self.store.has_access(self.editor))

        accepted = await self.feed(message=self.message(self.editor, code))
        self.assertIn("Доступ підтверджено", accepted[-1].text)
        self.assertTrue(self.store.has_access(self.editor))

        await self.dispatcher.storage.close()
        self.dispatcher = create_dispatcher(AccessStore(self.store.path), self.admin)
        [home] = await self.feed(message=self.message(self.editor, "/start"))
        self.assertIn("Доступ підтверджено", home.text)

    async def test_disabled_schedule_skips_source(self):
        code = self.store.issue_code(self.editor)
        self.assertTrue(self.store.redeem(code, self.editor))
        with patch.object(self.power, "photo") as photo:
            _, reply = await self.click(self.editor, "action:power_current")
        photo.assert_not_called()
        self.assertEqual(reply.text, "Функцію графіків вимкнено.")

    async def test_schedule_tomorrow_sends_photo_and_publish_button(self):
        code = self.store.issue_code(self.editor)
        self.assertTrue(self.store.redeem(code, self.editor))
        self.power.set_enabled("monitor", True)
        self.power.save_post(date(2026, 12, 21), -100123, 456)
        with patch("power.kyiv_day", return_value=date(2026, 12, 21)):
            with patch.object(self.power, "photo", return_value=SchedulePhoto(b"simulated image", {})) as photo:
                _, preview = await self.click(self.editor, "action:power_tomorrow")
        photo.assert_awaited_once_with(date(2026, 12, 22))
        self.assertIsInstance(preview, SendPhoto)
        self.assertEqual(preview.chat_id, self.editor)
        buttons = [row[0].callback_data for row in preview.reply_markup.inline_keyboard]
        self.assertEqual(buttons, ["power:apply:2026-12-22", "power:help:2026-12-22"])

    async def asyncTearDown(self):
        await self.dispatcher.storage.close()
