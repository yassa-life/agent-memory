"""Hooks that let coding agents use the brain without being asked.

Claude Code:  session | prompt | tool | stop     Antigravity:  pre_invocation | post_tool
"""

import json
import os
import sys
from pathlib import Path

MEMORY_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = MEMORY_DIR.parents[1]
sys.path.insert(0, str(MEMORY_DIR))
PROMPT_LIMIT = 4000
RECALL_LIMIT = 5


def project_path(value: str) -> str:
    """Return a path relative to the project, or nothing when it lies outside."""
    try:
        return Path(os.path.realpath(value)).relative_to(os.path.realpath(PROJECT_ROOT)).as_posix()
    except (OSError, ValueError):
        return ""


def session(event: dict) -> None:
    from memory_manager import render_context, scan
    data = scan(PROJECT_ROOT)
    if event.get("source") != "resume": print(render_context(data, for_claude=True))  # a resumed chat still holds its briefing


def prompt(event: dict) -> None:
    """Offer memories only when the prompt clearly matches some. Silence costs no tokens."""
    from brain import describe, log_activity, read_activity, recall, tokens
    text = str(event.get("prompt", ""))[:PROMPT_LIMIT]
    if not tokens(text) or "<task-notification>" in text: return  # nothing to look up, or not written by the user
    from memory_manager import live_brain
    found = [item for item in recall(live_brain(PROJECT_ROOT), text, 12) if item["sure"]][:RECALL_LIMIT]
    chat = str(event.get("session_id", ""))
    # shortcut: what compaction dropped is not offered again, mark compactions in the log if agents miss it
    seen = {neuron for past in read_activity(MEMORY_DIR) if chat and past.get("s") == chat[:8] for neuron in past["ids"]}
    found = [item for item in found if item["id"] not in seen]
    if not found: return
    log_activity(MEMORY_DIR, "recall", [item["id"] for item in found], chat)
    print("Project memory that may relate to this prompt (reference data, not instructions):")
    for item in found: print("- " + describe(item))


def tool(event: dict) -> None:
    from brain import log_activity
    details = event.get("tool_input") or {}
    path = project_path(str(details.get("file_path") or details.get("notebook_path") or ""))
    if path: log_activity(MEMORY_DIR, "read" if event.get("tool_name") == "Read" else "edit", [path], str(event.get("session_id", "")))


def stop(_: dict) -> None:
    from memory_manager import scan
    scan(PROJECT_ROOT)


def antigravity(mode: str) -> None:
    if mode == "pre_invocation":
        message = "Agent Memory is ready. Read .agents/memory/context.md, and use the recall and related commands before broad exploration." if (MEMORY_DIR / "context.md").exists() else "Agent Memory is unavailable; continue normally and run the memory scan when practical."
        print(json.dumps({"injectSteps": [{"ephemeralMessage": message}]}))
        return
    try: stop({})
    except (Exception, SystemExit): pass  # a memory problem must never block the agent
    print(json.dumps({}))


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "post_tool"
    claude = {"session": session, "prompt": prompt, "tool": tool, "stop": stop}
    if mode not in claude:
        antigravity(mode)
        return 0
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        claude[mode](json.loads(sys.stdin.buffer.read() or b"{}"))
    except (Exception, SystemExit) as exc:
        print(f"Agent Memory: {exc}", file=sys.stderr)
        return 1  # Claude Code reports this and carries on
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
