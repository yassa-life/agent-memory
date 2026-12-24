# Agent Memory Protocol

At the start of a task, read `.agents/memory/context.md`. Run `python .agents/memory/memory_manager.py recall "topic"` to find relevant files and decisions, and `related "path/to/file"` to see what a file connects to. Verify relevant source before editing because memory is a map, not a substitute for source code.

After meaningful changes, run `python .agents/memory/memory_manager.py scan`.

Record durable decisions and unfinished tasks with the CLI. Never store secrets or private chat transcripts in project memory. The visual dashboard is `.agents/memory/visualizer.html`.
