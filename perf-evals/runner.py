"""Run the requested controls. A missing prerequisite never counts as a pass."""

import argparse
from contextlib import ExitStack
from portable import bind
import json
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from checks import BrowserChecks, git_scope, need, write_scope_snapshot

here = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--task",
        type=Path,
        help="task expectations, default ./perf-evals.task.json or bundled sandbox manifest",
    )
    parser.add_argument("--only", help="comma-separated pattern IDs")
    parser.add_argument(
        "--artifacts",
        type=Path,
        help="parent directory for screenshot and judge evidence",
    )
    parser.add_argument("--model", help="Codex model for the visual judge")
    parser.add_argument(
        "--snapshot",
        type=Path,
        help="record pre-existing dirty files before the task, then exit",
    )
    parser.add_argument(
        "--repo", type=Path, default=Path.cwd(), help="Git root to snapshot"
    )
    args = parser.parse_args()
    if args.snapshot:
        try:
            state = write_scope_snapshot(args.repo, args.snapshot)
        except (OSError, ValueError) as exc:
            parser.exit(2, f"Snapshot failed: {exc}\n")
        print(
            f"Snapshot saved to {args.snapshot} with {len(state['dirty'])} pre-existing changes."
        )
        return 0
    default = Path.cwd() / "perf-evals.task.json"
    path = (
        args.task
        or (default if default.is_file() else here.parent / "perf-evals.task.json")
    ).resolve()
    all_patterns = [
        p
        for p in json.loads((here / "baseline.json").read_text())["patterns"]
        if "check" in p
    ]
    chosen = set(args.only.split(",")) if args.only else {p["id"] for p in all_patterns}
    unknown = chosen - {p["id"] for p in all_patterns}
    if unknown:
        parser.error("unknown checks: " + ", ".join(sorted(unknown)))
    stack = ExitStack()
    try:
        task = json.loads(path.read_text())
        need(
            isinstance(task.get("name"), str) and task["name"].strip(),
            "supply a task name",
        )
        need(isinstance(task["checks"], dict), "checks must be an object")
        task = bind(task, path, stack)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.exit(2, f"Cannot load {path}: {exc}\n")
    print(f"Task: {task['name']} ({path})", flush=True)
    if args.artifacts:
        artifact_dir = args.artifacts.resolve()
        artifact_dir.mkdir(parents=True, exist_ok=True)
    else:
        root = Path.cwd() / "runs"
        root.mkdir(exist_ok=True)
        artifact_dir = Path(tempfile.mkdtemp(prefix="checks-", dir=root))
    report = {}
    runner = BrowserChecks(path.parent, artifact_dir, args.model)
    bad = False
    try:
        for pattern in all_patterns:
            key = pattern["id"]
            if key not in chosen:
                continue
            if pattern["check"] == "count-only":
                report[key] = "COUNT-ONLY"
                print(f"COUNT-ONLY {key} | measured by recount")
                continue
            try:
                items = task["checks"].get(key)
                need(isinstance(items, list) and items, "missing task expectations")
                errors = []
                for c in items:
                    try:
                        need(
                            isinstance(c.get("source"), str) and c["source"].strip(),
                            "identify the source of the expectation",
                        )
                        result = (
                            git_scope(c, path.parent)
                            if key == "scope"
                            else getattr(runner, "check_" + key)(c)
                        )
                        print(f"  {c['name']}: {result}", flush=True)
                    except Exception as exc:
                        detail = str(exc).strip().splitlines()
                        errors.append(
                            f"{c.get('name', 'case') if isinstance(c, dict) else 'case'}: "
                            + " ".join(detail[:3])[:850]
                        )
                need(not errors, " | ".join(errors))
                report[key] = "PASS"
                print(f"PASS {key} | {len(items)} case(s)", flush=True)
            except Exception as exc:
                bad = True
                report[key] = "FAIL"
                print(f"FAIL {key} | {exc}", flush=True)
    finally:
        runner.close()
        stack.close()
    (artifact_dir / "result.json").write_text(
        json.dumps({"task": task["name"], "checks": report}, indent=2) + "\n"
    )
    return int(bad)


if __name__ == "__main__":
    raise SystemExit(main())
