import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from access import AccessStore
from alerts import Alerts, format_post, relevant_text
from alerts_source import parse_posts

HTML = """<div class="tgme_widget_message" data-post="kpszsu/5">
<div class="tgme_widget_message_text js-message_text"><i class="emoji"><b>🏍</b></i> Полтава: БпЛА<br/>Дніпро: БпЛА</div>
<time datetime="2026-10-26T16:56:00+00:00" class="time">16:56</time></div>"""


class AlertsTest(unittest.IsolatedAsyncioTestCase):
    def test_parse_and_filter(self):
        [(post_id, _, text)] = parse_posts(HTML)
        self.assertEqual(post_id, 5)
        self.assertEqual(relevant_text(text), "🏍 Полтава: БпЛА")
        self.assertEqual(relevant_text("БпЛА на Черкащину з Полтавщини.\nБпЛА на захід."), "")
        self.assertTrue(relevant_text("БпЛА на Полтавщину, курсом на Кобеляки"))
        self.assertEqual(format_post("Полтава: БпЛА."), "Полтава: БпЛА, – ПС.")

    async def test_publishes_only_new_and_only_once(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                "os.environ", {"ZMIST_ALERTS_CHANNEL": "@test"}):
            alerts = Alerts(AccessStore(Path(folder) / "db.sqlite3"), SimpleNamespace(channel="", admin_id=1))
            bot = SimpleNamespace(send_message=AsyncMock(
                return_value=SimpleNamespace(message_id=10)))
            alerts.set_autopost(True)
            now = int(time.time()) + 1
            posts = [(1, now - 3600, "Полтава: старе"), (2, now, "Полтава: нове")]
            with patch("alerts.fetch_posts", AsyncMock(return_value=posts)):
                await alerts.check(bot)
                await alerts.check(bot)
            bot.send_message.assert_awaited_once()
            self.assertIn("нове", bot.send_message.await_args.args[1])

    async def test_offers_once_and_publishes_by_button(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                "os.environ", {"ZMIST_ALERTS_CHANNEL": "@test"}):
            alerts = Alerts(AccessStore(Path(folder) / "db.sqlite3"),
                            SimpleNamespace(channel="", admin_id=1), lambda: (1,))
            bot = SimpleNamespace(send_message=AsyncMock(
                return_value=SimpleNamespace(message_id=10)))
            with patch("alerts.fetch_posts",
                       AsyncMock(return_value=[(2, int(time.time()), "Полтава: нове")])):
                await alerts.check(bot)
                await alerts.check(bot)
            bot.send_message.assert_awaited_once()
            callback = SimpleNamespace(bot=bot, answer=AsyncMock())
            await alerts.publish_button(callback, 2)
            await alerts.publish_button(callback, 2)
            self.assertEqual(bot.send_message.await_count, 2)
            self.assertEqual(bot.send_message.await_args.args[0], "@test")


if __name__ == "__main__":
    unittest.main()
