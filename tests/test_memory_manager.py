import http.client
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

MEMORY_SOURCE = Path(__file__).parents[1] / ".agents" / "memory"
sys.path.insert(0, str(MEMORY_SOURCE))
import brain
import memory_manager
import server


class ProjectMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "main.py").write_text("print('hello')\n", encoding="utf-8")
        (self.root / "README.md").write_text("# Sample\n", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_scan_builds_agent_context_and_dashboard(self):
        data = memory_manager.scan(self.root, description="A sample project")
        self.assertEqual(data["summary"]["file_count"], 2)
        self.assertIn("Python", data["project"]["tech_stack"])
        self.assertIn("src/main.py", data["entrypoints"])
        self.assertTrue((self.root / ".agents/memory/context.md").exists())
        self.assertTrue((self.root / ".agents/memory/visualizer.html").exists())
        dashboard = (self.root / ".agents/memory/visualizer.html").read_text(encoding="utf-8")
        self.assertNotIn("/*BRAIN_DATA*/", dashboard)
        self.assertIn('"id":"src/main.py"', dashboard)
        self.assertEqual(len(data["agent_catalog"]), 8)

    def test_scans_detailed_git_commit_history(self):
        subprocess.run(["git", "init", str(self.root)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.root), "add", "README.md", "src/main.py"], check=True, capture_output=True)
        subprocess.run([
            "git", "-C", str(self.root), "-c", "user.name=Memory Test",
            "-c", "user.email=memory@example.test", "commit", "-m", "Add sample files",
        ], check=True, capture_output=True)
        data = memory_manager.scan(self.root)
        self.assertTrue(data["git"]["is_repository"])
        self.assertEqual(data["git"]["commits"][0]["subject"], "Add sample files")
        self.assertIn("README.md", {item["path"] for item in data["git"]["commits"][0]["files"]})
        with mock.patch.object(memory_manager.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 20)):
            self.assertEqual(memory_manager.scan(self.root)["git"]["commits"], data["git"]["commits"])

    def test_scan_preserves_durable_records(self):
        memory_manager.scan(self.root)
        task = memory_manager.add_record(self.root, "tasks", {"title": "Ship it", "status": "pending"})
        memory_manager.add_record(self.root, "decisions", {"title": "Keep Python", "rationale": "No dependencies"})
        memory_manager.scan(self.root)
        data = memory_manager.load_memory(self.root)
        self.assertEqual(data["tasks"][0]["title"], "Ship it")
        self.assertEqual(data["decisions"][0]["title"], "Keep Python")
        memory_manager.update_task(self.root, task["id"], "done")
        self.assertEqual(memory_manager.load_memory(self.root)["tasks"][0]["status"], "done")

    def test_ignore_files_and_generated_outputs(self):
        (self.root / "secret.txt").write_text("not indexed", encoding="utf-8")
        (self.root / ".memoryignore").write_text("secret.txt\n", encoding="utf-8")
        (self.root / "src" / ".uv-cache").mkdir()
        (self.root / "src" / ".uv-cache" / "package.py").write_text("", encoding="utf-8")
        first = memory_manager.scan(self.root)
        second = memory_manager.scan(self.root)
        paths = {item["path"] for item in second["files"]}
        self.assertNotIn("secret.txt", paths)
        self.assertNotIn("src/.uv-cache/package.py", paths)
        real = Path.read_text
        with mock.patch.object(Path, "read_text", autospec=True, side_effect=[PermissionError("busy"), real(self.root / ".agents/memory/memory.json", encoding="utf-8")]):
            self.assertEqual(memory_manager.load_memory(self.root)["schema_version"], 5)
        self.assertNotIn(".agents/memory/memory.json", paths)
        self.assertEqual(first["summary"]["file_count"], second["summary"]["file_count"])

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def edges(self, data):
        return {(edge["source"], edge["target"]) for edge in data["graph"]["edges"]}

    def test_resolves_references_across_languages(self):
        self.write("src/utils.py", "VALUE = 1\n")
        self.write("src/main.py", "from . import utils\nimport json\n")
        self.write("tools/json.py", "")
        self.write("web/src/app.ts", 'import { a } from "./lib/api";\nimport b from "@/shared/button";\nimport c from "./esm.js";\nimport React from "react";\n')
        self.write("web/src/lib/api.ts", 'export * from "../shared/button";\n')
        self.write("web/src/shared/button.tsx", "export const Button = () => null;\n")
        self.write("web/src/esm.ts", "")
        self.write("backend/app/db.py", "def connect(): pass\n")
        self.write("backend/app/api.py", "from app.db import connect\n")
        self.write("jvm/src/com/acme/User.java", "")
        self.write("jvm/src/com/acme/Shop.java", "import com.acme.User;\n")
        self.write("docs/guide.md", "[code](../src/utils.py)\n")
        self.write("broken.py", "import src.utils\ndef (:\n")
        data = memory_manager.scan(self.root)
        self.assertEqual(self.edges(data), {
            ("src/main.py", "src/utils.py"), ("web/src/app.ts", "web/src/lib/api.ts"), ("web/src/app.ts", "web/src/shared/button.tsx"),
            ("web/src/app.ts", "web/src/esm.ts"), ("web/src/lib/api.ts", "web/src/shared/button.tsx"), ("backend/app/api.py", "backend/app/db.py"),
            ("jvm/src/com/acme/Shop.java", "jvm/src/com/acme/User.java"), ("docs/guide.md", "src/utils.py"), ("broken.py", "src/utils.py"),
        })
        symbols = {item["path"]: item["symbols"] for item in data["files"]}
        self.assertEqual(symbols["backend/app/db.py"], ["connect"])
        self.assertEqual(symbols["web/src/shared/button.tsx"], ["Button"])

    def test_lobes_open_up_folders_that_hold_everything(self):
        paths = ["readme.md", *(f"repo/apps/{app}/src/{part}/{n}.ts" for app in ("web", "api") for part in ("ui", "data") for n in range(20)), *(f"extra{n}/a.ts" for n in range(12))]
        lobes = brain.assign_lobes(paths)
        self.assertEqual(set(lobes), set(paths))
        self.assertEqual(lobes["repo/apps/web/src/ui/1.ts"], "repo/apps/web/src/ui")
        self.assertLessEqual(len(set(lobes.values())), brain.MAX_LOBES)
        self.assertEqual(lobes["extra9/a.ts"], "other folders")

    def test_related_shows_neighbours_and_memories(self):
        self.write("src/utils.py", "VALUE = 1\n")
        self.write("src/main.py", "from . import utils\n")
        memory_manager.scan(self.root)
        memory_manager.add_record(self.root, "notes", {"text": "Values are frozen"}, ["utils.py"])
        result = memory_manager.related(self.root, "./main.py")
        self.assertEqual([item["id"] for item in result["neurons"]], ["src/utils.py"])
        deeper = memory_manager.related(self.root, "src/main.py", depth=2)
        self.assertEqual([item["id"] for item in deeper["neurons"]], ["note:1", "src/utils.py"])
        with self.assertRaises(SystemExit): memory_manager.related(self.root, "missing.py")

    def test_incremental_scan_reuses_unchanged_files(self):
        self.write("src/utils.py", "VALUE = 1\n")
        self.write("src/main.py", "from . import utils\n")
        first = memory_manager.scan(self.root)
        second = memory_manager.scan(self.root)
        self.assertEqual(second["summary"]["reused_files"], second["summary"]["file_count"])
        self.assertEqual(second["graph"]["edges"], first["graph"]["edges"])
        self.write("src/main.py", "print('no import')\n")
        changed = memory_manager.scan(self.root)
        self.assertEqual(changed["summary"]["reused_files"], changed["summary"]["file_count"] - 1)
        self.assertEqual(changed["graph"]["edges"], [])
        self.assertEqual(memory_manager.scan(self.root, full_scan=True)["summary"]["reused_files"], 0)

    def test_git_decides_which_files_exist(self):
        subprocess.run(["git", "init", str(self.root)], check=True, capture_output=True)
        self.write("app/.gitignore", "local/\n")
        self.write("app/local/private.py", "")
        self.write("app/tool.dll", "")
        self.write("app/ünïcode.py", "")
        paths = {item["path"] for item in memory_manager.scan(self.root)["files"]}
        self.assertEqual(paths, {"README.md", "src/main.py", "app/.gitignore", "app/ünïcode.py"})

    def test_older_store_keeps_memories_and_gains_symbols(self):
        data = memory_manager.scan(self.root)
        data.update({"schema_version": 4, "notes": [{"id": 1, "text": "Keep me"}], "decisions": [{"id": 1, "title": "Old", "rationale": "Reason"}]})
        data["graph"]["nodes"] = [{"id": "src/main.py"}]
        data["git"]["remotes"] = [{"name": "origin", "url": "https://user:token@example.test"}]
        for item in data["files"]: item.pop("refs"), item.pop("symbols")
        data.pop("chat_sources")
        store = self.root / ".agents/memory/memory.json"
        store.write_text(json.dumps(data), encoding="utf-8")
        report = memory_manager.doctor(self.root)
        self.assertFalse(report["ok"])
        self.assertIn("upgrade schema 4 to 5", report["issues"])
        self.write("src/main.py", "def start(): pass\n")
        self.assertTrue(memory_manager.doctor(self.root, repair=True)["ok"])
        self.assertTrue((self.root / ".agents/memory/memory.json.bak").exists())
        migrated = memory_manager.scan(self.root)
        self.assertEqual((migrated["schema_version"], migrated["notes"][0]["text"], migrated["decisions"][0]["title"]), (5, "Keep me", "Old"))
        self.assertIn("start", next(item for item in migrated["files"] if item["path"] == "src/main.py")["symbols"])
        self.assertNotIn("token", store.read_text(encoding="utf-8"))

    def test_recall_ranks_matches_then_neighbours(self):
        self.write("src/auth_token.py", "def refresh_session(): pass\n")
        self.write("src/main.py", "from . import auth_token\n")
        memory_manager.scan(self.root)
        memory_manager.add_record(self.root, "decisions", {"title": "Rotate tokens daily", "rationale": "Limits leaks"})
        network = memory_manager.live_brain(self.root)
        found = brain.recall(network, "where do we refresh the auth token?")
        self.assertEqual(found[0]["id"], "src/auth_token.py")
        self.assertIn("decision:1", {item["id"] for item in found})
        neighbour = next(item for item in found if item["id"] == "src/main.py")
        self.assertEqual(neighbour["via"], "src/auth_token.py")
        self.assertFalse(neighbour["sure"])
        self.assertEqual(brain.recall(network, "ok, do it please"), [])

    def test_recall_points_at_lines(self):
        filler = "".join(f"def helper{n}(): pass\n" for n in range(60))
        self.write("src/store.py", filler + "def redact_secret():\n    return 1\n")
        self.write("src/view.ts", "// top\n\n  export class RedactPanel {}\nexport const RedactButton = 1;\n")
        self.write("src/main.py", "from . import store\ndef unrelated(): pass\n")
        memory_manager.scan(self.root)

        def recalled(query, width=240):
            return {item["id"]: brain.describe(item, width) for item in brain.recall(memory_manager.live_brain(self.root), query)}

        found = recalled("secret redaction")
        self.assertEqual(found["src/store.py"], "`src/store.py`: redact_secret (61-62)")
        self.assertEqual(found["src/view.ts"], "`src/view.ts`: RedactPanel (3), RedactButton (4)")
        self.assertNotIn("unrelated", found["src/main.py"])  # only a neighbour, so none of its names are offered
        self.assertEqual(recalled("redaction", 35)["src/view.ts"], "`src/view.ts`: RedactPanel (3)")
        self.write("src/store.py", "# moved\n" + filler + "def redact_secret():\n    return 1\n")
        self.assertIn("(62-63)", recalled("secret redaction")["src/store.py"])  # edited since the scan
        (self.root / "src/store.py").unlink()
        self.assertNotIn("src/store.py", recalled("secret redaction"))
        with self.assertRaises(SystemExit): memory_manager.related(self.root, "src/store.py")

    def test_files_used_together_grow_a_synapse(self):
        self.write("src/other.py", "")
        memory_manager.scan(self.root)
        directory = self.root / ".agents/memory"
        for _ in range(3):
            brain.log_activity(directory, "edit", ["src/main.py"], "one")
            brain.log_activity(directory, "edit", ["src/other.py"], "one")
        kinds = {(item["source"], item["target"]): item["kind"] for item in memory_manager.live_brain(self.root)["synapses"]}
        self.assertEqual(kinds[("src/main.py", "src/other.py")], "together")

    def test_connecting_claude_keeps_existing_settings(self):
        self.write(".claude/settings.json", json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}))
        memory_manager.enable_agent(self.root, "claude")
        memory_manager.enable_agent(self.root, "claude")
        settings = json.loads((self.root / ".claude/settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["model"], "opus")
        self.assertEqual([len(settings["hooks"][event]) for event in memory_manager.CLAUDE_HOOKS], [1, 1, 1, 2])
        self.write(".claude/settings.json", "{ not json")
        with self.assertRaises(SystemExit): memory_manager.enable_agent(self.root, "claude")
        self.assertEqual((self.root / ".claude/settings.json").read_text(encoding="utf-8"), "{ not json")

    def test_claude_hooks_brief_recall_and_log(self):
        directory = self.root / ".agents/memory"
        directory.mkdir(parents=True)
        for name in ("memory_manager.py", "relation_graph.py", "brain.py", "brain.html", "memory_hook.py"): shutil.copy2(MEMORY_SOURCE / name, directory / name)
        self.write("src/billing_invoice.py", "def total(): pass\n")

        def hook(mode, event):
            return subprocess.run([sys.executable, str(directory / "memory_hook.py"), mode], input=json.dumps(event).encode(), capture_output=True)

        briefing = hook("session", {"source": "startup"})
        self.assertEqual(briefing.returncode, 0, briefing.stderr)
        self.assertTrue(briefing.stdout.startswith(b"# Project memory"))
        self.assertLess(len(briefing.stdout), 10_000)
        self.assertIn(b"src/billing_invoice.py", hook("prompt", {"prompt": "fix the billing invoice \u2013 now", "session_id": "abc"}).stdout)
        self.assertEqual(hook("prompt", {"prompt": "fix the billing invoice", "session_id": "abc"}).stdout, b"")  # this chat already has it
        self.assertEqual(hook("session", {"source": "resume"}).stdout, b"")
        self.assertEqual(hook("prompt", {"prompt": "yes, go ahead"}).stdout, b"")
        self.assertEqual(hook("prompt", {"prompt": "<task-notification> billing invoice finished"}).stdout, b"")
        self.assertEqual(hook("tool", {"tool_name": "Edit", "tool_input": {"file_path": str(self.root / "src" / "main.py")}, "session_id": "abc"}).returncode, 0)
        hook("tool", {"tool_name": "Read", "tool_input": {"file_path": str(Path(self.root).parent / "outside.py")}})
        events = brain.read_activity(directory)
        self.assertEqual([(event["kind"], event["ids"][0]) for event in events], [("recall", "src/billing_invoice.py"), ("edit", "src/main.py")])
        self.assertNotIn("invoice \u2013 now", (directory / "activity.jsonl").read_text(encoding="utf-8"))
        (directory / "memory.json").write_text("{ broken", encoding="utf-8")
        self.assertEqual(hook("prompt", {"prompt": "billing invoice"}).returncode, 1)

    def test_background_scans_never_lose_a_memory(self):
        memory_manager.scan(self.root)
        scans = [threading.Thread(target=memory_manager.scan, args=(self.root,)) for _ in range(3)]
        notes = [threading.Thread(target=memory_manager.add_record, args=(self.root, "notes", {"text": str(number)})) for number in range(6)]
        for thread in scans + notes: thread.start()
        for thread in scans + notes: thread.join()
        self.assertEqual({note["text"] for note in memory_manager.load_memory(self.root)["notes"]}, {str(number) for number in range(6)})

    def test_server_recalls_remembers_and_refuses_other_sites(self):
        memory_manager.scan(self.root)
        live = server.Server(("127.0.0.1", 0), None)
        port = live.server_address[1]
        live.RequestHandlerClass = server.make_handler(self.root, port)
        threading.Thread(target=live.serve_forever, daemon=True).start()

        def request(method, path, body=None, **headers):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            connection.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json", "Host": f"localhost:{port}", **headers})
            response = connection.getresponse()
            text = response.read().decode("utf-8")
            connection.close()
            return response.status, text

        try:
            self.assertEqual(request("GET", "/")[0], 200)
            self.assertEqual(json.loads(request("GET", "/api/recall?q=main")[1])[0]["id"], "src/main.py")
            self.assertEqual(request("POST", "/api/memory", {"kind": "task", "title": "Ship", "files": ["src/main.py"]})[0], 201)
            self.assertEqual(request("POST", "/api/task", {"id": "1", "status": "done"})[0], 200)
            task = memory_manager.load_memory(self.root)["tasks"][0]
            self.assertEqual((task["status"], task["files"]), ("done", ["src/main.py"]))
            for status, answer in ((400, request("POST", "/api/memory", {"kind": "decision", "title": "No reason"})), (400, request("POST", "/api/memory", {"kind": "note", "title": "x", "files": ["nope.py"]})),
                                   (403, request("GET", "/api/brain", Host="evil.test")), (403, request("POST", "/api/memory", {"kind": "note", "title": "x"}, Origin="https://evil.test")),
                                   (404, request("GET", "/memory.json")), (404, request("GET", "/projects/../memory.js"))):
                self.assertEqual(answer[0], status, answer[1])
            self.assertEqual(memory_manager.load_memory(self.root)["notes"], [])
        finally:
            live.shutdown()
            live.server_close()

    def test_records_dated_change_history(self):
        memory_manager.scan(self.root)
        (self.root / "src" / "main.py").write_text("print('changed')\n", encoding="utf-8")
        data = memory_manager.scan(self.root)
        self.assertGreaterEqual(len(data["history"]), 2)
        self.assertIn("src/main.py", data["history"][-1]["changed"])

    def test_enables_agents_and_imports_chat_metadata(self):
        memory_manager.scan(self.root)
        agent = memory_manager.enable_agent(self.root, "codex")
        self.assertEqual(agent["name"], "Codex")
        self.assertIn("recall", (self.root / "AGENTS.md").read_text(encoding="utf-8"))
        custom = memory_manager.register_agent(self.root, "Local Agent", ".local-agent/instructions.md")
        self.assertEqual(custom["instruction_file"], ".local-agent/instructions.md")
        self.assertTrue((self.root / ".local-agent/instructions.md").exists())
        transcript = self.root / "chat.jsonl"
        transcript.write_text('{"role":"user","text":"hello"}\n', encoding="utf-8")
        chat = memory_manager.import_chat(self.root, transcript, "Claude", "Architecture chat", "Selected the service boundary")
        self.assertEqual(chat["line_count"], 1)
        stored = memory_manager.load_memory(self.root)
        self.assertEqual(stored["chats"][0]["summary"], "Selected the service boundary")
        self.assertNotIn("hello", str(stored["chats"][0]))

    def test_discovers_codex_chat_metadata_by_project_path(self):
        memory_manager.scan(self.root)
        codex_home = self.root / "codex-home"
        session_dir = codex_home / "sessions" / "2026" / "11" / "08"
        session_dir.mkdir(parents=True)
        session_id = "test-session-123"
        (codex_home / "session_index.jsonl").write_text(json.dumps({
            "id": session_id, "thread_name": "Improve sample project", "updated_at": "2026-11-08T10:00:00Z",
        }) + "\n", encoding="utf-8")
        session_file = session_dir / f"rollout-{session_id}.jsonl"
        session_file.write_text("\n".join([
            json.dumps({"timestamp": "2026-11-08T09:00:00Z", "type": "session_meta", "payload": {"id": session_id, "cwd": str(self.root), "timestamp": "2026-11-08T09:00:00Z"}}),
            json.dumps({"type": "response_item", "payload": {"role": "user", "content": "private transcript text"}}),
            json.dumps({"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "Implemented the parser and passed tests. api_key=supersecret and \"password\": \"super secret two\""}}),
        ]) + "\n", encoding="utf-8")
        records = memory_manager.sync_codex_chats(self.root, codex_home)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "Improve sample project")
        stored = memory_manager.load_memory(self.root)
        self.assertEqual(stored["chats"][0]["agent"], "Codex")
        self.assertFalse(stored["chats"][0]["transcript_stored"])
        self.assertIn("Implemented the parser", stored["chats"][0]["handoff"])
        self.assertIn("[redacted]", stored["chats"][0]["handoff"])
        self.assertNotIn("supersecret", json.dumps(stored["chats"]))
        self.assertNotIn("secret two", json.dumps(stored["chats"]))
        self.assertNotIn("private transcript text", json.dumps(stored["chats"]))
        context = (self.root / ".agents/memory/context.md").read_text(encoding="utf-8")
        self.assertIn("Earlier chats", context)
        self.assertIn("Implemented the parser", context)
        refreshed = memory_manager.scan(self.root)
        self.assertEqual(len([chat for chat in refreshed["chats"] if chat["agent"] == "Codex"]), 1)
        session_file.unlink()  # Codex cleans up old sessions; the memory of them must stay
        self.assertIn("Implemented the parser", memory_manager.scan(self.root)["chats"][0]["handoff"])

    def test_claude_memory_is_imported_and_filtered_by_source(self):
        memory_manager.scan(self.root)
        folder = self.root / "claude-home/projects" / "".join(letter if letter.isascii() and letter.isalnum() else "-" for letter in str(self.root.resolve()))
        self.write(str(folder / "memory/MEMORY.md"), "- [Index](parser-rule.md)\n")
        self.write(str(folder / "memory/parser-rule.md"), '---\nname: parser-rule\ndescription: "Keep the parser \\"pure\\""\nmetadata:\n  type: feedback\n---\n\nSee main.py. password=hunter2\n')

        def turn(text, **extra): return json.dumps({"type": "assistant", "cwd": str(self.root), "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}, **extra})
        title = json.dumps({"type": "custom-title", "customTitle": "Parser work"})
        self.write(str(folder / "one.jsonl"), "\n".join([json.dumps({"type": "user", "cwd": str(self.root), "message": {"content": "private parser prompt"}}), turn("Parser rebuilt."), turn("Helper parser chatter", isSidechain=True), title]) + "\n")
        self.write(str(folder / "two.jsonl"), turn("Other parser project", cwd=str(self.root.parent)) + "\n")  # its folder name maps to the same slug
        self.assertEqual(len(memory_manager.sync_claude(self.root, self.root / "claude-home")), 2)
        memory_manager.add_record(self.root, "decisions", {"title": "Parser stays small", "rationale": "Speed"})
        transcript = self.root / "gpt.txt"
        transcript.write_text("x", encoding="utf-8")
        memory_manager.import_chat(self.root, transcript, "ChatGPT", "Parser ideas", "Compared parser designs")

        stored = json.dumps(memory_manager.load_memory(self.root)["chats"])
        for private in ("hunter2", "private parser prompt", "Helper parser", "Other parser"): self.assertNotIn(private, stored)
        network = memory_manager.live_brain(self.root)
        note = next(item for item in network["neurons"] if item["id"] == "note:claude-memory-parser-rule")
        self.assertIn('Keep the parser "pure"', note["text"])
        self.assertIn((note["id"], "src/main.py"), {(item["source"], item["target"]) for item in network["synapses"]})
        found = {source: {item["id"] for item in brain.recall(network, "parser", 8, source)} for source in ("claude", "ChatGPT", "project", "nobody")}
        self.assertEqual(found, {"claude": {note["id"], "chat:claude-one"}, "ChatGPT": {"chat:1"}, "project": {"decision:1"}, "nobody": set()})

        data = memory_manager.scan(self.root)
        self.assertIn("- **parser-rule**: Keep the parser", memory_manager.render_context(data))
        self.assertNotIn("- **parser-rule**", memory_manager.render_context(data, for_claude=True))
        (folder / "memory/parser-rule.md").unlink()
        (folder / "one.jsonl").unlink()
        self.assertEqual({chat["title"] for chat in memory_manager.scan(self.root)["chats"]}, {"Parser work", "Parser ideas"})  # deleted note goes, old chat stays

    def test_tracks_another_project_from_its_memory(self):
        memory_manager.scan(self.root, display_name="Primary")
        with tempfile.TemporaryDirectory() as other_temp:
            other = Path(other_temp)
            (other / "app.py").write_text("print('other')\n", encoding="utf-8")
            memory_manager.scan(other, display_name="Other project")
            record = memory_manager.track_projects(self.root, [{"path": str(other)}])[0]
            self.assertEqual((record["name"], record["file_count"]), ("Other project", 1))
            self.assertIn("app.py", (self.root / ".agents/memory/projects" / f"{record['id']}.js").read_text(encoding="utf-8"))
            self.assertEqual({item["name"] for item in memory_manager.scan(self.root)["projects"]}, {"Primary", "Other project"})
            self.assertEqual([item["path"] for item in memory_manager.load_memory(self.root)["files"] if "projects/" in item["path"]], [])

    def test_syncs_and_deduplicates_project_manifest(self):
        memory_manager.scan(self.root)
        with tempfile.TemporaryDirectory() as other_temp:
            other = Path(other_temp)
            manifest = self.root / "projects.local.json"
            manifest.write_text(json.dumps({"projects": [
                {"projectId": "one", "label": "First label", "path": str(other)},
                {"projectId": "two", "label": "Updated label", "path": str(other)},
            ]}), encoding="utf-8")
            records = memory_manager.sync_projects(self.root, manifest)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["name"], "Updated label")
            self.assertTrue((self.root / ".agents/memory/projects/two.js").exists())
            self.assertFalse((other / ".agents").exists())


if __name__ == "__main__":
    unittest.main()
