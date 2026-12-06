"""Trusted issue worker. Codex produces proposed contents with tools disabled."""

import base64
import json
import os
import re
import sys
from pathlib import Path

from github import GitHub, SITE, RESULT, approved_spec
from spec import STR, array, obj, review, validate


def work(gh, issue, attempt):
    number = issue["number"]
    spec, base = approved_spec(gh, issue, attempt)
    spec = validate(spec)
    branch = f"perf/task-{number}"
    base_head = gh.api("/commits/" + base)["sha"]
    branches = gh.api("/git/matching-refs/heads/" + branch)
    ref = next((r for r in branches if r["ref"] == "refs/heads/" + branch), None)
    if ref is None:
        if attempt:
            raise ValueError("Retry branch missing")
        gh.api("/git/refs", "POST", ref="refs/heads/" + branch, sha=base_head)
        head = base_head
    else:
        head = ref["object"]["sha"]
    commit = gh.api("/git/commits/" + head)
    marker = f"Performeable-Run: {number}/{attempt}"
    if marker not in commit["message"].splitlines():
        current = {
            name: base64.b64decode(
                gh.api(f"/contents/{name}?ref={head}")["content"]
            ).decode()
            for name in SITE
        }
        schema = obj(
            {
                "files": array(
                    obj(
                        {
                            "path": {"type": "string", "enum": spec["files"]},
                            "content": STR,
                        }
                    )
                )
            }
        )
        prompt = (
            "Implement the approved spec in the supplied static site. Return complete contents of changed files only. "
            "Keep all other markup, wording and native styling. Never insert secrets, external resources or scripts. "
            "Use a semantic footer for a footer request. Scope updates to the accepted files.\n"
            + json.dumps({"approved": spec, "files": current}, ensure_ascii=False)
        )
        answer = review(prompt, schema, model="gpt-6.2-sol", timeout=240)
        tree = []
        seen = set()
        for f in answer["files"]:
            path, content = f["path"], f["content"]
            if (
                path not in spec["files"]
                or path in seen
                or not isinstance(content, str)
                or len(content) > 60000
            ):
                raise ValueError("Invalid proposed change")
            seen.add(path)
            if content != current[path]:
                tree.append(
                    {"path": path, "mode": "100644", "type": "blob", "content": content}
                )
        if not tree:
            raise ValueError("Codex returned no changes")
        new_tree = gh.api(
            "/git/trees", "POST", base_tree=commit["tree"]["sha"], tree=tree
        )["sha"]
        head = gh.api(
            "/git/commits",
            "POST",
            message=spec["goal"][:100] + "\n\n" + marker,
            tree=new_tree,
            parents=[head],
        )["sha"]
        gh.api("/git/refs/heads/" + branch, "PATCH", sha=head, force=False)
    pulls = gh.api(f"/pulls?state=all&head={gh.owner}:{branch}")
    pull = next((p for p in pulls if p["base"]["ref"] == base), None)
    if pull is None:
        pull = gh.api(
            "/pulls",
            "POST",
            title=spec["goal"][:100],
            head=branch,
            base=base,
            body=f"Approved sandbox task #{number}.\n\nReview the current checks before merging.",
        )
    if pull["state"] != "open":
        raise ValueError("Pull request is closed")
    gh.api(
        "/actions/workflows/perf-evals.yml/dispatches",
        "POST",
        ref="main",
        inputs={"pr": str(pull["number"])},
    )
    return {"ok": True, "pr": pull["number"], "sha": head}


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    repo, issue = event["repository"], event["issue"]
    gh = GitHub(repo["full_name"])
    if (
        not repo["private"]
        or repo["name"] != "performeable-sandbox"
        or issue["state"] != "open"
        or "pull_request" in issue
        or event["sender"]["id"] != repo["owner"]["id"]
        or issue["user"]["id"] != repo["owner"]["id"]
        or "performeable-task" not in [l["name"] for l in issue["labels"]]
    ):
        return
    attempt = 0
    if "comment" in event:
        match = re.match(
            r"<!-- performeable-retry:([12]) -->\n", event["comment"]["body"]
        )
        if not match:
            return
        attempt = int(match[1])
        previous = gh.result(issue["number"], attempt - 1)
        if not previous or not previous.get("ok"):
            raise ValueError("Retry requires the previous PR run")
    if gh.result(issue["number"], attempt):
        return
    try:
        result = work(gh, issue, attempt)
    except Exception as exc:
        # Publish only a fixed type. Diagnostics stay in the runner, without input or secrets.
        result = {"ok": False, "error": type(exc).__name__}
        print(
            "Worker failed:",
            type(exc).__name__,
            str(exc)[:180] if isinstance(exc, (ValueError, RuntimeError)) else "",
        )
    result["run"] = (
        f"https://github.com/{gh.repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    )
    gh.api(
        f"/issues/{issue['number']}/comments",
        "POST",
        body=f"{RESULT}{attempt} -->\n" + json.dumps(result),
    )
    if not result["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
