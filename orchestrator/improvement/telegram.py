"""Private Telegram controls. Only local records contain evidence and full reports."""

import asyncio
import difflib
import fcntl
import json
import logging
import os

from telegram.ext import ApplicationHandlerStop, MessageHandler, filters

from .cli import default_root
from .loop import Workflow
from .store import WorkflowError, data, key, now, write
from .watch import connection, cycle

HELP = (
    "/perf run <aggregate evidence>\n/perf feedback <run-id> <correction>\n"
    "/perf eval · /perf improve · /perf status\n/perf show <id> · /perf approve <proposal-id> "
    "· /perf rollback <proposal-id>\n/perf use <workflow> selects a workflow initialized on the Mac. "
    "Reply to a run result to give feedback."
)
MODEL_ACTIONS = {"run", "feedback", "eval", "improve"}


def summary(row):
    if "score" in row:
        s = row["score"]
        msg = (
            f"{row['id']} · {row.get('status', 'evaluated')}\n"
            f"Passed {s['before']}/{s['total']} → {s['after']}/{s['total']}. "
            f"{len(s['regressions'])} regressions."
        )
        if row.get("candidate"):
            delta = list(
                difflib.ndiff(
                    row["active_skill"].splitlines(), row["candidate"].splitlines()
                )
            )
            msg += f"\nSkill diff: +{sum(x.startswith('+ ') for x in delta)} / −{sum(x.startswith('- ') for x in delta)} lines."
            for before, after in zip(row["baseline"][:6], row["replay"][:6]):
                old = sum(c["pass"] for c in before["checks"])
                new = sum(c["pass"] for c in after["checks"])
                msg += f"\n{before['case']}: {old} → {new} of {len(after['checks'])}"
        if row.get("status") == "awaiting approval":
            msg += (
                f"\nInspect the skill diff on your Mac with perf show {row['workflow']} {row['id']}."
                f"\nTo apply it, send /perf approve {row['id']}."
            )
        return msg
    if row.get("kind") == "run":
        verdict = "passed" if row["verification"]["pass"] else "failed"
        return (
            f"{row['id']} · verification {verdict}\n{len(row['specialists'])} specialists, "
            f"{row['repairs']} repair passes. Read the report with perf show {row['workflow']} {row['id']}. "
            "Reply here with a correction."
        )
    if "pending" in row:
        recent = ", ".join(r["id"] for r in row["recent"][:3]) or "none"
        return (
            f"{row['workflow']} · {row['cases']} eval cases · {row['corrections']} corrections\n"
            f"Recent: {recent}\nPending approval: {', '.join(row['pending']) or 'none'}"
        )
    if row.get("case"):
        return f"Saved correction and calibrated {row['case']}. Send /perf improve to compare skills."
    if row.get("status") == "not a correction":
        return "This reply did not correct the report. Reply with what was wrong and the expected result."
    return f"{row['status']} · {row.get('proposal', '')}".strip()


class Control:
    def __init__(self, root, logs, workflow_factory=Workflow):
        self.root, self.logs, self.factory = root, logs, workflow_factory
        self.dir = root / ".performeable" / "telegram"
        self.statefile = self.dir / "control.json"
        self.jobs = self.dir / "jobs"

    def state(self):
        return (
            data(self.statefile)
            if self.statefile.exists()
            else {"workflow": "weekly-seo", "replies": {}}
        )

    def log(self, event, job):
        self.logs.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.logs / "tasks.jsonl").open("a") as out:
            os.fchmod(out.fileno(), 0o600)
            fcntl.flock(out, fcntl.LOCK_EX)
            print(
                json.dumps(
                    {
                        "at": now(),
                        "event": event,
                        "id": job["id"],
                        "action": job["action"],
                        "workflow": job["workflow"],
                    }
                ),
                file=out,
            )

    def workflow(self, name):
        return self.factory(self.root, name)

    def command(self, state, text, update, reply_id=None):
        target = state["replies"].get(str(reply_id))
        if text.split(maxsplit=1)[0].split("@")[0].lower() == "/perf":
            words = text.split(maxsplit=1)
            command = words[1] if len(words) > 1 else "help"
        elif (
            text.lower() == "go"
            and target
            and target.get("draft")
            and target["draft"] == state.get("draft", {}).get("id")
        ):
            command = "go"
        elif target and "run" in target:
            command = "feedback " + target["run"] + " " + text
        else:
            return None, None
        name = target["workflow"] if target and "run" in target else state["workflow"]
        action, _, arg = command.strip().partition(" ")
        action, arg = action.lower(), arg.strip()
        w = self.workflow(name)
        if action in ("help", "start"):
            return HELP, None
        if action == "use":
            w = self.workflow(key(arg))
            w.status()
            state.update(workflow=arg)
            state.pop("draft", None)
            return "Selected " + arg + ".", None
        if action == "cancel":
            state.pop("draft", None)
            return "Draft cleared.", None
        if action == "go":
            if "draft" not in state:
                return (
                    "There is no workflow draft. Send /perf run followed by aggregate evidence.",
                    None,
                )
            job = state["draft"]
            path = self.jobs / (job["id"] + ".json")
            if not path.exists():
                write(path, job)
                self.log("workflow-queued", job)
            state.pop("draft")
            return f"Queued {job['id']} on the Mac. The result will arrive here.", None
        if action in MODEL_ACTIONS:
            state.pop("draft", None)
            if not w.f.config.exists():
                raise WorkflowError(
                    f"Initialize {name} with perf init {name} on the Mac."
                )
            if action == "run" and not arg:
                raise WorkflowError("Send /perf run followed by aggregate evidence.")
            if action == "feedback":
                parts = arg.split(maxsplit=1)
                if len(parts) != 2:
                    raise WorkflowError(
                        "Send /perf feedback <run-id> followed by the correction."
                    )
                w.f.get(key(parts[0]), "run")
            if action in ("eval", "improve") and not w.f.cases():
                raise WorkflowError(
                    "There are no eval cases yet. Reply to a workflow result with a correction."
                )
            jid = "job-" + str(update)
            state["draft"] = {
                "id": jid,
                "action": action,
                "arg": arg,
                "workflow": name,
                "phase": "queued",
            }
            return (
                f"Plan: {action} for {name} using the Mac’s configured Codex plan. "
                "Send /perf go to start, or /perf cancel."
            ), {"draft": jid, "workflow": name}
        if action == "status":
            return summary(w.status()), None
        if action == "show":
            row = w.show(key(arg))
            return summary(row), (
                {"workflow": name, "run": row["id"]} if row["kind"] == "run" else None
            )
        if action in ("approve", "rollback"):
            return (
                summary(w.promote(key(arg), rollback=action == "rollback", wait=False)),
                None,
            )
        return "Unknown workflow command. Send /perf for the supported commands.", None

    def execute(self, job):
        w = self.workflow(job["workflow"])
        action, arg = job["action"], job["arg"]
        suffix = job["id"].partition("-")[2]
        if action == "run":
            row = w.run(arg, "paired Telegram", "run-tg-" + suffix)
        elif action == "feedback":
            rid, message = arg.split(maxsplit=1)
            row = w.feedback(rid, message)
        else:
            row = w.evaluate(
                improve=action == "improve",
                rid=("proposal" if action == "improve" else "eval") + "-tg-" + suffix,
            )
        binding = (
            {"workflow": job["workflow"], "run": row["id"]}
            if row.get("kind") == "run"
            else None
        )
        return summary(row), binding

    async def deliver(self, bot, chat, msg, binding):
        sent = await bot.send_message(chat, msg, protect_content=True)
        if binding:
            state = self.state()
            state["replies"][str(sent.message_id)] = binding
            write(self.statefile, state)

    async def pump(self, bot, chat):
        for path in sorted(self.jobs.glob("*.json")):
            job = data(path)
            if job["phase"] == "sent":
                continue
            if job["phase"] == "queued":
                try:
                    msg, binding = await asyncio.to_thread(self.execute, job)
                except (ValueError, RuntimeError, OSError) as exc:
                    msg, binding = failure(exc), None
                job.update(phase="ready", reply=msg, binding=binding)
                write(path, job)
            await self.deliver(bot, chat, job["reply"], job["binding"])
            write(path, {**job, "phase": "sent", "arg": ""})
            self.log("workflow-result", job)
            break


def failure(exc):
    if isinstance(exc, WorkflowError):
        return str(exc)
    if type(exc).__name__ == "RequestError":
        return str(exc)
    return f"The local workflow failed ({type(exc).__name__}). Check perf status on the Mac and retry."


def install(app, owner, chat, logs, *, enabled=True):
    control = Control(default_root(), logs)
    app.bot_data["workflow_control"] = control

    async def handle(update, context):
        msg = update.message
        if not (
            msg
            and msg.text
            and msg.text.strip()
            and msg.chat.type == "private"
            and msg.chat.id == chat
            and msg.from_user
            and msg.from_user.id == owner
            and not msg.from_user.is_bot
        ):
            return
        state = control.state()
        parent = msg.reply_to_message.message_id if msg.reply_to_message else None
        addressed = (
            msg.text.split(maxsplit=1)[0].split("@")[0].lower() == "/perf"
            or str(parent) in state["replies"]
        )
        if not addressed:
            return
        if update.update_id <= state.get("update", -1):
            raise ApplicationHandlerStop
        try:
            reply, binding = await asyncio.to_thread(
                control.command, state, msg.text, update.update_id, parent
            )
        except (ValueError, RuntimeError, OSError) as exc:
            reply, binding = failure(exc), None
        if reply is None:
            return
        state["replies"].update(control.state()["replies"])
        state["update"] = update.update_id
        write(control.statefile, state)
        await control.deliver(context.bot, chat, reply, binding)
        raise ApplicationHandlerStop

    app.add_handler(MessageHandler(filters.TEXT, handle), group=-1)
    if enabled:
        old_start, old_stop = app.post_init, app.post_stop

        async def start(application):
            if old_start:
                await old_start(application)
            application.bot_data["workflow_watcher"] = asyncio.create_task(
                background(application, chat)
            )

        async def stop(application):
            watcher = application.bot_data.pop("workflow_watcher", None)
            if watcher:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            if old_stop:
                await old_stop(application)

        app.post_init, app.post_stop = start, stop


async def background(app, chat):
    control = app.bot_data["workflow_control"]

    async def jobs():
        while True:
            try:
                await control.pump(app.bot, chat)
            except Exception:
                logging.getLogger("performeable").warning("Workflow delivery pending.")
            await asyncio.sleep(2)

    async def sources():
        while True:
            for path in sorted((control.root / "skills").glob("*/workflow.json")):
                try:
                    w = control.workflow(path.parent.name)
                    if connection(w) or any(w.f.inbox.glob("*.json")):
                        try:
                            result = await asyncio.to_thread(cycle, w)
                            health = {"checked": now(), "status": result["status"]}
                        except (OSError, ValueError, RuntimeError) as exc:
                            health = {
                                "checked": now(),
                                "status": "failed",
                                "error": failure(exc),
                            }
                        write(w.f.state / "watcher.json", health)
                    for ticket in sorted((w.f.state / "notifications").glob("*.json")):
                        event = data(ticket)
                        if not event["delivered"]:
                            rid = event.get("result", "")
                            if rid.startswith(("run-", "proposal-")):
                                row = w.f.get(rid)
                                binding = (
                                    {"workflow": w.f.name, "run": rid}
                                    if row["kind"] == "run"
                                    else None
                                )
                                await control.deliver(
                                    app.bot, chat, summary(row), binding
                                )
                            elif event["status"] == "failed":
                                await control.deliver(
                                    app.bot,
                                    chat,
                                    "A watched workflow failed. Check perf status "
                                    + w.f.name
                                    + " on the Mac.",
                                    None,
                                )
                            write(ticket, {**event, "delivered": True})
                except Exception:
                    logging.getLogger("performeable").warning(
                        "Workflow source unavailable. Will retry."
                    )
            await asyncio.sleep(300)

    await asyncio.gather(jobs(), sources())
