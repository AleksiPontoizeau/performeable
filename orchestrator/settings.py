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
    extra = []
    if ENV.exists():
        extra = [
            line
            for line in ENV.read_text().splitlines()
            if line.startswith("TARGET_REPO=")
        ]
    with tempfile.NamedTemporaryFile(mode="w", dir=ENV.parent, delete=False) as out:
        out.write(
            f"TELEGRAM_BOT_TOKEN={token}\nTELEGRAM_USER_ID={user}\nTELEGRAM_CHAT_ID={chat}\n"
        )
        if extra:
            out.write(extra[-1] + "\n")
    os.replace(out.name, ENV)


def build_config():
    """Only /build needs a target and Codex. Sandbox-only installations still work."""
    import shutil

    values = {}
    if ENV.exists():
        if ENV.is_symlink() or ENV.stat().st_mode & 0o077:
            raise ValueError("The bot .env must be private (mode 600).")
        values = dict(
            line.split("=", 1) for line in ENV.read_text().splitlines() if "=" in line
        )
    target = os.environ.get("TARGET_REPO") or values.get("TARGET_REPO")
    if not target or not Path(target).expanduser().is_absolute():
        raise ValueError(
            "Set TARGET_REPO to the absolute path of the VoxClone checkout."
        )
    binary = shutil.which("codex")
    if not binary:
        raise ValueError("Codex is missing from the bot PATH.")
    return Path(target).expanduser().resolve(strict=True), os.path.abspath(binary)
