"""Read Codex rollouts by event time, reconstruct user conversations and deduplicate transport copies."""

from __future__ import annotations
from collections import Counter, defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import base64
import hashlib
import io
import json
import re
import orjson
import zstandard

UTC = timezone.utc
import os
from functools import lru_cache


@lru_cache(maxsize=1)
def withdrawals():
    folder = Path(os.environ.get("PERF_AUDIT_DIR", Path.home() / "Library/Application Support/Performeable/audit"))
    path = folder / "withdrawals.json"
    return json.loads(path.read_text()) if path.is_file() else []
SYSTEM_PREFIXES = (
    "<environment_context",
    "<external_",
    "<skill>",
    "<skill ",
    "<turn_aborted",
    "# AGENTS.md instructions",
    "<subagent_",
    "<permissions",
    "<app-context",
    "<user_shell_command>",
    "<codex_apps_client_time_context",
    "<command_sessions",
)
FORGET = re.compile(
    r"^(?:please\s+)?(?:forget (?:my|the) (?:last|previous) message|oublie (?:mon|le) (?:dernier message|message précédent))[.!\s]*$",
    re.I,
)


@contextmanager
def opened(p):
    with p.open("rb") as raw:
        if p.suffix == ".zst":
            with io.BufferedReader(
                zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True),
                buffer_size=256 * 1024,
            ) as fh:
                yield fh
        else:
            yield raw


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def time_key(dt):
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def envelope_time(line):
    m = re.match(rb'\s*\{\s*"timestamp"\s*:\s*"([^"]+)"', line[:110])
    if not m:
        return None
    t = m[1].decode()
    if t.endswith("Z") and len(t) >= 20:
        a, _, b = t[:-1].partition(".")
        return a + "." + b.ljust(6, "0")[:6] + "Z"
    return time_key(datetime.fromisoformat(t))


def clean(raw):
    t = raw.strip()
    if t.startswith(("<heartbeat>", *SYSTEM_PREFIXES)):
        return []
    if t.startswith("<send_user_message_question_reply>"):
        a = orjson.loads(t.partition(">")[2].rpartition("</")[0])
        return [s["answer"] for s in a if s.get("answer")]
    if re.search(r"^## My request:\s*$", t, re.M):
        t = t.rsplit("## My request:", 1)[-1].strip()
    elif t.startswith("<in-app-browser-context"):
        t = t.partition("</in-app-browser-context>")[2].strip()
    annotations = re.search(r"<response-annotations>(.*?)</response-annotations>", raw, re.S)
    notes = []
    if annotations:
        notes = [r["comment"] for r in orjson.loads(annotations[1]) if r.get("comment")]
    return notes + ([t] if t else [])


def textparts(content):
    return [
        c["text"]
        for c in content
        if isinstance(c, dict)
        and c.get("type") in ("input_text", "text", "output_text")
        and c.get("text")
    ]


def spoken(raw):
    d = raw.partition("<transcript_delta>")[2].partition("</transcript_delta>")[0]
    return [
        (r, v.strip())
        for r, v in re.findall(
            r"(?m)^(user|assistant):[ \t]*(.*?)(?=^(?:user|assistant):|\Z)", d, re.S | re.M
        )
    ]


def image_url(value):
    if isinstance(value, str):
        return value if value.startswith("data:image/") else ""
    if isinstance(value, dict):
        return image_url(value.get("image_url") or value.get("url") or value.get("data") or "")
    return ""


def sync_value(x):
    if isinstance(x, str):
        try:
            return sync_value(orjson.loads(x))
        except orjson.JSONDecodeError:
            return None
    if isinstance(x, list):
        for v in x:
            res = sync_value(v.get("text", v) if isinstance(v, dict) else v)
            if res:
                return res
    if isinstance(x, dict) and isinstance(x.get("answers"), dict):
        return x["answers"]
    return None


def read_file(root, p, start, end):
    events = []
    older = deque(maxlen=32)
    pending_calls = {}
    turn = None
    media_line = None
    media_hashes = []
    rel = p.relative_to(root).as_posix()
    metadata = {}
    relevant = False
    after_user = False
    with opened(p) as fh:
        for line_num, line in enumerate(fh, 1):
            if not line.strip():
                continue
            t = envelope_time(line)
            if not t:
                z = orjson.loads(line)
                t = time_key(datetime.fromisoformat(z["timestamp"]))
            head = line[:720]
            if line_num == 1 or b'"type":"session_meta"' in head[:100]:
                z = orjson.loads(line)
                if z["type"] == "session_meta":
                    metadata = z["payload"]
                    origin = metadata.get("thread_source")
                    if (
                        origin not in ("user", "voice_chat", None)
                        or "subagent" in str(metadata.get("source", "")).lower()
                    ):
                        return []
                    continue
            sid = metadata.get("id") or metadata.get("session_id") or p.name
            if any(r["chat"] == sid and r["start"] <= t < r["end"] for r in withdrawals()):
                continue
            after = t > end
            if t >= start and not after:
                relevant = True
            if not relevant and after:
                break
            if after and after_user:
                break
            # Fast path for the compact JSONL representation used by the desktop logger.
            compact = head.startswith(b'{"timestamp":"') and b'","type":"' in head[:105]
            if compact and not any(
                k in head[:240]
                for k in (
                    b'"type":"session_meta"',
                    b'"type":"task_started"',
                    b'"type":"item_completed"',
                    b'"type":"user_message"',
                    b'"type":"message"',
                    b'"type":"function_call"',
                    b'"type":"function_call_output"',
                    b'"type":"custom_tool_call"',
                    b'"type":"custom_tool_call_output"',
                )
            ):
                continue
            if (
                compact
                and b'"type":"item_completed"' in head[:180]
                and b'"type":"UserMessage"' not in head
            ):
                continue
            if (
                compact
                and (
                    b'"type":"function_call"' in head[:160]
                    or b'"type":"custom_tool_call"' in head[:160]
                )
                and b"request_user_input" not in head
            ):
                continue
            if (
                compact
                and (
                    b'"type":"function_call_output"' in head[:170]
                    or b'"type":"custom_tool_call_output"' in head[:170]
                )
                and not pending_calls
            ):
                continue
            z = orjson.loads(line)
            q = z.get("payload", {})
            kind = q.get("type", "")
            role = q.get("role")
            event = {
                "chat": sid,
                "ts": t,
                "path": rel,
                "line": line_num,
                "cwd": metadata.get("cwd", ""),
                "git": (metadata.get("git") or {}).get("repository_url"),
                "turn": q.get("turn_id") or turn,
            }
            if kind == "task_started":
                turn = q.get("turn_id")
                continue
            if z["type"] == "response_item" and kind in ("function_call", "custom_tool_call"):
                if q.get("name", "").split(".")[-1] == "request_user_input":
                    args = q.get("arguments") or q.get("input") or "{}"
                    if isinstance(args, str):
                        args = orjson.loads(args)
                    pending_calls[q["call_id"]] = {
                        x["id"]: x.get("question", "") for x in args.get("questions", [])
                    }
                continue
            if z["type"] == "response_item" and kind in (
                "function_call_output",
                "custom_tool_call_output",
            ):
                ques = pending_calls.pop(q.get("call_id"), None)
                if ques is None:
                    continue
                ans = sync_value(q.get("output"))
                if ans is None:
                    # An interrupted or timed-out question can return no submitted answer.
                    if "answers" in str(q.get("output", "")):
                        raise ValueError(f"{rel}:{line_num} unrecognized panel response")
                    continue
                seg = [str(a) for k, v in ans.items() for a in v.get("answers", []) if a]
                if not seg:
                    continue
                event.update(
                    kind="user",
                    fmt="panel_sync",
                    id="panel-" + q["call_id"],
                    segments=seg,
                    question=" ".join(ques.values()),
                    media=[],
                    input_kind="question_panel_answer",
                )
            elif z["type"] == "response_item" and kind == "message" and role == "assistant":
                parts = textparts(q.get("content", []))
                if not parts:
                    continue
                a = "\n".join(parts).split("<oai-mem-citation>", 1)[0].strip()
                if not a or a.startswith(("::browser-complete", "<heartbeat>", "<subagent_")):
                    continue
                event.update(
                    kind="assistant",
                    text=a[:2200] + (" … " + a[-900:] if len(a) > 3100 else a[2200:]),
                )
            else:
                canonical = (
                    z["type"] == "event_msg"
                    and kind == "item_completed"
                    and q.get("item", {}).get("type") == "UserMessage"
                )
                legacy = z["type"] == "event_msg" and kind == "user_message"
                response = z["type"] == "response_item" and kind == "message" and role == "user"
                if not (canonical or legacy or response):
                    continue
                item = q["item"] if canonical else q
                content = item.get("content", [])
                raw = "\n".join(textparts(content)) if not legacy else q.get("message", "")
                if raw.strip().startswith("<heartbeat>"):
                    event.update(kind="boundary")
                else:
                    if raw.lstrip().startswith(SYSTEM_PREFIXES):
                        continue
                    descriptors = []
                    for c in content:
                        if c.get("type") in ("local_image", "image", "input_image"):
                            descriptors.append(
                                c.get("path") or ("embedded" if c.get("image_url") else "image")
                            )
                    if legacy:
                        descriptors = list(q.get("local_images") or []) or [
                            "embedded" for _ in q.get("images", [])
                        ]
                        enclosures = [image_url(c) for c in q.get("images", []) if image_url(c)]
                        if enclosures:
                            media_line = line_num
                            media_hashes = [digest(x) for x in enclosures]
                    if canonical or response:
                        enclosures = [url for c in content if (url := image_url(c))]
                        if enclosures or (response and descriptors):
                            media_line = line_num
                            media_hashes = [digest(url) for url in enclosures]
                    fmt = "item" if canonical else "legacy" if legacy else "response"
                    key = item.get("id") if canonical else None
                    event.update(
                        kind="user",
                        fmt=fmt,
                        id=key or fmt + "-" + t + "-" + digest(raw)[:14],
                        client=item.get("client_id"),
                        media=descriptors,
                        media_hashes=list(media_hashes) if descriptors else [],
                        embedded_line=(line_num if response and descriptors else media_line)
                        if descriptors
                        else None,
                    )
                    if canonical or legacy:
                        media_line = None
                        media_hashes = []
                    if raw.strip().startswith("<realtime_delegation>"):
                        event["speech"] = spoken(raw)
                        event["tail"] = "<source>transcript_tail_flush</source>" in raw
                        msg = raw.partition("<input>")[2].partition("</input>")[0].strip()
                        event.update(segments=[msg] if msg else [], input_kind="spoken_transcript")
                    else:
                        seg = clean(raw)
                        if not seg and not descriptors:
                            continue
                        panel = raw.strip().startswith("<send_user_message_question_reply>")
                        event.update(
                            segments=seg,
                            input_kind="question_panel_answer"
                            if panel
                            else "screenshot"
                            if not seg
                            else "chat_message",
                        )
                        if panel:
                            event["question"] = " ".join(
                                x["question"]
                                for x in orjson.loads(
                                    raw.strip().partition(">")[2].rpartition("</")[0]
                                )
                            )
            if after and event["kind"] == "user":
                # Include one subsequent real user turn only to bound the last turn's context.
                if event.get("fmt") != "response":
                    after_user = True
            if t < start:
                older.append(event)
            else:
                events.append(event)
    return list(older) + events if relevant else (list(older) if older else [])


def signature(e):
    data = [
        e.get("segments", []),
        e.get("media", []),
        e.get("media_hashes", []),
        e.get("utterance", 0),
    ]
    return digest(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def event_id(e):
    return (
        e["chat"] + "/" + e["id"] + ("/speech-" + str(e["utterance"]) if e.get("utterance") else "")
    )


def normalized(e):
    body = " ".join(e.get("segments", []))
    body = re.sub(r"<image\b[^>]*>\s*</image>|\[Image #\d+\]", "", body, flags=re.I)
    return " ".join(body.split())


def reconstruct(events, start, end):
    from bisect import bisect_left

    events.sort(key=lambda e: (e["ts"], e["path"], e["line"]))
    authoritative = [e for e in events if e["kind"] == "user" and e["fmt"] in ("item", "legacy")]
    canonical_turns = {(e["path"], e["turn"]) for e in authoritative if e.get("turn")}
    item_turns = set()
    auth_times = defaultdict(list)
    item_times = defaultdict(list)
    for e in authoritative:
        text = normalized(e)
        auth_times[text].append(e["ts"])
        if e["fmt"] == "item":
            identity = (text, len(e.get("media", [])))
            item_times[identity].append(e["ts"])
            if e.get("turn"):
                item_turns.add((e["path"], e["turn"], identity))
    times = [e["ts"] for e in authoritative]
    previous = None
    clean_events = []
    seen = set()
    client_ids = set()
    voice = []
    sync_seen = set()
    for e in events:
        if e["kind"] != "user":
            clean_events.append(e)
            continue
        fmt = e["fmt"]
        nt = normalized(e)
        if fmt == "response" and (e.get("turn") and (e["path"], e["turn"]) in canonical_turns):
            continue
        if fmt == "response" and nt in auth_times and nt:
            dt = datetime.fromisoformat(e["ts"])
            text_times = auth_times[nt]
            idx = bisect_left(text_times, e["ts"])
            if any(
                abs((dt - datetime.fromisoformat(ts)).total_seconds()) < 120
                for ts in text_times[max(0, idx - 1) : idx + 1]
            ):
                continue
        if (
            fmt == "response"
            and e.get("media")
            and len(nt) > 800
            and "<image " in " ".join(e["segments"])
        ):
            # The desktop can emit a model-facing image prompt while the composer is still
            # being edited. Preserve independently completed submissions, even if identical.
            k = bisect_left(times, e["ts"])
            match = False
            for other in authoritative[k:]:
                if (
                    datetime.fromisoformat(other["ts"]) - datetime.fromisoformat(e["ts"])
                ).total_seconds() > 30:
                    break
                if len(e["media"]) != len(other.get("media", [])):
                    continue
                other_text = normalized(other)
                prefix = max(0, min(len(nt), len(other_text)) - 32)
                if abs(len(nt) - len(other_text)) <= 64 and nt[:prefix] == other_text[:prefix]:
                    match = True
                    break
            if match:
                continue
        if fmt == "legacy":
            identity = (nt, len(e.get("media", [])))
            if (e["path"], e.get("turn"), identity) in item_turns:
                continue
            dt = datetime.fromisoformat(e["ts"])
            if any(
                abs((dt - datetime.fromisoformat(t)).total_seconds()) <= 2
                for t in item_times.get(identity, ())
            ):
                continue
        if e["id"] in seen or (e.get("client") and e["client"] in client_ids):
            continue
        seen.add(e["id"])
        if e.get("client"):
            client_ids.add(e["client"])
        if fmt == "panel_sync":
            # Replayed tool calls can carry the same call ID into another segment.
            marker = (e.get("turn"), e["question"], nt)
            if marker in sync_seen:
                continue
            sync_seen.add(marker)
        if FORGET.fullmatch(nt):
            if (
                any(r["chat"] == e["chat"] and r["end"] <= e["ts"] < r["forget_end"] for r in withdrawals())
            ):
                continue
            if previous is not None:
                del clean_events[previous:]
                previous = next(
                    (
                        k
                        for k in range(len(clean_events) - 1, -1, -1)
                        if clean_events[k]["kind"] == "user"
                    ),
                    None,
                )
            continue
        if e.get("tail"):
            user_n = 0
            delivered = Counter(voice[-12:])
            for role, s in e.get("speech", []):
                if role == "assistant":
                    clean_events.append({**e, "kind": "assistant", "text": s})
                    continue
                user_n += 1
                if delivered[s]:
                    delivered[s] -= 1
                    continue
                u = {**e, "segments": [s], "utterance": user_n}
                previous = len(clean_events)
                clean_events.append(u)
            voice = []
        else:
            if e.get("input_kind") == "spoken_transcript":
                voice.extend(e["segments"])
            else:
                voice = []
            previous = len(clean_events)
            clean_events.append(e)
    results = []
    for i, e in enumerate(clean_events):
        if e["kind"] != "user" or not start <= e["ts"] <= end:
            continue
        prev_user = None
        left = []
        right = []
        for j in range(i - 1, -1, -1):
            x = clean_events[j]
            if x["kind"] == "boundary":
                break
            if x["kind"] == "user":
                prev_user = x
                break
            if len(left) < 3:
                left.append(x["text"])
        for j in range(i + 1, len(clean_events)):
            x = clean_events[j]
            if x["kind"] != "assistant":
                break
            if len(right) < 2:
                right.append(x["text"])
        e["context"] = {
            "previous_user": (prev_user or {}).get("segments", []),
            "preceding_agent": list(reversed(left)),
            "following_agent": right,
            "question": e.get("question", ""),
        }
        results.append(e)
    return results


def collect(root, start, end, *, sessions_after=None, excluded_sessions=None):
    from concurrent.futures import ThreadPoolExecutor

    if not root.is_dir():
        raise ValueError(f"session directory missing: {root}")
    paths = sorted(
        p
        for p in root.rglob("*.jsonl*")
        if p.is_file() and (p.name.endswith(".jsonl") or p.name.endswith(".jsonl.zst"))
    )
    if not paths:
        raise ValueError(f"no JSONL transcripts under {root}")
    scanned = len(paths)
    if sessions_after is not None:
        # A resumed chat has a fresh rollout header with the same logical session ID.
        # Classify the whole chat by its earliest header, including out-of-window files.
        starts = {}
        segments = {}
        for path in paths:
            with opened(path) as fh:
                first = next((line for line in fh if line.strip()), None)
            if first is None:
                continue
            row = orjson.loads(first)
            meta = row.get("payload", {})
            sid = meta.get("id") or meta.get("session_id")
            if row.get("type") != "session_meta" or not sid:
                raise ValueError(f"cannot determine session start for {path.name}")
            stamp = datetime.fromisoformat(meta.get("timestamp") or row["timestamp"])
            if stamp.tzinfo is None:
                raise ValueError("session starts require an offset")
            key = time_key(stamp)
            starts[sid] = min(key, starts.get(sid, key))
            segments[path] = sid
        if excluded_sessions is not None:
            excluded_sessions.update(s for s, t in starts.items() if t <= sessions_after)
        paths = [p for p, sid in segments.items() if sessions_after < starts[sid] <= end]
    conversations = defaultdict(list)

    def read(p):
        try:
            return read_file(root, p, start, end)
        except Exception as exc:
            raise ValueError(f"cannot fully read {p.relative_to(root)}: {exc}") from exc

    with ThreadPoolExecutor(max_workers=4) as pool:
        for events in pool.map(read, paths):
            if events:
                conversations[events[0]["chat"]].extend(events)
    results = []
    for ev in conversations.values():
        results.extend(reconstruct(ev, start, end))
    results.sort(key=lambda x: (x["ts"], x["chat"], x["line"], x.get("utterance", 0)))
    return results, scanned


def images_for(e, root, directory):
    if not e.get("media"):
        return []
    images = []
    n = e.get("embedded_line")
    if n:
        with opened(root / e["path"]) as fh:
            for i, b in enumerate(fh, 1):
                if i != n:
                    continue
                payload = orjson.loads(b)["payload"]
                item = payload.get("item") or payload
                for c in [*item.get("content", []), *payload.get("images", [])]:
                    url = image_url(c)
                    if not isinstance(url, str) or not url.startswith("data:image/"):
                        continue
                    hdr, body = url.split(",", 1)
                    ext = hdr.split("/")[1].split(";")[0]
                    if ext not in ("png", "jpeg", "jpg", "webp", "gif"):
                        continue
                    dest = directory / f"{len(images)}.{ext}"
                    dest.write_bytes(base64.b64decode(body, validate=True))
                    images.append(dest)
                break
    if not images:
        # Restrict fallback attachment paths to conventional local image files.
        for value in e["media"]:
            if not isinstance(value, str):
                continue
            path = Path(value).expanduser()
            if (
                path.is_absolute()
                and path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif")
                and path.is_file()
            ):
                images.append(path)
    return images
