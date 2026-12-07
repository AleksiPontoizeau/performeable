"""Send only aggregate statistics produced by the frozen seven-day recount."""

import argparse
import asyncio
import csv
import fcntl
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "perf-evals"
sys.path.insert(0, str(ROOT / "orchestrator"))
from settings import credentials

sys.path.insert(0, str(EVAL))
from recount import delta

PARIS = ZoneInfo("Europe/Paris")


def latest_sunday(now):
    today = now.astimezone(PARIS)
    due = (today - timedelta(days=(today.weekday() - 6) % 7)).replace(
        hour=18, minute=0, second=0, microsecond=0
    )
    return due if due <= today else due - timedelta(days=7)


def atomic(path, content):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        out.write(content)
    os.replace(out.name, path)


def render(data, base, day, corrected=False):
    n = data["sessions"]
    available = data["complete"] and n > 0
    historic = Fraction(base["total"], base["sessions"])
    header = f"{'Corrected weekly' if corrected else 'Weekly'} corrections · {day}"
    if available:
        total = Fraction(data["total_corrections"], n)
        pct, label = delta(total, historic, data["total_corrections"], base["total"])
        overview = f"{data['total_corrections']} corrections / {n} sessions = {float(total):.3f}/session ({pct}, {label}). Baseline {float(historic):.3f}/session."
    elif data["complete"]:
        overview = f"0 eligible sessions · 0 corrections · too few data. Baseline {float(historic):.3f}/session."
    else:
        overview = f"{n} eligible sessions. {len(data['unresolved'])} unresolved inputs. Comparison unavailable."
    counts = {row["id"]: row["count"] for row in data["patterns"]}
    rows = []
    # Names and order tie breakers come from the frozen public taxonomy. No source text is rendered.
    for pattern in sorted(
        base["patterns"], key=lambda p: (-counts[p["id"]], -p["count"], p["id"])
    ):
        count = counts[pattern["id"]]
        previous = Fraction(pattern["count"], base["sessions"])
        rate = Fraction(count, n) if available else None
        change, label = (
            delta(rate, previous, count, pattern["count"])
            if data["complete"]
            else ("—", "unavailable")
        )
        rows.append(
            (
                pattern["pattern"],
                count,
                f"{float(rate):.3f}" if available else "—",
                f"{float(previous):.3f}",
                change,
                label,
            )
        )
    summary = "\n".join(
        [
            header,
            overview,
            "Sessions started after " + base["rules_applied_at"] + ".",
            "Top 10 · corrections/session",
            *[
                f"{i}. {r[0]} · {r[2]} · {r[4]} · {r[5]}"
                for i, r in enumerate(rows[:10], 1)
            ],
        ]
    )
    full = [
        f"# {header}",
        "",
        overview,
        "",
        f"Window {data['start']} through {data['end']}. Only sessions started after {base['rules_applied_at']} qualify.",
        "",
        f"Baseline {base['total']} corrections across {base['sessions']} active sessions. Frozen classifier {base['classifier_model']}.",
        f"User inputs {data['user_inputs']}. Corrections outside the taxonomy {data['other_without_baseline']}.",
        "",
        "| Pattern | Observed corrections | Per session | Baseline per session | Change | Label |",
        "|---|---:|---:|---:|---:|---|",
        *["| " + " | ".join(map(str, row)) + " |" for row in rows],
    ]
    return summary, "\n".join(full) + "\n"


def append_history(data):
    path = EVAL / "reviews/history.csv"
    seed = path if path.exists() else EVAL / "history.csv"
    with seed.open(newline="") as src:
        reader = csv.reader(src)
        header, *rows = reader
    row = [
        "weekly",
        data["start"],
        data["end"],
        str(data["sessions"]),
        str(data["total_corrections"]),
        f"{data['total_corrections'] / data['sessions']:.6f}"
        if data["sessions"]
        else "",
    ]
    rows = [
        old
        for old in rows
        if not (
            old[0] == "weekly"
            and datetime.fromisoformat(old[2]) == datetime.fromisoformat(row[2])
        )
    ]
    import io

    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\n").writerows([header, *rows, row])
    atomic(path, buf.getvalue())


async def deliver(summary):
    from telegram import Bot

    token, user, chat = credentials()
    if chat != user or user <= 0:
        raise ValueError("Invalid pairing")
    async with Bot(token) as bot:
        msg = await bot.send_message(chat, summary, protect_content=True)
        return msg.message_id


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--scheduled",
        action="store_true",
        help="send the latest Sunday 18:00 Europe/Paris report once",
    )
    parser.add_argument(
        "--week-ending", type=datetime.fromisoformat, help="Sunday date in Paris"
    )
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    due = latest_sunday(now)
    if args.week_ending:
        due = args.week_ending.replace(
            tzinfo=PARIS, hour=18, minute=0, second=0, microsecond=0
        )
        if due.weekday() != 6 or due > now:
            parser.error(
                "--week-ending requires a Sunday whose 18:00 Paris deadline has passed"
            )
    scheduled = (
        bool(args.week_ending)
        or args.scheduled
        or now.astimezone(PARIS).date() == due.date()
    )
    end = due if scheduled else now.astimezone(PARIS)
    start = end.astimezone(timezone.utc) - timedelta(days=7)
    day = end.date().isoformat()
    dest = EVAL / "reviews"
    dest.mkdir(mode=0o700, exist_ok=True)
    state = dest / (f".{day}.json" if scheduled else f".{day}.manual.json")
    with (dest / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("A review is already running.")
            return 0
        saved = json.loads(state.read_text()) if state.exists() else {}
        if not (dest / "history.csv").exists():
            atomic(dest / "history.csv", (EVAL / "history.csv").read_text())
        previous_receipt = saved.get("delivered")
        previous_summary = saved.get("summary")
        base = json.loads((EVAL / "baseline.json").read_text())
        method = "per-session-30pct-min3-v1/" + base["rules_applied_at"]
        same_method = saved.get("method") == method
        if previous_receipt and saved["complete"] and same_method:
            print(f"{day} already delivered, Telegram message {saved['delivered']}")
            return 0
        if not same_method or not saved.get("summary") or not saved["complete"]:
            with tempfile.TemporaryDirectory() as tmp:
                raw = Path(tmp) / "report.json"
                cmd = [
                    EVAL / "recount",
                    "--frozen",
                    "--after-rules",
                    "--from",
                    start.isoformat(),
                    "--to",
                    end.isoformat(),
                    "--output",
                    raw,
                ]
                result = subprocess.run(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                if result.returncode not in (0, 2) or not raw.exists():
                    print(
                        "Recount could not read the archive or verify its classifier.",
                        file=sys.stderr,
                    )
                    return 2
                data = json.loads(raw.read_text())
            summary, report = render(
                data,
                base,
                day,
                corrected=bool(
                    saved.get("corrected") or (previous_receipt and not same_method)
                ),
            )
            atomic(dest / f"{day}.md", report)
            if data["complete"]:
                append_history(data)
            saved = {
                "method": method,
                "corrected": summary.startswith("Corrected weekly"),
                "supersedes": saved.get("supersedes")
                or (previous_receipt if not same_method else None),
                "summary": summary,
                "complete": data["complete"],
                "delivered": None,
            }
            if previous_receipt and previous_summary == summary:
                saved["delivered"] = previous_receipt
            atomic(state, json.dumps(saved))
        print((dest / f"{day}.md").relative_to(ROOT))
        print(saved["summary"])
        if not args.report_only and not saved.get("delivered"):
            try:
                saved["delivered"] = asyncio.run(deliver(saved["summary"]))
            except Exception as exc:
                print(
                    f"Delivery pending ({type(exc).__name__}). Pair the bot and rerun.",
                    file=sys.stderr,
                )
                return 3
            atomic(state, json.dumps(saved))
            print(f"Telegram message {saved['delivered']}")
        return 0 if saved["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
