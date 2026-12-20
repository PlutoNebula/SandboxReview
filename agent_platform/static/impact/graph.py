"""Bind a call only when its lexical owner and target can be resolved."""
from collections import defaultdict
from pathlib import PurePosixPath
import posixpath

from agent_platform.static.references import web_module


def module_path(paths, path, item):
    spec = item["module"]
    if "level" not in item:
        return web_module(path, spec, paths), item["name"]
    directory = PurePosixPath(path).parent
    level = item["level"]
    roots = [directory.joinpath(*([".."] * (level-1)))] if level else [PurePosixPath("."), directory, PurePosixPath("src")]
    for module in ([spec + "." + item["name"], spec] if item["name"] != "*" else [spec]):
        for root in roots:
            stem = posixpath.normpath((root / module.strip(".").replace(".", "/")).as_posix())
            for ext in (".py", ".pyi", "/__init__.py", "/__init__.pyi"):
                candidate = posixpath.normpath(stem + ext)
                if candidate in paths:
                    return candidate, item["name"] if module == spec else "*"
    return None, item["name"]


def chain(scope):
    while scope:
        yield scope
        scope = scope.rpartition(".")[0]
    yield ""


class Graph:
    def __init__(self, parsed, sources, side):
        self.parsed, self.sources, self.side = parsed, sources, side
        self.by_caller = defaultdict(list)
        self.edges, self.clues, self.gaps = [], [], []
        self.defs, self.imports, self.reverse = defaultdict(list), defaultdict(list), defaultdict(list)
        self.locals = set()
        for path, data in sorted(parsed.items()):
            for d in data["definitions"]:
                self.defs[path, d["symbol"]].append(d)
            for owner, name in data["bindings"]:
                self.locals.add((path, owner, name))
            for problem in data["gaps"]:
                bucket = self.clues if problem["reason"] in {"dynamic_binding", "star_import"} else self.gaps
                bucket.append(dict(problem, path=path, side=side))
            for item in data["imports"]:
                target, symbol = module_path(parsed, path, item)
                self.imports[path, item["scope"], item["local"]].append((target, symbol, item))
                if target:
                    self.add(path, target, item, symbol)
                elif item["module"].startswith((".", "@/", "~/")) or item.get("level"):
                    self.clue(path, item, "unresolved_import")
        for path, data in sorted(parsed.items()):
            for call in data["calls"]:
                bound = self.bind(path, call)
                if bound:
                    target, symbol = bound
                    self.add(path, target, call, symbol)

    def clue(self, path, item, reason):
        self.clues.append({"side": self.side, "path": path, "line": item["line"],
                           "name": item.get("local", item["name"]), "reason": reason})

    def add(self, path, target, item, symbol):
        edge = {"source": path, "target": target, "line": item["line"], "kind": item["kind"],
                "owner": item.get("owner", item.get("scope", "")), "symbol": symbol,
                "binding": item.get("local", item["name"]), "side": self.side}
        self.edges.append(edge)
        self.by_caller[path].append(edge)
        if edge["kind"] in {"call", "event", "component"}:
            self.reverse[target, symbol].append(edge)

    def export(self, path, symbol, visited):
        if not path or (path, symbol) in visited or len(visited) >= 32:
            return None
        visited = visited | {(path, symbol)}
        data = self.parsed[path]
        symbol = data["aliases"].get(symbol, symbol)
        if symbol == "default" and path.endswith((".vue", ".svelte")):
            return path, "<component>"
        defs = self.defs.get((path, symbol), ())
        if len(defs) == 1:
            if path.endswith((".py", ".pyi")) or defs[0]["exported"] or "." in symbol:
                return path, symbol
            return None
        if defs:
            return None
        targets = set()
        for key in (symbol, "*"):
            for dest, name, binding in self.imports.get((path, "", key), ()):
                if binding["kind"] != "reexport" and symbol not in data["aliases"].values() and not path.endswith(".py"):
                    continue
                result = self.export(dest, symbol if name == "*" else name, visited)
                if result:
                    targets.add(result)
        return next(iter(targets)) if len(targets) == 1 else None

    def bind(self, path, call):
        parts = call["name"].split(".")
        for scope in chain(call["owner"]):
            if (path, scope, parts[0]) in self.locals:
                return None
            name = (scope + "." + call["name"]).lstrip(".")
            defs = self.defs.get((path, name), ())
            if defs:
                if len(defs) > 1:
                    self.clue(path, call, "ambiguous_symbol")
                    return None
                return path, name
            for size in range(len(parts), 0, -1):
                imports = self.imports.get((path, scope, ".".join(parts[:size])), ())
                if not imports:
                    continue
                if call.get("part") in {"expression", "event", "component", "instance", "setup", "module"}:
                    expected = "setup" if path.endswith(".vue") else "instance"
                    preferred = [entry for entry in imports if entry[2].get("part") == expected]
                    if call.get("part") == "module":
                        preferred = [entry for entry in imports if entry[2].get("part") == "module"]
                    imports = preferred or imports
                if len(imports) != 1:
                    self.clue(path, call, "ambiguous_import")
                    return None
                target, original, binding = imports[0]
                if not target:
                    return None
                if call.get("part") == "module" and binding.get("part") == "instance":
                    return None
                rest = parts[size:]
                if original == "*":
                    symbol = ".".join(rest) or "default"
                else:
                    symbol = ".".join([original, *rest])
                result = self.export(target, symbol, set())
                if not result:
                    self.clue(path, call, "unresolved_symbol")
                return result
        return None
