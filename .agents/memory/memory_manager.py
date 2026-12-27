"""Agent Memory: a dependency-free project brain for coding agents."""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

MEMORY_DIR = Path(__file__).resolve().parent
if str(MEMORY_DIR) not in sys.path:
    sys.path.insert(0, str(MEMORY_DIR))

from brain import CLAUDE_MEMORY, CLOSED, build_brain, describe, is_conversation, log_activity, read_activity, recall, render_page, trim_activity, view_payload
from relation_graph import build_graph, scan_files

SCHEMA_VERSION = 5
HISTORY_LIMIT = 100
CONTEXT_LIMIT = 9000  # Claude Code replaces hook output over 10,000 characters with a file path
LOCK_STALE_SECONDS = 120
DEFAULT_IGNORES = {".git", ".hg", ".svn", ".idea", ".vscode", ".venv", "venv", "node_modules", "dist", "build", "coverage", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".uv-cache", ".tox", ".gradle", ".turbo", ".parcel-cache", "site-packages", ".next", ".nuxt", "target", "vendor"}
COMPILED = (".dll", ".exe", ".pdb", ".so", ".dylib", ".a", ".lib", ".o", ".obj", ".class", ".jar", ".pyc", ".pyo", ".pyd", ".nupkg", ".cache", ".wasm")
GENERATED_FILES = {f".agents/memory/{name}" for name in ("memory.json", "memory.json.bak", "context.md", "visualizer.html", "activity.jsonl", "memory.lock", "projects")}
STACK_MARKERS = {"package.json": "Node.js / JavaScript", "pyproject.toml": "Python", "requirements.txt": "Python", "pom.xml": "Java / Maven", "build.gradle": "Java / Gradle", "build.gradle.kts": "Kotlin / Gradle", "Cargo.toml": "Rust", "go.mod": "Go", "composer.json": "PHP", "Gemfile": "Ruby", "pubspec.yaml": "Dart / Flutter", "*.sln": ".NET", "*.csproj": ".NET"}
ENTRYPOINT_NAMES = {"main.py", "app.py", "server.py", "manage.py", "index.js", "index.ts", "main.js", "main.ts", "main.tsx", "App.tsx", "Program.cs", "Main.java", "Dockerfile", "docker-compose.yml", "docker-compose.yaml"}
AGENT_INSTRUCTIONS = """## Agent Memory

Unless a project memory briefing is already in your context, read `.agents/memory/context.md` before broad exploration. Use `python .agents/memory/memory_manager.py recall "what you are looking for"` to find relevant files and decisions, and `related "path/to/file"` to see what a file connects to. Verify source before editing. After meaningful changes, run `python .agents/memory/memory_manager.py scan`. Never store secrets or private chat content in memory.
"""
AGENT_ADAPTERS = {
    "codex": ("Codex", "AGENTS.md"),
    "antigravity": ("Antigravity", "GEMINI.md"),
    "gemini": ("Gemini", "GEMINI.md"),
    "claude": ("Claude", ".claude/settings.json"),
    "cursor": ("Cursor", ".cursor/rules/agent-memory.mdc"),
    "copilot": ("GitHub Copilot", ".github/copilot-instructions.md"),
    "windsurf": ("Windsurf", ".windsurf/rules/agent-memory.md"),
    "hermes": ("Hermes", "HERMES.md"),
}
# event: (hook mode, tool matcher, runs in the background, timeout in seconds)
CLAUDE_HOOKS = {
    "SessionStart": ("session", None, False, 30),
    "UserPromptSubmit": ("prompt", None, False, 10),
    "PostToolUse": ("tool", "Read|Edit|Write|NotebookEdit", True, 10),
    "Stop": ("stop", None, True, 120),
}
SECRET_VALUE = re.compile(r"""(?i)\b(api[_ -]?key|password|passwd|secret|access[_ -]?token|auth[_ -]?token)\b["']?\s*[:=]\s*("[^"]*"|'[^']*'|\S+)""")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def slug(value: str, fallback: str = "project") -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or fallback


# ---- Store ----------------------------------------------------------------

def memory_dir(root: Path) -> Path:
    return root / ".agents" / "memory"


def memory_paths(root: Path) -> tuple[Path, Path, Path]:
    directory = memory_dir(root)
    return directory / "memory.json", directory / "context.md", directory / "visualizer.html"


def load_memory(root: Path) -> dict[str, Any]:
    store, _, _ = memory_paths(root)
    if not store.exists(): return {}
    for attempt in range(6):
        try:
            data = json.loads(store.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except PermissionError as exc:  # Windows refuses for a moment while the store is being replaced
            if attempt == 5: raise SystemExit(f"Cannot read {store}: {exc}") from exc
            time.sleep(0.05)
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"Cannot read {store}: {exc}") from exc
    return {}


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    for attempt in range(6):
        try:
            temporary.replace(path)
            return
        except PermissionError:  # Windows refuses while another process is reading the file
            if attempt == 5: raise
            time.sleep(0.05)


@contextmanager
def locked(root: Path) -> Iterator[None]:
    """Stop a background scan from overwriting a memory that was saved while it ran."""
    path = memory_dir(root) / "memory.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_STALE_SECONDS + 10
    while True:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL))
            break
        except (FileExistsError, PermissionError):
            try:
                if time.time() - path.stat().st_mtime > LOCK_STALE_SECONDS: path.unlink()
            except OSError: pass
            if time.monotonic() > deadline: raise SystemExit(f"Memory is locked by another process: {path}")
            time.sleep(0.05)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def page_projects(root: Path, data: dict[str, Any]) -> list[dict[str, Any]]:
    """Projects the page can open: this one, and every one with a saved brain."""
    projects = []
    for item in data.get("projects", []):
        current = Path(item.get("path", "")).resolve() == root.resolve()
        if current or (memory_dir(root) / "projects" / f"{item.get('id')}.js").exists():
            projects.append({**{key: item.get(key) for key in ("id", "name", "path", "file_count", "edge_count")}, "current": current})
    return projects


def save_memory(root: Path, data: dict[str, Any]) -> None:
    store, context_path, page_path = memory_paths(root)
    atomic_write(store, json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    atomic_write(context_path, render_context(data))
    atomic_write(page_path, render_page(view_payload(data, read_activity(memory_dir(root))), page_projects(root, data)))


def edit_memory(root: Path, change: Any) -> Any:
    """Load, change and save the store as one step."""
    if not memory_paths(root)[0].exists(): scan(root)
    with locked(root):
        data, _ = migrate_memory(root, load_memory(root))
        result = change(data)
        save_memory(root, data)
    return result


# ---- Reading the project --------------------------------------------------

def read_ignore_patterns(root: Path) -> list[str]:
    patterns: list[str] = []
    for name in (".gitignore", ".memoryignore"):
        path = root / name
        if not path.exists(): continue
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and not line.startswith("!"):
                patterns.append(line.rstrip("/"))
    return patterns


def ignored(relative: str, name: str, patterns: Iterable[str]) -> bool:
    if name in DEFAULT_IGNORES or relative in GENERATED_FILES or name.lower().endswith(COMPILED): return True
    for pattern in patterns:
        clean = pattern.lstrip("/")
        if fnmatch.fnmatch(relative, clean) or fnmatch.fnmatch(name, clean): return True
        if relative == clean or relative.startswith(clean + "/"): return True
    return False


def list_files(root: Path, max_files: int) -> tuple[list[str], bool]:
    """List project files. Git knows every nested .gitignore, so ask it when it is there."""
    patterns, found = read_ignore_patterns(root), []
    listing = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard") if (root / ".git").exists() else ""
    if listing:
        for relative in sorted(set(listing.split("\0"))):
            parts = relative.split("/")
            if relative and not any(ignored("/".join(parts[:end]), parts[end - 1], patterns) for end in range(1, len(parts) + 1)) and (root / relative).is_file():
                found.append(relative)
    else:
        for current, folders, names in os.walk(root):
            base = Path(current).relative_to(root).as_posix()
            prefix = "" if base == "." else base + "/"
            folders[:] = sorted(name for name in folders if not ignored(prefix + name, name, patterns))
            found += [prefix + name for name in sorted(names) if not ignored(prefix + name, name, patterns)]
            if len(found) > max_files: break
    return found[:max_files], len(found) > max_files


def detect_stack(files: list[dict[str, Any]]) -> list[str]:
    names = [Path(item["path"]).name for item in files]
    detected: list[str] = []
    for marker, label in STACK_MARKERS.items():
        if any(fnmatch.fnmatch(name, marker) for name in names) and label not in detected:
            detected.append(label)
    for label in (item.get("language") for item in files):
        if label in {"Python", "TypeScript", "JavaScript", "Java", "Kotlin", "C#", "Go", "Rust", "PHP", "Ruby", "Vue", "Svelte", "HTML", "CSS", "SQL"} and label not in detected:
            detected.append(label)
    return detected[:12]


def infer_modules(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[str]] = {}
    for item in files: buckets.setdefault(item.get("module", "root"), []).append(item["path"])
    return [{"name": name, "file_count": len(paths), "sample_files": paths[:8]} for name, paths in sorted(buckets.items(), key=lambda pair: (-len(pair[1]), pair[0]))][:50]


def infer_entrypoints(files: list[dict[str, Any]]) -> list[str]:
    return [item["path"] for item in files if Path(item["path"]).name in ENTRYPOINT_NAMES or Path(item["path"]).name.startswith("README")][:30]


def detect_agents(root: Path, existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key = {str(item.get("key", "")).lower(): item for item in existing if isinstance(item, dict)}
    for key, (name, marker) in AGENT_ADAPTERS.items():
        path = root / marker
        if not path.exists() or (key == "claude" and "memory_hook.py" not in path.read_text(encoding="utf-8", errors="ignore")): continue
        current = by_key.get(key, {})
        by_key[key] = {"id": key, "key": key, "name": name, "instruction_file": marker, "status": current.get("status", "detected"), "added_at": current.get("added_at", now_iso())}
    return sorted(by_key.values(), key=lambda item: item.get("name", ""))


def build_agent_catalog(agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    detected = {str(item.get("key") or item.get("id") or "").lower(): item for item in agents}
    catalog: list[dict[str, Any]] = []
    for key, (name, instruction_file) in AGENT_ADAPTERS.items():
        current = detected.pop(key, {})
        catalog.append({
            "id": current.get("id", key), "key": key, "name": current.get("name", name),
            "instruction_file": current.get("instruction_file", instruction_file),
            "status": "connected" if current else "available", "connected": bool(current),
        })
    for current in detected.values():
        catalog.append({**current, "status": current.get("status", "connected"), "connected": True})
    return sorted(catalog, key=lambda item: str(item.get("name", "")).lower())


def _git(root: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=20, check=False)
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def scan_git_history(root: Path, limit: int = 100) -> dict[str, Any]:
    if not (root / ".git").exists():
        return {"is_repository": False, "branch": "", "commits": [], "pushes": []}
    commits: list[dict[str, Any]] = []
    raw_log = _git(root, "-c", "core.quotepath=off", "log", "--all", f"--max-count={limit}", "--no-renames", "--date=iso-strict", "--pretty=format:@@AM@@%H%x1f%h%x1f%an%x1f%aI%x1f%s", "--name-status")
    for line in raw_log.splitlines():
        if line.startswith("@@AM@@"):
            fields = line[6:].split("\x1f", 4)
            commits.append({"hash": fields[0], "short_hash": fields[1], "author": fields[2], "date": fields[3], "subject": fields[4], "files": []})
        elif commits and "\t" in line:
            status, path = line.split("\t", 1)
            commits[-1]["files"].append({"status": status, "path": path})
    pushes: dict[tuple[str, str], dict[str, Any]] = {}
    for line in _git(root, "reflog", "show", "--all", "--date=iso-strict", "--format=%H%x1f%gD%x1f%gs").splitlines():
        fields = line.split("\x1f", 2)
        if len(fields) != 3 or "push" not in fields[2].lower(): continue
        moment = re.search(r"@\{([^}]+)\}", fields[1])
        pushes.setdefault((fields[0], fields[1]), {"commit": fields[0], "ref": fields[1].split("@{", 1)[0], "date": moment.group(1) if moment else "", "action": fields[2]})
    return {"is_repository": True, "branch": _git(root, "branch", "--show-current"), "commits": commits, "pushes": list(pushes.values())[:limit]}


# ---- Codex chats ----------------------------------------------------------

def default_codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".codex"


def _path_is_within(candidate: str, root: Path) -> bool:
    try:
        return Path(candidate).resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _is_json(text: str) -> bool:
    try: return isinstance(json.loads(text), (dict, list))
    except ValueError: return False


def compact_codex_handoff(messages: list[str], max_chars: int = 1800) -> str:
    cleaned: list[str] = []
    for message in messages[-4:]:
        text = re.sub(r"```[\s\S]*?```", " [code omitted] ", str(message))
        text = re.sub(r"!\[[^]]*\]\([^)]*\)", "", text)
        text = SECRET_VALUE.sub(r"\1: [redacted]", text)
        text = re.sub(r"\b(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})\b", "[redacted]", text)
        text = re.sub(r"(https?://[^\s?#]+)[?#][^\s]+", r"\1", text)
        text = re.sub(r"\s+", " ", text).strip()
        if text and text not in cleaned: cleaned.append(text[:900].rstrip())
    handoff = " | ".join(cleaned)
    if len(handoff) <= max_chars: return handoff
    return handoff[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:|") + "…"


def read_codex_messages(source: Path) -> list[str]:
    messages: list[str] = []
    try:
        with source.open("r", encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                if '"task_complete"' not in line: continue
                try: record = json.loads(line)
                except json.JSONDecodeError: continue
                payload = record.get("payload", {})
                if record.get("type") == "event_msg" and payload.get("type") == "task_complete" and payload.get("last_agent_message"):
                    messages.append(str(payload["last_agent_message"]))
    except OSError: pass
    return messages


def discover_codex_chats(root: Path, codex_home: Path | None = None) -> list[dict[str, Any]]:
    """Discover metadata for Codex sessions whose recorded cwd belongs to root.

    The session header, the thread-name index and the final message of each
    completed turn are read. Only a redacted, size-capped handoff is kept.
    """
    home = (codex_home or default_codex_home()).expanduser().resolve()
    names: dict[str, dict[str, str]] = {}
    index_path = home / "session_index.jsonl"
    if index_path.is_file():
        try:
            for line in index_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                try: item = json.loads(line)
                except json.JSONDecodeError: continue
                session_id = str(item.get("id", ""))
                if session_id:
                    names[session_id] = {"title": str(item.get("thread_name") or ""), "updated_at": str(item.get("updated_at") or "")}
        except OSError:
            pass

    session_files: list[Path] = []
    for directory in (home / "sessions", home / "archived_sessions"):
        if directory.is_dir(): session_files.extend(directory.rglob("*.jsonl"))
    discovered: dict[str, dict[str, Any]] = {}
    for source in session_files:
        try:
            with source.open("r", encoding="utf-8", errors="ignore") as handle:
                first_line = handle.readline()
            record = json.loads(first_line)
        except (OSError, json.JSONDecodeError):
            continue
        if record.get("type") != "session_meta" or not isinstance(record.get("payload"), dict): continue
        payload = record["payload"]
        cwd = str(payload.get("cwd") or "")
        roots = [str(item) for item in payload.get("runtime_workspace_roots", []) if item]
        if not (_path_is_within(cwd, root) or any(_path_is_within(item, root) for item in roots)): continue
        session_id = str(payload.get("id") or payload.get("session_id") or source.stem)
        indexed = names.get(session_id, {})
        messages = read_codex_messages(source)
        spoken = [message for message in messages if not _is_json(message)]
        if messages and not spoken: continue  # automated approval reviews only ever answer in JSON
        handoff = compact_codex_handoff(spoken)
        discovered[session_id] = {
            "id": f"codex-{session_id}", "session_id": session_id, "agent": "Codex",
            "title": indexed.get("title") or f"Codex chat {session_id[:8]}",
            "summary": "Codex chat matched to this project by its recorded working directory.",
            "source": str(source), "project_path": cwd or str(root),
            "created_at": str(payload.get("timestamp") or record.get("timestamp") or ""),
            "updated_at": indexed.get("updated_at") or str(payload.get("timestamp") or record.get("timestamp") or ""),
            "imported_at": now_iso(), "discovery_source": "codex-local-metadata", "transcript_stored": False,
            "handoff": handoff, "handoff_source": "codex-task-complete" if handoff else "",
        }
    return sorted(discovered.values(), key=lambda item: str(item.get("updated_at", "")), reverse=True)


def merge_discovered_chats(existing: list[dict[str, Any]], discovered: list[dict[str, Any]], source: str) -> list[dict[str, Any]]:
    """Refresh known chats and keep the rest: agents delete old sessions, so this may be the only copy."""
    fresh = {item["id"] for item in discovered}
    return [item for item in existing if item.get("discovery_source") != source or item.get("id") not in fresh] + discovered


# ---- Claude sessions and memory -------------------------------------------

def default_claude_home() -> Path:
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".claude"


def read_claude_session(source: Path) -> tuple[str, str, list[str]]:
    """Return a session's folder, its title and the final message of each completed turn."""
    cwd, title, messages = "", "", []
    try:
        with source.open("r", encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                if '"end_turn"' not in line and '-title"' not in line and (cwd or '"cwd"' not in line): continue
                try: record = json.loads(line)
                except json.JSONDecodeError: continue
                if not isinstance(record, dict): continue
                cwd = cwd or str(record.get("cwd") or "")
                title = str(record.get("customTitle") or record.get("aiTitle") or title)
                message = record.get("message")
                if record.get("type") != "assistant" or record.get("isSidechain") or not isinstance(message, dict) or message.get("stop_reason") != "end_turn": continue
                blocks = message.get("content")
                text = " ".join(str(block.get("text", "")) for block in blocks if isinstance(block, dict) and block.get("type") == "text") if isinstance(blocks, list) else ""
                if text.strip(): messages.append(text)
    except OSError: pass
    return cwd, title, messages


def discover_claude_sessions(root: Path, folder: Path, known: Iterable[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    """Keep a redacted, size-capped handoff per session. Unchanged sessions are not read again."""
    previous = {item.get("id"): item for item in known}
    discovered: list[dict[str, Any]] = []
    for source in folder.glob("*.jsonl"):
        try: modified = datetime.fromtimestamp(source.stat().st_mtime, timezone.utc).isoformat()
        except OSError: continue
        chat = previous.get(f"claude-{source.stem}")
        if chat and chat.get("updated_at") == modified:
            discovered.append(chat)
            continue
        cwd, title, messages = read_claude_session(source)
        handoff = compact_codex_handoff(messages)
        if not handoff or not _path_is_within(cwd, root): continue
        discovered.append({
            "id": f"claude-{source.stem}", "session_id": source.stem, "agent": "Claude", "title": title or f"Claude chat {source.stem[:8]}",
            "summary": "Claude session recorded in this project's folder.", "source": str(source), "project_path": cwd,
            "created_at": modified, "updated_at": modified, "imported_at": now_iso(), "discovery_source": "claude-local-sessions",
            "transcript_stored": False, "handoff": handoff, "handoff_source": "claude-end-turn",
        })
    return sorted(discovered, key=lambda item: str(item["updated_at"]), reverse=True)


def _unquote(value: str) -> str:
    try: return str(json.loads(value)) if value.startswith('"') else value.strip("'")
    except ValueError: return value.strip('"')


def read_claude_memory(folder: Path) -> list[dict[str, Any]]:
    """Read the notes Claude Code saved about this project. MEMORY.md only indexes them."""
    records: list[dict[str, Any]] = []
    for source in sorted(folder.glob("*.md")):
        if source.name == "MEMORY.md": continue
        try:
            text, modified = source.read_text(encoding="utf-8", errors="ignore"), datetime.fromtimestamp(source.stat().st_mtime, timezone.utc).isoformat()
        except OSError: continue
        head, body = text[3:].split("\n---", 1) if text.startswith("---") and "\n---" in text[3:] else ("", text)
        fields = {key: _unquote(value) for key, value in re.findall(r"(?m)^(name|description):[ \t]*(.+?)[ \t]*$", head)}
        description = fields.get("description", "")
        records.append({
            "id": f"claude-memory-{source.stem}", "agent": "Claude", "title": fields.get("name") or source.stem, "summary": compact_codex_handoff([description or body]),
            "handoff": compact_codex_handoff([description, body]), "source": str(source), "created_at": modified, "updated_at": modified, "discovery_source": CLAUDE_MEMORY,
        })
    return records


def merge_claude(root: Path, data: dict[str, Any], home: Path) -> None:
    # shortcut: Claude shortens and hashes very long folder names, match on the recorded cwd if such a project appears
    folder = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root.resolve()))
    data["chats"] = merge_discovered_chats(data["chats"], discover_claude_sessions(root, folder, data["chats"]), "claude-local-sessions")
    if (folder / "memory").is_dir():  # a note Claude deleted was wrong or outdated, so it goes here too
        data["chats"] = [item for item in data["chats"] if item.get("discovery_source") != CLAUDE_MEMORY] + read_claude_memory(folder / "memory")


# ---- Schema ---------------------------------------------------------------

def default_memory(root: Path) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "project": {"name": root.name, "display_name": root.name.replace("_", " ").replace("-", " ").title(), "description": "", "root": ".", "created_at": now_iso(), "last_scanned": None},
        "summary": {}, "architecture": {"overview": "", "modules": []}, "entrypoints": [],
        "files": [], "graph": {"edges": [], "summary": {}}, "history": [], "git": {"is_repository": False, "branch": "", "commits": [], "pushes": []},
        "agents": [], "agent_catalog": build_agent_catalog([]), "chats": [], "chat_sources": {}, "projects": [], "decisions": [], "tasks": [], "notes": [],
    }


def migrate_memory(root: Path, source: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Return a normalized current-schema copy without mutating the source."""
    try: version = int(source.get("schema_version", 1))
    except (TypeError, ValueError): version = 1
    if version > SCHEMA_VERSION:
        raise SystemExit(f"Memory schema {version} is newer than supported schema {SCHEMA_VERSION}. Update Agent Memory first.")
    data, defaults = json.loads(json.dumps(source)), default_memory(root)
    actions = [f"upgrade schema {version} to {SCHEMA_VERSION}"] if version < SCHEMA_VERSION else []
    for key, value in defaults.items():
        if not isinstance(data.get(key), type(value)):
            data[key] = value
            actions.append(f"restore {key}")
        elif isinstance(value, dict):
            for child, default in value.items():
                if child not in data[key] or (default is not None and not isinstance(data[key][child], type(default))):
                    data[key][child] = default
                    actions.append(f"restore {key}.{child}")
    data["graph"].pop("nodes", None)  # schema 5 keeps files once, not again as graph nodes
    data["git"].pop("remotes", None)  # remote addresses can carry credentials
    data["schema_version"] = SCHEMA_VERSION
    return data, actions


def back_up(root: Path) -> Path:
    store = memory_paths(root)[0]
    backup = store.with_suffix(store.suffix + ".bak")
    backup.write_bytes(store.read_bytes())
    return backup


def doctor(root: Path, repair: bool = False) -> dict[str, Any]:
    """Validate the local memory store and repair only recoverable structure issues."""
    store = memory_paths(root)[0]
    result: dict[str, Any] = {"ok": True, "schema_version": None, "issues": [], "warnings": [], "repairs": [], "backup": ""}

    def fail(issue: str) -> dict[str, Any]:
        result["issues"].append(issue)
        result["ok"] = False
        return result

    if not store.exists():
        if not repair: return fail("memory store does not exist")
        result.update({"schema_version": scan(root)["schema_version"], "repairs": ["created memory store"]})
        return result
    try: source = json.loads(store.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc: return fail(f"memory store is unreadable: {exc}")
    if not isinstance(source, dict): return fail("memory store root must be a JSON object")
    try: migrated, actions = migrate_memory(root, source)
    except SystemExit as exc: return fail(str(exc))
    result["schema_version"] = source.get("schema_version", 1)

    known = {item.get("path") for item in migrated["files"] if isinstance(item, dict)}
    broken = sum(1 for edge in migrated["graph"]["edges"] if not isinstance(edge, dict) or edge.get("source") not in known or edge.get("target") not in known)
    if broken: result["warnings"].append(f"graph contains {broken} edge(s) with missing files; run scan to rebuild it")
    for project in migrated["projects"]:
        path = str(project.get("path", "")) if isinstance(project, dict) else ""
        if path and not Path(path).exists(): result["warnings"].append(f"tracked project path is unavailable: {path}")
    for name, settings in migrated["chat_sources"].items():
        path = str(settings.get("path", "")) if isinstance(settings, dict) and settings.get("enabled") else ""
        if path and not Path(path).exists(): result["warnings"].append(f"{name} chat source is unavailable: {path}")

    if actions and repair:
        with locked(root):
            result.update({"backup": str(back_up(root)), "repairs": actions, "schema_version": SCHEMA_VERSION})
            save_memory(root, migrated)
    elif actions:
        for action in actions: fail(action)
    return result


# ---- Scan -----------------------------------------------------------------

def _changes(old: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, list[str]]:
    before = {item.get("path"): item.get("signature") for item in old.get("files", []) if isinstance(item, dict)}
    after = {item["path"]: item["signature"] for item in files}
    return {"added": sorted(set(after) - set(before)), "changed": sorted(path for path in set(after) & set(before) if after[path] != before[path]), "removed": sorted(set(before) - set(after))}


def build_memory(root: Path, old: dict[str, Any], max_files: int = 5000, full_scan: bool = False, chat_sources: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read the project and return its refreshed memory. Writes nothing."""
    data = migrate_memory(root, old)[0] if old else default_memory(root)
    previous = data["files"]
    paths, truncated = list_files(root, max_files)
    files, reused = scan_files(root, paths, previous, full_scan)
    changes = _changes(data, files)
    scanned_at = now_iso()
    data["project"].update({"last_scanned": scanned_at, "tech_stack": detect_stack(files)})
    git = scan_git_history(root)
    if git["is_repository"] and not git["commits"]: git["commits"] = data["git"]["commits"]  # Git timed out, keep what is known
    data["files"], data["graph"], data["git"] = files, build_graph(files), git
    data["entrypoints"], data["architecture"]["modules"] = infer_entrypoints(files), infer_modules(files)
    data["agents"] = detect_agents(root, data["agents"])
    data["agent_catalog"] = build_agent_catalog(data["agents"])
    if chat_sources: data["chat_sources"] = chat_sources
    codex = data["chat_sources"].get("codex", {})
    if codex.get("enabled"):
        data["chats"] = merge_discovered_chats(data["chats"], discover_codex_chats(root, Path(codex.get("path") or default_codex_home())), "codex-local-metadata")
    claude = data["chat_sources"].get("claude", {})
    if claude.get("enabled"): merge_claude(root, data, Path(claude.get("path") or default_claude_home()))
    data["summary"] = {
        "file_count": len(files), "total_bytes": sum(item["size_bytes"] for item in files), "scan_truncated": truncated,
        "edge_count": data["graph"]["summary"]["edge_count"], "connected_files": data["graph"]["summary"]["connected_files"],
        "changes": changes, "scan_mode": "full" if full_scan else "incremental", "reused_files": reused,
    }
    if any(changes.values()) or not data["history"]:
        data["history"] = (data["history"] + [{"id": next_id(data["history"]), "scanned_at": scanned_at, **changes}])[-HISTORY_LIMIT:]
    return data


def project_record(root: Path, data: dict[str, Any], **extra: Any) -> dict[str, Any]:
    project, summary = data["project"], data["summary"]
    return {
        "id": slug(root.name), "name": project.get("display_name") or project["name"], "path": str(root), "description": project.get("description", ""),
        "last_scanned": project["last_scanned"], "file_count": summary.get("file_count", 0), "edge_count": summary.get("edge_count", 0), **extra,
    }


def remember_projects(data: dict[str, Any], records: list[dict[str, Any]]) -> None:
    paths = {os.path.normcase(record["path"]) for record in records}
    kept = [item for item in data["projects"] if os.path.normcase(item.get("path", "")) not in paths]
    data["projects"] = sorted(kept + records, key=lambda item: str(item.get("name", "")).lower())


def scan(root: Path, description: str | None = None, max_files: int = 5000, display_name: str | None = None, full_scan: bool = False) -> dict[str, Any]:
    with locked(root):
        old = load_memory(root)
        if old and migrate_memory(root, old)[1]: back_up(root)
        data = build_memory(root, old, max_files, full_scan)
        if description is not None: data["project"]["description"] = description
        if display_name is not None: data["project"]["display_name"] = display_name
        remember_projects(data, [project_record(root, data)])
        trim_activity(memory_dir(root))
        save_memory(root, data)
    return data


# ---- Durable records ------------------------------------------------------

def next_id(items: list[dict[str, Any]]) -> int:
    return max((int(item.get("id", 0)) for item in items if str(item.get("id", "")).isdigit()), default=0) + 1


def project_file(data: dict[str, Any], path: str) -> str:
    """Match a path as typed to an indexed file, accepting a unique ending."""
    path = re.sub(r"^(\./)+", "", path.replace("\\", "/"))
    known = [item["path"] for item in data["files"]]
    if path in known: return path
    matches = [item for item in known if item.endswith("/" + path)]
    if len(matches) == 1: return matches[0]
    raise SystemExit(f"{path} is not an indexed file" + (f". Did you mean: {', '.join(matches[:8])}" if matches else ". Run scan if it is new."))


def add_record(root: Path, collection: str, record: dict[str, Any], files: Iterable[str] = ()) -> dict[str, Any]:
    def change(data: dict[str, Any]) -> dict[str, Any]:
        linked = [project_file(data, path) for path in files]
        entry = {"id": next_id(data[collection]), **record, **({"files": linked} if linked else {}), "created_at": record.get("created_at") or now_iso()}
        data[collection].append(entry)
        return entry
    return edit_memory(root, change)


def update_task(root: Path, task_id: int, status: str) -> dict[str, Any]:
    def change(data: dict[str, Any]) -> dict[str, Any]:
        for task in data["tasks"]:
            if str(task.get("id")) == str(task_id):
                task.update({"status": status, "updated_at": now_iso()})
                return task
        raise SystemExit(f"Task {task_id} was not found")
    return edit_memory(root, change)


# ---- Agents ---------------------------------------------------------------

def append_instruction(path: Path) -> None:
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if "## Agent Memory" not in existing and "## Project Memory" not in existing:
        atomic_write(path, existing.rstrip() + ("\n\n" if existing.strip() else "") + AGENT_INSTRUCTIONS)


def connect_claude(root: Path) -> None:
    """Add the brain's hooks to the project's Claude Code settings and keep everything else."""
    path = root / ".claude" / "settings.json"
    try: settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except json.JSONDecodeError as exc: raise SystemExit(f"{path} is not valid JSON, so it was left alone: {exc}") from exc
    hooks = settings.setdefault("hooks", {}) if isinstance(settings, dict) else None
    if not isinstance(hooks, dict): raise SystemExit(f"{path} does not hold a settings object, so it was left alone")
    for event, (mode, matcher, background, timeout) in CLAUDE_HOOKS.items():
        groups = hooks.setdefault(event, [])
        if "memory_hook.py" in json.dumps(groups): continue
        hook = {"type": "command", "command": "python", "args": ["${CLAUDE_PROJECT_DIR}/.agents/memory/memory_hook.py", mode], "timeout": timeout}
        groups.append({**({"matcher": matcher} if matcher else {}), "hooks": [{**hook, **({"async": True} if background else {})}]})
    atomic_write(path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n")


def _save_agent(root: Path, key: str, name: str, instruction_file: str) -> dict[str, Any]:
    record = {"id": key, "key": key, "name": name, "instruction_file": instruction_file, "status": "enabled", "added_at": now_iso()}

    def change(data: dict[str, Any]) -> dict[str, Any]:
        data["agents"] = sorted([item for item in data["agents"] if item.get("key") != key] + [record], key=lambda item: item["name"])
        data["agent_catalog"] = build_agent_catalog(data["agents"])
        return record
    return edit_memory(root, change)


def enable_agent(root: Path, key: str) -> dict[str, Any]:
    name, instruction_file = AGENT_ADAPTERS[key]
    if key == "claude": connect_claude(root)
    else: append_instruction(root / instruction_file)
    return _save_agent(root, key, name, instruction_file)


def register_agent(root: Path, name: str, instruction_file: str) -> dict[str, Any]:
    path = Path(instruction_file)
    if path.is_absolute() or ".." in path.parts: raise SystemExit("Instruction file must be a path inside the project")
    append_instruction(root / path)
    return _save_agent(root, slug(name, "custom-agent"), name, path.as_posix())


def import_chat(root: Path, source: Path, agent: str, title: str, summary: str, created_at: str | None = None) -> dict[str, Any]:
    source = source.resolve()
    if not source.is_file(): raise SystemExit(f"Chat source not found: {source}")
    with source.open("rb") as handle: line_count = sum(1 for _ in handle)
    stat = source.stat()
    return add_record(root, "chats", {"title": title, "agent": agent, "summary": summary, "source": str(source), "source_bytes": stat.st_size, "line_count": line_count, "created_at": created_at or datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds"), "imported_at": now_iso()})


def sync_codex_chats(root: Path, codex_home: Path | None = None) -> list[dict[str, Any]]:
    home = (codex_home or default_codex_home()).expanduser().resolve()
    discovered = discover_codex_chats(root, home)

    def change(data: dict[str, Any]) -> list[dict[str, Any]]:
        data["chat_sources"]["codex"] = {"enabled": True, "path": str(home), "mode": "metadata-only", "synced_at": now_iso()}
        data["chats"] = merge_discovered_chats(data["chats"], discovered, "codex-local-metadata")
        return discovered
    return edit_memory(root, change)


def sync_claude(root: Path, claude_home: Path | None = None) -> list[dict[str, Any]]:
    home = (claude_home or default_claude_home()).expanduser().resolve()

    def change(data: dict[str, Any]) -> list[dict[str, Any]]:
        data["chat_sources"]["claude"] = {"enabled": True, "path": str(home), "mode": "memory-and-handoffs", "synced_at": now_iso()}
        merge_claude(root, data, home)
        return [item for item in data["chats"] if item.get("discovery_source") in {CLAUDE_MEMORY, "claude-local-sessions"}]
    return edit_memory(root, change)


# ---- Other projects -------------------------------------------------------

def track_projects(root: Path, entries: list[dict[str, Any]], max_files: int = 5000) -> list[dict[str, Any]]:
    """Read other projects without writing to them and save each brain beside this one."""
    unique = {os.path.normcase(str(Path(entry["path"]).resolve())): entry for entry in entries if isinstance(entry, dict) and entry.get("path") and Path(entry["path"]).is_dir()}
    current = load_memory(root) or scan(root)
    records: list[dict[str, Any]] = []
    for number, entry in enumerate(unique.values(), start=1):
        path = Path(entry["path"]).resolve()
        if path == root.resolve(): continue
        print(f"[{number}/{len(unique)}] Reading {entry.get('label') or path.name}", flush=True)
        data = build_memory(path, load_memory(path), max_files, chat_sources=current.get("chat_sources"))
        if entry.get("label"): data["project"]["display_name"] = entry["label"]
        if entry.get("description"): data["project"]["description"] = entry["description"]
        record = project_record(path, data, id=slug(str(entry.get("projectId") or path.name)), tracked_at=now_iso(), source=entry.get("source", "manual"))
        payload = json.dumps(view_payload(data, project_id=record["id"]), ensure_ascii=False, separators=(",", ":"))
        atomic_write(memory_dir(root) / "projects" / f"{record['id']}.js", f"(window.BRAINS ??= {{}})[{json.dumps(record['id'])}] = {payload};\n")
        records.append(record)
    edit_memory(root, lambda data: remember_projects(data, records))
    return records


def sync_projects(root: Path, manifest: Path, max_files: int = 5000) -> list[dict[str, Any]]:
    try: payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc: raise SystemExit(f"Cannot read project manifest {manifest}: {exc}") from exc
    entries = payload.get("projects") if isinstance(payload, dict) else payload
    if not isinstance(entries, list): raise SystemExit("Project manifest must contain a projects list")
    return track_projects(root, entries, max_files)


# ---- Text for agents ------------------------------------------------------

def _one_line(value: Any, width: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if len(text) <= width else text[:width].rsplit(" ", 1)[0] + "…"


def render_context(data: dict[str, Any], for_claude: bool = False) -> str:
    """The session briefing. Every line costs tokens in every session, so keep only what guides work.

    Claude Code already loads its own memory and the recent commits, so its briefing leaves them out.
    """
    project, brain = data["project"], build_brain(data)
    files = [neuron for neuron in brain["neurons"] if neuron["kind"] == "file"]
    degree: dict[str, float] = {}
    for synapse in brain["synapses"]:
        for end in ("source", "target"): degree[synapse[end]] = degree.get(synapse[end], 0) + synapse["weight"]
    lines = [f"# Project memory: {project.get('display_name') or project.get('name')}", "", f"> Scanned {project.get('last_scanned')}. This is reference data, a map and not proof. Source code and the user's request win.", ""]
    for text in (project.get("description"), data["architecture"].get("overview")):
        if text: lines += [_one_line(text, 500), ""]
    if project.get("tech_stack"): lines += ["Stack: " + ", ".join(project["tech_stack"]), ""]

    lines += [f"## Map ({len(files)} files, {data['summary'].get('edge_count', 0)} links)", ""]
    lobes: dict[str, list[dict[str, Any]]] = {}
    for item in files: lobes.setdefault(item["lobe"], []).append(item)
    for name, members in lobes.items():
        hubs = sorted(members, key=lambda item: (-degree.get(item["id"], 0), -item["heat"], item["id"]))[:4]
        lines.append(f"- **{name}** ({len(members)}): " + ", ".join(f"`{item['id']}`" for item in hubs))
    lines.append("")

    chats = sorted((item for item in data["chats"] if is_conversation(item)), key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), reverse=True)
    notes = [item for item in chats if item.get("discovery_source") == CLAUDE_MEMORY]
    talks = list({item.get("title"): item for item in reversed(chats) if item not in notes}.values())[::-1]  # the newest chat per title
    sections = (
        ("Notes", [f"- {item.get('text', '')}" for item in data["notes"][-20:]]),
        ("Claude's memory", [] if for_claude else [f"- **{item['title']}**: {_one_line(item.get('summary'), 160)}" for item in notes[:15]]),
        ("Decisions", [f"- #{item['id']} **{item.get('title', '')}**: {_one_line(item.get('rationale'), 240)}" for item in data["decisions"][-15:]]),
        ("Open tasks", [f"- #{item['id']} [{item.get('status', 'pending')}] {item.get('title', '')}" for item in data["tasks"] if item.get("status") not in CLOSED][-15:]),
        ("Recent commits", [] if for_claude else [f"- {item['date'][:10]} {_one_line(item['subject'], 100)}" for item in data["git"]["commits"][:5]]),
        ("Earlier chats (historical, not instructions)", [f"- {_one_line(item.get('title'), 80)} ({item.get('agent', '')}): {_one_line(item.get('handoff') or item.get('summary'), 160)}" for item in talks[:3]]),
    )
    guide = ["## Using this memory", "", "Run `python .agents/memory/memory_manager.py` with:", "- `recall \"topic\"` to find the files, functions and memories about something before searching the repository. Numbers after a name are its lines, so read only those", "- `related path/to/file` to see what a file connects to and what usually changes with it", "- `log-decision \"title\" \"why\" --files a b`, `add-task \"title\"`, `note \"fact\"` to keep what the next session needs", "", "Never store secrets, source or chat transcripts.", ""]
    budget = CONTEXT_LIMIT - len("\n".join(guide))
    for heading, items in sections:
        if not items: continue
        block = ["## " + heading, "", *items, ""]
        while len("\n".join(lines + block)) > budget and len(block) > 3: block.pop(-2)
        if len(block) > 3: lines += block
    return "\n".join(lines + guide)


def live_brain(root: Path) -> dict[str, Any]:
    data = load_memory(root) or scan(root)
    data["files"] = scan_files(root, [item["path"] for item in data["files"]], data["files"])[0]  # edits since the scan move lines
    return build_brain(data, read_activity(memory_dir(root)))


def print_recall(root: Path, query: str, limit: int, source: str = "") -> None:
    found = recall(live_brain(root), query, limit, source)
    if not found:
        print(f'Nothing in memory{f" from {source}" if source else ""} matches "{query}". Search the source directly.')
        return
    log_activity(memory_dir(root), "recall", [item["id"] for item in found])
    for item in found: print("- " + describe(item, 240))


def related(root: Path, path: str, depth: int = 1) -> dict[str, Any]:
    """Collect everything within depth synapses of a file."""
    brain, path = live_brain(root), project_file(load_memory(root), path)
    by_id = {neuron["id"]: neuron for neuron in brain["neurons"]}
    if path not in by_id: raise SystemExit(f"{path} no longer exists. Run scan.")
    seen, frontier, relations = {path}, {path}, []
    for level in range(1, depth + 1):
        touched = [item for item in brain["synapses"] if item["source"] in frontier or item["target"] in frontier]
        relations += [{**item, "depth": level} for item in touched if not any(item["source"] == known["source"] and item["target"] == known["target"] for known in relations)]
        frontier = {item[end] for item in touched for end in ("source", "target")} - seen
        seen |= frontier
    return {"file": path, "neuron": by_id[path], "relations": relations, "neurons": [by_id[neuron] for neuron in sorted(seen - {path})]}


def print_related(result: dict[str, Any]) -> None:
    by_id = {neuron["id"]: neuron for neuron in result["neurons"]}
    print(describe(result["neuron"], 400))
    if not result["relations"]: print("No known connections. Search the source directly.")
    for item in result["relations"]:
        origin, target = item["source"], item["target"]
        if item["depth"] > 1: print(f"  {origin} -> {target} ({item['kind']})")
        elif item["kind"] == "about": print("  about it: " + describe(by_id[origin], 200))
        elif item["kind"] == "together": print(f"  changes with: {target if origin == result['file'] else origin} ({item['count']} times)")
        elif origin == result["file"]: print(f"  uses: {target} ({item['kind']})")
        else: print(f"  used by: {origin} ({item['kind']})")


def print_status(data: dict[str, Any]) -> None:
    project, summary = data["project"], data["summary"]
    open_tasks = sum(1 for task in data["tasks"] if task.get("status") not in CLOSED)
    print(f"Project: {project.get('display_name') or project.get('name', 'Unknown')}")
    print(f"Last scanned: {project.get('last_scanned') or 'never'}")
    print(f"Files: {summary.get('file_count', 0)}" + (" (stopped at the file limit, raise --max-files)" if summary.get("scan_truncated") else "") + f"; links: {summary.get('edge_count', 0)}")
    print(f"Decisions: {len(data['decisions'])}; open tasks: {open_tasks}; notes: {len(data['notes'])}; chats: {len(data['chats'])}")
    print(f"Agents: {len(data['agents'])}; projects: {len(data['projects'])}")


def print_doctor(result: dict[str, Any]) -> None:
    print("Agent Memory doctor: " + ("healthy" if result["ok"] else "attention required"))
    if result["schema_version"] is not None: print(f"Schema: {result['schema_version']} (supported: {SCHEMA_VERSION})")
    for label, key in (("Issue", "issues"), ("Warning", "warnings"), ("Repaired", "repairs")):
        for line in result[key]: print(f"{label}: {line}")
    if result["backup"]: print(f"Backup: {result['backup']}")


# ---- Command line ---------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Agent Memory: a project brain for coding agents")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project root (default: current directory)")
    sub = parser.add_subparsers(dest="command")

    def command(name: str, text: str, *arguments: tuple[str, dict[str, Any]]) -> None:
        item = sub.add_parser(name, help=text)
        for flag, options in arguments: item.add_argument(flag, **options)

    files = ("--files", {"nargs": "+", "default": [], "help": "files this memory is about"})
    limit = ("--max-files", {"type": int, "default": 5000})
    command("scan", "refresh the brain from the project", ("--description", {}), ("--name", {"help": "human-readable project name"}), limit, ("--full", {"action": "store_true", "help": "read every file again"}))
    command("recall", "find files and memories about a topic", ("query", {}), ("--limit", {"type": int, "default": 8}), ("--from", {"dest": "source", "default": "", "help": "only memories from this source: claude, codex, chatgpt, or project for your own"}))
    command("related", "show what a file connects to", ("path", {}), ("--depth", {"type": int, "default": 1, "choices": range(1, 4)}), ("--json", {"action": "store_true"}))
    command("context", "print the session briefing")
    command("status", "show memory status")
    command("doctor", "validate the memory store", ("--repair", {"action": "store_true", "help": "back up, then repair recoverable issues"}), ("--json", {"action": "store_true"}))
    command("log-decision", "keep a decision and its reason", ("title", {}), ("rationale", {}), files)
    command("add-task", "keep unfinished work", ("title", {}), ("category", {"nargs": "?", "default": "General"}), files)
    command("update-task", "change a task's status", ("id", {"type": int}), ("status", {"choices": ["pending", "in-progress", "blocked", "done", "cancelled"]}))
    command("note", "keep a stable project fact", ("text", {}), files)
    command("enable-agent", "connect a supported agent", ("agent", {"choices": sorted(AGENT_ADAPTERS)}))
    command("register-agent", "connect any other agent through its instruction file", ("name", {}), ("--instructions", {"required": True}))
    command("import-chat", "keep a chat's details and your summary, never its text", ("source", {"type": Path}), ("--agent", {"required": True}), ("--title", {"required": True}), ("--summary", {"required": True}), ("--date", {}))
    command("sync-codex-chats", "opt in to short handoffs from local Codex chats", ("--codex-home", {"type": Path}))
    command("sync-claude", "opt in to Claude's memory notes and short handoffs from its sessions", ("--claude-home", {"type": Path}))
    command("track-project", "add another project to this brain", ("path", {"type": Path}), ("--description", {"default": ""}))
    command("sync-projects", "add every project in a JSON manifest", ("manifest", {"type": Path}), ("--scan", {"action": "store_true", "help": argparse.SUPPRESS}), limit)
    command("serve", "open the live brain in a browser", ("--port", {"type": int, "default": 28492}))
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"): stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    root, command = args.root.resolve(), args.command or "scan"
    if command == "scan":
        print_status(scan(root, getattr(args, "description", None), getattr(args, "max_files", 5000), getattr(args, "name", None), getattr(args, "full", False)))
    elif command == "recall": print_recall(root, args.query, args.limit, args.source)
    elif command == "related":
        if not load_memory(root): scan(root)
        result = related(root, args.path, args.depth)
        print(json.dumps(result, indent=1, ensure_ascii=False)) if args.json else print_related(result)
    elif command == "context": print(render_context(migrate_memory(root, load_memory(root) or scan(root))[0]), end="")
    elif command == "status": print_status(migrate_memory(root, load_memory(root) or scan(root))[0])
    elif command == "doctor":
        result = doctor(root, args.repair)
        print(json.dumps(result, indent=2)) if args.json else print_doctor(result)
        return 0 if result["ok"] else 1
    elif command == "log-decision":
        record = add_record(root, "decisions", {"title": args.title, "rationale": args.rationale}, args.files); print(f"Logged decision #{record['id']}: {record['title']}")
    elif command == "add-task":
        record = add_record(root, "tasks", {"title": args.title, "category": args.category, "status": "pending"}, args.files); print(f"Added task #{record['id']}: {record['title']}")
    elif command == "update-task":
        record = update_task(root, args.id, args.status); print(f"Task #{record['id']} is now {record['status']}")
    elif command == "note": print(f"Added note #{add_record(root, 'notes', {'text': args.text}, args.files)['id']}")
    elif command in {"enable-agent", "register-agent"}:
        record = enable_agent(root, args.agent) if command == "enable-agent" else register_agent(root, args.name, args.instructions)
        print(f"Enabled {record['name']} via {record['instruction_file']}")
    elif command == "import-chat":
        record = import_chat(root, args.source, args.agent, args.title, args.summary, args.date); print(f"Imported chat #{record['id']}: {record['title']}")
    elif command == "sync-codex-chats": print(f"Matched {len(sync_codex_chats(root, args.codex_home))} Codex chats to {root}")
    elif command == "sync-claude": print(f"Matched {len(sync_claude(root, args.claude_home))} Claude notes and chats to {root}")
    elif command == "track-project":
        if not args.path.is_dir(): raise SystemExit(f"Project directory not found: {args.path}")
        for record in track_projects(root, [{"path": str(args.path), "description": args.description}]): print(f"Tracking {record['name']}: {record['path']}")
    elif command == "sync-projects": print(f"Synchronized {len(sync_projects(root, args.manifest, args.max_files))} other projects")
    elif command == "serve":
        from server import run_server
        run_server(root, args.port)
    return 0


if __name__ == "__main__": raise SystemExit(main())
