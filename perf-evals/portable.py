"""Resolve portable fixture URLs and PR-relative Git bounds from trusted expectations."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from threading import Thread


class StaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_head(self):
        path = Path(self.translate_path(self.path))
        if (
            not path.resolve().is_relative_to(Path(self.directory).resolve())
            or not path.is_file()
        ):
            self.send_error(404)
            return
        return super().send_head()


def bind(task, manifest, stack):
    candidates = Path(os.environ.get("PERF_CANDIDATE_ROOT", manifest.parent)).resolve()
    hosts = {}
    for name, folder in task.get("sites", {}).items():
        root = candidates if name == "candidate" else manifest.parent
        directory = (root / folder).resolve()
        if not directory.is_relative_to(root) or not directory.is_dir():
            raise ValueError(f"Invalid static site directory for {name}")
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(StaticHandler, directory=str(directory))
        )
        stack.callback(server.server_close)
        Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        ).start()
        stack.callback(server.shutdown)
        hosts[name] = f"http://127.0.0.1:{server.server_port}/"

    def resolve(x):
        if isinstance(x, dict):
            return {k: resolve(v) for k, v in x.items()}
        if isinstance(x, list):
            return [resolve(v) for v in x]
        if isinstance(x, str) and x.startswith("site://"):
            host, slash, path = x[7:].partition("/")
            return hosts[host] + path
        return x

    task = resolve(task)
    for case in task["checks"].get("scope", []):
        if case.get("repo") == "@candidate":
            case["repo"] = str(candidates)
        if case.get("base") == "@base":
            case["base"] = os.environ.get("PERF_BASE_SHA", "HEAD")
        if case.get("head") == "@head":
            case["head"] = os.environ.get("PERF_HEAD_SHA", "WORKTREE")
    return task
