import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from access import AccessStore
from menu import PAGES, HOME, menu_content

class AccessChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = AccessStore(Path(temp.name)/"test.sqlite")
    def test_unknown_user(self):
        self.assertFalse(self.store.has_access(301))
    def test_code_rejects_other_id(self):
        code = self.store.issue_code(301)
        self.assertFalse(self.store.redeem(code,302))
        self.assertTrue(self.store.redeem(code,301))
    def test_code_is_single_use(self):
        code = self.store.issue_code(301)
        self.assertTrue(self.store.redeem(code,301))
        self.assertFalse(self.store.redeem(code,301))
    def test_access_persists(self):
        self.assertTrue(self.store.redeem(self.store.issue_code(301),301))
        self.assertTrue(AccessStore(self.store.path).has_access(301))
    def test_reissue_revokes_unused_code(self):
        old = self.store.issue_code(301)
        current = self.store.issue_code(301)
        self.assertFalse(self.store.redeem(old,301))
        self.assertTrue(self.store.redeem(current,301))
    def test_bad_format(self):
        for code in ("", "x"*23, "*"*24):
            with self.subTest(code=code):
                self.assertFalse(self.store.redeem(code,301))
    def test_expiry_at_24_hours(self):
        with patch("access.time.time",return_value=100000):
            code = self.store.issue_code(301)
        with patch("access.time.time",return_value=186400):
            self.assertFalse(self.store.redeem(code,301))
    def test_concurrent_redemption(self):
        code = self.store.issue_code(301)
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(self.store.redeem,code,301) for _ in range(2)]
            self.assertEqual(sorted(f.result() for f in attempts),[False, True])
    def test_old_database_preserves_members(self):
        old = self.store.path.with_name("old.sqlite")

        with closing(sqlite3.connect(old)) as db, db:
            db.executescript("CREATE TABLE invitations (digest TEXT PRIMARY KEY, expires_at INTEGER NOT NULL, used_by INTEGER); CREATE TABLE members (telegram_id INTEGER PRIMARY KEY, joined_at INTEGER NOT NULL); INSERT INTO members VALUES (301, 1);")
        migrated = AccessStore(old)
        self.assertTrue(migrated.has_access(301))
        self.assertTrue(migrated.redeem(migrated.issue_code(302),302))

class MenuChecks(unittest.TestCase):
    def test_menu_routes(self):
        for page,(_,_,parent) in PAGES.items():
            _, keyboard = menu_content(page)
            actions = [b.callback_data for row in keyboard.inline_keyboard for b in row]
            if page != HOME:
                self.assertEqual(actions[-1],f"menu:{parent}")
            for action in actions:
                if action.startswith("menu:"):
                    self.assertIn(action[5:], PAGES)

if __name__ == '__main__':
    unittest.main()
