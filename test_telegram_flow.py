import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, GetChat, GetChatMember, SendMessage, SendPhoto

from access import AccessStore
from bot import create_dispatcher
from bot_settings import BotSettings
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
        self.config = Path(directory.name) / ".env"
        self.config.write_text(f"BOT_TOKEN=42:local_test_only\nZMIST_ADMIN_IDS={self.admin}\n",encoding="utf-8")
        self.settings = BotSettings(self.config)
        self.power = Power(self.store, self.admin, can_manage=self.settings.can_manage)
        self.dispatcher = create_dispatcher(self.store, self.settings, self.power)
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

    async def test_unlisted_id_cannot_open_menu_even_with_old_sqlite_access(self):
        self.store.redeem(self.store.issue_code(self.editor), self.editor)
        [message] = await self.feed(message=self.message(self.editor, "/start"))
        self.assertIsInstance(message, SendMessage)
        self.assertIn("Доступ закрито", message.text)
        [answer] = await self.click(self.editor, "menu:home")
        self.assertIsInstance(answer, AnswerCallbackQuery)
        self.assertTrue(answer.show_alert)

    async def test_autopost_updates_color_in_the_same_menu(self):
        _, off = await self.click(self.admin, "menu:power_autopost")
        self.assertEqual(off.reply_markup.inline_keyboard[1][0].text, "🔴 Вимкнути")
        _, on = await self.click(self.admin, "action:power_autopost_on")
        self.assertEqual(on.reply_markup.inline_keyboard[0][0].text, "🟢 Увімкнути")
        _, off = await self.click(self.admin, "action:power_autopost_off")
        self.assertEqual(off.reply_markup.inline_keyboard[1][0].text, "🔴 Вимкнути")

    async def test_channel_picker_checks_rights_and_persists_channel(self):
        _, channel_menu = await self.click(self.admin, "menu:power_channels")
        self.assertIn("канал ще не підключено", channel_menu.text)
        _, prompt = await self.click(self.admin, "action:power_channel_connect")
        picker = prompt.reply_markup.keyboard[0][0].request_chat
        self.assertTrue(picker.chat_is_channel)
        self.assertIn("Увага!", prompt.text)
        chat = SimpleNamespace(id=-100123, type="channel", title="Тест")
        rights = SimpleNamespace(status="administrator", can_post_messages=True, can_edit_messages=False)

        def api_response(bot, method, **options):
            if isinstance(method, GetChat):
                return chat
            if isinstance(method, GetChatMember):
                return rights
            return True

        self.api.side_effect = api_response
        shared = self.message(self.admin, None)
        shared["chat_shared"] = {"request_id": picker.request_id, "chat_id": chat.id}
        await self.feed(message=shared)
        self.assertFalse(self.power.channel)
        rights.can_edit_messages = True
        await self.feed(message=shared)
        restarted = Power(self.store, self.admin)
        self.assertEqual(restarted.channel, chat.id)
        self.assertIn("Тест", restarted.menu_content("power_channels")[0])

    async def test_disabled_schedule_skips_source(self):
        self.settings.add_admin(self.editor)
        with patch.object(self.power, "photo") as photo:
            _, reply = await self.click(self.editor, "action:power_current")
        photo.assert_not_called()
        self.assertEqual(reply.text, "Функцію графіків вимкнено.")

    async def test_schedule_tomorrow_sends_photo_and_publish_button(self):
        self.settings.add_admin(self.editor)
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

    async def test_id_grant_opens_menu_and_schedule_settings(self):
        _, settings_menu = await self.click(self.admin, "menu:settings")
        buttons = [b.callback_data for row in settings_menu.reply_markup.inline_keyboard for b in row]
        self.assertIn("action:access_grant", buttons)
        await self.click(self.admin, "action:access_grant")
        await self.feed(message=self.message(self.admin, str(self.editor)))
        self.assertTrue(BotSettings(self.config).can_manage(self.editor))
        [home] = await self.feed(message=self.message(self.editor, "/start"))
        self.assertIn("Доступ підтверджено", home.text)
        await self.click(self.editor, "action:power_monitor_on")
        self.assertTrue(self.power.enabled("monitor"))

        stranger = 404
        await self.feed(message=self.message(stranger, "/add_member 405"))
        self.assertFalse(self.settings.can_manage(405))
        await self.feed(message=self.message(self.editor, "/add_member 405"))
        self.assertTrue(self.settings.can_manage(405))

    async def test_grant_by_username_rechecks_current_telegram_account(self):
        await self.feed(message=self.message(self.admin, "/add_member @editor_test"))
        self.assertFalse(self.settings.can_manage(self.editor))
        await self.feed(message=self.message(self.editor, "/start"))
        chat = SimpleNamespace(id=self.editor, type="private", username="other_name")
        self.api.side_effect = lambda bot, method, **options: chat if isinstance(method, GetChat) else True
        await self.feed(message=self.message(self.admin, "/add_member @EDITOR_TEST"))
        self.assertFalse(self.settings.can_manage(self.editor))
        chat.username = "editor_test"
        await self.feed(message=self.message(self.admin, "/add_member @EDITOR_TEST"))
        self.assertTrue(self.settings.can_manage(self.editor))

    async def asyncTearDown(self):
        await self.dispatcher.storage.close()
