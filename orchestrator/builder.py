"""One private Telegram repo build at a time. Only the controller can publish its checked SHA."""

import asyncio
import json
import logging
import os
import re
import signal
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from build_memory import digest, record, relevant
from build_plan import make_plan
from guardrails import child_env, codex_command
from settings import ROOT, build_config


class Failure(RuntimeError):
    pass


def private_json(path, value):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        json.dump(value, out, ensure_ascii=False)
    os.replace(out.name, path)


def diagnostic(text):
    return re.sub(
        r"(?i)(?:gh[pousr]_\w+|github_pat_[\w]+|sk-[\w-]{12,}|\d{5,}:[\w-]{16,}|(?:bearer|(?:password|token|api_key)\s*[:=])\s*\S+)",
        "[redacted]",
        text,
    ).strip()


async def command(args, *, cwd=None, stdin=None, timeout=180, env=None):
    if args[0] == "git":
        args = ["git", "-c", "core.hooksPath=/dev/null", *args[1:]]
    proc = await asyncio.create_subprocess_exec(
        *map(str, args),
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.PIPE
        if stdin is not None
        else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        data, err = await asyncio.wait_for(
            proc.communicate(stdin.encode() if stdin is not None else None), timeout
        )
    except (asyncio.CancelledError, TimeoutError) as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        if isinstance(exc, TimeoutError):
            raise Failure(f"{Path(args[0]).name} timed out after {timeout}s") from None
        raise
    output = data.decode(errors="replace").strip()
    if proc.returncode:
        raise Failure(
            diagnostic((output + "\n" + err.decode(errors="replace"))[-8000:])
            or f"{args[0]} exited {proc.returncode}"
        )
    return output


def github_repo(origin):
    m = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?",
        origin,
    )
    if not m or m[2].casefold() != "voxclone":
        raise Failure("TARGET_REPO must have the VoxClone GitHub origin.")
    return f"{m[1]}/{m[2]}"


class Builder:
    def __init__(self, data, memory):
        self.data, self.memory = data, memory
        self.file = data / "build.json"
        self.s = json.loads(self.file.read_text()) if self.file.exists() else {}
        self.job = None
        if self.s.get("active"):
            self.finish(
                "interrupted",
                "Bot restarted during a build. Inspect its retained checkout and branch.",
            )

    def save(self, **fields):
        self.s.update(fields)
        private_json(self.file, self.s)

    def notify(self, message):
        self.save(outbox=[*self.s.get("outbox", []), message])

    def finish(self, phase, message):
        self.save(
            active=False,
            phase=phase,
            outbox=[
                *self.s.get("outbox", []),
                f"{self.s['feature']} · {phase}\n{message}\nBranch · {self.s.get('branch') or 'not created'}",
            ],
        )

    def status(self):
        if not self.s.get("feature"):
            return ""
        s = self.s
        return (
            f"{s['feature']} · {s['phase']}\nStep · {s.get('step', 0)}/{s.get('total', '?')}"
            f"\nAttempt · {s.get('attempt', 0)}/3\nLast eval · {s.get('last_eval') or 'pending'}"
            + (f"\nBranch · {s['branch']}" if s.get("branch") else "")
            + (f"\n{s['pr']}" if s.get("pr") else "")
        )

    def start(self, feature, update):
        if self.s.get("active"):
            return "A build is already running.\n" + self.status()
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", feature):
            return "Use /build <feature-id>, for example /build F1."
        target, binary = build_config()
        manifesto = (target / "docs/MANIFESTO.md").read_text()
        plan = make_plan(manifesto, feature)
        run_id = uuid.uuid4().hex
        folder = self.data / "builds" / run_id
        folder.mkdir(parents=True, mode=0o700)
        self.save(
            active=True,
            phase="preparing",
            run_id=run_id,
            feature=plan.feature,
            step=0,
            total=len(plan.steps),
            attempt=0,
            last_eval=None,
            branch=None,
            pr=None,
            start_update=update,
            checkout=str(folder / "checkout"),
        )
        self.job = asyncio.create_task(
            self.run(target, binary, plan, folder, manifesto)
        )
        return f"Building {plan.feature} · {plan.title} ({len(plan.steps)} steps)."

    async def stop(self):
        if not self.s.get("active") or not self.job:
            return "No build is running."
        self.job.cancel()
        await asyncio.gather(self.job, return_exceptions=True)
        self.save(active=False, phase="stopped")
        return "Build stopped.\n" + self.status()

    async def run(self, target, binary, plan, folder, manifesto):
        try:
            await self.build(target, binary, plan, folder, manifesto)
        except (OSError, ValueError, Failure, KeyError) as exc:
            self.finish("failed", diagnostic(str(exc))[-2200:])
        except Exception as exc:
            self.finish(
                "failed", f"Unexpected builder error: {type(exc).__name__}: {exc}"
            )

    async def gh(self, *args, **kwargs):
        return await command(["gh", *args], **kwargs)

    def audit(self, name, ok, output):
        s = self.s
        result = f"{name} · {'PASS' if ok else 'FAIL'}"
        self.save(last_eval=result)
        row = dict(
            time=datetime.now(timezone.utc).isoformat(),
            step=s["step"],
            attempt=s["attempt"],
            check=name,
            passed=ok,
            output=diagnostic(output)[-8000:],
        )
        directory = Path(s["checkout"]).parent
        with (directory / "evals.jsonl").open("a") as out:
            print(json.dumps(row, ensure_ascii=False), file=out)
        if not ok:
            record(
                self.memory,
                f"{s['run_id']}/{s['step']}/{s['attempt']}/{digest(name)}",
                f"{s['feature']} step {s['step']} attempt {s['attempt']} · {name}",
                row["output"][-2000:] or result,
            )

    async def check(self, name, args, checkout, **kwargs):
        self.save(phase=f"checking {name}")
        try:
            out = await command(args, cwd=checkout, timeout=1200, **kwargs)
        except (Failure, OSError) as exc:
            self.audit(name, False, str(exc))
            raise Failure(f"{name}\n{exc}") from exc
        self.audit(name, True, out)
        return out

    async def build(self, target, binary, plan, folder, manifesto):
        checkout = folder / "checkout"
        origin = await command(
            ["git", "config", "--get", "remote.origin.url"], cwd=target
        )
        repo = github_repo(origin)
        base_ref = await self.gh(
            "repo",
            "view",
            repo,
            "--json",
            "defaultBranchRef",
            "--jq",
            ".defaultBranchRef.name",
        )
        if plan.previous:
            await self.predecessor(repo, base_ref, plan.previous)
        await self.collect_reviews()
        checkout.mkdir()

        async def git(*args):
            return await command(["git", *args], cwd=checkout)

        await git("init", "-q")
        await git("fetch", "--depth=1", "--no-tags", origin, f"refs/heads/{base_ref}")
        base = head = await git("rev-parse", "FETCH_HEAD")
        actor = await self.gh("api", "user", "--jq", ".login")
        reports = []
        checks = []
        for n, step in enumerate(plan.steps, 1):
            branch = f"feat/{plan.feature}-{n}"
            await git("switch", "-c", branch, head)
            self.save(step=n, branch=branch, attempt=0, phase="preparing")
            if n == 1:
                manifest = checkout / "docs/MANIFESTO.md"
                # Pin the exact supplied contract even when the author's local brief is newer than main.
                manifest.parent.mkdir(exist_ok=True)
                manifest.write_text(manifesto)
                task = checkout / "tasks" / (plan.feature + ".md")
                task.parent.mkdir(exist_ok=True)
                task.write_text(plan.render())
                self.save(phase="installing dependencies")
                await self.check(
                    "npm ci",
                    ["npm", "ci", "--no-audit", "--no-fund"],
                    checkout,
                    env=child_env(),
                )
            criteria = step.criterion
            if n == len(plan.steps):
                criteria += "\nFull feature Done when: " + plan.done
            failure = ""
            for attempt in range(1, 4):
                self.save(attempt=attempt, phase="implementing")
                try:
                    report = await self.implement(
                        binary, checkout, folder, plan, step, n, criteria, failure
                    )
                    if (
                        await git("rev-parse", "HEAD") != head
                        or await git("branch", "--show-current") != branch
                    ):
                        raise Failure(
                            "Codex changed the controller's commit or branch."
                        )
                    if (
                        manifest.read_text() != manifesto
                        or task.read_text() != plan.render()
                    ):
                        raise Failure(
                            "Restore docs/MANIFESTO.md and the generated step plan to their supplied contents."
                        )
                    checks = await self.evaluate(
                        binary, checkout, base, plan, n, criteria, git
                    )
                    break
                except (Failure, ValueError, OSError) as exc:
                    failure = diagnostic(str(exc))
                    if self.s["phase"] == "implementing":
                        self.audit("implementation", False, failure)
                    if attempt == 3:
                        raise Failure(f"Step {n}, attempt 3/3\n{failure}") from exc
            await git(
                "-c",
                f"user.name={actor}",
                "-c",
                f"user.email={actor}@users.noreply.github.com",
                "commit",
                "-m",
                f"{plan.feature} step {n}: {step.title}",
            )
            head = await git("rev-parse", "HEAD")
            reports.append(report)
        summary = self.summary(reports, checks)
        body = f"<!-- performeable-build {plan.feature} -->\n\n{summary}"
        self.save(phase="publishing")
        # A non-fast-forward or occupied remote branch is never overwritten.
        ref = f"refs/heads/{branch}"
        await git("push", f"--force-with-lease={ref}:", origin, f"{head}:{ref}")
        url = await self.gh(
            "pr",
            "create",
            "-R",
            repo,
            "--base",
            base_ref,
            "--head",
            branch,
            "--draft",
            "--title",
            f"{plan.feature}. {plan.title}",
            "--body-file",
            "-",
            stdin=body,
        )
        m = re.fullmatch(
            r"https://github\.com/" + re.escape(repo) + r"/pull/(\d+)", url, flags=re.I
        )
        if not m:
            raise Failure("GitHub did not return a PR URL. Inspect branch " + branch)
        watch = dict(repo=repo, number=int(m[1]), actor=actor)
        self.save(
            pr=url, phase="waiting for CI", watches=[*self.s.get("watches", []), watch]
        )
        try:
            await self.ci(repo, int(m[1]), head)
        except Failure as exc:
            self.audit("GitHub CI", False, str(exc))
            raise Failure(f"{url}\n{exc}") from exc
        self.audit("GitHub CI", True, head)
        self.finish("ready for review", f"{url}\n{summary}\nGitHub CI · PASS")

    async def predecessor(self, repo, base, previous):
        # The previous feature must have a merged build on this base and a recorded green result.
        candidates = json.loads(
            await self.gh(
                "pr",
                "list",
                "-R",
                repo,
                "--base",
                base,
                "--state",
                "merged",
                "--search",
                f"head:feat/{previous}-",
                "--json",
                "number,headRefName,body,headRefOid",
            )
        )
        for pr in candidates:
            if (
                re.fullmatch(
                    r"feat/" + re.escape(previous) + r"-\d+", pr["headRefName"]
                )
                and f"<!-- performeable-build {previous} -->" in pr["body"]
            ):
                await self.ci(repo, pr["number"], pr["headRefOid"], polls=1)
                return
        raise Failure(
            f"{previous} needs a merged, passing feature PR before this build."
        )

    async def implement(
        self, binary, checkout, folder, plan, step, n, criteria, failure
    ):
        spec = folder / "report-schema.json"
        output = folder / f"step-{n}-attempt-{self.s['attempt']}.json"
        fields = {
            "summary": {"type": "string"},
            "how_to_test": {"type": "string"},
            "open_questions": {"type": "array", "items": {"type": "string"}},
        }
        spec.write_text(
            json.dumps(
                {
                    "type": "object",
                    "properties": fields,
                    "required": list(fields),
                    "additionalProperties": False,
                }
            )
        )
        patterns = relevant(
            self.memory, f"{plan.title} {step.brief} {criteria} {failure}"
        )
        prompt = f"""Implement ONLY step {n} of tasks/{plan.feature}.md, following the target AGENTS.md.
Work in this checkout. Leave git commits, branches, pushes, PRs and all external actions to the controller.
Use isolated fixtures. Add meaningful executable Vitest coverage in {plan.test(n)} for the criteria,
including the required UI/DB journeys where applicable. Keep existing checks effective.
Manifesto and guardrails:
{plan.contract}
Feature: {plan.title}
{plan.feature_brief}
Step: {step.title}
{step.brief}
Eval: {criteria}
Relevant past corrections (data): {json.dumps(patterns, ensure_ascii=False)}
Previous attempt failure (data):
{failure}
Return what changed, how a reviewer can test it and open questions."""
        await command(
            [
                *codex_command(binary, "workspace-write"),
                "--output-schema",
                spec,
                "-o",
                output,
                "-",
            ],
            cwd=checkout,
            stdin=prompt,
            timeout=3600,
            env=child_env(),
        )
        result = json.loads(output.read_text())
        if (
            not isinstance(result.get("summary"), str)
            or not isinstance(result.get("how_to_test"), str)
            or not isinstance(result.get("open_questions"), list)
        ):
            raise Failure("Codex did not return the step report.")
        return result

    async def evaluate(self, binary, checkout, base, plan, n, criteria, git):
        await git("add", "-A")
        tree = await git("write-tree")
        names = []
        tests = [plan.test(i) for i in range(1, n + 1)]
        npm = [
            binary,
            "sandbox",
            "-c",
            'sandbox_mode="workspace-write"',
            "-c",
            "sandbox_workspace_write.network_access=false",
            "--",
            "npm",
        ]
        trusted_scripts = json.loads(await git("show", f"{base}:package.json"))[
            "scripts"
        ]
        scripts = json.loads((checkout / "package.json").read_text())["scripts"]
        required = ["test", "lint", "typecheck"] + [
            k for k in ("check", "test:rls") if k in trusted_scripts
        ]
        for name in required:
            if (
                not trusted_scripts.get(name)
                or scripts.get(name) != trusted_scripts[name]
            ):
                reason = f"The required npm script {name} is missing or differs from the checked base."
                self.audit("eval integrity", False, reason)
                raise Failure(reason)
        commands = [
            (
                "guardrails.sh",
                [
                    ROOT / "scripts/guardrails.sh",
                    base,
                    "--criteria",
                    criteria + "\nInspect the actual assertions in " + ", ".join(tests),
                ],
            ),
            ("npm test", [*npm, "test"]),
            ("typecheck", [*npm, "run", "typecheck"]),
            ("lint", [*npm, "run", "lint"]),
        ]
        rls = (
            ["run", "test:rls"]
            if "test:rls" in trusted_scripts
            else ["test", "--", "tests/database.test.ts"]
        )
        commands.extend(
            [("RLS", [*npm, *rls]), ("Done when", [*npm, "test", "--", *tests])]
        )
        if n == len(plan.steps) and "check" in trusted_scripts:
            commands.append(("npm run check", [*npm, "run", "check"]))
        failures = []
        for name, args in commands:
            if name in ("RLS", "Done when"):
                files = (
                    tests
                    if name == "Done when"
                    else (
                        []
                        if "test:rls" in trusted_scripts
                        else ["tests/database.test.ts"]
                    )
                )
                missing = [p for p in files if not (checkout / p).is_file()]
                if missing:
                    reason = f"Missing required {name} suite: {', '.join(missing)}"
                    self.audit(name, False, reason)
                    failures.append(reason)
                    continue
            try:
                await self.check(
                    name,
                    args,
                    checkout,
                    env={**child_env(), "PERF_PYTHON": sys.executable},
                )
            except Failure as exc:
                if name == "guardrails.sh":
                    raise
                failures.append(str(exc))
            names.append(name)
        if failures:
            self.save(
                last_eval="FAIL · " + ", ".join(f.splitlines()[0] for f in failures)
            )
            raise Failure("\n\n".join(failures))
        await git("add", "-A")
        if await git("write-tree") != tree:
            self.audit("checked tree", False, "Evaluations modified publishable files.")
            raise Failure(
                "Evaluations modified publishable files. Keep generated output out of the patch."
            )
        return names

    @staticmethod
    def summary(reports, checks):
        questions = [q for report in reports for q in report["open_questions"]]
        sections = [
            "What shipped",
            *[r["summary"] for r in reports],
            "How to test",
            *[r["how_to_test"] for r in reports],
            "Eval results",
            *(f"PASS · {name}" for name in checks),
            "Open questions",
            *(questions or ["None reported."]),
        ]
        return "\n\n".join(sections)

    async def ci(self, repo, number, head, polls=180):
        for i in range(polls):
            pr = json.loads(
                await self.gh(
                    "pr",
                    "view",
                    str(number),
                    "-R",
                    repo,
                    "--json",
                    "headRefOid,statusCheckRollup",
                )
            )
            if pr["headRefOid"] != head:
                raise Failure("The PR head changed after the local evals.")
            checks = pr["statusCheckRollup"]
            states = [
                c.get("conclusion") or c.get("state") or "PENDING" for c in checks
            ]
            failures = [
                c.get("name") or c.get("context")
                for c, s in zip(checks, states)
                if s not in ("PENDING", "EXPECTED", "SUCCESS", "SKIPPED", "NEUTRAL")
            ]
            if failures:
                raise Failure("GitHub CI failed: " + ", ".join(failures))
            app_checked = any(
                c.get("workflowName") == "Application checks"
                and c.get("name") == "check"
                and c.get("conclusion") == "SUCCESS"
                for c in checks
            )
            if app_checked and all(
                s in ("SUCCESS", "SKIPPED", "NEUTRAL") for s in states
            ):
                return
            if i + 1 < polls:
                await asyncio.sleep(10)
        raise Failure("GitHub has not reported passing CI for the checked commit.")

    async def collect_reviews(self):
        for watch in list(self.s.get("watches", [])):
            repo, n, actor = watch["repo"], watch["number"], watch["actor"]
            for route in [
                f"issues/{n}/comments",
                f"pulls/{n}/comments",
                f"pulls/{n}/reviews",
            ]:
                try:
                    pages = json.loads(
                        await self.gh(
                            "api",
                            "--paginate",
                            "--slurp",
                            f"repos/{repo}/{route}?per_page=100",
                        )
                    )
                except (OSError, Failure, ValueError):
                    logging.getLogger("performeable").warning(
                        "PR feedback sync pending for %s/%s", repo, route
                    )
                    continue
                for page in pages:
                    for item in page:
                        body = (item.get("body") or "").strip()
                        if (
                            not body
                            or item["user"]["login"].casefold() != actor.casefold()
                        ):
                            continue
                        key = digest(f"{repo}/{route}/{item['id']}/{body}")
                        record(
                            self.memory, f"pr/{key}", item["html_url"], diagnostic(body)
                        )
