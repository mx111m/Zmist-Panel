import hashlib
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path


class AccessStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS invitations (
                    digest TEXT PRIMARY KEY,
                    expires_at INTEGER NOT NULL,
                    telegram_id INTEGER,
                    used_by INTEGER
                );
                CREATE TABLE IF NOT EXISTS members (
                    telegram_id INTEGER PRIMARY KEY,
                    joined_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS seen_usernames (
                    telegram_id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE
                );
            """)

        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            columns = {column[1] for column in db.execute("PRAGMA table_info(invitations)")}
            if "telegram_id" not in columns:
                db.execute("ALTER TABLE invitations ADD COLUMN telegram_id INTEGER")

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def issue_code(self, telegram_id: int) -> str:
        code = secrets.token_urlsafe(18)
        expires_at = int(time.time()) + 24 * 60 * 60
        with closing(self.connect()) as db, db:
            db.execute(
                "DELETE FROM invitations WHERE telegram_id = ? AND used_by IS NULL",
                (telegram_id,),
            )
            db.execute(
                "INSERT INTO invitations (digest, expires_at, telegram_id) VALUES (?, ?, ?)",
                (self.digest(code), expires_at, telegram_id),
            )
        return code

    def has_access(self, telegram_id: int) -> bool:
        with closing(self.connect()) as db:
            return db.execute(
                "SELECT 1 FROM members WHERE telegram_id = ?", (telegram_id,)
            ).fetchone() is not None

    def remember_username(self, telegram_id: int, username: str | None) -> None:
        with closing(self.connect()) as db, db:
            if username:
                db.execute("INSERT OR REPLACE INTO seen_usernames VALUES (?, ?)",
                           (telegram_id, username.casefold()))
            else:
                db.execute("DELETE FROM seen_usernames WHERE telegram_id = ?", (telegram_id,))

    def id_for_username(self, username: str) -> int | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT telegram_id FROM seen_usernames WHERE username = ?",
                             (username.casefold(),)).fetchone()
        return row[0] if row else None

    def redeem(self, code: str, telegram_id: int) -> bool:
        if len(code) != 24 or any(
            c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in code
        ):
            return False
        now = int(time.time())
        with closing(self.connect()) as db, db:
            result = db.execute(
                """UPDATE invitations SET used_by = ?
                   WHERE digest = ? AND expires_at > ? AND used_by IS NULL
                     AND telegram_id = ?""",
                (telegram_id, self.digest(code), now, telegram_id),
            )
            if result.rowcount != 1:
                return False
            db.execute(
                "INSERT OR IGNORE INTO members (telegram_id, joined_at) VALUES (?, ?)",
                (telegram_id, now),
            )
        return True

    @staticmethod
    def digest(code: str) -> str:
        return hashlib.sha256(code.encode("ascii")).hexdigest()

