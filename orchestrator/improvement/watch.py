"""Observe a read-only source and process durable inbox files once per content change."""

import fcntl
import json
import re
from contextlib import contextmanager
from pathlib import Path

from .store import WorkflowError, data, digest, key, now, read, write


def aggregate_report(text):
    """Only numeric GSC rows and the period header leave the recorded SEO report."""
    rows = []
    labels = r"(?:Clics Web|Impressions Web|CTR affiché|Position moyenne|Requête exacte « voxclone » : (?:clics|impressions|position moyenne))"
    values = r"[\d., %\u202f−-]+"
    for line in text.splitlines():
        if re.fullmatch(rf"\|\s*{labels}\s*\|{values}\|{values}\|\s*", line, re.I):
            rows.append(line)
    if not rows:
        raise WorkflowError(
            "No supported aggregate Search Console rows were found in this report."
        )
    months = r"(?:janvier|février|mars|avril|mai|juin|juillet|août|septembre|octobre|novembre|décembre)"
    period = rf"\d{{1,2}}(?:er)?\s+{months}\s*[–−-]\s*\d{{1,2}}(?:er)?\s+{months}"
    dates = re.search(
        rf"Période actuelle\s+\*\*({period})\*\*,\s*précédente\s+\*\*({period})\*\*",
        text,
        re.I,
    )
    header = (
        f"Actuelle : {dates[1]}. Précédente : {dates[2]}."
        if dates
        else "Bornes non extraites."
    )
    return (
        "Source : relevé SEO/GEO, agrégats Search Console. "
        + header
        + "\n| Mesure | Précédente | Actuelle |\n"
        + "\n".join(rows)
        + "\nLes observations par moteur GEO ne sont pas incluses dans cet extrait."
    )


def configure(w, directory, pattern, aggregate=False, future_only=False):
    root = Path(directory).expanduser().resolve(strict=True)
    if (
        not root.is_dir()
        or Path(pattern).is_absolute()
        or ".." in Path(pattern).parts
        or "**" in pattern
    ):
        raise WorkflowError(
            "Supply an existing source directory and a relative, non-recursive file glob."
        )
    if w.f.root == root or w.f.root in root.parents:
        raise WorkflowError(
            "Watch a source outside the workflow workspace to prevent a feedback loop."
        )
    spec = {
        "directory": str(root),
        "glob": pattern,
        "format": "seo-aggregates" if aggregate else "markdown",
    }
    if future_only:
        # Metadata only. Current files wait for an actual edit before processing.
        spec["existing"] = {
            str(p.relative_to(root)): p.stat().st_mtime_ns
            for p in root.glob(pattern)
            if p.is_file()
        }
    with w.f.lock():
        read(w.f.config)
        write(w.f.state / "source.json", spec)
    return {"status": "connected", "glob": pattern, "format": spec["format"]}


def enqueue(w, text, rid=None):
    if not text.strip() or len(text) > 48000:
        raise WorkflowError("Send 1–48,000 characters of evidence.")
    if rid:
        key(rid)
    row = (
        {"type": "feedback", "run": rid, "message": text}
        if rid
        else {"type": "task", "input": text}
    )
    event = "event-" + digest(row)[:16]
    read(w.f.config)
    write(w.f.inbox / (event + ".json"), row)
    return {"queued": event}


@contextmanager
def cycle_lock(w):
    w.f.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (w.f.state / "cycle.lock").open("a") as fp:
        try:
            fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def inputs(w, conf):
    for p in sorted(w.f.inbox.glob("*.json")):
        yield p, "inbox", p.name
    if conf:
        root = Path(conf["directory"])
        if not root.is_dir():
            raise WorkflowError(
                "The workflow source directory is offline. Reconnect it or update the source."
            )
        # pathlib.glob can silently skip a protected macOS directory.
        next(root.iterdir(), None)
        for p in sorted(root.glob(conf["glob"])):
            if (
                not p.is_file()
                or p.is_symlink()
                or root.resolve() not in p.resolve().parents
            ):
                continue
            label = str(p.relative_to(root))
            if conf.get("existing", {}).get(label) != p.stat().st_mtime_ns:
                yield p, "source", label


def connection(w):
    path = w.f.state / "source.json"
    return data(path) if path.exists() else None


def notice(w, token, row):
    path = w.f.state / "notifications" / (token + ".json")
    if not path.exists():
        write(path, {**row, "delivered": False})


def cycle(w, retry=False):
    with cycle_lock(w) as acquired:
        if not acquired:
            return {"status": "busy", "events": []}
        read(w.f.config)
        conf = connection(w)
        statepath = w.f.state / "cycle.json"
        state = data(statepath) if statepath.exists() else {"events": {}}
        output = []
        for p, origin, label in inputs(w, conf):
            token = digest([origin, label, p.stat().st_mtime_ns, p.stat().st_size])
            prior = state["events"].get(token, {})
            if prior.get("status") == "done" or (
                prior.get("attempts", 0) >= 3 and not retry
            ):
                continue
            try:
                raw = read(p, limit=512_000)
                if origin == "inbox":
                    event = json.loads(raw)
                else:
                    evidence = (
                        aggregate_report(raw)
                        if conf.get("format") == "seo-aggregates"
                        else raw
                    )
                    event = {"type": "task", "input": evidence}
                # Identical file contents reuse a run even when a file is touched or a cycle restarts.
                eid = digest([origin, label, event])[:16]
                if event["type"] == "feedback":
                    result = w.feedback(event["run"], event["message"])
                    rid = result.get("case") or result["run"]
                elif event["type"] == "task":
                    result = w.run(event["input"], origin + "/" + label, "run-" + eid)
                    rid = result["id"]
                    if not result["verification"]["pass"]:
                        w.feedback(
                            rid,
                            result["verification"]["reason"],
                            source="independent verifier",
                        )
                else:
                    raise WorkflowError("Inbox type must be task or feedback.")
                row = {"status": "done", "result": rid}
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                row = {
                    "status": "failed",
                    "error": str(exc),
                    "attempts": prior.get("attempts", 0) + 1,
                }
            receipt = eid if row["status"] == "done" else token
            notice(w, receipt + "-" + row["status"], row)
            state["events"][token] = {**row, "date": now()}
            write(statepath, state)
            output.append(row)
            if len(output) >= 3:
                break
        if w.f.cases():
            mark = digest(w.f.checkpoint())
            previous = state.get("benchmark", {})
            if previous.get("mark") != mark or (
                previous.get("status") == "failed"
                and (retry or previous["attempts"] < 3)
            ):
                # Adopt a completed comparison if the process stopped between its write and our checkpoint.
                snapshot = w.f.checkpoint()
                proposals = sorted(
                    w.f.runs.glob("proposal-*.json"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                done = next(
                    (
                        row
                        for row in map(data, proposals)
                        if row.get("snapshot") == snapshot
                    ),
                    None,
                )
                try:
                    result = done or w.evaluate(improve=True)
                    state["benchmark"] = {
                        "mark": mark,
                        "status": result["status"],
                        "result": result["id"],
                    }
                except (OSError, ValueError, RuntimeError) as exc:
                    attempts = (
                        previous.get("attempts", 0)
                        if previous.get("mark") == mark
                        else 0
                    )
                    state["benchmark"] = {
                        "mark": mark,
                        "status": "failed",
                        "error": str(exc),
                        "attempts": attempts + 1,
                    }
                notice(
                    w,
                    mark + "-" + state["benchmark"]["status"].replace(" ", "-"),
                    state["benchmark"],
                )
                write(statepath, state)
                output.append(state["benchmark"])
        return {"status": "processed" if output else "idle", "events": output}
