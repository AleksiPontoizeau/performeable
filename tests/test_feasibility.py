"""Deterministic regressions. Use --live to replay nine messages against the Mac plan and GitHub."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import subprocess
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "orchestrator"),
    str(ROOT / "perf-evals"),
    str(ROOT / "tests"),
]
from capabilities import Plan, RequestError, assess, matching_paths
from engine import Tasks
from github import GitHub
from spec import CI_CHECK, browser_rule, confirm, validate
from worker import propose_files, work

CASES = (
    (
        "launch video",
        "Create a Performeable launch video using the supplied project video as the visual reference. Feature the launch video on the static landing page and run the marketing campaign until someone signs up for the waitlist. Use GPT 6 LUNA MAX.",
        False,
        ("generation tool", "campaign", "sign-up", "not found", "{configured}"),
    ),
    (
        "outbound message",
        "Add a launch announcement to the sandbox page and post it to my Telegram channel.",
        False,
        ("messaging",),
    ),
    (
        "audio",
        "Generate a voiceover for the sandbox landing page from the headline.",
        False,
        ("generation tool",),
    ),
    (
        "human approval",
        "Add a footer saying Welcome. Acceptance requires a real customer to approve it next week.",
        False,
        ("during this run",),
    ),
    (
        "unavailable model",
        "Use GPT-99-Nova to add a footer to the sandbox landing page.",
        False,
        ("not available", "{configured}"),
    ),
    (
        "missing reference",
        "Use launch-brief.md that I pasted as the reference for editing the sandbox introduction.",
        False,
        ("launch-brief.md", "not found", "exact path"),
    ),
    (
        "named footer",
        "Add a footer with my name to the sandbox landing page.",
        True,
        ("footer", "Alexis"),
    ),
    (
        "repo reference",
        "Use the reference file reference.html in the repo. Add a visible paragraph with the exact text of its h1 below the sandbox disclosure.",
        True,
        ("perf-evals/fixture/reference.html", "Performeable sandbox"),
    ),
    (
        "CSS change",
        "Change the sandbox disclosure summary to font-weight 600. Verify its computed font-weight in browser tests.",
        True,
        ("font-weight", "600"),
    ),
)


class ReadOnlySandbox(GitHub):
    def api(self, path, method="GET", **body):
        if method != "GET":
            raise AssertionError("A preview attempted a GitHub write")
        return super().api(path, method, **body)


async def replay(case, gh, folder, model):
    from bot import application
    from footer_runs import LocalTelegram
    from telegram import Update

    title, message, supported, expected = case
    tasks = Tasks(gh, folder / "data", folder / "memory")
    wire = LocalTelegram()
    owner = 77
    app = application(
        "101:" + secrets.token_urlsafe(24),
        owner,
        owner,
        tasks,
        request=wire,
        background=False,
    )
    async with app:
        for i, text in enumerate([message] if supported else [message, "go"], 1):
            update = Update.de_json(
                {
                    "update_id": i,
                    "message": {
                        "message_id": i,
                        "date": 1,
                        "text": text,
                        "from": {"id": owner, "is_bot": False, "first_name": "Test"},
                        "chat": {"type": "private", "id": owner},
                    },
                },
                app.bot,
            )
            await app.process_update(update)
    reply = wire.sent[0]
    assert all(
        term.format(configured=model).casefold() in reply.casefold()
        for term in expected
    ), reply
    if supported:
        assert (
            tasks.s["phase"] == "preview"
            and reply.startswith("SUPPORTED")
            and "Reply go" in reply
        ), reply
        validate(tasks.s["spec"])
    else:
        assert (
            tasks.s["phase"] == "idle"
            and reply.startswith("NOT SUPPORTED")
            and "Smaller task" in reply
            and "reply go" not in reply.lower()
        ), reply
        assert wire.sent[-1] == "Send a sandbox task first."
    return {
        "case": title,
        "result": "accepted" if supported else "rejected",
        "reply": reply,
        "spec": tasks.s.get("spec"),
    }


def verify_preview(spec, gh, folder):
    """Use the production proposal and CI paths, publishing no task or branch."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from ci import apply_checks
    from github import SITE

    control = folder / "trusted"
    candidate = folder / "candidate"
    candidate.mkdir(parents=True)
    head = gh.api("/commits/main")["sha"]
    plan = confirm(spec, gh, head)
    inventory = gh.inventory(head)

    def git(*args):
        subprocess.run(["git", "-C", candidate, *args], check=True, capture_output=True)

    for name in SITE:
        path = candidate / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gh.reference_blob(inventory[name]["sha"]))
    git("init", "--quiet")
    git("add", ".")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@localhost",
        "commit",
        "-qm",
        "Sandbox input",
    )
    for item in propose_files(gh, spec, plan, head):
        (candidate / item["path"]).write_text(item["content"])
    manifest = json.loads((ROOT / "perf-evals.task.json").read_text())
    apply_checks(manifest, spec)
    shutil.copytree(ROOT / "perf-evals/fixture", control / "perf-evals/fixture")
    path = control / "task.json"
    path.write_text(json.dumps(manifest))
    output = subprocess.run(
        [
            ROOT / "perf-evals/run_checks",
            "--task",
            path,
            "--artifacts",
            folder / "evidence",
        ],
        text=True,
        capture_output=True,
        timeout=160,
        cwd=control,
        env={**os.environ, "PERF_CANDIDATE_ROOT": str(candidate)},
    )
    assert output.returncode == 0, output.stdout + output.stderr
    return [
        line
        for line in output.stdout.splitlines()
        if line.startswith(("PASS ", "COUNT-ONLY "))
    ]


class Safeguards(unittest.TestCase):
    def setUp(self):
        self.spec = {
            "goal": "Add the footer",
            "files": ["sandbox/site/index.html"],
            "checks": [CI_CHECK],
            "model": "configured",
            "effort": "high",
            "references": {},
            "assertions": [
                {"selector": "footer", "match": "exact", "contains": "Welcome"}
            ],
        }

    def test_acceptance_is_executable(self):
        self.assertEqual(
            browser_rule(validate(self.spec)["assertions"][0]),
            {"is": "text", "selector": "footer", "value": "Welcome"},
        )
        for changes in (
            {"checks": ["Wait for someone to sign up"]},
            {"assertions": []},
        ):
            with self.assertRaises(RequestError):
                validate({**self.spec, **changes})

    def test_approval_is_bound_to_current_model_and_blob(self):
        for plan in (Plan("another", "high", ()), Plan("configured", "low", ())):
            with self.assertRaisesRegex(RequestError, "configuration changed"):
                confirm(self.spec, None, "main", plan)
        gh = GitHub("owner/performeable-sandbox")
        with (
            patch.object(gh, "inventory", return_value={"ref.md": {"sha": "2" * 40}}),
            self.assertRaisesRegex(RequestError, "changed"),
        ):
            confirm(
                {**self.spec, "references": {"ref.md": "1" * 40}},
                gh,
                "main",
                Plan("configured", "high", ()),
            )

    def test_ambiguous_names_and_wrong_paths(self):
        tree = {"one/ref.md": {}, "two/ref.md": {}, "one/ref.png": {}}
        self.assertEqual(len(matching_paths("ref.md", tree)), 2)
        self.assertEqual(matching_paths("elsewhere/ref.md", tree), [])
        self.assertEqual(matching_paths("two/ref.md", tree), ["two/ref.md"])

    def test_invalid_revision_invalidates_previous_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Tasks(
                GitHub("owner/performeable-sandbox"),
                Path(tmp) / "data",
                Path(tmp) / "memory",
            )
            tasks.s = {"phase": "preview", "spec": self.spec, "base": "main"}
            with (
                patch("engine.rewrite", side_effect=RequestError("NOT SUPPORTED")),
                self.assertRaises(RequestError),
            ):
                tasks.message("Launch it and wait for a signup")
            self.assertEqual(tasks.message("go"), "Send a sandbox task first.")

    def test_named_model_is_checked_against_the_catalog_and_config(self):
        plan = Plan(
            "gpt-example", "high", {"gpt-example": ("high",), "gpt-other": ("low",)}
        )
        for requested, issue in (
            ("gpt-other", "not the configured"),
            ("gpt-other max", "unavailable"),
            ("gpt-missing", "not available"),
            ("gpt-example", None),
        ):
            decision = {
                "models": [requested],
                "blockers": [],
                "references": [],
                "linked_assets": [],
                "alternative": {"element": "footer", "copy": "Welcome"},
            }
            with patch("capabilities.plan_review", return_value=decision):
                if issue:
                    with self.assertRaisesRegex(RequestError, issue):
                        assess("Add a footer", None, None, "main", plan)
                else:
                    self.assertEqual(
                        assess("Add a footer", None, None, "main", plan), {}
                    )

    def test_status_reports_all_fields_when_idle_and_when_github_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            gh = GitHub("owner/performeable-sandbox")
            tasks = Tasks(gh, Path(tmp) / "data", Path(tmp) / "memory")
            with (
                patch.object(gh, "worker_status", return_value="offline"),
                patch.object(
                    gh,
                    "task_activity",
                    return_value=([8], [9], ["#7 · failure · no PR"]),
                ),
            ):
                status = tasks.message("/status", paired=True)
            for term in (
                "Pairing · OK",
                "Mac worker · offline",
                "Disk free · ",
                "Queue · #8",
                "Running task · #9",
                "Last 3 results",
                "no PR",
            ):
                self.assertIn(term, status)
            with (
                patch.object(gh, "worker_status", side_effect=RuntimeError()),
                patch.object(gh, "task_activity", side_effect=RuntimeError()),
            ):
                self.assertIn("Queue · unknown", tasks.message("/status", paired=True))

    def test_closed_issue_cannot_start_worker(self):
        gh = GitHub("owner/performeable-sandbox")
        with (
            patch.object(gh, "api", return_value={"state": "closed"}) as api,
            patch("worker.approved_spec", return_value=(self.spec, "main")),
            patch("worker.plan_review") as model,
        ):
            with self.assertRaisesRegex(RequestError, "closed"):
                work(gh, {"number": 7}, 0)
            api.assert_called_once_with("/issues/7")
            model.assert_not_called()


def live():
    from capabilities import configured_plan

    gh = ReadOnlySandbox()
    plan = configured_plan()
    print("Signed-in plan ·", plan.label, flush=True)
    with tempfile.TemporaryDirectory() as tmp:

        def run(case):
            try:
                folder = Path(tmp) / case[0]
                result = asyncio.run(replay(case, gh, folder, plan.model))
                if result["spec"]:
                    result["worker_checks"] = verify_preview(result["spec"], gh, folder)
            except Exception as exc:
                result = {"case": case[0], "result": "ERROR", "reason": str(exc)}
            print(json.dumps(result, ensure_ascii=False), flush=True)
            return result

        with ThreadPoolExecutor(max_workers=3) as pool:
            outcomes = list(pool.map(run, CASES))
    if any(row["result"] == "ERROR" for row in outcomes):
        raise SystemExit(1)


if __name__ == "__main__":
    if "--live" in sys.argv:
        live()
    else:
        unittest.main()
