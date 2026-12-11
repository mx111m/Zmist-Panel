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
                    used_by INTEGER
                );
                CREATE TABLE IF NOT EXISTS members (
                    telegram_id INTEGER PRIMARY KEY,
                    joined_at INTEGER NOT NULL
                );
            """)

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def issue_code(self) -> str:
        code = secrets.token_urlsafe(18)
        expires_at = int(time.time()) + 24 * 60 * 60
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO invitations (digest, expires_at) VALUES (?, ?)",
                (self.digest(code), expires_at),
            )
        return code

    def has_access(self, telegram_id: int) -> bool:
        with closing(self.connect()) as db:
            return db.execute(
                "SELECT 1 FROM members WHERE telegram_id = ?", (telegram_id,)
            ).fetchone() is not None

    def redeem(self, code: str, telegram_id: int) -> bool:
        if len(code) != 24 or any(
            c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in code
        ):
            return False
        now = int(time.time())
        with closing(self.connect()) as db, db:
            result = db.execute(
                """UPDATE invitations SET used_by = ?
                   WHERE digest = ? AND expires_at > ? AND used_by IS NULL""",
                (telegram_id, self.digest(code), now),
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

