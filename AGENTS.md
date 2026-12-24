# Agent Memory Instructions

Unless a project memory briefing is already in your context, read `.agents/memory/context.md` before broad repository exploration. Run `python .agents/memory/memory_manager.py recall "topic"` to find relevant files and decisions, and `related "path/to/file"` to see what a file connects to. Always verify relevant source before editing.

After meaningful changes, run `python .agents/memory/memory_manager.py scan`.

Record durable architectural reasoning with `log-decision`, future work with `add-task`, and stable project facts with `note`. Chat tracking must be explicit and summary-only. Do not store secrets, credentials, source contents, or private conversation text in memory.
