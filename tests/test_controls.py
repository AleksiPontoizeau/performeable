import sys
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
        self.assertIn("0.500/session (-66.7%, improved)", summary)
        self.assertIn("Layout · 0.500 · -66.7% · improved", summary)
        self.assertNotIn("PRIVATE SENTINEL", summary + full)
        report.update(complete=False, unresolved=[{"quote": "PRIVATE SENTINEL"}])
        summary, full = render(report, base, "2026-12-06")
        self.assertIn("Comparison unavailable", summary)
        self.assertNotIn("improved", summary)
        self.assertNotIn("PRIVATE SENTINEL", summary + full)
        report.update(complete=True, sessions=0, unresolved=[])
        self.assertIn("Comparison unavailable", render(report, base, "2026-12-06")[0])
        self.assertEqual(delta(Fraction(1), Fraction(0)), ("n/a", "new"))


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
