"""Single-owner task state machine. External transitions are persisted before submission."""

from datetime import datetime, timezone
import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from zoneinfo import ZoneInfo

from github import GitHub, ROOT
from capabilities import RequestError
from spec import confirm, public_text, render, rewrite


class Tasks:
    def __init__(self, gh=None, data=None, memory=None, base="main"):
        self.gh = gh or GitHub()
        self.data = data or ROOT / "logs"
        self.memory = memory or ROOT / "memory"
        self.base = base
        self.data.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.memory.mkdir(parents=True, exist_ok=True)
        self.file = self.data / "current.json"
        self.s = (
            json.loads(self.file.read_text())
            if self.file.is_file()
            else {"phase": "idle"}
        )

    def save(self, event, **fields):
        self.s.update(fields)
        with tempfile.NamedTemporaryFile("w", dir=self.data, delete=False) as out:
            json.dump(self.s, out, ensure_ascii=False)
        os.replace(out.name, self.file)
        record = {
            "at": datetime.now(timezone.utc).isoformat(),
            "event": event,
            **{
                k: self.s[k]
                for k in ("id", "phase", "issue", "pr", "sha", "attempt", "base")
                if k in self.s
            },
        }
        if "spec" in self.s:
            record["goal"] = self.s["spec"]["goal"]
        with (self.data / "tasks.jsonl").open("a") as out:
            os.fchmod(out.fileno(), 0o600)
            fcntl.flock(out, fcntl.LOCK_EX)
            print(json.dumps(record, ensure_ascii=False), file=out)

    def record_correction(self):
        s = self.s
        path = self.memory / "corrections.md"
        text = path.read_text() if path.exists() else "# Corrections\n"
        marker = f"<!-- {s['id']}/{s['attempt']} -->"
        if marker not in text:
            day = datetime.now(ZoneInfo("Europe/Paris")).date()
            text += f"\n{marker}\n- {day} · https://github.com/{self.gh.repo}/pull/{s['pr']} · {s['correction']}\n"
            with tempfile.NamedTemporaryFile("w", dir=self.memory, delete=False) as out:
                out.write(text)
            os.replace(out.name, path)

    def advance(self):
        s = self.s
        phase = s["phase"]
        if phase == "issuing":
            try:
                confirm(s["spec"], self.gh, s["base"])
            except RequestError:
                self.save("approval-invalidated", phase="idle")
                raise
            issue = self.gh.create_issue(s["id"], s["spec"], s["base"])
            self.save("issue-created", issue=issue, phase="working")
            return f"Approved. Sandbox issue https://github.com/{self.gh.repo}/issues/{issue}"
        if phase == "retrying":
            try:
                confirm(s["spec"], self.gh, f"perf/task-{s['issue']}")
            except RequestError:
                self.save("retry-invalidated", phase="review", attempt=s["attempt"] - 1)
                raise
            self.record_correction()
            self.gh.retry(s["issue"], s["attempt"], s["spec"])
            self.save("retry-requested", phase="working")
            return f"Correction saved. Retry {s['attempt']} of 2 is on the same branch."
        if phase == "working":
            result = self.gh.result(s["issue"], s["attempt"], watch=True)
            if not result:
                return None
            if not result["ok"]:
                self.save("worker-failed", phase="stopped")
                return (
                    result.get("reason", "The worker failed before completing the PR.")
                    + " Review its run, then reply close. "
                    + result["run"]
                )
            self.save(
                "pr-created",
                pr=result["pr"],
                sha=result["sha"],
                run=result["run"],
                phase="checking",
            )
            phase = "checking"
        if phase == "checking":
            report = self.gh.report(s["pr"], s["sha"])
            if not report:
                return None
            self.save(
                "checks-reported",
                phase="review",
                passed=report["ok"],
                table=report["table"],
                comment=report["comment"],
            )
            rows = "\n".join(f"{key}  {value}" for key, value in report["table"])
            return f"{report['url']}\n{report['summary']}\n\nCheck  Result\n{rows}\n\n{report['comment']}\nReply merge, close, or send a correction."
        if phase in ("merging", "closing"):
            merge = phase == "merging"
            if s.get("pr"):
                try:
                    self.gh.finish(s["pr"], s["issue"], s["sha"], merge)
                except ValueError:
                    self.save("merge-withheld", phase="review")
                    return "Merge withheld. Check the current PR head and status."
            else:
                self.gh.api(f"/issues/{s['issue']}", "PATCH", state="closed")
            self.save("merged" if merge else "closed", phase="idle")
            return (
                ("Merged" if merge else "Closed")
                + f" the sandbox task. https://github.com/{self.gh.repo}/issues/{s['issue']}"
            )
        return None

    def reconcile_closed(self):
        if self.s.get("issue") and self.s["phase"] in (
            "stopped",
            "working",
            "checking",
            "review",
            "limit",
        ):
            if self.gh.api(f"/issues/{self.s['issue']}")["state"] == "closed":
                self.save("externally-closed", phase="idle", notification=None)

    def status(self, paired=False):
        phase = self.s["phase"]
        disk = shutil.disk_usage(self.data)
        lines = ["Pairing · " + ("OK" if paired else "unverified")]
        try:
            worker = self.gh.worker_status()
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
            worker = "unknown (GitHub runner status unavailable)"
        lines += ["Mac worker · " + worker, f"Disk free · {disk.free / 2**30:.1f} GiB"]
        try:
            queue, running, results = self.gh.task_activity()
            lines += [
                "Queue · " + (", ".join(f"#{n}" for n in queue) or "empty"),
                "Running task · " + (", ".join(f"#{n}" for n in running) or "none"),
            ]
            if phase in ("working", "checking", "issuing", "retrying"):
                lines.append(
                    f"Bot task · {phase}"
                    + (f" #{self.s['issue']}" if self.s.get("issue") else "")
                )
            lines += ["Last 3 results", *(results or ["No completed tasks"])]
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
            lines += [
                "Queue · unknown",
                "Running task · unknown",
                "Last 3 results · GitHub workflow history unavailable",
            ]
        if phase in ("review", "limit", "stopped"):
            url = f"https://github.com/{self.gh.repo}/issues/{self.s['issue']}"
            if self.s.get("pr"):
                url = f"https://github.com/{self.gh.repo}/pull/{self.s['pr']}"
            lines.append(f"Current task · {phase} · {url}")
            if phase in ("review", "limit"):
                try:
                    report = self.gh.report(self.s["pr"], self.s["sha"])
                except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
                    report = None
                    lines.append(
                        "The reviewed PR head or its check report is unavailable. Refresh /status before merging."
                    )
                if report:
                    self.save(
                        "checks-refreshed",
                        passed=report["ok"],
                        table=report["table"],
                        comment=report["comment"],
                    )
                    lines.extend(f"{a}  {b}" for a, b in report["table"])
        if phase == "preview":
            lines.append("Current task · awaiting approval")
        return "\n".join(lines)

    def message(self, message, *, paired=False):
        text = message.strip()
        cmd = text.casefold()
        if cmd in ("/status", "status"):
            try:
                self.reconcile_closed()
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                pass
            return self.status(paired)
        self.reconcile_closed()
        s = self.s
        phase = s["phase"]
        if cmd in ("/start", "/help"):
            return "Send a sandbox task." if phase == "idle" else self.status(paired)
        if phase == "idle":
            if cmd in ("go", "merge", "close"):
                return "Send a sandbox task first."
            self.s = {
                "id": uuid.uuid4().hex,
                "attempt": 0,
                "base": self.base,
                "phase": "idle",
                "last_update": s.get("last_update", -1),
            }
            try:
                spec = rewrite(text, memory_dir=self.memory, gh=self.gh, ref=self.base)
            except RequestError:
                self.save("request-rejected")
                raise
            self.save("spec-proposed", spec=spec, phase="preview")
            return (
                render(spec)
                + "\n\nReply go to open a sandbox issue, or close to discard."
            )
        if cmd == "close" and phase == "preview":
            self.save("discarded", phase="idle")
            return "Draft discarded."
        if phase == "preview":
            if cmd == "go":
                self.save("approved", phase="issuing")
                return self.advance()
            if cmd == "merge":
                return "Review the spec and reply go or close."
            try:
                spec = rewrite(text, s["spec"], self.memory, gh=self.gh, ref=s["base"])
            except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
                self.save("draft-invalidated", phase="idle")
                raise
            self.save("spec-revised", spec=spec)
            return render(spec) + "\n\nReply go or close."
        if phase in ("review", "stopped", "limit"):
            if cmd == "merge" and phase in ("review", "limit") and s.get("passed"):
                self.save("merge-requested", phase="merging")
                return self.advance()
            if cmd == "close":
                self.save("close-requested", phase="closing")
                return self.advance()
            if cmd in ("merge", "go"):
                return "This action requires a reviewed PR with passing checks."
            if phase == "stopped":
                return "The worker stopped. Reply close to finish this task."
            if s["attempt"] >= 2:
                self.save("retry-limit", phase="limit")
                return "Both retries have been used. Reply close or merge the checked PR, then start a new task."
            correction = public_text(text)
            spec = rewrite(
                correction,
                s["spec"],
                self.memory,
                gh=self.gh,
                ref=f"perf/task-{s['issue']}",
            )
            self.save(
                "correction-received",
                spec=spec,
                correction=correction,
                attempt=s["attempt"] + 1,
                phase="retrying",
            )
            return self.advance()
        return self.advance() or self.status()
