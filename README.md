# Agent Memory

A project brain for coding agents. It maps your repository once, remembers your decisions, and tells an agent which files and lines to read, so it doesn't have to search the whole project in every chat.

It runs on your computer and needs only Python. It works best with Claude Code. Codex, Antigravity, Gemini, Cursor, Copilot, Windsurf, Hermes and any other agent that can run a command can use it too.

- **Neurons** are your files, plus the decisions, tasks, notes and chat summaries you keep.
- **Synapses** are imports, includes, assets, links and quoted paths. Files that are repeatedly committed or used together grow learned synapses.
- **Recall** wakes the neurons that match a topic and lets the activation spread to their neighbours.

Memory says where to look. The source code stays the authority.

## Contents

- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [How it saves tokens](#how-it-saves-tokens)
- [Everyday use](#everyday-use)
- [See the brain](#see-the-brain)
- [Connect your agents](#connect-your-agents)
- [Bring in earlier chats](#bring-in-earlier-chats)
- [Several projects in one place](#several-projects-in-one-place)
- [Command reference](#command-reference)
- [What is stored, and privacy](#what-is-stored-and-privacy)
- [Choose what is scanned](#choose-what-is-scanned)
- [Update or remove it](#update-or-remove-it)
- [Troubleshooting](#troubleshooting)
- [Limits](#limits)
- [Development](#development)

## Quick start

You need Python 3.10 or later, available as `python`. Git is optional, but without it there is no commit history and no learning from commits. There are no packages to install.

1. Get the code:

   ```text
   git clone https://github.com/yassa-life/agent-memory.git
   cd agent-memory
   ```

2. Install it into your project:

   ```text
   python install_project_memory.py path/to/your/project
   ```

3. From your project's folder, ask it something and open the brain:

   ```text
   python .agents/memory/memory_manager.py recall "login session"
   python .agents/memory/memory_manager.py serve
   ```

The installer copies the engine into `.agents/`, scans the project, connects Claude, Codex and Gemini, and keeps generated memory out of Git. Your existing hook files and instructions are preserved.

## How it works

```mermaid
flowchart LR
    A[Project files] --> S[scan]
    G[Git history] --> S
    S --> M[(memory.json)]
    D[Decisions, tasks, notes] --> M
    C[Chat handoffs, opt-in] --> M
    M --> B[Briefing]
    M --> R[recall and related]
    M --> P[Brain page]
    B --> X[Your agent]
    R --> X
```

1. **Scan.** Each file is read to find its functions, classes and references. Only those names, their line numbers and the references are kept. Later scans read only files whose size or modification time changed.
2. **Connect.** References are matched to real project files. Two files that are committed or used together at least twice also become connected.
3. **Recall.** Your words are compared with file names, folders, function names and saved memories. Rare words count for more than common ones. Part of each match's score spreads to connected files, and recently used files rank higher.
4. **Remember.** Decisions, tasks and notes stay until you change them. A new scan never removes them.

## How it saves tokens

An agent usually starts a chat by listing folders, searching and opening whole files. Memory replaces much of that with short answers.

These sizes come from this repository, estimated at four characters per token:

| What the agent reads | Tokens, about |
| --- | --- |
| The briefing, once per chat | 1,000 |
| One `recall` answer | 200 to 350 |
| All of `memory_manager.py` | 13,900 |
| One function in it, `read_claude_session` | 320 |

Actual savings depend on the agent and the task, and have not been measured across real sessions. In a short chat that never touches the code, the briefing is a small extra cost.

It also avoids repeating itself in Claude Code. The briefing leaves out what Claude Code already loads, and a prompt only brings up memories that clearly match and that the chat has not already seen.

## Everyday use

Run these from your project's folder.

### Find something

```text
python .agents/memory/memory_manager.py recall "import claude memory"
```

One of the lines it prints:

```text
- `.agents/memory/memory_manager.py`: default_claude_home (384-386), read_claude_session (389-407), discover_claude_sessions (410-430)
```

The numbers are the lines to read. In Python you get the first and last line. In other languages you get only the first. `linked to` after a result means it was found through a connected file or memory.

Edited files are checked again on every recall, so line numbers stay correct between scans. New files appear after the next scan.

### See what a file affects

```text
python .agents/memory/memory_manager.py related src/auth.py
```

This lists what the file uses, what uses it, what usually changes with it, and the memories about it. A unique ending such as `auth.py` is enough. Add `--depth 2` to go one step further.

### Keep what the next chat needs

```text
python .agents/memory/memory_manager.py log-decision "Use SQLite" "One user, no server to run" --files src/db.py
python .agents/memory/memory_manager.py add-task "Add rate limiting" Security --files src/api.py
python .agents/memory/memory_manager.py update-task 1 done
python .agents/memory/memory_manager.py note "Staging resets every night"
```

- Use a **decision** for a choice and the reason behind it.
- Use a **task** for unfinished work.
- Use a **note** for a fact that stays true.

`--files` connects the memory to files, so recalling one brings up the other.

### Refresh

```text
python .agents/memory/memory_manager.py scan
```

Claude Code's hooks do this for you. With other agents, run it after meaningful changes.

## See the brain

```text
python .agents/memory/memory_manager.py serve
```

Open `http://localhost:28492`. Folders are lobes of the cortex and memories sit in the hippocampus.

- Drag, or use the arrow keys, to turn it. Scroll, or press `+` and `-`, to zoom.
- Click a neuron to fire it and see its connections, commits and memories.
- Press Dark or Light to change the theme. It follows your system until you do.
- Type in the recall box (`/`) to see what the agent would recall.
- Use **Memories from** to show only memories from one source, such as Claude or Codex.
- Drag the timeline, or press Replay, to watch the project's history light up.
- Add notes, decisions and tasks, and finish tasks, from the panel.
- Press `Esc` to return to the overview.
- While an agent works with the Claude Code hooks on, the files it reads and edits fire in orange and what it recalls fires in blue.

`.agents/memory/visualizer.html` is the same page as a saved snapshot. It opens without a server, but cannot save or show live work.

## Connect your agents

| Agent | Command | File it changes |
| --- | --- | --- |
| Claude Code | `enable-agent claude` | `.claude/settings.json` |
| Codex | `enable-agent codex` | `AGENTS.md` |
| Antigravity | `enable-agent antigravity` | `GEMINI.md` |
| Gemini | `enable-agent gemini` | `GEMINI.md` |
| Cursor | `enable-agent cursor` | `.cursor/rules/agent-memory.mdc` |
| GitHub Copilot | `enable-agent copilot` | `.github/copilot-instructions.md` |
| Windsurf | `enable-agent windsurf` | `.windsurf/rules/agent-memory.md` |
| Hermes | `enable-agent hermes` | `HERMES.md` |
| Any other | `register-agent "Name" --instructions path/to/file.md` | The file you name |

Run each command with `python .agents/memory/memory_manager.py`. The installer has already connected Claude, Codex and Gemini.

Claude Code gets its memory automatically through hooks. The other agents get a short instruction to read the briefing and use `recall`, so they benefit only when they follow it. The installer also adds an Antigravity hook file, `.agents/hooks.json`, which reminds that agent about the memory and rescans after edits.

### What the Claude Code hooks do

| Hook | What it does |
| --- | --- |
| `SessionStart` | Rescans, then gives Claude a briefing: map, notes, decisions, open tasks. It is capped at 9,000 characters. It leaves out recent commits and Claude's own memory, which Claude Code already loads, and stays silent when a chat is resumed |
| `UserPromptSubmit` | Recalls up to five files or memories that clearly match the prompt. It adds nothing when none do, and never repeats what the chat already recalled, read or edited |
| `PostToolUse` | Notes which file was read or edited, in the background |
| `Stop` | Rescans in the background |

Your other settings are left alone. Claude can also run `recall`, `related` and the other commands by itself.

## Bring in earlier chats

Nothing is read from your chats until you run one of these commands. After that, each scan keeps that source up to date.

| Source | Command | What is kept |
| --- | --- | --- |
| Claude Code | `sync-claude` | The notes Claude saved about this project, and a short handoff from each session |
| Codex | `sync-codex-chats` | A short handoff from each chat that ran in this project |
| ChatGPT and others | `import-chat` | The file's location, size and date, and the summary you write |

A handoff is a shortened copy of the agent's final messages, at most about 1,800 characters. Code blocks are removed, and so are common kinds of secrets. Your prompts are never kept.

ChatGPT has no local store to read, so export a chat to a file and describe it yourself:

```text
python .agents/memory/memory_manager.py import-chat chat.txt --agent ChatGPT --title "Pricing ideas" --summary "Chose three plans, yearly billing later"
```

To see memories from one source only, add `--from`:

```text
python .agents/memory/memory_manager.py recall "pricing" --from chatgpt
```

If your agents keep their data somewhere unusual, use `--claude-home` or `--codex-home`. The `CLAUDE_CONFIG_DIR` and `CODEX_HOME` environment variables are respected too.

## Several projects in one place

Add other projects to the brain page's project menu. They are only read, never changed.

```text
python .agents/memory/memory_manager.py track-project path/to/another/project
```

To add many at once, list them in a JSON file and run `sync-projects projects.json`:

```json
{
  "projects": [
    {"path": "D:/work/shop", "label": "Shop", "description": "Online store"},
    {"path": "D:/work/blog"}
  ]
}
```

Only `path` is required. These are saved copies, so run the command again to refresh them. If you turned on chat sources here, chats from the added projects are included in their copies.

## Command reference

Run each with `python .agents/memory/memory_manager.py`. Add `--root path` before the command to use another folder.

| Command | Purpose |
| --- | --- |
| `scan [--full] [--name N] [--description D] [--max-files 5000]` | Refresh the brain. `--full` reads every file again. The name and description appear in the briefing |
| `recall "topic" [--limit 8] [--from SOURCE]` | Find files, functions and memories. `--from` takes `claude`, `codex`, `chatgpt` or any imported agent, or `project` for memories kept here |
| `related path/to/file [--depth 1-3] [--json]` | Show what a file uses, what uses it, and what changes with it |
| `log-decision "title" "reason" [--files a b]` | Keep a decision |
| `add-task "title" [category] [--files a b]` | Keep unfinished work |
| `update-task ID STATUS` | Set `pending`, `in-progress`, `blocked`, `done` or `cancelled` |
| `note "fact" [--files a b]` | Keep a stable fact |
| `context` | Print the briefing |
| `status` | Print a short summary |
| `doctor [--repair] [--json]` | Check the store. Repair backs it up first |
| `enable-agent NAME` | Connect a supported agent |
| `register-agent "Name" --instructions path` | Connect any other agent |
| `import-chat file --agent A --title T --summary S [--date D]` | Keep a chat's details and your summary, never its text |
| `sync-codex-chats [--codex-home path]` | Opt in to handoffs from local Codex chats |
| `sync-claude [--claude-home path]` | Opt in to Claude's notes and session handoffs |
| `track-project path [--description D]` | Add another project to the page |
| `sync-projects manifest.json [--max-files 5000]` | Add several projects |
| `serve [--port 28492]` | Open the live brain |

## What is stored, and privacy

Everything is in `.agents/memory/`, and Git ignores the generated files:

| File | Contents |
| --- | --- |
| `memory.json` | File paths, sizes, hashes, names and line numbers of functions and classes, references, commit details, and your memories |
| `memory.json.bak` | A backup made before an upgrade or repair |
| `context.md` | The briefing |
| `activity.jsonl` | Which files an agent read, edited or recalled, and when. Never your prompts |
| `visualizer.html`, `projects/` | The saved pages |

- **Nothing is uploaded.** The tool makes no network requests. What an agent reads from memory is sent to that agent's provider, like anything else it reads.
- **Source code is not stored.** Files are read to find names and references, then discarded.
- **The page is private to your computer.** The server listens only on `127.0.0.1` and refuses requests from other websites.
- **Secret removal is a safety net, not a guarantee.** It covers common patterns in Claude and Codex handoffs. Nothing checks what you type, so never put secrets in notes, decisions, tasks or summaries.
- **Handoffs outlive their chats.** They are kept even after the agent deletes the session. A Claude note disappears here when Claude deletes it.

Because memory is not committed, your decisions and notes stay on your computer. Copy `memory.json` yourself if you need them elsewhere or want a backup.

## Choose what is scanned

In a Git repository, the brain follows Git's ignore rules. To leave out more, add a `.memoryignore` file to the project's root:

```text
# one pattern per line
fixtures/
*.snap
docs/archive
```

Patterns starting with `!` are not supported. Dependencies, build output and compiled files are always left out.

A scan stops at 5,000 files, and `status` tells you when that happens. Raise it with `scan --max-files 20000`. The limit applies to that scan only, and the automatic scans use 5,000 again, so for a large project it is better to ignore folders you don't need.

## Update or remove it

**Update:** get the latest version of this repository, then run the installer on your project again. It replaces the engine and keeps your memories.

```text
git pull
python install_project_memory.py path/to/your/project
```

Restart `serve` if it was running.

**Disconnect Claude Code:** delete the hooks that mention `memory_hook.py` from `.claude/settings.json`.

**Remove it completely:** disconnect Claude Code first, then:

1. Delete `.agents/memory/`, `.agents/skills/project-memory/` and `.agents/rules/memory.md`. This deletes your decisions, tasks and notes too, so copy `memory.json` first if you want them.
2. Remove the `antigravity-visual-memory` entry from `.agents/hooks.json`.
3. Remove the **Agent Memory** section from `AGENTS.md`, `GEMINI.md` and any other agent files you connected.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| `recall` finds nothing | Use words that appear in file, function or folder names. Run `scan` if the files are new |
| A file is missing | Check `.gitignore` and `.memoryignore`, then look at `status` for the file limit |
| Claude gets no briefing | Check that `python` works in a terminal, run `enable-agent claude`, then start a new chat |
| `Port 28492 is not available` | The brain may already be running. Otherwise use `serve --port 28493` |
| `Memory is locked by another process` | Another scan is running or was interrupted. An abandoned lock is cleared after two minutes |
| The store looks damaged | Run `doctor`, then `doctor --repair`. Repair fixes missing or outdated parts, but not a file that is no longer valid JSON. For that, restore `memory.json.bak` if you have one |
| Links or names look out of date | Run `scan --full` |

## Limits

- Recall matches words, not meaning. Searching "sign in" will not find a file that only says "login".
- Functions and classes can be recalled. Most constants and variables cannot.
- At most 500 names are kept per file, and files over 1 MB are listed without their names or references.
- `@/` and `~/` imports are assumed to mean the package folder or its `src` folder. Other `tsconfig` path aliases are not read.
- Imports are not resolved for Go, Rust, C#, PHP, Ruby or Swift, though their functions and classes can be recalled.
- Push history comes from the local reflog and can be incomplete.

## Development

| Path | Purpose |
| --- | --- |
| `.agents/memory/memory_manager.py` | Commands, storage, scanning, chats and the briefing |
| `.agents/memory/relation_graph.py` | Finds names and references, and matches them to files |
| `.agents/memory/brain.py` | Builds the network, ranks recall and prepares the page |
| `.agents/memory/brain.html` | The brain page |
| `.agents/memory/server.py` | The local server |
| `.agents/memory/memory_hook.py` | Claude Code and Antigravity hooks |
| `install_project_memory.py` | Installs the engine into another project |
| `tests/` | The tests |

Run the tests with:

```text
python -m unittest discover -s tests
```
