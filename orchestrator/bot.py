import asyncio
import fcntl
import logging
import os
import subprocess

from builder import Builder
from capabilities import RequestError
from engine import Tasks
from improvement.telegram import install as install_workflows
from settings import credentials
from telegram import Update
from telegram.ext import Application, MessageHandler, filters


def chunk(text):
    # A Telegram message can contain 4096 UTF-16 code units.
    prefix = text.encode("utf-16-le")[:8000].decode("utf-16-le", errors="ignore")
    return prefix, text[len(prefix) :]


async def deliver_build(bot, chat, builds):
    pending = builds.s.get("outbox", [])
    if pending:
        part, rest = chunk(pending[0])
        await bot.send_message(chat, part, protect_content=True)
        builds.save(outbox=([rest] if rest else []) + builds.s["outbox"][1:])


def application(token, owner, chat, tasks, request=None, background=True):
    lock = asyncio.Lock()
    builds = Builder(tasks.data, tasks.memory)

    async def on_text(update, context):
        msg = update.message
        if not (
            msg
            and msg.text
            and msg.chat.type == "private"
            and msg.chat.id == chat
            and msg.from_user
            and msg.from_user.id == owner
            and not msg.from_user.is_bot
        ):
            return
        async with lock:
            # Drop redeliveries across restarts without logging any incoming message text.
            if update.update_id <= tasks.s.get("last_update", -1):
                return
            try:
                words = msg.text.strip().split(maxsplit=1)
                cmd = words[0].lower() if words else ""
                if cmd == "/build":
                    if builds.s.get("start_update") == update.update_id:
                        reply = builds.status()
                    else:
                        reply = builds.start(
                            words[1] if len(words) > 1 else "", update.update_id
                        )
                elif cmd == "/stop":
                    reply = await builds.stop()
                elif cmd == "/status" and builds.s.get("active"):
                    reply = builds.status()
                else:
                    reply = await asyncio.to_thread(
                        tasks.message, msg.text, paired=True
                    )
                    if cmd == "/status" and builds.status():
                        reply = builds.status() + "\n\n" + reply
                    if cmd in ("/help", "/start"):
                        reply += "\n/build <feature-id> · /status · /stop"
            except RequestError as exc:
                reply = str(exc)
            except subprocess.TimeoutExpired:
                reply = "The Mac timed out waiting for GitHub. Send /status to check the queue, then resend the task."
            except (RuntimeError, ValueError) as exc:
                reply = str(exc) + ". Send /status to refresh the task."
            except FileNotFoundError as exc:
                reply = (
                    f"Build input missing: {exc.filename}. Check TARGET_REPO and docs/MANIFESTO.md."
                    if cmd == "/build"
                    else "Missing task file. Check the sandbox installation."
                )
            except OSError as exc:
                reply = f"The Mac could not read or save the task ({type(exc).__name__}). Check disk free with /status and retry."
            tasks.save("update-processed", last_update=update.update_id)
            while reply:
                part, reply = chunk(reply)
                await context.bot.send_message(chat, part, protect_content=True)

    async def poll(app):
        while True:
            try:
                async with lock:
                    pending = tasks.s.get("notification")
                    if not pending and tasks.s["phase"] not in (
                        "idle",
                        "preview",
                        "review",
                        "stopped",
                        "limit",
                    ):
                        pending = await asyncio.to_thread(tasks.advance)
                        if pending:
                            tasks.save("notification-pending", notification=pending)
                    if pending:
                        await app.bot.send_message(chat, pending, protect_content=True)
                        tasks.save("notification-delivered", notification=None)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("performeable").warning(
                    "Task update pending. Retrying."
                )
            await asyncio.sleep(5)

    async def build_notifications(app):
        while True:
            try:
                await deliver_build(app.bot, chat, builds)
            except Exception:
                logging.getLogger("performeable").warning("Build notification pending.")
            await asyncio.sleep(2)

    async def reviews():
        while True:
            try:
                await builds.collect_reviews()
            except Exception:
                logging.getLogger("performeable").warning(
                    "Build PR feedback sync pending."
                )
            await asyncio.sleep(120)

    async def start(app):
        if background:
            try:
                await asyncio.to_thread(tasks.reconcile_closed)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                logging.getLogger("performeable").warning(
                    "GitHub issue state will be checked on the next message."
                )
            app.bot_data["watchers"] = [
                asyncio.create_task(poll(app)),
                asyncio.create_task(build_notifications(app)),
                asyncio.create_task(reviews()),
            ]

    async def stop(app):
        for job in app.bot_data.get("watchers", []):
            job.cancel()
        await asyncio.gather(*app.bot_data.get("watchers", []), return_exceptions=True)
        if builds.s.get("active"):
            await builds.stop()
            builds.notify("Bot shutdown. " + builds.status())

    builder = Application.builder().token(token).post_init(start).post_stop(stop)
    if request:
        builder = builder.request(request).get_updates_request(request)
    app = builder.build()
    app.bot_data["builder"] = builds
    app.add_handler(MessageHandler(filters.TEXT, on_text))
    install_workflows(app, owner, chat, tasks.data, enabled=background)
    return app


if __name__ == "__main__":
    os.umask(0o077)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.CRITICAL)
    token, user, chat = credentials()
    tasks = Tasks()
    with (tasks.data / "bot.lock").open("a") as fp:
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        from telegram.error import TelegramError

        try:
            application(token, user, chat, tasks).run_polling(
                allowed_updates=[Update.MESSAGE], drop_pending_updates=False
            )
        except TelegramError as exc:
            raise SystemExit(
                f"Telegram polling failed ({type(exc).__name__}). Check local pairing."
            ) from None
