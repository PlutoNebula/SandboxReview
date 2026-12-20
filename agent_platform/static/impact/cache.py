"""Content-addressed syntax records. Edges are resolved again against each tree."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from pathlib import Path

from agent_platform.static.impact import javascript, python
from agent_platform.static.references import WEB

HERE = Path(__file__).parent
COMPONENTS = HERE / "components"
LANGUAGES = {".py", ".pyi", *WEB}
VERSION = "syntax-v1-" + hashlib.sha256(b"".join(p.read_bytes() for p in (
    HERE / "javascript.py", HERE / "python.py", COMPONENTS / "extract.cjs",
    COMPONENTS / "package-lock.json", HERE.parent / "web_syntax.py",
))).hexdigest()[:16]


def connect(folder):
    path = ":memory:"
    if folder:
        root = folder / ".sandboxreview"
        root.mkdir(exist_ok=True)
        path = root / "symbols.sqlite3"
    db = sqlite3.connect(path, timeout=30)
    try:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS syntax (
                parser TEXT, language TEXT, digest TEXT, payload TEXT NOT NULL,
                PRIMARY KEY(parser,language,digest));
            CREATE TABLE IF NOT EXISTS snapshots (
                repository TEXT, revision TEXT, path TEXT, parser TEXT, language TEXT, digest TEXT,
                PRIMARY KEY(repository,revision,path));
            CREATE TABLE IF NOT EXISTS relations (
                repository TEXT, revision TEXT, source TEXT, target TEXT, line INTEGER, payload TEXT);
            CREATE INDEX IF NOT EXISTS reverse_lookup ON relations(repository,revision,target);
            CREATE INDEX IF NOT EXISTS forward_lookup ON relations(repository,revision,source);
        """)
    except sqlite3.Error:
        db.close()
        raise
    return db


@contextmanager
def database(folder):
    with closing(connect(folder)) as db, db:
        yield db


def component_parts(inputs):
    node = shutil.which("node")
    if not node:
        return [{"error": "node_missing"}] * len(inputs)
    try:
        result = subprocess.run([node, str(COMPONENTS / "extract.cjs")], cwd=COMPONENTS,
                                input=json.dumps(inputs).encode(), capture_output=True, timeout=15,
                                env={k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "PATH", "TEMP", "TMP"}})
        if result.returncode:
            return [{"error": "component_dependencies_missing" if b"MODULE_NOT_FOUND" in result.stderr
                     else "component_helper_failed"}] * len(inputs)
        output = [json.loads(row) for row in result.stdout.splitlines()]
        if len(output) == len(inputs):
            return output
    except subprocess.TimeoutExpired:
        return [{"error": "component_timeout"}] * len(inputs)
    except (ValueError, OSError):
        pass
    return [{"error": "invalid_component_output"}] * len(inputs)


def index_files(db, sources):
    parsed, keys, pending, misses = {}, {}, {}, {}
    for name, source in sorted(sources.items()):
        suffix = Path(name).suffix.lower()
        if suffix not in LANGUAGES:
            continue
        raw = "\n".join(source.lines)
        key = (VERSION, suffix, hashlib.sha256(raw.encode()).hexdigest())
        keys[name] = key
        row = db.execute("SELECT payload FROM syntax WHERE parser=? AND language=? AND digest=?", key).fetchone()
        if row:
            try:
                obj = json.loads(row[0])
                if all(isinstance(obj[k], list) for k in ("definitions", "imports", "bindings", "gaps", "calls")):
                    parsed[name] = obj
                    continue
            except (KeyError, ValueError, TypeError):
                pass
        misses.setdefault(key, []).append(name)
        pending[key] = {"language": suffix[1:], "text": raw}

    components = [k for k in pending if k[1] in {".svelte", ".vue"}]
    pieces = {}
    for pos in range(0, len(components), 32):
        batch = components[pos:pos+32]
        pieces.update(zip(batch, component_parts([pending[k] for k in batch])))

    for key, source in pending.items():
        try:
            if key in pieces:
                item = pieces[key]
                if "error" in item:
                    raise ValueError(item["error"])
                obj = javascript.parse(item["parts"])
            elif key[1] in {".py", ".pyi"}:
                obj = python.parse(source["text"])
            else:
                obj = javascript.parse([{"code": source["text"], "kind": "script",
                                         "line": 1, "lang": source["language"]}])
        except (SyntaxError, ValueError, TypeError, KeyError, AttributeError, RecursionError, IndexError) as exc:
            obj = {"definitions": [], "imports": [], "bindings": [], "calls": [], "aliases": {},
                   "gaps": [{"reason": pieces.get(key, {}).get("error", "syntax_error"),
                             "line": getattr(exc, "lineno", None)}]}
        if not obj["gaps"] or all(d["reason"] == "dynamic_binding" for d in obj["gaps"]):
            db.execute("INSERT OR REPLACE INTO syntax VALUES (?,?,?,?)", (*key, json.dumps(obj)))
        for name in misses[key]:
            parsed[name] = obj
    return parsed, keys, {"parsed": len(pending), "reused": len(keys)-len(pending), "files": len(keys), "version": VERSION}


def save_snapshot(db, repository, revision, keys, edges):
    identity = str(repository), revision
    db.execute("DELETE FROM snapshots WHERE repository=? AND revision=?", identity)
    db.execute("DELETE FROM relations WHERE repository=? AND revision=?", identity)
    db.executemany("INSERT INTO snapshots VALUES (?,?,?,?,?,?)",
                   [(*identity, path, *key) for path, key in keys.items()])
    db.executemany("INSERT INTO relations VALUES (?,?,?,?,?,?)",
                   [(*identity, e["source"], e["target"], e["line"], json.dumps(e)) for e in edges])
