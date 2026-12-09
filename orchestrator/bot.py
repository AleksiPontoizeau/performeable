import asyncio
import fcntl
import logging
import os
import subprocess

from telegram import Update
from telegram.ext import Application, MessageHandler, filters

from capabilities import RequestError
from engine import Tasks
from improvement.telegram import install as install_workflows
from settings import credentials


def application(token, owner, chat, tasks, request=None, background=True):
    lock = asyncio.Lock()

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
                reply = await asyncio.to_thread(tasks.message, msg.text, paired=True)
            except RequestError as exc:
                reply = str(exc)
            except subprocess.TimeoutExpired:
                reply = "The Mac timed out waiting for GitHub. Send /status to check the queue, then resend the task."
            except (RuntimeError, ValueError) as exc:
                reply = str(exc) + ". Send /status to refresh the task."
            except OSError as exc:
                reply = f"The Mac could not read or save the task ({type(exc).__name__}). Check disk free with /status and retry."
            tasks.save("update-processed", last_update=update.update_id)
            if reply:
                await context.bot.send_message(chat, reply, protect_content=True)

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

    async def start(app):
        if background:
            try:
                await asyncio.to_thread(tasks.reconcile_closed)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                logging.getLogger("performeable").warning(
                    "GitHub issue state will be checked on the next message."
                )
            app.bot_data["watcher"] = asyncio.create_task(poll(app))

    async def stop(app):
        task = app.bot_data.get("watcher")
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    builder = Application.builder().token(token).post_init(start).post_stop(stop)
    if request:
        builder = builder.request(request).get_updates_request(request)
    app = builder.build()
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
