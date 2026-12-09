"""Turn a correction into calibrated checks and compare individual properties."""

from .agents import AUDIT
from .store import WorkflowError


def properties(rules):
    if not isinstance(rules, list) or not 1 <= len(rules) <= 6:
        raise WorkflowError(
            "A case needs one to six checkable properties. Give a concrete correction."
        )
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict):
            raise WorkflowError("Each check needs a kind and a value.")
        kind, value = rule.get("kind"), rule.get("value")
        if (
            kind not in {"contains", "excludes", "rubric"}
            or not isinstance(value, str)
            or not value.strip()
        ):
            raise WorkflowError(
                "A check is empty or unsupported. State the expected evidence or wording."
            )
        if len(value) > 1600 or (kind, value.casefold()) in seen:
            raise WorkflowError(
                "Use distinct, focused checks of at most 1,600 characters each."
            )
        seen.add((kind, value.casefold()))
    return rules


def grade(model, rules, evidence, output):
    result = []
    for rule in properties(rules):
        kind, value = rule["kind"], rule["value"]
        if kind == "rubric":
            score = model.ask(
                "regression judge",
                "Decide only whether the stated property is satisfied "
                "by this output on this evidence. State the observable basis for the verdict.",
                {"property": value, "input": evidence, "output": output},
                AUDIT,
            )
        else:
            found = value.casefold() in output.casefold()
            score = {
                "pass": found if kind == "contains" else not found,
                "reason": "Literal present" if found else "Literal absent",
            }
        result.append({**rule, **score})
    return result


def compare(before, after):
    wins, losses = [], []

    def indexed(batch):
        return {
            (r["case"], c["kind"], c["value"]): c["pass"]
            for r in batch
            for c in r["checks"]
        }

    old, new = indexed(before), indexed(after)
    if not old or old.keys() != new.keys():
        raise WorkflowError(
            "Both runs must check every property of the same frozen suite."
        )
    for item in old:
        if old[item] != new[item]:
            (wins if new[item] else losses).append(
                {"case": item[0], "property": item[2]}
            )
    return {
        "before": sum(old.values()),
        "after": sum(new.values()),
        "total": len(old),
        "improvements": wins,
        "regressions": losses,
        "eligible": bool(wins and not losses),
    }
