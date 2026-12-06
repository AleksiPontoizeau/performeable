"""The workflow always takes this file and the task manifest from the trusted base."""

import json
import os
import re
import subprocess as sp
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "performeable-ci-result.json"
ORDER = (
    "reference",
    "scope",
    "layout",
    "flow",
    "brand",
    "coverage",
    "facts",
    "finish",
    "repeat",
    "tone",
)


def api(path, method="GET", **data):
    cmd = ["gh", "api", "--method", method, path]
    if data:
        cmd.extend(["--input", "-"])
    return json.loads(
        sp.check_output(cmd, input=json.dumps(data).encode() if data else None)
        or "null"
    )


def emit(name, value):
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"{name}={value}", file=out)


def main():
    job = sys.argv[1]
    repo = os.environ["GITHUB_REPOSITORY"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pr = int(event.get("number") or event["inputs"]["pr"])
    origin = f"repos/{repo}"
    if job == "prepare":
        pull = api(f"{origin}/pulls/{pr}")
        if pull["state"] != "open":
            raise ValueError("Pull request is closed")
        for key in ("base", "head"):
            sha = pull[key]["sha"]
            if not re.fullmatch("[0-9a-f]{40,64}", sha):
                raise ValueError("Invalid commit ID")
            emit(key, sha)
        emit("pr", pr)
        branch = re.fullmatch(r"perf/task-(\d+)", pull["head"]["ref"])
        if branch and repo.endswith("/performeable-sandbox"):
            sys.path.insert(0, str(ROOT / "orchestrator"))
            from github import GitHub, approved_spec
            from spec import validate

            gh = GitHub(repo)
            issue = gh.api("/issues/" + branch[1])
            if (
                issue["user"]["login"] != gh.owner
                or pull["head"]["repo"]["full_name"] != repo
            ):
                raise ValueError("Wrong task owner")
            msg = gh.api("/git/commits/" + pull["head"]["sha"])["message"]
            attempt = re.search(
                r"(?m)^Performeable-Run: " + branch[1] + r"/([012])$", msg
            )
            if not attempt:
                raise ValueError("Missing approved task revision")
            spec, expected_base = approved_spec(gh, issue, int(attempt[1]))
            if expected_base != pull["base"]["ref"]:
                raise ValueError("Unexpected task base")
            spec = validate(spec)
            manifest = json.loads((ROOT / "perf-evals.task.json").read_text())
            for case in manifest["checks"]["coverage"][0]["cases"].values():
                for rule in spec["assertions"]:
                    case["expect"].append(
                        {"is": "visible", "selector": rule["selector"]}
                    )
                    case["expect"].append(
                        {
                            "is": "text"
                            if rule.get("match") == "exact"
                            else "contains-text",
                            "selector": rule["selector"],
                            "value": rule["contains"],
                        }
                    )
            manifest["checks"]["scope"][0]["allowed"] = list(spec["files"])
            # Include originally approved paths for follow-up commits on the same branch.
            if int(attempt[1]):
                for prior in range(int(attempt[1])):
                    earlier, _ = approved_spec(gh, issue, prior)
                    manifest["checks"]["scope"][0]["allowed"].extend(
                        validate(earlier)["files"]
                    )
            (ROOT / ".approved-task.json").write_text(json.dumps(manifest))
        return
    sha = os.environ["PERF_HEAD_SHA"]
    if job == "run":
        directory = Path(os.environ["PERF_CANDIDATE_ROOT"])
        if (
            sp.check_output(
                ["git", "-C", directory, "rev-parse", "HEAD"], text=True
            ).strip()
            != sha
        ):
            raise ValueError("Checkout moved during this run")
        manifest = ROOT / ".approved-task.json"
        cmd = [
            ROOT / "perf-evals/run_checks",
            "--task",
            manifest if manifest.exists() else ROOT / "perf-evals.task.json",
            "--artifacts",
            OUT.parent / "perf-evidence",
        ]
        common = sp.check_output(
            ["git", "-C", directory, "merge-base", os.environ["PERF_BASE_SHA"], sha],
            text=True,
        ).strip()
        done = sp.run(
            cmd,
            cwd=ROOT,
            stdout=sp.PIPE,
            stderr=sp.STDOUT,
            text=True,
            env={**os.environ, "PERF_BASE_SHA": common},
        )
        print(done.stdout, flush=True)
        rows = {}
        for line in done.stdout.splitlines():
            match = re.fullmatch(r"(PASS|FAIL|COUNT-ONLY) ([a-z]+) \| (.*)", line)
            if match and match[2] in ORDER:
                # A PR comment exposes only known status values and numeric layout measurements.
                detail = re.search(
                    r"was (\d+(?:\.\d+)?)px, expected (\d+)–(\d+)px", match[3]
                )
                rows[match[2]] = (
                    match[1],
                    f"{detail[1]} px, expected {detail[2]}–{detail[3]} px"
                    if detail
                    else "",
                )
        OUT.write_text(
            json.dumps(
                {
                    "sha": sha,
                    "pass": done.returncode == 0 and set(rows) == set(ORDER),
                    "rows": rows,
                }
            )
        )
        return
    if job != "publish":
        raise ValueError("Unknown job")
    result = json.loads(OUT.read_text()) if OUT.exists() else {}
    if result.get("sha") != sha:
        result = {}
    ok = bool(result.get("pass"))
    rows = result.get("rows", {})
    base_url = f"https://github.com/{repo}"
    run = f"{base_url}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    marker = "<!-- performeable-checks -->"
    body = [
        marker,
        f"## perf-evals · {'PASS' if ok else 'FAIL'}",
        "",
        f"Commit `{sha}` · [Workflow log]({run})",
        "",
        "| Check | Result | Measurement |",
        "|---|---|---|",
    ]
    for key in ORDER:
        status, detail = rows.get(key, ("ERROR", "Runner did not report this check"))
        body.append(f"| {key} | {status} | {detail} |")
    table = "\n".join(body)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        print(table, file=out)
    api(
        f"{origin}/statuses/{sha}",
        "POST",
        state="success" if ok else "failure",
        context="perf-evals",
        target_url=run,
        description="All executable checks passed"
        if ok
        else "Checks failed or could not run",
    )
    if api(f"{origin}/pulls/{pr}")["head"]["sha"] == sha:
        comments = api(f"{origin}/issues/{pr}/comments?per_page=100")
        existing = next(
            (
                c
                for c in comments
                if c["user"]["login"] == "github-actions[bot]"
                and c["body"].startswith(marker)
            ),
            None,
        )
        if existing:
            api(f"{origin}/issues/comments/{existing['id']}", "PATCH", body=table)
        else:
            api(f"{origin}/issues/{pr}/comments", "POST", body=table)
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
