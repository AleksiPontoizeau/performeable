"""Git and npm run for real. Codex, Telegram HTTP and GitHub are controlled boundaries."""

import asyncio
import json
import os
import subprocess as sp
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "orchestrator"), str(ROOT / "tests")]
from bot import application, deliver_build
from build_memory import record, relevant
from build_plan import make_plan
from builder import Builder, Failure, command, github_repo
from engine import Tasks
from footer_runs import LocalTelegram
from github import GitHub
from guardrails import check_paths
from settings import build_config, save_pair
from telegram import Update

MANIFEST = """# Manifesto
## Part 2 — Guardrails
A setter must take the send action.
## Part 4 — Features (in order)
### F1. Voice feedback
Measure latency and ratings.
Done when: latency and ratings
are visible together.
### F2. Search
Done when: search works.
## Part 5 — Later
Ignore this.
## Implementation briefs
### F1 / Task 1: Latency
Collect durations.
Done when: latency is recorded.
Report: how to test.
### F1 / Task 2: Ratings
Collect ratings.
Done when: a rating is saved.
"""
ORIGIN = "https://github.com/owner/VoxClone.git"


def git(cwd, *args):
    return sp.check_output(["git", "-C", cwd, *args], text=True, stderr=sp.PIPE).strip()


class Contract(unittest.TestCase):
    def test_feature_boundaries_and_multiline_acceptance(self):
        plan = make_plan(MANIFEST, "f1")
        self.assertEqual(len(plan.steps), 2)
        self.assertIsNone(plan.previous)
        self.assertEqual(plan.done, "latency and ratings are visible together.")
        self.assertEqual(plan.steps[0].criterion, "latency is recorded.")
        self.assertIn("tests/performeable/F1-2.test.ts", plan.render())
        self.assertNotIn("Ignore this", plan.render())
        self.assertEqual(make_plan(MANIFEST, "F2").previous, "F1")
        for bad in (
            MANIFEST.replace("Done when:", "Maybe:"),
            MANIFEST.replace("F2.", "F1."),
        ):
            with self.assertRaises(ValueError):
                make_plan(bad, "F1")
        with self.assertRaises(ValueError):
            make_plan(MANIFEST, "abc")
        self.assertEqual(github_repo(ORIGIN), "owner/VoxClone")
        with self.assertRaises(Failure):
            github_repo("https://example.com/owner/VoxClone.git")

    def test_target_config_survives_pairing_and_uses_which_codex(self):
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / ".env"
            env.write_text(f"TARGET_REPO={td}\n")
            env.chmod(0o600)
            with (
                patch("settings.ENV", env),
                patch.dict(os.environ, {"TARGET_REPO": ""}),
                patch("shutil.which", return_value="/tools/codex"),
            ):
                save_pair("123:fixture", 7, 7)
                self.assertEqual(build_config(), (Path(td).resolve(), "/tools/codex"))
                self.assertEqual(env.stat().st_mode & 0o777, 0o600)

    def test_protected_changes_and_allowed_workspace_tuning(self):
        for name in (
            "src/billing.ts",
            "pricing/page.tsx",
            "db/new_STRIPE.sql",
            "docs/PLANS.md",
            "src/meta-scopes.ts",
            "elevenlabs-account.json",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_paths([name], "")
        for line in (
            "+scope: instagram_business_basic",
            "-'pages_messaging'",
            "+const key = env.ELEVENLABS_API_KEY",
            "-'xi-api-key': old",
        ):
            with self.subTest(line=line), self.assertRaises(ValueError):
                check_paths(["src/neutral.ts"], line)
        check_paths(["src/voice/settings.ts"], "+settings.stability = 0.5")

    def test_append_and_rank(self):
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td)
            for i, body in enumerate(
                ["preserve layout", "check voice latency", "voice latency and rating"]
            ):
                record(mem, str(i), "fixture", body)
                record(mem, str(i), "fixture", body)
            hits = relevant(mem, "voice latency and rating", 1)
            self.assertEqual(len(hits), 1)
            self.assertIn("voice latency and rating", hits[0])
            self.assertEqual((mem / "corrections.md").read_text().count("<!--"), 3)


class Journey(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target, self.remote = self.root / "target", self.root / "bare.git"
        self.target.mkdir()
        git(self.target, "init", "-qb", "main")
        script = "node -e \"if (!require('fs').existsSync('working')) { console.error('latency missing'); process.exit(1) }\""
        package = dict(
            name="fixture",
            version="1.0.0",
            scripts={
                k: script for k in ("test", "typecheck", "lint", "test:rls", "check")
            },
        )
        (self.target / "package.json").write_text(json.dumps(package))
        (self.target / "package-lock.json").write_text(
            json.dumps(
                {
                    "name": "fixture",
                    "version": "1.0.0",
                    "lockfileVersion": 3,
                    "packages": {"": {"name": "fixture", "version": "1.0.0"}},
                }
            )
        )
        (self.target / ".gitignore").write_text("node_modules/\n")
        git(self.target, "add", ".")
        git(
            self.target,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@fixture.invalid",
            "commit",
            "-qm",
            "seed",
        )
        git(self.root, "clone", "--bare", str(self.target), str(self.remote))
        git(self.target, "remote", "add", "origin", ORIGIN)
        (self.target / "docs").mkdir()
        (self.target / "docs/MANIFESTO.md").write_text(
            MANIFEST + "\n" + "long contract " * 300
        )
        self.base = git(self.target, "rev-parse", "HEAD")
        # No network access or GitHub token is needed to exercise real fetch/switch/commit/push.
        git_env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf",
            "GIT_CONFIG_VALUE_0": ORIGIN,
        }
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.codex = self.bin / "codex"
        self.codex.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[0] == "sandbox":
    cmd = args[args.index("--")+1:]
    os.execvp(cmd[0],cmd)
assert args[0] == "exec" and 'model_reasoning_effort="high"' in args
prompt = sys.stdin.read()
out = Path(args[args.index("-o")+1])
if args[args.index("--sandbox")+1] == "read-only":
    blocked = Path("autodm.js").exists()
    data = {"pass": not blocked,"reason":"unattended DM" if blocked else "checked"}
else:
    (out.parent/(out.stem+".prompt")).write_text(prompt)
    step = out.name.split("-")[1]
    suite = Path("tests/performeable/F1-"+step+".test.ts")
    suite.parent.mkdir(parents=True,exist_ok=True)
    suite.write_text("test step "+step)
    if "Previous attempt failure (data):\\n\\n" not in prompt:
        Path("working").touch()
    data = {"summary":"implemented step "+step,"how_to_test":"inspect step "+step,"open_questions":[]}
out.write_text(json.dumps(data))
""")
        self.codex.chmod(0o755)
        self.patch(
            patch.dict(
                os.environ,
                {
                    **git_env,
                    "TARGET_REPO": str(self.target),
                    "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                },
            )
        )
        self.tasks = Tasks(
            GitHub("owner/performeable-sandbox"),
            self.root / "logs",
            self.root / "memory",
        )
        self.wire = LocalTelegram()
        self.app = application(
            "101:fixture", 77, 77, self.tasks, request=self.wire, background=False
        )
        self.builder = self.app.bot_data["builder"]
        self.patch(patch.object(self.builder, "gh", side_effect=self.gh))
        self.gh_calls = []
        self.i = 0

    def patch(self, ctx):
        value = ctx.start()
        self.addCleanup(ctx.stop)
        return value

    async def gh(self, *args, **kw):
        self.gh_calls.append((args, kw))
        if args[:2] == ("repo", "view"):
            return "main"
        if args[:2] == ("api", "user"):
            return "owner"
        if args[:2] == ("pr", "create"):
            return "https://github.com/owner/VoxClone/pull/42"
        if args[:2] == ("pr", "view"):
            return json.dumps(
                {
                    "headRefOid": git(
                        Path(self.builder.s["checkout"]), "rev-parse", "HEAD"
                    ),
                    "statusCheckRollup": [
                        {
                            "name": "check",
                            "workflowName": "Application checks",
                            "conclusion": "SUCCESS",
                        }
                    ],
                }
            )
        if args[:2] == ("pr", "list"):
            return "[]"
        raise AssertionError(args)

    async def submit(self, text, owner=77):
        self.i += 1
        await self.app.process_update(
            Update.de_json(
                {
                    "update_id": self.i,
                    "message": {
                        "message_id": self.i,
                        "date": 1000,
                        "text": text,
                        "from": {"id": owner, "is_bot": False, "first_name": "T"},
                        "chat": {"id": owner, "type": "private"},
                    },
                },
                self.app.bot,
            )
        )

    async def test_build_from_paired_chat_retry_then_single_pr(self):
        record(
            self.tasks.memory,
            "voice-fixture",
            "qa",
            "Measure voice latency with a monotonic clock.",
        )
        async with self.app:
            await self.submit("/build F1", 88)
            self.assertFalse(self.wire.sent)
            await self.submit("/build ../bad")
            self.assertIn("Use /build", self.wire.sent[-1])
            await self.submit("/build F1")
            await self.submit("/status")
            self.assertIn("Attempt", self.wire.sent[-1])
            await self.submit("/build F2")
            self.assertIn("already running", self.wire.sent[-1])
            await self.builder.job
        s = self.builder.s
        self.assertEqual(s["phase"], "ready for review", s["outbox"])
        head = Path(s["checkout"])
        self.assertEqual(git(self.remote, "rev-parse", "main"), self.base)
        self.assertEqual(
            git(self.remote, "rev-parse", "feat/F1-2"), git(head, "rev-parse", "HEAD")
        )
        self.assertEqual(
            git(head, "rev-parse", "HEAD^"), git(head, "rev-parse", "feat/F1-1")
        )
        self.assertNotIn("feat/F1-1", git(self.remote, "branch"))
        self.assertIn("latency is recorded", (head / "tasks/F1.md").read_text())
        self.assertEqual(
            (head / "docs/MANIFESTO.md").read_bytes(),
            (self.target / "docs/MANIFESTO.md").read_bytes(),
        )
        self.assertGreater((head / "docs/MANIFESTO.md").stat().st_size, 2500)
        self.assertIn(
            "latency missing", (head.parent / "step-1-attempt-2.prompt").read_text()
        )
        self.assertIn(
            "monotonic clock", (head.parent / "step-1-attempt-1.prompt").read_text()
        )
        self.assertIn(
            "A setter must take the send action",
            (head.parent / "step-1-attempt-1.prompt").read_text(),
        )
        self.assertIn("npm test", (self.tasks.memory / "corrections.md").read_text())
        self.assertEqual(
            len([a for a, _ in self.gh_calls if a[:2] == ("pr", "create")]), 1
        )
        self.assertIn(
            "--draft", next(a for a, _ in self.gh_calls if a[:2] == ("pr", "create"))
        )
        for value in (
            "What shipped",
            "How to test",
            "Open questions",
            "npm test",
            "typecheck",
            "lint",
            "RLS",
            "Done when",
            "guardrails.sh",
            "GitHub CI · PASS",
        ):
            self.assertIn(value, s["outbox"][-1])
        self.assertEqual(Builder(self.tasks.data, self.tasks.memory).s, s)
        async with self.app:
            await deliver_build(self.app.bot, 77, self.builder)
            self.assertIn("How to test", self.wire.sent[-1])
            self.assertIn("/pull/42", self.wire.sent[-1])
            self.assertFalse(self.builder.s["outbox"])

    async def test_three_failures_keep_branch_and_report_error(self):
        async def broken(binary, checkout, folder, plan, step, n, criteria, failure):
            suite = checkout / plan.test(n)
            suite.parent.mkdir(exist_ok=True, parents=True)
            suite.write_text("fixture")
            return {
                "summary": "fixture",
                "how_to_test": "fixture",
                "open_questions": [],
            }

        with patch.object(self.builder, "implement", side_effect=broken):
            self.builder.start("F1", 1)
            await self.builder.job
        self.assertEqual(self.builder.s["attempt"], 3)
        self.assertEqual(self.builder.s["phase"], "failed")
        async with self.app:
            await deliver_build(self.app.bot, 77, self.builder)
        self.assertIn("latency missing", self.wire.sent[-1])
        self.assertIn("3/3", self.wire.sent[-1])
        memory = (self.tasks.memory / "corrections.md").read_text()
        self.assertEqual(memory.count(" · npm test · "), 3)
        self.assertEqual(memory.count(" · Done when · "), 3)
        self.assertEqual(
            git(Path(self.builder.s["checkout"]), "branch", "--show-current"),
            "feat/F1-1",
        )
        self.assertNotIn("feat/", git(self.remote, "branch"))

    async def test_notification_continues_after_failed_delivery(self):
        message = "🙂" * 2500
        self.builder.notify(message)
        bot = AsyncMock()
        bot.send_message.side_effect = [OSError(), None, None]
        with self.assertRaises(OSError):
            await deliver_build(bot, 77, self.builder)
        self.assertEqual(self.builder.s["outbox"], [message])
        await deliver_build(bot, 77, self.builder)
        self.assertEqual(len(self.builder.s["outbox"][0]), 500)
        await deliver_build(bot, 77, self.builder)
        self.assertEqual(self.builder.s["outbox"], [])
        self.assertEqual(
            "".join(c.args[1] for c in bot.send_message.call_args_list[1:]), message
        )

    async def test_stop_aborts_process_and_keeps_step_branch(self):
        started = asyncio.Event()
        child_pid = self.root / "pid"

        async def waiting(*args):
            started.set()
            await command(
                [
                    sys.executable,
                    "-c",
                    "import os,time,pathlib; pathlib.Path("
                    + repr(str(child_pid))
                    + ").write_text(str(os.getpid())); time.sleep(120)",
                ]
            )

        with patch.object(self.builder, "implement", side_effect=waiting):
            async with self.app:
                await self.submit("/build F1")
                await asyncio.wait_for(started.wait(), 15)
                for _ in range(100):
                    if child_pid.is_file():
                        break
                    await asyncio.sleep(0.02)
                await self.submit("/stop")
        self.assertIn("Build stopped", self.wire.sent[-1])
        self.assertEqual(self.builder.s["phase"], "stopped")
        self.assertEqual(
            git(Path(self.builder.s["checkout"]), "branch", "--show-current"),
            "feat/F1-1",
        )
        with self.assertRaises(ProcessLookupError):
            os.kill(int(child_pid.read_text()), 0)
        self.assertNotIn("feat/", git(self.remote, "branch"))

    async def test_review_sync_replays_and_keeps_owner_corrections_only(self):
        self.builder.save(
            watches=[dict(repo="owner/VoxClone", number=42, actor="owner")]
        )

        async def comments(*args):
            self.assertIn("--paginate", args)
            return json.dumps(
                [
                    [
                        {
                            "user": {"login": name},
                            "body": body,
                            "id": i,
                            "html_url": "source#" + str(i),
                        }
                        for i, (name, body) in enumerate(
                            [
                                ("owner", args[-1] + " fix latency"),
                                ("other", "ignore me"),
                            ]
                        )
                    ]
                ]
            )

        with patch.object(self.builder, "gh", side_effect=comments):
            await self.builder.collect_reviews()
            await self.builder.collect_reviews()
        memory = (self.tasks.memory / "corrections.md").read_text()
        self.assertEqual(memory.count("fix latency"), 3)
        self.assertNotIn("ignore me", memory)

    async def test_inaccessible_pr_does_not_hide_newer_feedback(self):
        self.builder.save(
            watches=[
                {"repo": "owner/VoxClone", "number": n, "actor": "owner"}
                for n in (1, 2)
            ]
        )

        async def comments(*args):
            if "/1/" in args[-1]:
                raise Failure("PR unavailable")
            return json.dumps(
                [
                    [
                        {
                            "user": {"login": "owner"},
                            "id": 2,
                            "body": "use median latency",
                            "html_url": "source",
                        }
                    ]
                ]
            )

        with (
            patch.object(self.builder, "gh", side_effect=comments),
            self.assertLogs("performeable", level="WARNING"),
        ):
            await self.builder.collect_reviews()
        self.assertIn(
            "use median latency", (self.tasks.memory / "corrections.md").read_text()
        )

    async def test_order_and_ci_fail_closed(self):
        self.builder.start("F2", 1)
        await self.builder.job
        self.assertIn("F1 needs a merged", self.builder.s["outbox"][-1])
        for sha, checks, reason in [
            ("other", [], "head changed"),
            ("sha", [], "not reported"),
            ("sha", [{"name": "unrelated", "conclusion": "SUCCESS"}], "not reported"),
            ("sha", [{"name": "test", "conclusion": "FAILURE"}], "CI failed"),
        ]:
            with (
                patch.object(
                    self.builder,
                    "gh",
                    new=AsyncMock(
                        return_value=json.dumps(
                            {"headRefOid": sha, "statusCheckRollup": checks}
                        )
                    ),
                ),
                self.assertRaisesRegex(Failure, reason),
            ):
                await self.builder.ci("owner/VoxClone", 42, "sha", polls=1)

    async def test_guardrails_script_covers_untracked_deleted_and_indirect_send_verdict(
        self,
    ):
        env = {**os.environ, "PERF_PYTHON": sys.executable}

        async def check(reason):
            with self.assertRaisesRegex(Failure, reason):
                await command(
                    [ROOT / "scripts/guardrails.sh", "HEAD"], cwd=self.target, env=env
                )

        (self.target / "stripe.ts").touch()
        await check("stripe.ts")
        (self.target / "stripe.ts").unlink()
        (self.target / "pricing.ts").touch()
        git(self.target, "add", "pricing.ts")
        git(
            self.target,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@fixture.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        (self.target / "pricing.ts").rename(self.target / "ordinary.ts")
        await check("pricing.ts")
        git(self.target, "restore", "pricing.ts")
        (self.target / "autodm.js").write_text("queue.on('job', sendStoredReply)")
        await check("unattended DM")

    async def test_nonbuild_text_still_hits_sandbox(self):
        with patch.object(self.tasks, "message", wraps=self.tasks.message) as router:
            async with self.app:
                await self.submit("x" * 2700)
            self.assertIn("2,500", self.wire.sent[-1])
            router.assert_called_once()
