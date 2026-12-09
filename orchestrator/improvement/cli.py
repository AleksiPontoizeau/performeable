"""Command surface for the file-backed improvement loop."""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .loop import Workflow
from .store import WorkflowError, read
from .watch import configure, cycle, enqueue


def default_root():
    if os.environ.get("PERF_WORKSPACE"):
        return Path(os.environ["PERF_WORKSPACE"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Performeable/improvements"
    return Path.home() / ".local/share/performeable/improvements"


def formatter(row):
    if "output" in row:
        return f"{row['id']} · {row['model']}\n\n{row['output']}\n\nVerification: {row['verification']['reason']}"
    if "score" in row:
        score = row["score"]
        lines = [
            f"{row['id']} · {row.get('status', 'evaluation')} · {row['model']}",
            f"Passed {score['before']}/{score['total']} → {score['after']}/{score['total']}. "
            f"{len(score['regressions'])} regressions.",
            "",
            "| Case | Property | Active | Proposed |",
            "| --- | --- | --- | --- |",
        ]
        proposed = row.get("replay", row["baseline"])
        for base, new in zip(row["baseline"], proposed):
            for old, check in zip(base["checks"], new["checks"]):
                prop = old["value"].replace("|", "/").replace("\n", " ")
                lines.append(
                    f"| {base['case']} | {prop} | {'PASS' if old['pass'] else 'FAIL'} "
                    f"| {'PASS' if check['pass'] else 'FAIL'} |"
                )
        if row.get("diff"):
            lines.extend(["", row["diff"]])
        return "\n".join(lines)
    return json.dumps(row, indent=2, ensure_ascii=False)


def parser():
    p = argparse.ArgumentParser(
        prog="perf", description="Teach, test and approve a recurring Codex workflow."
    )
    p.add_argument(
        "--workspace",
        type=Path,
        default=default_root(),
        help="workflow files (or PERF_WORKSPACE)",
    )
    p.add_argument("--json", action="store_true", help="machine-readable full record")
    sub = p.add_subparsers(dest="action", required=True)
    for name in (
        "init",
        "run",
        "enqueue",
        "feedback",
        "eval",
        "improve",
        "show",
        "approve",
        "rollback",
        "status",
        "connect",
        "disconnect",
        "cycle",
        "watch",
    ):
        cmd = sub.add_parser(name)
        cmd.add_argument("workflow")
        if name == "init":
            cmd.add_argument("--skill-from", type=Path)
        if name in ("run", "enqueue"):
            group = cmd.add_mutually_exclusive_group(required=True)
            group.add_argument("--input", type=Path)
            group.add_argument("--text")
        if name in ("feedback", "show", "approve", "rollback"):
            cmd.add_argument("id")
        if name == "feedback":
            cmd.add_argument("message")
            cmd.add_argument("--expected-file", type=Path)
        if name == "connect":
            cmd.add_argument("directory", type=Path)
            cmd.add_argument("--glob", default="*.md")
            cmd.add_argument(
                "--seo-aggregates",
                action="store_true",
                help="extract only whitelisted GSC figures",
            )
            cmd.add_argument(
                "--future-only",
                action="store_true",
                help="skip current files until they change",
            )
        if name == "cycle":
            cmd.add_argument(
                "--retry",
                action="store_true",
                help="retry failed events past the retry limit",
            )
        if name == "watch":
            cmd.add_argument("--interval", type=int, default=300)
    return p


def main(args=None):
    opts = parser().parse_args(args)
    w = Workflow(opts.workspace, opts.workflow)
    cmd = opts.action
    if cmd == "init":
        result = w.f.init(opts.skill_from)
    elif cmd in ("run", "enqueue"):
        evidence = read(opts.input) if opts.input else opts.text
        result = (
            w.run(evidence, opts.input.name if opts.input else "manual")
            if cmd == "run"
            else enqueue(w, evidence)
        )
    elif cmd == "feedback":
        result = w.feedback(
            opts.id,
            opts.message,
            expected=read(opts.expected_file) if opts.expected_file else None,
        )
    elif cmd in ("eval", "improve"):
        result = w.evaluate(improve=cmd == "improve")
        if "candidate" in result:
            result = w.show(result["id"])
    elif cmd == "show":
        result = w.show(opts.id)
    elif cmd in ("approve", "rollback"):
        result = w.promote(opts.id, rollback=cmd == "rollback")
    elif cmd == "status":
        result = w.status()
    elif cmd == "connect":
        result = configure(
            w, opts.directory, opts.glob, opts.seo_aggregates, opts.future_only
        )
    elif cmd == "disconnect":
        with w.f.lock():
            read(w.f.config)
            (w.f.state / "source.json").unlink(missing_ok=True)
        result = {"status": "disconnected", "workflow": w.f.name}
    elif cmd == "cycle":
        result = cycle(w, retry=opts.retry)
    else:
        if opts.interval < 10:
            raise WorkflowError("Use a watch interval of at least 10 seconds.")
        while True:
            try:
                print(formatter(cycle(w)), flush=True)
            except (OSError, ValueError, RuntimeError) as exc:
                print(str(exc), file=sys.stderr, flush=True)
            time.sleep(opts.interval)
    print(
        json.dumps(result, indent=2, ensure_ascii=False)
        if opts.json
        else formatter(result)
    )
    if cmd in ("run", "eval", "cycle"):
        if result.get("verification", {}).get("pass") is False:
            return 1
        if cmd == "eval" and result["score"]["before"] != result["score"]["total"]:
            return 1
        if any(event["status"] == "failed" for event in result.get("events", [])):
            return 1
    return 0
