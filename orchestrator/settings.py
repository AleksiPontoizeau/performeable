"""Private Telegram configuration. Secrets are never interpolated into shell commands."""

import os
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
if ENV.is_symlink():
    shared = Path.home() / "Library/Application Support/Performeable/runtime/.env"
    if ENV.resolve() != shared:
        raise ValueError("Unexpected credential link")
    ENV = shared


def credentials():
    if not ENV.exists() or ENV.is_symlink() or ENV.stat().st_mode & 0o077:
        raise ValueError(
            "Run scripts/pair-telegram to create a private .env (mode 600)."
        )
    values = dict(
        line.split("=", 1) for line in ENV.read_text().splitlines() if "=" in line
    )
    return (
        values["TELEGRAM_BOT_TOKEN"],
        int(values["TELEGRAM_USER_ID"]),
        int(values["TELEGRAM_CHAT_ID"]),
    )


def save_pair(token, user, chat):
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or user <= 0 or user != chat:
        raise ValueError("A private user chat is required.")
    with tempfile.NamedTemporaryFile(mode="w", dir=ENV.parent, delete=False) as out:
        out.write(
            f"TELEGRAM_BOT_TOKEN={token}\nTELEGRAM_USER_ID={user}\nTELEGRAM_CHAT_ID={chat}\n"
        )
    os.replace(out.name, ENV)
