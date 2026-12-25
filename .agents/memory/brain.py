"""The associative layer: neurons, synapses, recall, and live activity.

Files and memories are neurons. References between files are synapses, and files
that are repeatedly changed or used together grow learned synapses. Recall wakes
the neurons that match a query, then lets the activation spread to their neighbours.
"""

from __future__ import annotations

import json
import math
import posixpath
import re
from collections import Counter
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Any, Iterable

ACTIVITY_FILE = "activity.jsonl"
ACTIVITY_LIMIT = 2000
HALF_LIFE_DAYS = 14
CLAUDE_MEMORY = "claude-memory"  # discovery_source of notes Claude Code keeps itself
MAX_LOBES = 9
CLOSED = {"done", "completed", "cancelled"}
STOP_WORDS = set("""
about add after all also and any are because been before being build but can cannot change check code could create did does doing
done dont each edit ensure even every explain file files find fix for from get give going had has have help here how into its just keep know
let like look make many may more most much must need new not now one only other our out over please project put read remove run same
see should show some still such take tell than that the their them then there these they thing this those through try update use used using want was
way well were what when where which while who why will with work would write wrong yes you your
""".split())
FILE_TOKEN = re.compile(r"[\w@./-]*[\w-]\.[A-Za-z][A-Za-z0-9]{0,5}\b")


def tokens(text: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [word for word in re.findall(r"[^\W_]+", spaced.lower()) if len(word) > 2 and word not in STOP_WORDS]


def is_conversation(chat: dict[str, Any]) -> bool:
    """Codex stores its automated approval reviews as chats that only contain JSON verdicts."""
    return not str(chat.get("handoff", "")).startswith("{")


def _age_days(value: Any, now: datetime) -> float | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None: moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (now - moment).total_seconds() / 86400)


# ---- Activity -------------------------------------------------------------

def log_activity(memory_dir: Path, kind: str, ids: Iterable[str], session: str = "") -> None:
    """Append one event. Only neuron ids and a time are kept, never prompts or content."""
    event = {"t": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "kind": kind, "ids": list(ids), "s": session[:8]}
    if event["ids"]:
        with (memory_dir / ACTIVITY_FILE).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def read_activity(memory_dir: Path, after: str = "") -> list[dict[str, Any]]:
    path = memory_dir / ACTIVITY_FILE
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()[-ACTIVITY_LIMIT:]:
            try: event = json.loads(line)
            except json.JSONDecodeError: continue
            if isinstance(event, dict) and isinstance(event.get("ids"), list) and str(event.get("t", "")) > after: events.append(event)
    return events


def trim_activity(memory_dir: Path) -> None:
    # shortcut: an event appended during this rewrite is lost, lock the log if activity ever becomes a record of truth
    path = memory_dir / ACTIVITY_FILE
    if path.exists() and path.stat().st_size > ACTIVITY_LIMIT * 400:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()[-ACTIVITY_LIMIT // 2:]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---- Network --------------------------------------------------------------

def assign_lobes(paths: list[str]) -> dict[str, str]:
    """Group files by folder, opening up any folder that would swallow the brain."""
    groups: dict[str, list[str]] = {"": list(paths)}
    settled: dict[str, list[str]] = {}  # files that sit directly in a folder and cannot be split further
    while groups:
        name = max(groups, key=lambda key: len(groups[key]))
        if name and len(groups[name]) <= max(8, len(paths) * 0.3): break
        for path in groups.pop(name):
            rest = path[len(name):].lstrip("/")
            if "/" in rest: groups.setdefault(posixpath.join(name, rest.split("/", 1)[0]), []).append(path)
            else: settled.setdefault(name or "root", []).append(path)
    ranked = sorted([*groups.items(), *settled.items()], key=lambda pair: (-len(pair[1]), pair[0]))
    if len(ranked) > MAX_LOBES:
        ranked = ranked[:MAX_LOBES - 1] + [("other folders", [path for _, members in ranked[MAX_LOBES - 1:] for path in members])]
    return {path: name for name, members in ranked for path in members}


def _heat(data: dict[str, Any], activity: list[dict[str, Any]], now: datetime) -> dict[str, float]:
    """How recently and how often each neuron was used, from 0 to 1."""
    raw: Counter[str] = Counter()

    def warm(ids: Iterable[str], when: Any, amount: float) -> None:
        age = _age_days(when, now)
        if age is not None:
            for neuron in ids: raw[neuron] += amount * 0.5 ** (age / HALF_LIFE_DAYS)

    for commit in data.get("git", {}).get("commits", []):
        warm([item["path"] for item in commit.get("files", [])], commit.get("date"), 1)
    for entry in data.get("history", []):
        warm(entry.get("changed", []), entry.get("scanned_at"), 0.5)
    for event in activity:
        warm(event["ids"], event.get("t"), 0.5 if event.get("kind") == "edit" else 0.2)
    peak = max(raw.values(), default=0)
    return {neuron: round(math.sqrt(value / peak), 3) for neuron, value in raw.items()} if peak else {}


def _learned(data: dict[str, Any], activity: list[dict[str, Any]]) -> dict[tuple[str, str], int]:
    """Count how often two files were committed together or used in the same stretch of work."""
    together: Counter[tuple[str, str]] = Counter()
    for commit in data.get("git", {}).get("commits", []):
        paths = sorted({item["path"] for item in commit.get("files", [])})
        if len(paths) <= 15: together.update(combinations(paths, 2))  # sweeping commits say nothing about pairs
    recent: dict[str, list[str]] = {}
    for event in activity:
        if event.get("kind") not in {"read", "edit"}: continue
        window = recent.setdefault(event.get("s", ""), [])
        for path in event["ids"]:
            together.update(tuple(sorted((path, other))) for other in set(window[-4:]) - {path})
            window.append(path)
    return {pair: count for pair, count in together.items() if count >= 2}


def build_brain(data: dict[str, Any], activity: list[dict[str, Any]] | None = None, now: datetime | None = None) -> dict[str, Any]:
    activity, now = activity or [], now or datetime.now(timezone.utc)
    files = data.get("files", [])
    lobes = assign_lobes([item["path"] for item in files])
    heat = _heat(data, activity, now)
    neurons: list[dict[str, Any]] = [{
        "id": item["path"], "kind": "file", "label": item["name"], "lobe": lobes[item["path"]], "heat": heat.get(item["path"], 0),
        "language": item.get("language", ""), "size": item.get("size_bytes", 0), "symbols": item.get("symbols", []), "lines": item.get("lines", []), "modified": item.get("modified", ""),
    } for item in files]
    memories = [("decision", item, item.get("title", ""), item.get("rationale", "")) for item in data.get("decisions", [])]
    memories += [("task", item, item.get("title", ""), item.get("category", "")) for item in data.get("tasks", [])]
    memories += [("note", item, item.get("text", ""), "") for item in data.get("notes", [])]
    memories += [("note" if item.get("discovery_source") == CLAUDE_MEMORY else "chat", item, item.get("title", ""), item.get("handoff") or item.get("summary", "")) for item in data.get("chats", []) if is_conversation(item)]
    known = {item["path"] for item in files}
    names: dict[str, list[str]] = {}
    for path in known: names.setdefault(posixpath.basename(path), []).append(path)

    synapses: dict[tuple[str, str], dict[str, Any]] = {}

    def connect(source: str, target: str, kind: str, weight: float, count: int = 1) -> None:
        existing = synapses.get((source, target)) or synapses.get((target, source))
        if existing:
            existing["weight"] = round(existing["weight"] + weight, 2)
            if kind == "together": existing["count"] = count
        else:
            synapses[(source, target)] = {"source": source, "target": target, "kind": kind, "weight": round(weight, 2), "count": count}

    for edge in data.get("graph", {}).get("edges", []):
        if edge["source"] in known and edge["target"] in known: connect(edge["source"], edge["target"], edge["kind"], 1)
    for (first, second), count in _learned(data, activity).items():
        if first in known and second in known: connect(first, second, "together", min(1, count * 0.25), count)
    for kind, item, title, text in memories:
        neuron = f"{kind}:{item.get('id')}"
        neurons.append({
            "id": neuron, "kind": kind, "label": title, "lobe": "memory", "heat": heat.get(neuron, 0), "text": text,
            "status": item.get("status", ""), "agent": item.get("agent", ""), "created": item.get("updated_at") or item.get("created_at") or item.get("date") or "",
        })
        mentioned = list(item.get("files", []))
        for token in FILE_TOKEN.findall(f"{title} {text}"):
            token = token.replace("\\", "/")
            mentioned += [token] if token in known else names.get(posixpath.basename(token), []) if len(names.get(posixpath.basename(token), [])) == 1 else []
        for path in dict.fromkeys(mentioned):
            if path in known: connect(neuron, path, "about", 1)
    return {"neurons": neurons, "synapses": list(synapses.values())}


# ---- Recall ---------------------------------------------------------------

def from_source(neuron: dict[str, Any], source: str) -> bool:
    """Match the agent a memory came from. Memories kept in this project itself come from "project"."""
    return not source or (neuron["kind"] != "file" and (neuron.get("agent") or "project").lower() == source.lower())


def recall(brain: dict[str, Any], query: str, limit: int = 8, source: str = "") -> list[dict[str, Any]]:
    """Rank neurons by how well they match, plus what spreads to them from their neighbours."""
    neurons = brain["neurons"]
    index: dict[str, dict[int, float]] = {}
    for position, neuron in enumerate(neurons):
        path_words = tokens(posixpath.dirname(neuron["id"])) if neuron["kind"] == "file" else []
        fields = ((path_words, 1.0), (tokens(neuron.get("text", "")), 1.0), (tokens(" ".join(neuron.get("symbols", []))), 2.0), (tokens(neuron["label"]), 3.0))
        for words, weight in fields:
            for word in words:
                entry = index.setdefault(word, {})
                entry[position] = max(entry.get(position, 0), weight)

    direct: Counter[int] = Counter()
    matched: dict[int, list[str]] = {}
    terms: dict[int, set[str]] = {}
    named: set[int] = set()
    words = list(dict.fromkeys(tokens(query)))
    for word in words:
        found: dict[int, float] = {}
        titled: set[int] = set()
        near: list[str] = []
        for term, places in index.items():
            if term == word: closeness = 1.0
            elif min(len(term), len(word)) >= 4 and (term.startswith(word) or word.startswith(term)): closeness = 0.7
            else: continue
            near.append(term)
            for position, weight in places.items():
                found[position] = max(found.get(position, 0), weight * closeness)
                if term == word and weight == 3.0: titled.add(position)
        if not found or (len(neurons) > 12 and len(found) > len(neurons) * 0.4): continue  # too common to mean anything
        if len(titled) <= 3: named |= titled  # a distinctive name is enough on its own
        for term in near:
            for position in index[term]: terms.setdefault(position, set()).add(term)
        rarity = math.log(1 + len(neurons) / len(found))
        for position, weight in found.items():
            direct[position] += weight * rarity
            matched.setdefault(position, []).append(word)

    positions = {neuron["id"]: position for position, neuron in enumerate(neurons)}
    links: dict[int, list[tuple[int, float]]] = {}
    for synapse in brain["synapses"]:
        first, second = positions[synapse["source"]], positions[synapse["target"]]
        links.setdefault(first, []).append((second, synapse["weight"]))
        links.setdefault(second, []).append((first, synapse["weight"]))
    total, via, wave = Counter(direct), {}, dict(direct)
    for _ in range(2):
        spread: Counter[int] = Counter()
        for position, energy in wave.items():
            neighbours = links.get(position, [])
            for other, weight in neighbours:
                passed = energy * 0.35 * min(weight, 1.5) / math.sqrt(len(neighbours))
                if passed > spread[other] and other not in direct: via.setdefault(other, neurons[position]["id"])
                spread[other] += passed
        total.update(spread)
        wave = dict(spread)
    ranked = sorted((position for position in total if from_source(neurons[position], source)), key=lambda position: (-total[position] * (1 + 0.3 * neurons[position]["heat"]), neurons[position]["id"]))
    return [{
        **neurons[position], "score": round(total[position], 2), "matched": matched.get(position, []), "terms": sorted(terms.get(position, ())), "via": via.get(position, ""),
        "sure": len(matched.get(position, [])) >= max(1 if position in named else 2, len(words) * 0.15),
    } for position in ranked[:limit]]


def describe(item: dict[str, Any], width: int = 160) -> str:
    """One compact line per neuron, written for an agent's context window."""
    if item["kind"] == "file":
        symbols = list(zip(item.get("symbols", []), item.get("lines", [])))
        if "terms" in item:  # recalled: name only what matched, best first
            hits = {name: len(set(tokens(name)) & set(item["terms"])) for name, _ in symbols}
            symbols = sorted((symbol for symbol in symbols if hits[symbol[0]]), key=lambda symbol: -hits[symbol[0]])
        line = f"`{item['id']}`"
        for count, (name, lines) in enumerate(symbols[:6]):
            more = f"{', ' if count else ': '}{name} ({lines})"
            if len(line + more) > width: break  # half a line range would mislead
            line += more
    else:
        status = f" [{item['status']}]" if item.get("status") else ""
        body = re.sub(r"\s+", " ", f"{item['label']}: {item['text']}" if item.get("text") else item["label"])
        line = f"{item['kind']} #{item['id'].split(':', 1)[1]}{status} {body}" if not item.get("agent") else f"{item['kind']} ({item['agent']}) {body}"
    line = line if len(line) <= width else line[:width].rstrip() + "…"
    return line + (f" (linked to `{item['via']}`)" if item.get("via") else "")


# ---- View -----------------------------------------------------------------

def view_payload(data: dict[str, Any], activity: list[dict[str, Any]] | None = None, project_id: str = "") -> dict[str, Any]:
    """The trimmed, index-based form of the brain that the page draws."""
    brain = build_brain(data, activity)
    position = {neuron["id"]: index for index, neuron in enumerate(brain["neurons"])}

    def event(kind: str, when: str, title: str, meta: str, paths: list[str]) -> dict[str, Any]:
        return {"kind": kind, "t": when, "title": title, "meta": meta, "total": len(paths), "n": [position[path] for path in paths if path in position]}

    git = data.get("git", {})
    events = [event("commit", item.get("date", ""), item.get("subject", ""), f"{item.get('short_hash', '')} by {item.get('author', '')}", [file["path"] for file in item.get("files", [])]) for item in git.get("commits", [])]
    events += [event("push", item.get("date", ""), item.get("action", "Push"), f"{item.get('commit', '')[:7]} to {item.get('ref', '')}", []) for item in git.get("pushes", [])]
    for item in data.get("history", []):
        counts = ", ".join(f"{len(item.get(key, []))} {key}" for key in ("added", "changed", "removed") if item.get(key))
        events.append(event("scan", item.get("scanned_at", ""), "Files changed on disk", counts or "First scan", item.get("added", []) + item.get("changed", []) + item.get("removed", [])))
    project = data.get("project", {})
    return {
        "id": project_id,
        "project": {key: project.get(key) for key in ("display_name", "name", "description", "last_scanned", "tech_stack")},
        "branch": git.get("branch", ""), "truncated": bool(data.get("summary", {}).get("scan_truncated")),
        "neurons": brain["neurons"],
        "synapses": [[position[item["source"]], position[item["target"]], item["kind"], item["weight"], item["count"]] for item in brain["synapses"]],
        "events": sorted((item for item in events if item["t"]), key=lambda item: item["t"]),
        "agents": [{key: agent.get(key) for key in ("name", "connected", "instruction_file")} for agent in data.get("agent_catalog", [])],
    }


def render_page(payload: dict[str, Any], projects: list[dict[str, Any]]) -> str:
    template = Path(__file__).with_name("brain.html").read_text(encoding="utf-8")
    encoded = json.dumps({"brain": payload, "projects": projects}, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("/*BRAIN_DATA*/null", encoded, 1)
