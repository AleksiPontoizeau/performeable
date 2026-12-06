"""Build a reviewable spec locally without publishing the global rules or memory."""

import json
import os
import re
import sys
from pathlib import Path
from github import ROOT, SITE

sys.path.insert(0, str(ROOT / "perf-evals"))
from model_review import array, obj, review

STR = {"type": "string"}
ASSERTION = obj(
    {
        "selector": STR,
        "contains": STR,
        "match": {"type": "string", "enum": ["contains", "exact"]},
    }
)
SCHEMA = obj(
    {
        "goal": STR,
        "files": array({"type": "string", "enum": list(SITE)}),
        "checks": array(STR),
        "assertions": array(ASSERTION),
    }
)
PRIVATE = re.compile(
    r"(?:\b(?:sk[-_]|gh[pousr]_|github_pat_|xox[bp]-|AIza)[\w-]{12,}|\b\d{5,}:[\w-]{16,}|-----BEGIN [^-]+PRIVATE KEY|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b(?:bearer|basic)\s+[\w+/=.-]{10,}|\b(?:api[_ -]?key|password|secret|access[_ -]?token)\s*[:=]\s*\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?:/Users/|/home/)\S+|https?://[^\s]+|\b(?:customer|client)\s+(?:name|email|address|record|id)\s*[:=])",
    re.I,
)


def public_text(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 2500
        or PRIVATE.search(value)
    ):
        raise ValueError(
            "Use a short sandbox task without credentials, contact details or customer data."
        )
    return value.strip()


def validate(spec):
    public_text(spec["goal"])
    if not spec["files"] or not set(spec["files"]) <= set(SITE) or not spec["checks"]:
        raise ValueError("Spec needs sandbox files and acceptance checks.")
    for check in spec["checks"]:
        public_text(check)
    for rule in spec["assertions"]:
        if not re.fullmatch(r"[\w.\-# >:()\[\]=\"']{1,100}", rule["selector"]):
            raise ValueError("Invalid browser assertion")
        if rule.get("match", "contains") not in ("contains", "exact"):
            raise ValueError("Invalid assertion match mode")
        public_text(rule["contains"])
    if len(render(spec)) > 3400:
        raise ValueError("Make the task smaller.")
    return {k: spec[k] for k in SCHEMA["required"]}


def render(spec):
    return "\n".join(
        [
            spec["goal"],
            "",
            "Files",
            *spec["files"],
            "",
            "Acceptance checks",
            *["• " + c for c in spec["checks"]],
            *[
                f"• {r['selector']} {'equals' if r.get('match') == 'exact' else 'contains'} {r['contains']}"
                for r in spec["assertions"]
            ],
        ]
    )


def rewrite(message, previous=None, memory_dir=None):
    public_text(message)
    global_rules = Path(
        os.environ.get("PERF_GLOBAL_RULES", Path.home() / ".codex/AGENTS.md")
    )
    memory = memory_dir or ROOT / "memory"
    trusted = [global_rules.read_text(), (ROOT / "AGENTS.md").read_text()]
    trusted.extend(
        p.read_text() for p in sorted(memory.glob("*.md")) if not p.is_symlink()
    )
    prompt = (
        "Write a concise, concrete task spec for the private static landing-page sandbox. "
        "Use the supplied instructions and corrections as context only. Omit customer information, secrets, "
        "URLs, quotes from memory and source paths outside the allowed site files. "
        "Resolve 'my name' from the project brief (First user). Preserve the requested action. "
        "The native page already has h1 and details/summary. Choose the smallest set of existing files. "
        "Return observable acceptance checks. For a footer with a requested name, include a footer selector "
        "and the exact name in assertions. For exact text requests use match=exact and preserve quoted punctuation verbatim. For a correction keep the original goal and update the desired outcome. "
        "Do not add extra content, brand choices or requirements.\n"
        + json.dumps(
            {"instructions": trusted, "request": message, "previous": previous},
            ensure_ascii=False,
        )
    )
    return validate(review(prompt, SCHEMA, model="gpt-6.2-sol"))
