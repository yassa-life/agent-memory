"""Serve the live brain to this computer only."""

from __future__ import annotations

import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import memory_manager as memory
from brain import read_activity, recall, render_page, view_payload

MAX_BODY = 20_000
MAX_TEXT = 4_000


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # on Windows this would let two servers share one port
    daemon_threads = True


def make_handler(root: Path, port: int) -> type[BaseHTTPRequestHandler]:
    directory = memory.memory_dir(root)
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status: int, body: object, kind: str = "application/json") -> None:
            content = body.encode("utf-8") if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(content)

        def trusted(self) -> bool:
            """Refuse other websites: a rebound DNS name fails on Host, a cross-site form on Origin."""
            origin = self.headers.get("Origin")
            if self.headers.get("Host") in hosts and (origin is None or origin in {f"http://{host}" for host in hosts}): return True
            self.reply(403, {"error": "Only pages served from this address may use the brain"})
            return False

        def version(self) -> int:
            store = memory.memory_paths(root)[0]
            return store.stat().st_mtime_ns if store.exists() else 0

        def payload(self) -> dict:
            data = memory.migrate_memory(root, memory.load_memory(root))[0]
            return {"brain": view_payload(data, read_activity(directory)), "projects": memory.page_projects(root, data), "version": str(self.version())}

        def handle_safely(self, action) -> None:
            if not self.trusted(): return
            try: action()
            except (SystemExit, ValueError) as exc: self.reply(400, {"error": str(exc)})
            except ConnectionError: pass

        def do_GET(self) -> None: self.handle_safely(self.get)
        def do_POST(self) -> None: self.handle_safely(self.post)

        def get(self) -> None:
            url = urlsplit(self.path)
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            project = re.fullmatch(r"/projects/([a-z0-9-]+)\.js", url.path)
            if url.path in {"/", "/index.html", "/visualizer.html"}:
                state = self.payload()
                self.reply(200, render_page(state["brain"], state["projects"]), "text/html")
            elif url.path == "/api/brain": self.reply(200, self.payload())
            elif url.path == "/api/activity": self.reply(200, {"events": read_activity(directory, query.get("after", ""))[-50:], "version": str(self.version())})
            elif url.path == "/api/recall":
                found = recall(memory.live_brain(root), query.get("q", "")[:MAX_TEXT], 12, query.get("from", ""))
                self.reply(200, [{key: item[key] for key in ("id", "score", "matched", "via")} for item in found])
            elif project and (directory / "projects" / f"{project[1]}.js").exists():
                self.reply(200, (directory / "projects" / f"{project[1]}.js").read_text(encoding="utf-8"), "text/javascript")
            else: self.reply(404, {"error": "Not found"})

        def post(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_BODY or self.headers.get_content_type() != "application/json": raise ValueError("Send a small JSON body")
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict): raise ValueError("Send a JSON object")
            if self.path == "/api/task":
                if body.get("status") not in {"pending", "in-progress", "blocked", "done", "cancelled"}: raise ValueError("Unknown task status")
                self.reply(200, memory.update_task(root, body.get("id"), body["status"]))
            elif self.path == "/api/memory":
                title, text, files = str(body.get("title", "")).strip()[:MAX_TEXT], str(body.get("text", "")).strip()[:MAX_TEXT], body.get("files", [])
                if not title: raise ValueError("Write something to remember")
                if not isinstance(files, list) or not all(isinstance(path, str) for path in files): raise ValueError("Files must be a list of paths")
                records = {"note": ("notes", {"text": title}), "task": ("tasks", {"title": title, "category": text or "General", "status": "pending"}), "decision": ("decisions", {"title": title, "rationale": text})}
                if body.get("kind") not in records: raise ValueError("Unknown kind of memory")
                if body["kind"] == "decision" and not text: raise ValueError("A decision needs its reason")
                self.reply(201, memory.add_record(root, *records[body["kind"]], files))
            else: self.reply(404, {"error": "Not found"})

        def log_message(self, *_: object) -> None: pass

    return Handler


def run_server(root: Path, port: int = 28492) -> None:
    if not memory.load_memory(root): memory.scan(root)
    try: server = Server(("127.0.0.1", port), make_handler(root, port))
    except OSError as exc: raise SystemExit(f"Port {port} is not available ({exc}). Try --port {port + 1}.") from exc
    with server:
        print(f"The brain is live at http://localhost:{port}", flush=True)
        try: server.serve_forever()
        except KeyboardInterrupt: print("Stopped.")
