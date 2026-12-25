# Agent Memory

A project brain for coding agents. It runs on your computer, needs only Python 3.10 or later, and works best with Claude Code. Codex, Antigravity, Gemini, Cursor, Copilot, Windsurf, Hermes and any other agent that can run a command can use it too.

- **Neurons** are your files, plus the decisions, tasks, notes and chat summaries you keep.
- **Synapses** are imports, includes, assets, links and quoted paths. Files that are repeatedly committed or used together grow learned synapses.
- **Recall** wakes the neurons that match a topic and lets the activation spread to their neighbours, so an agent gets a short list of relevant files and decisions instead of searching the whole repository.

Memory says where to look. The source code stays the authority.

## See the brain

```text
python .agents/memory/memory_manager.py serve
```

Open `http://localhost:28492`. Folders are lobes of the cortex and memories sit in the hippocampus.

- Drag, or use the arrow keys, to turn it. Scroll to zoom.
- Click a neuron to fire it and see its connections, commits and memories.
- Press Dark or Light to change the theme. It follows your system until you do.
- Type in the recall box (`/`) to see what the agent would recall.
- Drag the timeline, or press Replay, to watch the project's history light up.
- Add notes, decisions and tasks, and finish tasks, from the panel.
- While an agent works with the Claude Code hooks on, the files it reads and edits fire in orange and what it recalls fires in blue.

`.agents/memory/visualizer.html` is the same page as a saved snapshot. It opens without a server, but cannot save or show live work.

## Claude Code

```text
python .agents/memory/memory_manager.py enable-agent claude
```

This adds four hooks to `.claude/settings.json` and leaves your other settings alone:

| Hook | What it does |
| --- | --- |
| `SessionStart` | Rescans, then gives Claude a briefing: map, notes, decisions, open tasks. It is capped at 9,000 characters. It leaves out recent commits and Claude's own memory, which Claude Code already loads, and stays silent when a chat is resumed |
| `UserPromptSubmit` | Recalls up to five files or memories that clearly match the prompt. It adds nothing when none do, and never repeats what the chat already recalled, read or edited |
| `PostToolUse` | Notes which file was read or edited, in the background |
| `Stop` | Rescans in the background |

Claude can also run `recall`, `related` and the commands below by itself. To disconnect it, delete those hooks from `.claude/settings.json`.

## Install into a project

```text
python install_project_memory.py D:\path\to\project
```

This copies the engine, scans the project, connects Claude, Codex and Gemini, and keeps generated memory out of Git. Existing hook files and instructions are preserved.

## Commands

Run each with `python .agents/memory/memory_manager.py`:

| Command | Purpose |
| --- | --- |
| `scan [--full] [--name N] [--description D]` | Refresh the brain. Unchanged files are not read again |
| `recall "topic" [--limit 8] [--from SOURCE]` | Find files, functions and memories about something. `sync_claude (713-720)` gives the lines to read, or only the first line outside Python. `--from claude`, `codex`, `chatgpt` or any imported agent shows only its memories, `--from project` only the ones kept here |
| `related path/to/file [--depth 1-3] [--json]` | Show what a file uses, what uses it, and what changes with it |
| `log-decision "title" "reason" [--files a b]` | Keep a decision |
| `add-task "title" [category] [--files a b]`, `update-task 1 done` | Keep and finish work |
| `note "fact" [--files a b]` | Keep a stable fact |
| `context`, `status` | Print the briefing or a summary |
| `doctor [--repair] [--json]` | Check the store. Repair backs it up first |
| `enable-agent NAME`, `register-agent "Name" --instructions path` | Connect an agent |
| `import-chat file --agent A --title T --summary S` | Keep a chat's details and your summary, never its text |
| `sync-codex-chats [--codex-home path]` | Opt in to short handoffs from local Codex chats |
| `sync-claude [--claude-home path]` | Opt in to the notes Claude Code saved about this project and short handoffs from its sessions |
| `track-project path`, `sync-projects manifest.json` | Add other projects to the page's project menu. They are only read |
| `serve [--port 28492]` | Open the live brain |

## What is stored

Everything is in `.agents/memory/` and generated files are ignored by Git:

- `memory.json`: file paths, sizes, hashes, names and line numbers of functions and classes, references, commit subjects, and the memories you add
- `context.md`: the briefing
- `activity.jsonl`: which files an agent read, edited or recalled, and when. Prompts are never written
- `visualizer.html` and `projects/`: the saved pages

File contents are read to find names and references, then discarded. Nothing is uploaded. The server answers only this computer and refuses requests from other websites. Codex and Claude handoffs have common secret patterns removed and are kept even after the agent deletes the session. A Claude note disappears here when Claude deletes it. ChatGPT has no local store to read, so add its chats with `import-chat file --agent ChatGPT`. On the page, **Memories from** filters everything by source. Do not put secrets in notes, decisions, tasks or summaries.

In a Git repository the brain follows Git's ignore rules. Add more exclusions to `.memoryignore`. Dependencies, build output and compiled files are always left out.

## Limits

- `@/` and `~/` imports are assumed to mean the package folder or its `src` folder. Other `tsconfig` path aliases are not read.
- Imports are not resolved for Go, Rust, C#, PHP, Ruby or Swift, though their functions and classes can be recalled.
- Push history comes from the local reflog and can be incomplete.

## Tests

```text
python -m unittest discover -s tests
```
