"""Structured, noninteractive reviews using the signed-in Codex CLI."""

from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import tempfile


def obj(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def array(item):
    return {"type": "array", "items": item}


def review(prompt, schema, *, model=None, images=(), timeout=240, effort="low", require_reported_model=False):
    # Only the separately configured hosted visual judge may use a paid API key.
    env = {k: v for k, v in os.environ.items() if k not in {"OPENAI_API_KEY", "CODEX_API_KEY", "GH_TOKEN", "GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN"}}
    exe = shutil.which("codex")
    if not exe:
        raise RuntimeError("Install and sign in to the Codex CLI to run a model review.")
    login = subprocess.run([exe, "login", "status"], env=env, text=True, capture_output=True, timeout=20)
    if login.returncode or "using ChatGPT" not in login.stdout + login.stderr:
        raise RuntimeError("Not logged in with a ChatGPT plan. Sign in with codex login.")
    with tempfile.TemporaryDirectory(prefix="perf-eval-model-") as root:
        here = Path(root)
        schema_path = here / "schema.json"
        answer = here / "answer.json"
        schema_path.write_text(json.dumps(schema))
        args = [
            exe,
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--disable",
            "shell_tool",
            "--disable",
            "unified_exec",
            "-c",
            'web_search="disabled"',
            "-c",
            "project_doc_max_bytes=0",
            "-c",
            "model_reasoning_effort=" + json.dumps(effort),
            "--color",
            "never",
            "--output-schema",
            str(schema_path),
            "-o",
            str(answer),
        ]
        if model:
            args.extend(["--model", model])
        for path in images:
            args.extend(["--image", str(Path(path).resolve())])
        args.append("-")
        proc = subprocess.run(
            args, input=prompt, text=True, cwd=here, capture_output=True, timeout=timeout, env=env
        )
        if proc.returncode or not answer.is_file() or not answer.stat().st_size:
            # stderr can echo transcript input. Only surface the actual transport/auth diagnostics.
            lines = [
                s.strip()
                for s in proc.stderr.splitlines()
                if any(
                    word in s.lower()
                    for word in (
                        "error:",
                        "not logged",
                        "timed out",
                        "unauthorized",
                        "rate limit",
                        "usage limit",
                    )
                )
            ]
            raise RuntimeError(
                "Codex review failed: "
                + (lines[-1][:350] if lines else f"exit {proc.returncode}, no structured answer")
            )
        try:
            result = json.loads(answer.read_text())
            matched = re.search(r"(?m)^model:\s*([^\s]+)", proc.stderr)
            if require_reported_model and not matched:
                raise RuntimeError("The CLI did not report its model.")
            actual = matched[1] if matched else model or "Codex CLI default (model ID unreported)"
            result["_review_model"] = actual
            return result
        except (UnicodeError, ValueError) as exc:
            raise RuntimeError("The judge returned invalid JSON.") from exc
