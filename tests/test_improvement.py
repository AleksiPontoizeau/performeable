import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator"))

from improvement.checks import compare
from improvement.loop import Workflow
from improvement.store import WorkflowError, data, read, write
from improvement.watch import aggregate_report, configure, cycle, enqueue


class FixturePlan:
    label = "offline test plan"

    def __init__(self):
        self.calls = []
        self.calibrated = True
        self.verifies = True

    def ask(self, role, instruction, facts, schema):
        self.calls.append((role, facts))
        if role == "coordinator":
            return {
                "assignments": [
                    {"role": "measure", "assignment": "check periods"},
                    {"role": "coverage", "assignment": "check coverage"},
                ]
            }
        if role == "evidence specialist":
            return {"text": "Inspected evidence."}
        if role == "workflow author":
            return {
                "text": "Aggregate report. "
                + (
                    "GEO unavailable"
                    if "required marker" in facts["skill"]
                    else "Unmeasured"
                )
            }
        if role == "independent verifier":
            return {"pass": self.verifies, "reason": "Aggregate verification"}
        if role == "feedback reader":
            return {
                "is_correction": facts["feedback"] != "thanks",
                "reason": "Classified feedback",
            }
        if role == "eval designer":
            return {
                "checks": [
                    {
                        "kind": "contains",
                        "value": "GEO unavailable" if self.calibrated else "report",
                    }
                ],
                "corrected_output": "Aggregate report. GEO unavailable",
            }
        if role == "skill editor":
            return {
                "text": facts["active_skill"]
                + "\nUse the required marker for missing coverage."
            }
        raise AssertionError(role)


class Improvement(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "workspace"
        self.model = FixturePlan()
        self.w = Workflow(self.root, "weekly-seo", lambda: self.model)
        self.w.f.init()

    def corrected(self):
        run = self.w.run("GSC aggregate; no GEO panel.")
        return self.w.feedback(run["id"], "Mark missing coverage.")

    def test_correct_calibrate_replay_approve_and_rollback(self):
        original = read(self.w.f.skill)
        case = self.corrected()
        self.assertIn(case["run"], read(self.w.f.memory / (case["case"] + ".md")))
        self.assertEqual(self.w.feedback(case["run"], "Mark missing coverage."), case)
        self.assertEqual(
            self.w.feedback(case["run"], "thanks")["status"], "not a correction"
        )
        proposal = self.w.evaluate(improve=True)
        self.assertEqual(
            (proposal["score"]["before"], proposal["score"]["after"]), (1, 2)
        )
        self.assertEqual(proposal["score"]["regressions"], [])
        self.assertIn("+Use the required marker", self.w.show(proposal["id"])["diff"])
        self.assertEqual(read(self.w.f.skill), original)
        self.w.promote(proposal["id"])
        self.assertEqual(self.w.evaluate(improve=True)["status"], "no change")
        self.w.promote(proposal["id"], rollback=True)
        self.assertEqual(read(self.w.f.skill), original)
        authors = [
            facts for role, facts in self.model.calls if role == "workflow author"
        ]
        self.assertTrue(
            all("checks" not in f and "expected_output" not in f for f in authors)
        )
        self.assertEqual(authors[1]["specialists"], authors[2]["specialists"])

    def test_bad_calibration_preserves_memory_and_retries(self):
        run = self.w.run("GSC aggregate.")
        self.model.calibrated = False
        with self.assertRaisesRegex(WorkflowError, "did not distinguish"):
            self.w.feedback(run["id"], "Mark missing coverage.")
        self.assertEqual(self.w.status()["corrections"], 1)
        self.assertEqual(self.w.status()["cases"], 0)
        self.model.calibrated = True
        self.w.feedback(run["id"], "Mark missing coverage.")
        self.assertEqual(self.w.status()["cases"], 1)

    def test_stale_suite_and_edited_skill_block_promotion(self):
        self.corrected()
        proposal = self.w.evaluate(True)
        case = next(self.w.f.evals.glob("*.json"))
        original = read(case)
        write(case, {**data(case), "correction": "Changed acceptance criteria"})
        with self.assertRaisesRegex(
            WorkflowError, "Cases or workflow configuration changed"
        ):
            self.w.promote(proposal["id"])
        write(case, original)
        write(self.w.f.skill, "# Edited after the replay")
        with self.assertRaisesRegex(WorkflowError, "active skill changed"):
            self.w.promote(proposal["id"])

    def test_editing_linked_memory_invalidates_the_benchmark(self):
        feedback = self.corrected()
        proposal = self.w.evaluate(True)
        memo = self.w.f.memory / (feedback["case"] + ".md")
        write(memo, read(memo) + "\nUse the revised terminology.")
        with self.assertRaisesRegex(WorkflowError, "Cases or workflow configuration"):
            self.w.promote(proposal["id"])
        self.w.evaluate(True)
        examples = [
            facts["examples"]
            for name, facts in self.model.calls
            if name == "skill editor"
        ]
        self.assertIn("revised terminology", examples[-1][0]["feedback"])

    def test_model_change_requires_a_new_replay(self):
        self.corrected()
        proposal = self.w.evaluate(True)
        self.model.label = "different configured plan"
        with self.assertRaisesRegex(WorkflowError, "configured model"):
            self.w.promote(proposal["id"])

    def test_failed_attempt_is_logged_locally(self):
        with patch.object(
            self.model, "ask", side_effect=WorkflowError("Plan unavailable.")
        ):
            with self.assertRaisesRegex(WorkflowError, "Plan unavailable"):
                self.w.run("aggregate")
        attempt = data(next(self.w.f.runs.glob("failure-*.json")))
        self.assertEqual((attempt["action"], attempt["status"]), ("run", "failed"))

    def test_regression_blocks_better_total(self):
        def batch(values):
            return [
                {
                    "case": "one",
                    "checks": [
                        {"kind": "contains", "value": str(i), "pass": val}
                        for i, val in enumerate(values)
                    ],
                }
            ]

        score = compare(batch([True, False, False]), batch([False, True, True]))
        self.assertGreater(score["after"], score["before"])
        self.assertFalse(score["eligible"])
        self.assertEqual(len(score["regressions"]), 1)

    def test_watch_deduplicates_content_and_stops_after_three_failures(self):
        source = self.root.parent / "reports"
        source.mkdir()
        (source / "old.md").write_text("Archived")
        configure(self.w, source, "*.md", future_only=True)
        self.assertEqual(cycle(self.w)["status"], "idle")
        new = source / "new.md"
        new.write_text("Aggregate weekly evidence")
        event = cycle(self.w)["events"][0]
        self.assertEqual(event["status"], "done")
        new.touch()
        cycle(self.w)
        self.assertEqual(len(list(self.w.f.runs.glob("run-*.json"))), 1)
        write(self.w.f.inbox / "invalid.json", {"type": "unknown"})
        for _ in range(3):
            self.assertEqual(cycle(self.w)["events"][0]["status"], "failed")
        self.assertEqual(cycle(self.w)["status"], "idle")
        self.assertEqual(cycle(self.w, retry=True)["events"][0]["attempts"], 4)
        self.assertTrue(list((self.w.f.state / "notifications").glob("*.json")))
        self.assertNotIn(str(source), read(self.w.f.config))

    def test_watch_builds_candidate_from_feedback_without_promoting(self):
        original = read(self.w.f.skill)
        enqueue(self.w, "Aggregate weekly evidence")
        rid = cycle(self.w)["events"][0]["result"]
        enqueue(self.w, "Mark missing coverage.", rid)
        results = cycle(self.w)["events"]
        self.assertTrue(any(r["status"] == "awaiting approval" for r in results))
        self.assertEqual(cycle(self.w)["status"], "idle")
        self.assertEqual(read(self.w.f.skill), original)

    def test_verifier_has_one_repair_and_can_fail(self):
        self.model.verifies = False
        row = self.w.run("aggregate")
        self.assertFalse(row["verification"]["pass"])
        self.assertEqual(row["repairs"], 1)
        self.assertEqual(
            sum(name == "workflow author" for name, _ in self.model.calls), 2
        )

    def test_aggregate_adapter_excludes_sensitive_text(self):
        report = (
            "# Private name\nPériode actuelle **10 novembre–7 décembre**, précédente **13 octobre–9 novembre**.\n"
            "| Clics Web | 13 | 10 |\n| Reference | private@example.org | 3 |\n"
            "Contact private@example.org\n| Clics Web | private@example.org | 10 |"
        )
        safe = aggregate_report(report)
        self.assertIn("10 novembre–7 décembre", safe)
        self.assertIn("| Clics Web | 13 | 10 |", safe)
        self.assertNotIn("private", safe.lower())
        with self.assertRaisesRegex(WorkflowError, "No supported aggregate"):
            aggregate_report("Contact private@example.org")

    def test_clean_cli_custom_workflow(self):
        custom = self.root.parent / "existing.md"
        custom.write_text("# Review the release")
        cli = [str(ROOT / "scripts/perf"), "--workspace", str(self.root), "--json"]
        subprocess.run(
            cli + ["init", "release", "--skill-from", str(custom)],
            check=True,
            capture_output=True,
        )
        status = json.loads(subprocess.check_output(cli + ["status", "release"]))
        self.assertEqual(status["cases"], 0)
        bad = subprocess.run(cli + ["status", "../escape"], capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse((self.root.parent / "escape").exists())


class TelegramWorkflow(unittest.IsolatedAsyncioTestCase):
    async def test_paired_conversation_from_run_through_approval(self):
        from bot import application
        from engine import Tasks
        from footer_runs import LocalTelegram
        from telegram import Update

        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"PERF_WORKSPACE": tmp}
        ):
            root = Path(tmp)
            model = FixturePlan()
            w = Workflow(root, "weekly-seo", lambda: model)
            w.f.init()
            tasks = Tasks(data=root / "log", memory=root / "sandbox-memory")
            wire = LocalTelegram()
            owner = 77
            app = application(
                "101:fixture-token", owner, owner, tasks, request=wire, background=False
            )
            ctrl = app.bot_data["workflow_control"]
            ctrl.factory = lambda root, name: Workflow(root, name, lambda: model)
            n = 0

            async def message(
                text, user=owner, parent=None, chat=owner, kind="private"
            ):
                nonlocal n
                n += 1
                msg = {
                    "message_id": n,
                    "date": 1,
                    "text": text,
                    "from": {"id": user, "is_bot": False, "first_name": "Test"},
                    "chat": {"type": kind, "id": chat},
                }
                if parent:
                    msg["reply_to_message"] = {
                        "message_id": parent,
                        "date": 1,
                        "text": "Result",
                        "chat": msg["chat"],
                    }
                await app.process_update(
                    Update.de_json({"update_id": n, "message": msg}, app.bot)
                )

            async with app:
                await message("/perf run SECRET CUSTOMER DETAIL", user=42)
                await message("/perf status", chat=-123, kind="group")
                self.assertEqual(wire.sent, [])
                await message("/perf run SECRET CUSTOMER DETAIL")
                self.assertIn("/perf go", wire.sent[-1])
                self.assertFalse(model.calls)
                await message("/perf go")
                await ctrl.pump(app.bot, owner)
                self.assertIn("verification passed", wire.sent[-1])
                await message("Mark missing coverage.", parent=len(wire.sent))
                await message("/perf go")
                await ctrl.pump(app.bot, owner)
                self.assertEqual(w.status()["cases"], 1)
                await message("/perf improve")
                await message("/perf go")
                await ctrl.pump(app.bot, owner)
                pid = w.status()["pending"][0]
                self.assertIn(pid, wire.sent[-1])
                await message("/perf approve " + pid)
                self.assertIn("approved", wire.sent[-1])
                await message("/perf rollback " + pid)
                self.assertIn("rolled back", wire.sent[-1])
                self.assertNotIn("SECRET CUSTOMER DETAIL", str(wire.sent))
                self.assertNotIn(
                    "SECRET CUSTOMER DETAIL", read(root / "log/tasks.jsonl")
                )
