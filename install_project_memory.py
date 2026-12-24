"""Install Agent Memory into another repository."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parent
MEMORY_FILES = ("memory_manager.py", "relation_graph.py", "brain.py", "brain.html", "server.py", "memory_hook.py")
GENERATED = ("__pycache__/", "memory.json", "memory.json.bak", "memory.lock", "context.md", "visualizer.html", "activity.jsonl", "projects/", "*.tmp", "*.local.json")


def install(target: Path) -> None:
    target = target.resolve()
    if not target.exists() or not target.is_dir():
        raise SystemExit(f"Target is not a directory: {target}")
    memory_dir = target / ".agents" / "memory"
    skill_dir = target / ".agents" / "skills" / "project-memory"
    rules_dir = target / ".agents" / "rules"
    memory_dir.mkdir(parents=True, exist_ok=True)
    skill_dir.mkdir(parents=True, exist_ok=True)
    rules_dir.mkdir(parents=True, exist_ok=True)
    for name in MEMORY_FILES:
        shutil.copy2(SOURCE_ROOT / ".agents" / "memory" / name, memory_dir / name)
    shutil.copy2(SOURCE_ROOT / ".agents" / "skills" / "project-memory" / "SKILL.md", skill_dir / "SKILL.md")
    shutil.copy2(SOURCE_ROOT / ".agents" / "rules" / "memory.md", rules_dir / "memory.md")
    hooks = target / ".agents" / "hooks.json"
    if not hooks.exists():
        shutil.copy2(SOURCE_ROOT / ".agents" / "hooks.json", hooks)
    ignore = memory_dir / ".gitignore"  # generated memory holds local paths and stays out of the repository
    if not ignore.exists():
        ignore.write_text("\n".join(GENERATED) + "\n", encoding="utf-8")
    for command in (["scan"], ["enable-agent", "codex"], ["enable-agent", "gemini"], ["enable-agent", "claude"]):
        subprocess.run([sys.executable, str(memory_dir / "memory_manager.py"), "--root", str(target), *command], check=True)
    print(f"Agent Memory installed in {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Install Agent Memory into a repository")
    parser.add_argument("target", type=Path)
    install(parser.parse_args().target)


if __name__ == "__main__":
    main()
