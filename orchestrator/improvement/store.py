"""Human-editable workflow files, with private atomic writes and per-workflow locks."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


class WorkflowError(ValueError):
    pass


def key(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]{0,79}", value
    ):
        raise WorkflowError("Use a lowercase workflow name or an ID printed by perf.")
    return value


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ident(prefix):
    return prefix + "-" + uuid4().hex[:12]


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def read(path, limit=None):
    try:
        if limit and path.stat().st_size > limit:
            raise WorkflowError(f"{path.name} exceeds the workflow input size limit.")
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise WorkflowError(
            f"Missing {path.name}. Check its path or run perf init."
        ) from None


def data(path):
    try:
        return json.loads(read(path))
    except json.JSONDecodeError:
        raise WorkflowError(
            f"Invalid JSON in {path.name}. Fix the file and retry."
        ) from None


def write(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not isinstance(value, str):
        value = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as out:
        temp = Path(out.name)
        try:
            out.write(value)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class Files:
    def __init__(self, root, workflow):
        self.root = Path(root).expanduser().resolve()
        self.name = key(workflow)
        self.skill = self.root / "skills" / self.name / "SKILL.md"
        self.config = self.skill.with_name("workflow.json")
        self.memory = self.root / "memory" / self.name
        self.evals = self.root / "evals" / self.name
        self.runs = self.root / "runs" / self.name
        self.inbox = self.root / "inbox" / self.name
        self.state = self.root / ".performeable" / self.name

    @contextlib.contextmanager
    def lock(self, wait=True):
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.state / "lock").open("a") as fp:
            try:
                fcntl.flock(
                    fp, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB
                )
            except BlockingIOError:
                raise WorkflowError(
                    "A workflow run is active. Retry your decision when its result arrives."
                ) from None
            yield

    def init(self, source=None):
        with self.lock():
            if self.config.exists() or self.skill.exists():
                raise WorkflowError(
                    "Workflow already exists. Use status to inspect it."
                )
            sample = Path(__file__).parent / "examples/weekly-seo"
            if self.name != "weekly-seo" and source is None:
                raise WorkflowError(
                    "Supply --skill-from with your existing SKILL.md for this workflow."
                )
            skill = read(Path(source).expanduser() if source else sample / "SKILL.md")
            if not skill.strip():
                raise WorkflowError(
                    "The initial skill is empty. Supply a populated SKILL.md."
                )
            roles = data(sample / "roles.json") if self.name == "weekly-seo" else []
            for folder in (self.memory, self.evals, self.runs, self.inbox):
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            for folder in (
                self.memory,
                self.evals,
                self.runs,
                self.inbox,
                self.state.parent,
            ):
                ignore = folder / ".gitignore"
                if not ignore.exists():
                    write(ignore, "*\n!.gitignore\n")
            write(self.skill, skill)
            write(self.config, {"workflow": self.name, "specialists": roles})
        return {"workflow": self.name, "skill": str(self.skill)}

    @contextlib.contextmanager
    def attempts(self, action):
        try:
            yield
        except (ValueError, RuntimeError, OSError) as exc:
            self.record(
                "failure", {"action": action, "status": "failed", "error": str(exc)}
            )
            raise

    def checkpoint(self):
        execution_config = {k: v for k, v in data(self.config).items() if k != "source"}
        return {
            "skill": digest(read(self.skill)),
            "config": digest(execution_config),
            "cases": digest(self.cases()),
        }

    def cases(self):
        cases = []
        for path in sorted(self.evals.glob("*.json")):
            case = data(path)
            required = ("id", "input", "bad_output", "correction", "expected_output")
            if (
                not isinstance(case, dict)
                or any(
                    not isinstance(case.get(k), str) or not case[k].strip()
                    for k in required
                )
                or "checks" not in case
            ):
                raise WorkflowError(
                    f"{path.name} needs an ID, input, bad output, correction, expected output and checks."
                )
            memo = self.memory / (key(case["id"]) + ".md")
            if memo.exists():
                # Keep the frozen correction in the eval. A later human edit also enters the
                # proposal context and invalidates a benchmark made against the older memory.
                body = read(memo).split("\n\n", 2)[-1].strip()
                if body != case["correction"].strip():
                    case["current_memory"] = body
            cases.append(case)
        return cases

    def record(self, kind, value, rid=None):
        rid = key(rid) if rid else ident(kind)
        row = {**value, "id": rid, "kind": kind, "date": now(), "workflow": self.name}
        write(self.runs / (rid + ".json"), row)
        return row

    def get(self, rid, kind=None):
        row = data(self.runs / (key(rid) + ".json"))
        if kind and row.get("kind") != kind:
            raise WorkflowError(f"Supply a {kind} ID from perf status.")
        return row
