"""Repository-scoped GitHub operations used by both the Mac bot and its issue worker."""

import json
import os
import re
import subprocess as sp
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ("sandbox/site/index.html", "sandbox/site/style.css")
TASK = "<!-- performeable-task:"
RETRY = "<!-- performeable-retry:"
RESULT = "<!-- performeable-result:"
CHECKS = "<!-- performeable-checks -->"


def sandbox_repo():
    repo = os.environ.get("PERF_SANDBOX_REPO")
    if not repo:
        origin = sp.check_output(
            ["git", "-C", ROOT, "remote", "get-url", "origin"], text=True
        ).strip()
        match = re.fullmatch(
            r"(?:https://github\.com/|git@github\.com:)([\w.-]+)/[\w.-]+", origin
        )
        if not match:
            raise ValueError("Set PERF_SANDBOX_REPO")
        repo = match[1] + "/performeable-sandbox"
    if not re.fullmatch(r"[\w.-]+/performeable-sandbox", repo):
        raise ValueError("Select the private performeable-sandbox repository")
    return repo


def diff_summary(files):
    """Describe the actual patch without forwarding the candidate's text or arbitrary filenames."""
    lines = []
    semantic = re.compile(
        r"<(footer|header|main|nav|section|details|summary|h1|button)\b", re.I
    )
    for change in files:
        name = change["filename"]
        if name not in SITE:
            lines.append("Additional changed file outside the approved site")
            continue
        patch = (change.get("patch") or "").splitlines()
        added = {
            tag.lower()
            for line in patch
            if line.startswith("+")
            for tag in semantic.findall(line)
        }
        removed = {
            tag.lower()
            for line in patch
            if line.startswith("-")
            for tag in semantic.findall(line)
        }
        parts = []
        for verb, tags in (
            ("added", added - removed),
            ("removed", removed - added),
            ("updated", added & removed),
        ):
            if tags:
                parts.append(verb + " " + ", ".join(sorted(tags)))
        change_type = ", ".join(parts) or (
            "updated styles" if name.endswith(".css") else "updated markup"
        )
        lines.append(
            f"{name} · {change_type} (+{change['additions']}/−{change['deletions']})"
        )
    return "\n".join(lines)


class GitHub:
    def __init__(self, repo=None):
        self.repo = repo or sandbox_repo()
        self.owner = self.repo.split("/")[0]

    def api(self, path, method="GET", **body):
        cmd = ["gh", "api", "--method", method, f"repos/{self.repo}{path}"]
        if body:
            cmd.extend(["--input", "-"])
        p = sp.run(
            cmd,
            input=json.dumps(body) if body else None,
            capture_output=True,
            text=True,
            timeout=45,
        )
        if p.returncode:
            status = re.search(r"HTTP (\d{3})", p.stderr)
            raise RuntimeError(
                f"GitHub {method} {path.split('?')[0]} failed ({status[1] if status else p.returncode})"
            )
        return json.loads(p.stdout) if p.stdout.strip() else None

    def comments(self, issue):
        return self.api(f"/issues/{int(issue)}/comments?per_page=100")

    def create_issue(self, task_id, spec, base):
        marker = f"{TASK}{task_id} -->"
        for item in self.api("/issues?state=all&labels=performeable-task&per_page=100"):
            if (item.get("body") or "").startswith(marker):
                return item["number"]
        data = {"spec": spec, "base": base}
        issue = self.api(
            "/issues",
            "POST",
            title=spec["goal"][:100],
            labels=["performeable-task"],
            body=marker + "\n" + json.dumps(data, ensure_ascii=False, indent=2),
        )
        return issue["number"]

    def retry(self, issue, attempt, spec):
        marker = f"{RETRY}{attempt} -->"
        if not any(
            (c.get("body") or "").startswith(marker)
            and c["user"]["login"] == self.owner
            for c in self.comments(issue)
        ):
            self.api(
                f"/issues/{issue}/comments",
                "POST",
                body=marker + "\n" + json.dumps(spec, ensure_ascii=False, indent=2),
            )

    def result(self, issue, attempt, *, watch=False):
        marker = f"{RESULT}{attempt} -->"
        comments = self.comments(issue)
        for c in reversed(comments):
            if c["user"]["login"] == "github-actions[bot]" and c["body"].startswith(
                marker + "\n"
            ):
                return json.loads(c["body"].split("\n", 1)[1])
        if watch:
            event = "issue_comment" if attempt else "issues"
            marker = f"{RETRY}{attempt} -->\n"
            identifier = next(
                (
                    str(c["id"])
                    for c in comments
                    if c["user"]["login"] == self.owner and c["body"].startswith(marker)
                ),
                "initial",
            )
            runs = self.api(
                f"/actions/workflows/worker.yml/runs?event={event}&per_page=50"
            )["workflow_runs"]
            run = next(
                (
                    r
                    for r in runs
                    if r["display_title"] == f"Task {issue} · {identifier}"
                ),
                None,
            )
            if run and run["conclusion"] in (
                "failure",
                "cancelled",
                "timed_out",
                "action_required",
            ):
                return {"ok": False, "run": run["html_url"]}
        return None

    def report(self, pr, head):
        pull = self.api(f"/pulls/{pr}")
        if pull["head"]["sha"] != head or pull["state"] != "open":
            raise ValueError("Pull request head or state changed")
        comments = self.comments(pr)
        comment = next(
            (
                c
                for c in reversed(comments)
                if c["user"]["login"] == "github-actions[bot]"
                and c["body"].startswith(CHECKS)
                and f"`{head}`" in c["body"]
            ),
            None,
        )
        statuses = self.api(f"/commits/{head}/statuses?per_page=100")
        check = next(
            (
                s
                for s in statuses
                if s["context"] == "perf-evals"
                and s["creator"]["login"] == "github-actions[bot]"
            ),
            None,
        )
        if (
            not comment
            or not check
            or check["state"] not in ("success", "failure", "error")
        ):
            return None
        rows = re.findall(
            r"^\| ([a-z]+) \| (PASS|FAIL|COUNT-ONLY|ERROR) \|", comment["body"], re.M
        )
        return {
            "ok": (
                check["state"] == "success"
                and "## perf-evals · PASS" in comment["body"]
                and len(rows) == 10
                and all(value in ("PASS", "COUNT-ONLY") for _, value in rows)
            ),
            "table": rows,
            "url": pull["html_url"],
            "comment": comment["html_url"],
            "summary": diff_summary(self.api(f"/pulls/{pr}/files?per_page=100")),
            "head": head,
        }

    def finish(self, pr, issue, head, merge):
        pull = self.api(f"/pulls/{pr}")
        if merge:
            if not pull["merged"]:
                result = self.report(pr, head)
                if not result or not result["ok"]:
                    raise ValueError(
                        "Merge requires passing checks on the reviewed commit."
                    )
                done = self.api(
                    f"/pulls/{pr}/merge", "PUT", sha=head, merge_method="squash"
                )
                if not done.get("merged"):
                    raise ValueError("GitHub did not merge this head")
        elif pull["state"] == "open":
            self.api(f"/pulls/{pr}", "PATCH", state="closed")
        self.api(f"/issues/{issue}", "PATCH", state="closed")


def issue_data(issue):
    first, body = (issue.get("body") or "").split("\n", 1)
    if not re.fullmatch(r"<!-- performeable-task:[0-9a-f]{32} -->", first):
        raise ValueError("Unrecognized task")
    data = json.loads(body)
    if data["base"] != "main" and not re.fullmatch(
        r"qa/footer-[0-9a-z-]+", data["base"]
    ):
        raise ValueError("Unrecognized base branch")
    return data


def approved_spec(gh, issue, attempt):
    data = issue_data(issue)
    if attempt:
        marker = f"{RETRY}{attempt} -->\n"
        spec = next(
            json.loads(c["body"][len(marker) :])
            for c in gh.comments(issue["number"])
            if c["user"]["login"] == gh.owner and c["body"].startswith(marker)
        )
    else:
        spec = data["spec"]
    return spec, data["base"]
