"""Write the three isolated test conversations and include their labeled task events in the local journal."""

import fcntl
import json
import os
from pathlib import Path
from github import ROOT


def evidence(folder):
    folder = Path(folder)
    lines = [
        "# Footer sandbox journeys",
        "",
        "Telegram messages below were driven through the production python-telegram-bot handler with a local HTTP transport. The spec generator, issue workers, Codex plan, GitHub branches, pull requests and CI were live. All merges targeted disposable QA branches.",
        "",
    ]
    records = []
    for case in sorted(folder.glob("run-*")):
        state = json.loads((case / "current.json").read_text())
        lines += [
            "## " + case.name.replace("run-", "Run "),
            "",
            "Target branch `" + state["base"] + "`.",
            "",
        ]
        for entry in (
            json.loads(row)
            for row in (case / "conversation.jsonl").read_text().splitlines()
        ):
            lines += [
                "**" + ("Test owner" if entry["direction"] == "in" else "Bot") + "**",
                "",
                "```text",
                entry["message"],
                "```",
                "",
            ]
        records.extend(
            {
                **json.loads(row),
                "transport": "simulated-telegram",
                "scenario": case.name,
            }
            for row in (case / "tasks.jsonl").read_text().splitlines()
        )
    (folder / "report.md").write_text("\n".join(lines))
    logs = ROOT / "logs"
    logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (logs / "tasks.jsonl").open("a+") as out:
        os.fchmod(out.fileno(), 0o600)
        fcntl.flock(out, fcntl.LOCK_EX)
        out.seek(0)
        existing = {
            (entry["at"], entry.get("id"), entry["event"])
            for row in out
            if row.strip()
            for entry in [json.loads(row)]
        }
        for entry in sorted(records, key=lambda e: e["at"]):
            if (entry["at"], entry["id"], entry["event"]) not in existing:
                print(json.dumps(entry, ensure_ascii=False), file=out)
    return folder / "report.md"
