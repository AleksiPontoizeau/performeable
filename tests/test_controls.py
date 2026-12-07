import json
import sys
import tempfile
import unittest
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "orchestrator")]
from github import GitHub, diff_summary
from spec import public_text
from weekly import delta, latest_sunday, render


class WeeklyControls(unittest.TestCase):
    def test_sunday_is_paris_time_across_both_clock_changes(self):
        for iso in ("2026-03-29T16:00:00+00:00", "2026-10-25T17:00:00+00:00"):
            instant = datetime.fromisoformat(iso)
            self.assertEqual(latest_sunday(instant), instant)
            self.assertEqual(latest_sunday(instant).hour, 18)
        early = datetime.fromisoformat("2026-10-25T16:59:00+00:00")
        self.assertEqual(latest_sunday(early).day, 18)

    def test_session_denominator_and_aggregate_only_messages(self):
        base = {
            "rules_applied_at": "2026-12-06T11:42:05+01:00",
            "total": 3,
            "sessions": 2,
            "classifier_model": "fixture",
            "patterns": [{"id": "layout", "pattern": "Layout", "count": 3}],
        }
        report = {
            "sessions": 4,
            "complete": True,
            "total_corrections": 2,
            "unresolved": [],
            "patterns": [{"id": "layout", "count": 2}],
            "user_inputs": 14,
            "start": "start",
            "end": "end",
            "other_without_baseline": 0,
            "corrections": [{"quote": "PRIVATE SENTINEL"}],
        }
        summary, full = render(report, base, "2026-12-06")
        self.assertIn("0.500/session (-66.7%, too few data)", summary)
        self.assertIn("Layout · 0.500 · -66.7% · too few data", summary)
        self.assertNotIn("PRIVATE SENTINEL", summary + full)
        report.update(complete=False, unresolved=[{"quote": "PRIVATE SENTINEL"}])
        summary, full = render(report, base, "2026-12-06")
        self.assertIn("Comparison unavailable", summary)
        self.assertNotIn("improved", summary)
        self.assertNotIn("PRIVATE SENTINEL", summary + full)
        report.update(complete=True, sessions=0, unresolved=[])
        self.assertIn(
            "0 eligible sessions · 0 corrections · too few data",
            render(report, base, "2026-12-06")[0],
        )
        self.assertEqual(delta(Fraction(1), Fraction(0), 4, 0), ("—", "too few data"))

    def test_exact_thresholds_and_both_sample_sizes(self):
        for rate, expected in (
            (699, "improved"),
            (700, "improved"),
            (701, "unchanged"),
            (1000, "unchanged"),
            (1299, "unchanged"),
            (1300, "worse"),
            (1301, "worse"),
        ):
            with self.subTest(rate=rate):
                self.assertEqual(
                    delta(Fraction(rate, 1000), Fraction(1), 3, 3)[1], expected
                )
        for counts in ((2, 20), (20, 2), (0, 0)):
            self.assertEqual(
                delta(Fraction(2), Fraction(1), *counts)[1], "too few data"
            )

    def test_session_birth_excludes_resumed_and_exact_cutoff(self):
        from transcripts import collect

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, (sid, hour) in enumerate(
                (("resumed", "09"), ("resumed", "12"), ("equal", "10"), ("new", "11"))
            ):
                started = f"2026-12-06T{hour}:00:00.000000Z"
                rows = [
                    {
                        "type": "session_meta",
                        "timestamp": started,
                        "payload": {"id": sid, "timestamp": started},
                    },
                    {
                        "type": "event_msg",
                        "timestamp": "2026-12-06T13:00:00.000000Z",
                        "payload": {
                            "type": "user_message",
                            "message": "Please update the page",
                        },
                    },
                ]
                (root / f"{i}.jsonl").write_text(
                    "".join(json.dumps(r) + "\n" for r in rows)
                )
            excluded = set()
            events, files = collect(
                root,
                "2026-12-06T00:00:00.000000Z",
                "2026-12-06T17:00:00.000000Z",
                sessions_after="2026-12-06T10:00:00.000000Z",
                excluded_sessions=excluded,
            )
            self.assertEqual(files, 4)
            self.assertEqual(excluded, {"resumed", "equal"})
            self.assertEqual([e["chat"] for e in events], ["new"])


class TelegramDelivery(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_paired_chat_can_receive_a_review(self):
        import secrets
        from telegram import Bot
        from footer_runs import LocalTelegram
        from weekly import deliver

        token = "123:" + secrets.token_urlsafe(24)
        wire = LocalTelegram()
        original = Bot
        with (
            patch("weekly.credentials", return_value=(token, 77, 77)),
            patch("telegram.Bot", side_effect=lambda key: original(key, request=wire)),
        ):
            self.assertEqual(await deliver("Aggregate fixture"), 1)
        self.assertEqual(wire.sent, ["Aggregate fixture"])
        with patch("weekly.credentials", return_value=(token, 77, 78)):
            with self.assertRaises(ValueError):
                await deliver("Aggregate fixture")
        self.assertEqual(wire.sent, ["Aggregate fixture"])


class SandboxControls(unittest.TestCase):
    def test_diff_describes_real_markup_without_quoting_text(self):
        changed = [
            {
                "filename": "sandbox/site/index.html",
                "patch": "@@ -1 +2 @@\n+<footer>PRIVATE SENTINEL</footer>",
                "additions": 1,
                "deletions": 0,
            }
        ]
        self.assertEqual(
            diff_summary(changed), "sandbox/site/index.html · added footer (+1/−0)"
        )

    def test_sensitive_inputs_are_rejected_before_rewriting(self):
        for text in (
            "client email: example@example.invalid",
            "password=made-up-fixture",
            "/Users/example/private",
            "token " + str(123456) + ":" + "a" * 32,
        ):
            with self.assertRaises(ValueError):
                public_text(text)

    def test_merge_requires_verified_head(self):
        gh = GitHub("owner/performeable-sandbox")
        with (
            patch.object(
                gh, "api", return_value={"merged": False, "state": "open"}
            ) as api,
            patch.object(gh, "report", return_value={"ok": False}),
        ):
            with self.assertRaises(ValueError):
                gh.finish(1, 2, "old", True)
            self.assertEqual(api.call_count, 1)
        with patch.object(
            gh, "api", return_value={"head": {"sha": "new"}, "state": "open"}
        ):
            with self.assertRaises(ValueError):
                gh.report(1, "old")


if __name__ == "__main__":
    unittest.main()
