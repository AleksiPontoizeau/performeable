"""Recount corrective user interventions and compare exact weekly rates."""

from __future__ import annotations
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo
import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile

sys.dont_write_bytecode = True
from transcripts import collect, event_id, signature, time_key
from review_turns import review_batch, source, validate, reviewed_record, excerpt

HERE = Path(__file__).resolve().parent
AUDIT_DIR = Path(os.environ.get("PERF_AUDIT_DIR", Path.home() / "Library/Application Support/Performeable/audit"))
UTC = timezone.utc
DAY_US = 86400 * 1000000


def delta(rate, base, current_count, baseline_count):
    change = (rate / base - 1) if rate is not None and base else None
    pct = f"{float(100 * change):+.1f}%" if change is not None else "—"
    if min(current_count, baseline_count) < 3:
        return pct, "too few data"
    if change is None:
        return pct, "unavailable"
    if change <= Fraction(-3, 10):
        return pct, "improved"
    if change >= Fraction(3, 10):
        return pct, "worse"
    return pct, "unchanged"


def endpoint(value, zone, end=False):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        d = date.fromisoformat(value)
        return datetime.combine(d + timedelta(days=int(end)), datetime.min.time(), zone), True
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("timestamps need a UTC offset or Z; date-only input uses Europe/Paris")
    return dt, False


def micros(delta):
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def atomic_json(path, report):
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temp = f.name
        json.dump(report, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(temp, path)


def chunks(events, n):
    part = []
    for e in events:
        if e.get("media"):
            if part:
                yield part
                part = []
            yield [e]
            continue
        part.append(e)
        if len(part) >= n:
            yield part
            part = []
    if part:
        yield part


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="start", metavar="DATE_OR_TIMESTAMP")
    parser.add_argument("--to", dest="end", metavar="DATE_OR_TIMESTAMP")
    parser.add_argument(
        "--baseline-window", action="store_true", help="use the exact original 60-day interval"
    )
    parser.add_argument("--sessions", type=Path, default=Path.home() / ".codex/sessions")
    parser.add_argument(
        "--audit",
        type=Path,
        default=AUDIT_DIR / "corrections.json",
        help="original curated audit for verified historical decisions",
    )
    parser.add_argument(
        "--fresh", action="store_true", help="classify every selected user input afresh"
    )
    parser.add_argument(
        "--reviewed-only",
        action="store_true",
        help="make no model calls; report unseen turns for review",
    )
    parser.add_argument(
        "--decisions",
        type=Path,
        help="reviewed decisions with source fingerprints, in the format described in the README",
    )
    parser.add_argument("--frozen", action="store_true", help="verify classifier hashes and reuse its pinned model")
    parser.add_argument("--after-rules", action="store_true", help="include only sessions started after baseline.rules_applied_at")
    parser.add_argument("--model", help="Codex model for previously unseen inputs")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument(
        "--output",
        type=Path,
        help="save JSON counts, source-attributed corrections and unresolved inputs",
    )
    args = parser.parse_args()
    base = json.loads((HERE / "baseline.json").read_text())
    if args.frozen:
        lock = json.loads((HERE / "classifier.lock.json").read_text())
        for name, digest in lock["sha256"].items():
            if hashlib.sha256((HERE / name).read_bytes()).hexdigest() != digest:
                parser.exit(2, "Frozen classifier differs from its lock: " + name + "\n")
        if args.model and args.model != lock["model"]:
            parser.error("--frozen requires the pinned model")
        args.model = lock["model"]
    window = base["window"]
    zone = ZoneInfo(window["timezone"])
    if args.baseline_window and (args.start or args.end):
        parser.error("choose --baseline-window or --from and --to")
    if not args.baseline_window and not (args.start and args.end):
        parser.error("supply --baseline-window or both --from and --to")
    if not 1 <= args.batch_size <= 24:
        parser.error("batch size must be 1–24")
    try:
        if args.baseline_window:
            start = datetime.fromisoformat(window["start_inclusive"])
            end = datetime.fromisoformat(window["end_inclusive"])
            exclusive = False
        else:
            start, _ = endpoint(args.start, zone)
            end, exclusive = endpoint(args.end, zone, end=True)
        now = datetime.now(UTC)
        if (
            args.sessions.expanduser().resolve() == (Path.home() / ".codex/sessions").resolve()
            and end > now
        ):
            if exclusive and date.fromisoformat(args.end) == now.astimezone(zone).date():
                end = now
                exclusive = False
            else:
                raise ValueError("the requested interval includes future time")
        span = micros(end.astimezone(UTC) - start.astimezone(UTC))
        if span <= 0:
            raise ValueError("the interval must have positive duration")
        start_key = time_key(start)
        end_key = time_key(end.astimezone(UTC) - timedelta(microseconds=int(exclusive)))
        root = args.sessions.expanduser().resolve()
        if args.output:
            dest = args.output.resolve()
            sources = {
                args.audit.resolve(),
                (HERE.parent / "corrections.json").resolve(),
                HERE / "baseline.json",
                AUDIT_DIR / "reviewed-index.json.gz",
            }
            if dest in sources or (
                dest.is_relative_to(root) and dest.name.endswith((".jsonl", ".jsonl.zst"))
            ):
                raise ValueError(
                    "choose a report path separate from the audit, baseline and source logs"
                )
        cutoff = time_key(endpoint(base["rules_applied_at"], zone)[0]) if args.after_rules else None
        excluded_sessions = set()
        events, files = collect(root, start_key, end_key, sessions_after=cutoff, excluded_sessions=excluded_sessions)
        ids = {p["id"] for p in base["patterns"]}
        auditrows = {}
        cache = {}
        canonical = root == (Path.home() / ".codex/sessions").resolve()
        if (AUDIT_DIR / "reviewed-index.json.gz").is_file():
            index = json.loads(gzip.decompress((AUDIT_DIR / "reviewed-index.json.gz").read_bytes()))
            if index["audit_sha256"] != base["source_sha256"]:
                raise ValueError("baseline and reviewed index have different origins")
            cache = index["entries"]
        if not args.fresh and args.audit.is_file():
            data = args.audit.read_bytes()
            if hashlib.sha256(data).hexdigest() != base["source_sha256"]:
                raise ValueError(
                    "curated audit differs from the baseline; supply the original audit or use --fresh"
                )
            auditrows = {r["id"]: r for r in json.loads(data)["corrections"]}
        overrides = {}
        if args.decisions:
            for d in json.loads(args.decisions.read_text())["decisions"]:
                if d["key"] in overrides:
                    raise ValueError("duplicate override " + d["key"])
                overrides[d["key"]] = d
        counts = Counter()
        modes = Counter()
        records = []
        unresolved = []
        pending = []
        seen = set()
        decisions = []

        def issue(e, why):
            unresolved.append(
                {
                    "key": event_id(e),
                    "fingerprint": signature(e),
                    "source": source(e),
                    "reason": why,
                    "user_excerpt": excerpt(" ".join(e["segments"]), 360),
                }
            )

        def take(e, d):
            validate(e, d, ids)
            decisions.append({**d, "fingerprint": signature(e)})
            if d["outcome"] == "needs_review":
                issue(e, d.get("evidence") or "Manual review required")
            elif d["outcome"] == "correction":
                records.append(reviewed_record(e, d, zone))
                counts[d["group"]] += 1

        for e in events:
            key = event_id(e)
            seen.add(key)
            prior = cache.get(key)
            if key in overrides:
                d = overrides[key]
                if d.get("fingerprint") != signature(e):
                    raise ValueError("override fingerprint mismatch " + key)
                take(e, d)
                modes["manual"] += 1
            elif (
                not args.fresh
                and prior
                and prior[0] == e["ts"]
                and prior[1] == signature(e)
                and (prior[2] is None or prior[2] in auditrows)
            ):
                if prior[2]:
                    r = dict(auditrows[prior[2]])
                    r["source"] = {**r["source"], "path": e["path"], "line": e["line"]}
                    records.append(r)
                    counts[r["group"]] += 1
                modes["historically_reviewed"] += 1
            elif args.reviewed_only:
                issue(
                    e,
                    "No matching reviewed decision; run without --reviewed-only or supply an adjudication.",
                )
            else:
                pending.append(e)
        if canonical:
            for key, prior in cache.items():
                if (start_key <= prior[0] <= end_key and key not in seen
                        and (cutoff is None or prior[0] > cutoff and key.split("/", 1)[0] not in excluded_sessions)):
                    unresolved.append(
                        {
                            "key": key,
                            "reason": "Previously reviewed source input is missing from this archive.",
                        }
                    )
        if pending:
            print(
                f"Reviewing {len(pending)} unseen or fresh user inputs with Codex.",
                file=sys.stderr,
                flush=True,
            )
        halt_reason = None
        for group in chunks(pending, args.batch_size):
            if halt_reason:
                for e in group:
                    issue(e, halt_reason)
                continue
            try:
                result = review_batch(group, base, root, args.model)
            except Exception as exc:
                # A failed batch has no defensible contribution to any rate.
                reason = str(exc)
                if any(
                    term in reason.lower()
                    for term in (
                        "not logged",
                        "unauthorized",
                        "rate limit",
                        "usage limit",
                        "install and sign in",
                    )
                ):
                    halt_reason = reason
                for e in group:
                    issue(e, reason)
                continue
            for e in group:
                key = event_id(e)
                if result[key].get("evidence", "").startswith("Reviewer output needs correction:"):
                    try:
                        result[key] = review_batch([e], base, root, args.model)[key]
                    except Exception as exc:
                        issue(e, str(exc))
                        continue
                take(e, result[key])
                modes["contextual_review"] += 1
        complete = not unresolved
        sessions = len({e["chat"] for e in events})
        comparison = []
        for p in base["patterns"]:
            current = Fraction(counts[p["id"]] * 7 * DAY_US, span)
            historic = Fraction(p["count"] * 7, window["duration_days"])
            status = (
                (
                    "improved"
                    if current < historic
                    else "worse"
                    if current > historic
                    else "unchanged"
                )
                if complete and events
                else "unavailable"
            )
            session_rate = Fraction(counts[p["id"]], sessions) if sessions else None
            baseline_rate = Fraction(p["count"], base["sessions"])
            if args.after_rules and complete:
                _, status = delta(session_rate, baseline_rate, counts[p["id"]], p["count"])
            comparison.append(
                {
                    "id": p["id"],
                    "pattern": p["pattern"],
                    "count": counts[p["id"]],
                    "per_week": float(current) if complete else None,
                    "baseline_count": p["count"],
                    "baseline_per_week": float(historic),
                    "comparison": status,
                    **({"per_session": float(session_rate) if complete and session_rate is not None else None,
                        "baseline_per_session": float(baseline_rate)} if args.after_rules else {}),
                }
            )
        records.sort(key=lambda r: datetime.fromisoformat(r["timestamp"]))
        report = {
            "complete": complete,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "end_exclusive": exclusive,
            "elapsed_days": span / DAY_US,
            "comparison_available": bool(events) and complete,
            "review_model": args.model or "signed-in Codex CLI default",
            "archive": str(root),
            "files_scanned": files,
            "user_inputs": len(events),
            "sessions": sessions,
            "decisions_by_source": dict(modes),
            "total_corrections": len(records),
            "other_without_baseline": counts["other"],
            "patterns": comparison,
            "corrections": records,
            "decisions": decisions,
            "unresolved": unresolved,
        }
        if args.output:
            atomic_json(args.output, report)
        print(
            f"{start.isoformat()} through {end.isoformat()} | {span / DAY_US:.6g} days | {len(events)} user inputs | {len(records)} observed corrections"
        )
        unit = "session" if args.after_rules else "week"
        print(f"Pattern                                         Count    /{unit}    Baseline    Comparison")
        for r in comparison:
            current_rate, base_rate = r["per_" + unit], r["baseline_per_" + unit]
            rate = "—" if current_rate is None else f"{current_rate:.3f}"
            print(f"{r['pattern']:48s} {r['count']:5d} {rate:>8} {base_rate:9.3f}   {r['comparison']}")
        if counts["other"]:
            print(f"{counts['other']} additional corrections outside the baseline taxonomy.")
        if not events:
            print("No user activity observed. There is no basis for an improvement comparison.")
        if unresolved:
            print(
                f"Incomplete: {len(unresolved)} inputs unresolved. "
                + str(unresolved[0].get("reason", ""))
                + " Use --output for details.",
                file=sys.stderr,
            )
        return 0 if complete else 2
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(2, f"Recount failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
