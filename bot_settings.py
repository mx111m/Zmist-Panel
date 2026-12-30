import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile


def _entries(text):
    entries = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and key and not key.startswith("#"):
            value = value.strip()
            if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
                value = value[1:-1]
            entries[key] = value
    return entries


def _admin_ids(value):
    if not value:
        return ()
    parts = [item.strip() for item in value.split(",")]
    if any(not re.fullmatch(r"[1-9][0-9]{0,15}", item) or int(item) >= 2**52 for item in parts):
        raise ValueError("У ZMIST_ADMIN_IDS запишіть числові Telegram ID через кому.")
    return tuple(dict.fromkeys(int(item) for item in parts))


class BotSettings:
    def __init__(self, path: Path):
        self.path = path
        fields = _entries(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        self.token = fields.get("BOT_TOKEN", "")
        self.admin_ids = _admin_ids(fields.get("ZMIST_ADMIN_IDS", ""))

    def can_manage(self, telegram_id):
        return telegram_id in self.admin_ids

    def add_admin(self, telegram_id):
        raw = self.path.read_bytes() if self.path.exists() else b""
        text = raw.decode("utf-8-sig")
        fields = _entries(text)
        ids = _admin_ids(fields.get("ZMIST_ADMIN_IDS", ""))
        if telegram_id in ids:
            self.admin_ids = ids
            return False
        new_ids = (*ids, telegram_id)
        line = "ZMIST_ADMIN_IDS=" + ",".join(map(str, new_ids))
        pattern = r"(?m)^[ \t]*ZMIST_ADMIN_IDS[ \t]*=[^\r\n]*"
        if re.search(pattern, text):
            updated = re.sub(pattern, line, text)
        else:
            updated = text + ("\n" if text and not text.endswith("\n") else "") + line + "\n"
        new_file = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, prefix=".env.", delete=False) as tmp:
                new_file = Path(tmp.name)
                tmp.write(updated.encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"))
            os.replace(new_file, self.path)
        finally:
            if new_file is not None:
                new_file.unlink(missing_ok=True)
        self.admin_ids = new_ids
        return True
