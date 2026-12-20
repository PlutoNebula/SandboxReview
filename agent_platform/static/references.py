"""Find local import edges from post-change lines without importing project code."""

import ast
import posixpath
import re
from collections import defaultdict
from pathlib import PurePosixPath

from agent_platform.static.web_syntax import syntax_uses

WEB = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte")


def resolve(paths, *candidates):
    for candidate in candidates:
        path = posixpath.normpath(candidate)
        if path in paths:
            return path
    return None


def python_edges(source, changed, paths):
    tree = ast.parse("\n".join(source.lines))
    parent = PurePosixPath(source.path).parent
    uses = defaultdict(set)

    def record(node, lines):
        if not lines:
            return
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            prefix = node.id
            uses[prefix].update(lines)
            for part in reversed(parts):
                prefix += "." + part
                uses[prefix].update(lines)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load) and node.lineno in changed:
            record(node, {node.lineno})
        if isinstance(node, ast.Call) and node.end_lineno > node.lineno:
            record(node.func, changed.intersection(range(node.lineno, node.end_lineno + 1)))

    def module(name, level):
        if level > len(parent.parts) + 1:
            return None
        roots = [parent.joinpath(*([".."] * (level - 1)))] if level else [PurePosixPath("."), parent, PurePosixPath("src")]
        for root in roots:
            stem = (root / name.replace(".", "/")).as_posix()
            match = resolve(paths, stem + ".py", stem + ".pyi", stem + "/__init__.py", stem + "/__init__.pyi")
            if match:
                return match
        return None

    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for alias in node.names:
            if isinstance(node, ast.ImportFrom):
                name = alias.asname or alias.name
                base = node.module or ""
                target = module(".".join(filter(None, [base, alias.name])), node.level) or module(base, node.level)
            else:
                name = alias.asname or alias.name
                target = module(alias.name, 0)
            touched = changed.intersection(range(alias.lineno, alias.end_lineno + 1))
            if node.lineno in changed and isinstance(node, ast.ImportFrom):
                touched.add(node.lineno)
            lines = touched | uses[name]
            if target and lines:
                yield target, name, lines


def web_module(source_path, specifier, paths):
    parent = PurePosixPath(source_path).parent
    if specifier.startswith(("./", "../")):
        roots = [parent]
    elif specifier.startswith(("@/", "~/")):
        roots = [p / "src" for p in [parent, *parent.parents] if p.name != "src"]
        specifier = specifier[2:]
    else:
        return None
    for root in roots:
        stem = (root / specifier.split("?")[0]).as_posix()
        candidates = [stem, *(stem + ext for ext in WEB), *(stem + "/index" + ext for ext in WEB)]
        if stem.endswith(".js"):
            candidates.extend([stem[:-3] + ".ts", stem[:-3] + ".tsx"])
        elif stem.endswith((".mjs", ".cjs")):
            candidates.append(stem[:-2] + "ts")
        if found := resolve(paths, *candidates):
            return found
    return None


# Preserve offsets so imports and symbol uses can be matched to exact diff lines.
COMMENTS = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|<!--[\s\S]*?-->|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""")
WEB_IMPORT = re.compile(
    r"""\b(?:import|export)\s+(?:type\s+)?(?:(?P<names>[\w$*,{}\s]+?)\s*from\s*)?"""
    r"""(?P<quote>['"])(?P<path>[^'"\n]+)(?P=quote)"""
    r"""|(?:(?:const|let|var)\s+(?P<binding>[\w{},:$\s]+?)\s*=\s*(?:await\s+)?)?"""
    r"""\b(?:require|import)\s*\(\s*['"](?P<dynamic>[^'"\n]+)['"]\s*\)"""
)


def mask(match):
    return re.sub(r"[^\n]", " ", match.group())


def web_uses(path, text, code, tokens, changed):
    raw = code.split("\n")
    if not path.endswith((".vue", ".svelte")):
        return syntax_uses(path, text, changed, raw)
    identifiers = tokens.split("\n")
    uses = defaultdict(set)
    for line in changed:
        expression = identifiers[line - 1]
        if path.endswith(".vue"):
            # Ordinary attribute strings remain masked. Vue directives contain JS expressions.
            for match in re.finditer(r"""(?:v-[\w:-]+|[@:][\w.-]+)\s*=\s*(['"])(.*?)\1""", raw[line - 1]):
                expression += " " + COMMENTS.sub(mask, match[2])
        for symbol in re.findall(r"[\w$]+", expression):
            uses[symbol].add(line)
        for tag in re.findall(r"<([\w-]+)", identifiers[line - 1]):
            uses["".join(p[:1].upper() + p[1:] for p in tag.split("-"))].add(line)
    return uses


def web_edges(source, changed, paths):
    text = "\n".join(source.lines)
    code = COMMENTS.sub(lambda m: m.group() if m.group()[0] in "'\"" else mask(m), text)
    tokens = COMMENTS.sub(mask, text)
    uses = web_uses(source.path, text, code, tokens, changed)
    for match in WEB_IMPORT.finditer(code):
        if tokens[match.start()].isspace():
            continue
        specifier = match["path"] or match["dynamic"]
        target = web_module(source.path, specifier, paths)
        if not target:
            continue
        start = 1 + code.count("\n", 0, match.start())
        end = start + match.group().count("\n")
        touched = changed.intersection(range(start, end + 1))
        bindings = match["names"] or match["binding"] or ""
        if touched:
            yield target, specifier, touched
        else:
            for part in bindings.translate(str.maketrans("{}:", "   ")).split(","):
                if not part.strip():
                    continue
                name = part.split()[-1]
                if uses[name]:
                    yield target, name, uses[name]


def other_edges(source, changed, paths):
    suffix = PurePosixPath(source.path).suffix.lower()
    parent = posixpath.dirname(source.path)
    for i, line in enumerate(source.lines, 1):
        if suffix in {".java", ".kt"}:
            match = re.match(r"\s*import\s+(?:static\s+)?([\w.]+)", line)
            if not match:
                continue
            name = match[1].split(".")[-1]
            locations = {n for n in changed if re.search(rf"\b{re.escape(name)}\b", source.lines[n - 1])}
            module = match[1].replace(".", "/") + suffix
            found = [p for p in paths if p == module or p.endswith("/" + module)]
            if len(found) == 1 and locations:
                yield found[0], name, locations
        elif i in changed:
            match = re.match(r"""\s*(?:#\s*include|@(?:import|use|forward))\s*["']([^"']+)["']""", line)
            if match and (target := resolve(paths, posixpath.join(parent, match[1]), match[1])):
                yield target, match[1], {i}


def references(source, changed: set[int], paths: set[str]) -> list[dict]:
    if not changed:
        return []
    suffix = PurePosixPath(source.path).suffix.lower()
    resolver = python_edges if suffix in {".py", ".pyi"} else web_edges if suffix in WEB else other_edges
    merged = defaultdict(set)
    for target, symbol, lines in resolver(source, changed, paths):
        if source.path != target:
            merged[target, symbol].update(lines)
    return [{"source": source.path, "target": target, "symbol": name, "lines": sorted(lines)}
            for (target, name), lines in sorted(merged.items())]
