"""Private, append-only corrections shared by sandbox tasks and repo builds."""

import fcntl
import hashlib
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def record(memory, key, source, body):
    marker = f"<!-- {key} -->"
    path = memory / "corrections.md"
    with path.open("a+", encoding="utf-8") as out:
        fcntl.flock(out, fcntl.LOCK_EX)
        out.seek(0)
        existing = out.read()
        if marker in existing:
            return
        if not existing:
            out.write("# Corrections\n")
        day = datetime.now(ZoneInfo("Europe/Paris")).date()
        out.write(f"\n{marker}\n- {day} · {source} · {' '.join(body.split())}\n")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def relevant(memory: Path, query, limit=5):
    def tokens(text):
        return set(re.findall(r"[a-z0-9_]{2,}", text.casefold())) - {
            "the",
            "and",
            "for",
            "from",
            "with",
            "that",
            "https",
            "github",
            "com",
            "when",
        }

    terms = tokens(query)
    matches = []
    for path in sorted(memory.glob("*.md")):
        if path.is_symlink():
            continue
        for line in path.read_text().splitlines():
            if line.startswith(("- ", "* ")):
                score = len(terms & tokens(line))
                if score:
                    matches.append((score, len(matches), line[:1800]))
    return [line for _, _, line in sorted(matches, reverse=True)[:limit]]
