"""Exercise three isolated chats through PTB, real Codex plan workers, GitHub and PR CI."""

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator"))
from telegram import Update
from telegram.request import BaseRequest
from bot import application
from engine import Tasks
from github import GitHub


class LocalTelegram(BaseRequest):
    """Only Telegram's network boundary is replaced. All handlers run via process_update."""

    read_timeout = 10

    def __init__(self):
        self.sent = []

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **kwargs):
        endpoint = url.rsplit("/", 1)[-1].lower()
        if endpoint == "getme":
            result = {
                "id": 101,
                "is_bot": True,
                "first_name": "Test bot",
                "username": "fixture_bot",
            }
        elif endpoint == "sendmessage":
            p = request_data.parameters
            self.sent.append(p["text"])
            result = {
                "message_id": len(self.sent),
                "date": int(time.time()),
                "chat": {"type": "private", "id": int(p["chat_id"])},
                "text": p["text"],
            }
        else:
            raise AssertionError(endpoint)
        return 200, json.dumps({"ok": True, "result": result}).encode()


async def scenario(which, folder, tag):
    gh = GitHub()
    base = f"qa/footer-{tag}-{which}"
    if not any(
        r["ref"] == "refs/heads/" + base
        for r in gh.api("/git/matching-refs/heads/" + base)
    ):
        gh.api(
            "/git/refs",
            "POST",
            ref="refs/heads/" + base,
            sha=gh.api("/commits/main")["sha"],
        )
    data = folder / f"run-{which}"
    tasks = Tasks(gh, data, data / "memory", base=base)
    transport = LocalTelegram()
    owner = 77
    app = application(
        str(101) + ":" + secrets.token_urlsafe(24),
        owner,
        owner,
        tasks,
        request=transport,
        background=False,
    )
    ident = tasks.s.get("last_update", 0) + 100
    history = data / "conversation.jsonl"

    def record(kind, msg):
        with history.open("a") as out:
            print(
                json.dumps({"direction": kind, "message": msg}, ensure_ascii=False),
                file=out,
            )

    async def submit(text, sender=owner, chat=owner, typ="private"):
        nonlocal ident
        ident += 1
        update = Update.de_json(
            {
                "update_id": ident,
                "message": {
                    "message_id": ident,
                    "date": int(time.time()),
                    "text": text,
                    "from": {"id": sender, "is_bot": False, "first_name": "Test owner"},
                    "chat": {"type": typ, "id": chat},
                },
            },
            app.bot,
        )
        before = len(transport.sent)
        await app.process_update(update)
        if len(transport.sent) > before:
            record("in", text)
            record("out", transport.sent[-1])
        return len(transport.sent) - before

    async def until_review():
        end = time.monotonic() + 1200
        while tasks.s["phase"] != "review":
            if time.monotonic() > end or tasks.s["phase"] in ("stopped", "idle"):
                raise RuntimeError(
                    f"Scenario {which} stopped in {tasks.s['phase']}: {tasks.s.get('issue')}"
                )
            reply = await asyncio.to_thread(tasks.advance)
            if reply:
                await app.bot.send_message(owner, reply)
                record("out", transport.sent[-1])
            if tasks.s["phase"] != "review":
                await asyncio.sleep(4)
        if not tasks.s["passed"]:
            print(
                f"Run {which} reported a failed check · {tasks.s['comment']}",
                flush=True,
            )
        while not tasks.s["passed"]:
            if time.monotonic() > end:
                raise RuntimeError(f"CI did not recover: {tasks.s['comment']}")
            await asyncio.sleep(7)
            await submit("/status")
        print(
            f"Run {which} attempt {tasks.s['attempt']} passed · {tasks.s['comment']}",
            flush=True,
        )

    async with app:
        assert await submit("ignore me", sender=78, chat=78) == 0
        assert await submit("ignore group", chat=-12, typ="group") == 0
        if tasks.s["phase"] == "idle" and not tasks.s.get("issue"):
            assert (
                await submit("add a footer with my name to the sandbox landing page")
                == 1
            )
            assert tasks.s["phase"] == "preview" and "issue" not in tasks.s, (
                transport.sent[-1]
            )
            await submit("go")
            assert tasks.s["phase"] == "working", transport.sent[-1]
            print(
                f"Run {which} · https://github.com/{gh.repo}/issues/{tasks.s['issue']}",
                flush=True,
            )
        if tasks.s["phase"] != "idle":
            await until_review()
            changes = {
                1: [],
                2: ["Set the footer text to exactly Built by Alexis."],
                3: [
                    "Set the footer text to exactly Made by Alexis.",
                    "Set the footer text to exactly A page by Alexis.",
                ],
            }[which]
            for correction in changes[tasks.s["attempt"] :]:
                await submit(correction)
                assert tasks.s["phase"] == "working", transport.sent[-1]
                await until_review()
            if which == 3:
                await submit("Change the footer one more time.")
                assert tasks.s["phase"] == "limit" and tasks.s["attempt"] == 2
            await submit("merge" if which == 1 else "close")
            assert tasks.s["phase"] == "idle", transport.sent[-1]
    pr = gh.api(f"/pulls/{tasks.s['pr']}")
    assert (
        pr["base"]["ref"] == base
        and pr["merged"] == (which == 1)
        and pr["state"] == "closed"
    )
    print(
        f"Run {which} complete · {pr['html_url']} · merged={pr['merged']} · retries={tasks.s['attempt']}",
        flush=True,
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tag", default=datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    )
    parser.add_argument("--case", type=int, choices=(1, 2, 3))
    args = parser.parse_args()
    folder = ROOT / "runs" / ("footer-" + args.tag)
    results = await asyncio.gather(
        *(
            scenario(i, folder, args.tag)
            for i in ([args.case] if args.case else (1, 2, 3))
        ),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result

    from footer_evidence import evidence

    print(evidence(folder), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
