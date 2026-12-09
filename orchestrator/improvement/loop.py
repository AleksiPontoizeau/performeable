"""Run, learn, replay and promote. Only explicit approval writes the active skill."""

import difflib
from concurrent.futures import ThreadPoolExecutor

from . import agents
from .checks import compare, grade, properties
from .store import Files, WorkflowError, data, digest, key, now, read, write


class Workflow:
    def __init__(self, root, workflow, provider=agents.Codex):
        self.f = Files(root, workflow)
        self.provider = provider
        self._model = None

    @property
    def model(self):
        if self._model is None:
            self._model = self.provider()
        return self._model

    def run(self, evidence, source="manual", rid=None):
        if not isinstance(evidence, str) or not 0 < len(evidence.strip()) <= 48000:
            raise WorkflowError("Supply 1–48,000 characters of workflow evidence.")
        with self.f.lock(), self.f.attempts("run"):
            if rid and (self.f.runs / (key(rid) + ".json")).exists():
                return self.f.get(rid, "run")
            skill, config = read(self.f.skill), data(self.f.config)
            team = agents.specialists(self.model, config, evidence)
            result = agents.execute(self.model, skill, evidence, team)
            return self.f.record(
                "run",
                {
                    "input": evidence,
                    "source": source,
                    "skill": digest(skill),
                    "model": self.model.label,
                    "specialists": team,
                    **result,
                },
                rid,
            )

    def feedback(self, rid, message, *, expected=None, source="human"):
        if not isinstance(message, str) or not 0 < len(message.strip()) <= 6000:
            raise WorkflowError("Send one concrete correction of 1–6,000 characters.")
        with self.f.lock(), self.f.attempts("feedback"):
            run = self.f.get(rid, "run")
            cid = "case-" + digest([rid, message, expected, source])[:16]
            path = self.f.evals / (cid + ".json")
            memo = self.f.memory / (cid + ".md")
            if path.exists():
                return {"status": "recorded", "case": cid, "run": rid}
            facts = {
                "input": run["input"],
                "observed_output": run["output"],
                "feedback": message,
            }
            if not memo.exists():
                if source == "human":
                    decision = self.model.ask(
                        "feedback reader",
                        "Identify actionable feedback on the "
                        "observed output. A correction states a mistake or changes an "
                        "expectation. Praise, unrelated new tasks and questions are not corrections.",
                        facts,
                        agents.CLASS,
                    )
                    if not decision["is_correction"]:
                        return {
                            "status": "not a correction",
                            "reason": decision["reason"],
                            "run": rid,
                        }
                write(
                    memo,
                    f"# Correction {cid}\n\nDate: {now()}\nSource: {source} on {rid}\n\n{message}\n",
                )
            proposal = self.model.ask(
                "eval designer",
                "Produce a corrected exemplar and one to six "
                "generalizable, independently checkable properties for this correction. "
                "Use contains/excludes only for explicitly required literal wording. "
                "Use rubric for semantic equivalence. Do not test mere wording differences. "
                "Honor any human-supplied corrected output exactly.",
                {**facts, "supplied_exemplar": expected},
                agents.CASE,
            )
            good = expected if expected is not None else proposal["corrected_output"]
            rules = properties(proposal["checks"])
            if (
                not isinstance(good, str)
                or not good.strip()
                or good.strip() == run["output"].strip()
            ):
                raise WorkflowError(
                    f"Memory {cid} saved. Supply a distinct corrected output and retry feedback."
                )
            bad_scores = grade(self.model, rules, run["input"], run["output"])
            good_scores = grade(self.model, rules, run["input"], good)
            if all(x["pass"] for x in bad_scores) or not all(
                x["pass"] for x in good_scores
            ):
                raise WorkflowError(
                    f"Memory {cid} saved. The checks did not distinguish the original from "
                    "the correction. Send a more specific correction or an expected file."
                )
            write(
                path,
                {
                    "id": cid,
                    "source": source,
                    "date": now(),
                    "run": rid,
                    "input": run["input"],
                    "bad_output": run["output"],
                    "correction": message,
                    "expected_output": good,
                    "checks": rules,
                    "calibration": {"original": bad_scores, "expected": good_scores},
                },
            )
            return {"status": "recorded", "case": cid, "run": rid}

    def replay(self, cases, skill, teams):
        def evaluate(case):
            output = agents.execute(self.model, skill, case["input"], teams[case["id"]])
            checks = grade(self.model, case["checks"], case["input"], output["output"])
            checks.append(
                {
                    "kind": "verification",
                    "value": "Consistent with the skill and evidence",
                    **output["verification"],
                }
            )
            return {"case": case["id"], "output": output["output"], "checks": checks}

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(evaluate, cases))

    def evaluate(self, improve=False, rid=None):
        with self.f.lock(), self.f.attempts("improve" if improve else "eval"):
            if rid and (self.f.runs / (key(rid) + ".json")).exists():
                return self.f.get(rid, "proposal" if improve else "eval")
            active, config, cases = (
                read(self.f.skill),
                data(self.f.config),
                self.f.cases(),
            )
            if not cases:
                raise WorkflowError(
                    "There are no eval cases yet. Run the workflow, then send feedback on its output."
                )
            for case in cases:
                properties(case["checks"])
            if len({c["id"] for c in cases}) != len(cases):
                raise WorkflowError(
                    "Two eval cases share an ID. Give each case a unique ID."
                )
            snapshot = self.f.checkpoint()
            teams = {
                c["id"]: agents.specialists(self.model, config, c["input"])
                for c in cases
            }
            baseline = self.replay(cases, active, teams)
            common = {
                "snapshot": snapshot,
                "model": self.model.label,
                "specialists": teams,
                "baseline": baseline,
            }
            score = compare(baseline, baseline)
            if not improve:
                return self.f.record("eval", {**common, "score": score}, rid)
            if score["before"] == score["total"]:
                return self.f.record(
                    "proposal", {**common, "status": "no change", "score": score}, rid
                )
            changes = [
                {
                    "input": c["input"],
                    "feedback": c.get("current_memory", c["correction"]),
                    "checks": c["checks"],
                    "observed": b,
                }
                for c, b in zip(cases, baseline)
            ]
            candidate = self.model.ask(
                "skill editor",
                "Revise the current skill as reusable Markdown "
                "instructions. Address the observed failing properties. Preserve its "
                "existing requirements. Do not embed case-specific answers, facts, or IDs.",
                {"active_skill": active, "examples": changes},
                agents.REPORT,
            )["text"].strip()
            if not candidate:
                raise WorkflowError(
                    "The skill editor returned an empty change. Retry improve."
                )
            candidate += "\n"
            proposed = (
                self.replay(cases, candidate, teams)
                if candidate.strip() != active.strip()
                else baseline
            )
            score = compare(baseline, proposed)
            return self.f.record(
                "proposal",
                {
                    **common,
                    "active_skill": active,
                    "candidate": candidate,
                    "candidate_hash": digest(candidate),
                    "replay": proposed,
                    "score": score,
                    "status": "awaiting approval" if score["eligible"] else "rejected",
                },
                rid,
            )

    def show(self, rid):
        row = self.f.get(rid)
        if "candidate" in row:
            row["diff"] = "".join(
                difflib.unified_diff(
                    row["active_skill"].splitlines(True),
                    row["candidate"].splitlines(True),
                    fromfile="active/SKILL.md",
                    tofile="proposed/SKILL.md",
                )
            )
        return row

    def promote(self, pid, rollback=False, wait=True):
        with self.f.lock(wait=wait):
            p = self.f.get(pid, "proposal")
            if not p.get("score", {}).get("eligible") or not p.get("candidate"):
                raise WorkflowError(
                    "This proposal failed the improvement gate. Review the eval results."
                )
            if compare(p["baseline"], p["replay"]) != p["score"]:
                raise WorkflowError(
                    "The score disagrees with the stored replays. Run improve again."
                )
            if (
                digest(p["candidate"]) != p["candidate_hash"]
                or digest(p["active_skill"]) != p["snapshot"]["skill"]
            ):
                raise WorkflowError(
                    "The benchmarked skill text changed. Run improve again."
                )
            if rollback:
                if p["status"] not in ("approved", "rolling back"):
                    raise WorkflowError(
                        "Only a previously approved active revision can be rolled back."
                    )
                old, new, pending, done = (
                    p["candidate"],
                    p["active_skill"],
                    "rolling back",
                    "rolled back",
                )
            else:
                if p["status"] not in ("awaiting approval", "approving"):
                    raise WorkflowError(
                        "This proposal is no longer waiting for approval."
                    )
                if self.model.label != p["model"]:
                    raise WorkflowError(
                        "The configured model or reasoning setting changed. Run improve again."
                    )
                check = self.f.checkpoint()
                if any(check[k] != p["snapshot"][k] for k in ("cases", "config")):
                    raise WorkflowError(
                        "Cases or workflow configuration changed. Run improve again."
                    )
                old, new, pending, done = (
                    p["active_skill"],
                    p["candidate"],
                    "approving",
                    "approved",
                )
            active = read(self.f.skill)
            if active != old and not (p["status"] == pending and active == new):
                raise WorkflowError(
                    "The active skill changed since this replay. Refusing to overwrite it."
                )
            path = self.f.runs / (p["id"] + ".json")
            write(path, {**p, "status": pending})
            write(self.f.skill, new)
            write(path, {**p, "status": done, "decision_date": now()})
            return {"status": done, "proposal": pid, "skill": str(self.f.skill)}

    def status(self):
        read(self.f.config)
        rows = []
        for p in sorted(
            self.f.runs.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True
        ):
            r = data(p)
            rows.append(
                {
                    "id": r["id"],
                    "kind": r["kind"],
                    "status": r.get(
                        "status",
                        (
                            "passed"
                            if r.get("verification", {}).get("pass", True)
                            else "verification failed"
                        ),
                    ),
                }
            )
        return {
            "workflow": self.f.name,
            "skill": str(self.f.skill),
            "cases": len(self.f.cases()),
            "corrections": len(list(self.f.memory.glob("*.md"))),
            "recent": rows[:10],
            "pending": [r["id"] for r in rows if r["status"] == "awaiting approval"],
            "source": (
                data(self.f.state / "source.json")
                if (self.f.state / "source.json").exists()
                else None
            ),
            "watcher": (
                data(self.f.state / "watcher.json")
                if (self.f.state / "watcher.json").exists()
                else None
            ),
            "last_cycle": (
                data(self.f.state / "cycle.json")
                if (self.f.state / "cycle.json").exists()
                else None
            ),
        }
