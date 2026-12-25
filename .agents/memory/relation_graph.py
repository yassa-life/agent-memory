"""Index project files and resolve how they reference each other.

File contents are read to find symbol names and references, then discarded. Only
paths, sizes, hashes, symbol names with their lines, and references reach the memory store.
"""

from __future__ import annotations

import ast
import hashlib
import os
import posixpath
import re
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

LANGUAGES = {
    ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
    ".cs": "C#", ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP", ".swift": "Swift",
    ".c": "C", ".h": "C", ".cc": "C++", ".cpp": "C++", ".hpp": "C++", ".html": "HTML", ".xml": "XML",
    ".css": "CSS", ".scss": "SCSS", ".vue": "Vue", ".svelte": "Svelte", ".md": "Markdown",
    ".json": "JSON", ".yaml": "YAML", ".yml": "YAML", ".toml": "TOML",
}
FAMILIES = {
    ".py": "python", ".html": "markup", ".xml": "markup", ".css": "css", ".scss": "css", ".md": "markdown",
    **dict.fromkeys((".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte"), "javascript"),
    **dict.fromkeys((".java", ".kt", ".kts"), "java"),
    **dict.fromkeys((".c", ".cc", ".cpp", ".h", ".hpp"), "c"),
}
# What a reference without an extension may point at, in order of preference.
SUFFIXES = {
    "python": (".py", "/__init__.py"),
    "javascript": tuple(
        [ext for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte", ".json", ".css", ".scss")]
        + [f"/index{ext}" for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue")]
    ),
    "java": (".java", ".kt"),
    "css": (".css", ".scss"),
}
REFERENCES = {
    "python": [("import", re.compile(r"^\s*(?:from|import)\s+([\w.]+)", re.M))],  # only when ast cannot parse it
    "javascript": [
        ("import", re.compile(r"\bfrom\s*[\"']([^\"'\n]+)[\"']")),
        ("import", re.compile(r"\b(?:import|require)\s*\(?\s*[\"']([^\"'\n]+)[\"']")),
    ],
    "markup": [("asset", re.compile(r"(?:src|href)\s*=\s*[\"']([^\"'#?\n]+)[\"'#?]", re.I))],
    "css": [
        ("import", re.compile(r"@(?:import|use|forward)\s+(?:url\()?\s*[\"']?([^\"')\s;]+)", re.I)),
        ("asset", re.compile(r"url\(\s*[\"']?([^\"')\n]+)", re.I)),
    ],
    "markdown": [("link", re.compile(r"!?\[[^\]\n]*\]\(([^)#?\s]+)"))],
    "java": [("import", re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)", re.M))],
    "c": [("include", re.compile(r"^\s*#include\s*[\"<]([^\">\n]+)[\">]", re.M))],
}
QUOTED_PATH = re.compile(r"[\"'`]([\w@./-]*[\w-]\.[A-Za-z][A-Za-z0-9]{0,5})[\"'`]")
SYMBOLS = re.compile(
    r"^[ \t]*(?:(?:export|default|public|private|protected|internal|static|final|abstract|async|sealed|open|data|pub(?:\([^)]*\))?)\s+)*"
    r"(?:class|interface|enum|struct|trait|record|object|function\*?|func|fun|fn|def|module|type)\s+(?:\([^)\n]*\)\s*)?([A-Za-z_$][\w$]*)"
    r"|^(?:export\s+)?const\s+([A-Z][A-Za-z0-9]*[a-z]\w*|use[A-Z]\w*)\s*[:=]", re.M)
MAX_READ_BYTES = 1_000_000
FULL_HASH_BYTES = 2_000_000
OPAQUE_READ_BYTES = 64_000
MAX_SYMBOLS = 500
MAX_REFERENCES = 400


def _extract_python(text: str) -> tuple[dict[str, str], list[tuple[str, str]]] | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    symbols: dict[str, str] = {}
    references: list[tuple[str, str]] = []
    for node in ast.walk(tree):  # breadth first, so top-level names come first
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("__"):
                symbols.setdefault(node.name, f"{node.lineno}-{node.end_lineno}")
        elif isinstance(node, ast.Import):
            references += [("import", alias.name.replace(".", "/")) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = "" if not node.level else "./" if node.level == 1 else "../" * (node.level - 1)
            module = base + (node.module or "").replace(".", "/")
            references += [("import", module if alias.name == "*" else posixpath.join(module, alias.name)) for alias in node.names]
    return symbols, references


def _match_symbols(text: str) -> dict[str, str]:
    """Without a parser only the first line of a definition is known."""
    symbols: dict[str, str] = {}
    line, position = 1, 0
    for match in SYMBOLS.finditer(text):
        start = match.start(match.lastindex)
        line, position = line + text.count("\n", position, start), start
        symbols.setdefault(match[match.lastindex], str(line))
    return symbols


def extract(text: str, extension: str) -> tuple[dict[str, str], list[list[str]]]:
    """Return the names a file defines with their lines, and the raw references it makes."""
    family = FAMILIES.get(extension)
    parsed = _extract_python(text) if family == "python" else None
    if parsed:
        symbols, references = parsed
    else:
        code = extension in LANGUAGES and family not in {"markup", "css", "markdown"} and extension not in {".json", ".yaml", ".yml", ".toml"}
        symbols = _match_symbols(text) if code else {}
        references = [(kind, match) for kind, pattern in REFERENCES.get(family or "", []) for match in pattern.findall(text)]
        if family in {"python", "java"}:
            references = [(kind, ref.replace(".", "/")) for kind, ref in references]
        if family == "javascript":  # a bare name such as "react" is a package, not a project file
            references = [(kind, ref) for kind, ref in references if "/" in ref]
    references += [("path", match) for match in QUOTED_PATH.findall(text)]
    local = [ref for ref in dict.fromkeys(references) if not re.match(r"(?:[a-z][a-z0-9+.-]*:|//|#)", ref[1], re.I)]
    return dict(list(symbols.items())[:MAX_SYMBOLS]), [list(ref) for ref in local[:MAX_REFERENCES]]


def _read(path: Path, size: int, modified_ns: int) -> tuple[str, bytes | None]:
    """Return a content signature and, for files small enough to parse, the bytes."""
    if path.suffix.lower() not in LANGUAGES and size > OPAQUE_READ_BYTES:  # images and archives are never opened
        return hashlib.sha256(f"{size}:{modified_ns}".encode()).hexdigest()[:16], None
    if size <= FULL_HASH_BYTES:
        content = path.read_bytes()
        return hashlib.sha256(content).hexdigest()[:16], content if size <= MAX_READ_BYTES else None
    digest = hashlib.sha256(f"{size}:{modified_ns}".encode())
    with path.open("rb") as handle:
        digest.update(handle.read(65536))
        handle.seek(size - 65536)
        digest.update(handle.read(65536))
    return digest.hexdigest()[:16], None


def scan_files(root: Path, paths: Iterable[str], previous: Iterable[dict[str, Any]] = (), full: bool = False) -> tuple[list[dict[str, Any]], int]:
    """Index paths, reusing every record whose size and modification time match."""
    cache = {} if full else {item.get("path"): item for item in previous if isinstance(item, dict) and "refs" in item and "lines" in item}
    files: list[dict[str, Any]] = []
    reused = 0
    for relative in paths:
        path = root / relative
        extension = path.suffix.lower()
        try:
            stat = path.stat()
            cached = cache.get(relative)
            if cached and cached.get("size_bytes") == stat.st_size and cached.get("modified_ns") == stat.st_mtime_ns:
                files.append(cached)
                reused += 1
                continue
            signature, content = _read(path, stat.st_size, stat.st_mtime_ns)
        except OSError:
            continue
        symbols, refs = extract(content.decode("utf-8", "ignore"), extension) if content and extension in LANGUAGES else ({}, [])
        files.append({
            "path": relative, "name": path.name, "extension": extension,
            "language": LANGUAGES.get(extension, extension.lstrip(".").upper() or "File"),
            "module": relative.split("/", 1)[0] if "/" in relative else "root",
            "size_bytes": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "modified_ns": stat.st_mtime_ns, "signature": signature, "symbols": list(symbols), "lines": list(symbols.values()), "refs": refs,
        })
    return files, reused


def _match(base: str, suffixes: tuple[str, ...], known: set[str]) -> str | None:
    base = posixpath.normpath(base)
    candidates = [base] + [base + suffix for suffix in suffixes]
    stem, extension = posixpath.splitext(base)
    if extension in {".js", ".jsx", ".mjs"}:  # TypeScript sources import their compiled names
        candidates += [stem + ".ts", stem + ".tsx"]
    return next((path for path in candidates if path in known), None)


def _resolve(source: str, kind: str, ref: str, known: set[str], by_name: dict[str, list[str]]) -> str | None:
    family = FAMILIES.get(posixpath.splitext(source)[1].lower(), "")
    suffixes = SUFFIXES.get(family, ()) if kind != "path" else ()
    parent = posixpath.dirname(source)
    if ref.startswith("/"):
        bases = [ref.lstrip("/"), "public" + ref]
    elif ref.startswith("."):
        bases = [posixpath.join(parent, ref)]
    elif ref[:2] in {"@/", "~/"}:
        # shortcut: assumes the alias means <package>/src or <package>, read tsconfig paths if projects need others
        bases, folder = [], parent
        while True:
            bases += [posixpath.join(folder, "src", ref[2:]), posixpath.join(folder, ref[2:])]
            if not folder: break
            folder = posixpath.dirname(folder)
    else:
        bases = [posixpath.join(parent, ref), ref]
    for base in bases:
        found = _match(base, suffixes, known)
        if found: return found
    if ref.startswith((".", "@/", "~/")) and kind != "path":
        return None
    if family == "python" and kind == "import" and ref.split("/", 1)[0] in sys.stdlib_module_names:
        return None
    # Source roots: "app/db" may live at "backend/app/db.py". Prefer the closest match.
    tail = posixpath.normpath(ref.lstrip("./")) if ref.strip("./") else ""
    if not tail: return None
    matches = [path for suffix in ("", *suffixes) for path in by_name.get(posixpath.basename(tail + suffix), []) if path.endswith("/" + tail + suffix)]
    if len(matches) > 1 and "/" not in tail:
        return None
    return max(matches, key=lambda path: len(posixpath.commonprefix([path, source])), default=None)


def build_graph(files: list[dict[str, Any]]) -> dict[str, Any]:
    """Resolve every stored reference to a project file. One edge per pair."""
    known = {item["path"] for item in files}
    by_name: dict[str, list[str]] = {}
    for path in sorted(known):
        by_name.setdefault(posixpath.basename(path), []).append(path)
    edges: dict[tuple[str, str], str] = {}
    for item in files:
        source = item["path"]
        for kind, ref in item.get("refs", []):
            ref = ref.strip().replace("\\", "/")
            target = _resolve(source, kind, ref, known, by_name)
            if not target and kind == "import" and FAMILIES.get(item["extension"]) == "python" and "/" in ref.strip("./"):
                target = _resolve(source, kind, posixpath.dirname(ref), known, by_name)  # "from module import name"
            if target and target != source:
                edges.setdefault((source, target), kind)
    connected = {path for pair in edges for path in pair}
    return {
        "edges": [{"source": source, "target": target, "kind": kind} for (source, target), kind in sorted(edges.items())],
        "summary": {"node_count": len(files), "edge_count": len(edges), "connected_files": len(connected), "isolated_files": len(known) - len(connected)},
    }
