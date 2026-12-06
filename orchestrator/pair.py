import asyncio
import getpass
import secrets
import sys
import time

from telegram import Bot
from telegram.error import TelegramError

from settings import save_pair


async def pair():
    token = getpass.getpass("Paste your BotFather token (hidden): ").strip()
    challenge = "/pair " + secrets.token_hex(8)
    async with Bot(token) as bot:
        if (await bot.get_webhook_info()).url:
            raise ValueError(
                "Use a dedicated bot with long polling and no existing webhook."
            )
        print(
            f"Open https://t.me/{bot.username} in your own private chat and send {challenge}",
            flush=True,
        )
        end = time.monotonic() + 300
        offset = None
        while time.monotonic() < end:
            for update in await bot.get_updates(
                offset=offset, timeout=15, allowed_updates=["message"]
            ):
                offset = update.update_id + 1
                msg = update.message
                if (
                    msg
                    and msg.chat.type == "private"
                    and msg.from_user
                    and not msg.from_user.is_bot
                    and msg.text == challenge
                    and msg.from_user.id == msg.chat_id
                ):
                    save_pair(token, msg.from_user.id, msg.chat_id)
                    await bot.send_message(
                        msg.chat_id, "Performeable is paired with this private chat."
                    )
                    print(
                        f"Paired. Your private chat ID is {msg.chat_id}. Credentials saved locally."
                    )
                    return
        raise ValueError("Pairing timed out. Run again for a new code.")


if __name__ == "__main__":
    try:
        asyncio.run(pair())
    except (ValueError, TelegramError, KeyboardInterrupt) as exc:
        print(
            f"Pairing did not finish ({type(exc).__name__}). Check the token and try again.",
            file=sys.stderr,
        )
        sys.exit(1)
