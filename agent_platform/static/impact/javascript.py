"""Index JS/TS and the script and expression ranges extracted from component ASTs."""
import re

from tree_sitter import Parser
from agent_platform.static.web_syntax import _grammar

FUNCTIONS = {"function_declaration", "function_expression", "arrow_function", "method_definition",
             "generator_function_declaration", "class_declaration"}
SCRIPT = {"script", "module", "instance", "setup"}


def text(node):
    return node.text.decode("utf8") if node is not None else ""


def field(node, name):
    return node.child_by_field_name(name)


def shape(node):
    while node and node.type in {"parenthesized_expression", "as_expression", "satisfies_expression"}:
        node = node.named_child(0)
    keys = []
    if node and node.type == "object":
        for child in node.named_children:
            if child.type in {"pair", "method_definition"}:
                keys.append(text(field(child, "key") or field(child, "name")).strip("'\""))
            elif child.type == "shorthand_property_identifier":
                keys.append(text(child))
    return [node.type if node else "void", sorted(keys)]


def parse(parts):
    data = {"definitions": [], "imports": [], "calls": [], "aliases": {}, "bindings": [], "gaps": [],
            "instances": [], "writes": []}
    # Forward diff selection also needs lexical scope. Keep a name when the
    # same line refers to both a loop variable and an imported binding.
    bound, free = set(), set()
    for part in parts:
        _part(data, part, bound, free)
    if bound:
        data["shadowed"] = sorted(bound - free)
    for item in data["definitions"]:
        if item["symbol"] in data["aliases"].values():
            item["exported"] = True
    return data


def parse_script(language, code):
    """Retry implicit TS member separators only at a parser-inserted closing brace."""
    parser = Parser(language)
    raw = code.encode()
    tree = parser.parse(raw)
    if not tree.root_node.has_error:
        return tree
    # Some grammars close a type too early before a field beginning with a
    # keyword. Only a legal newline separator may be inserted. Keep line IDs.
    pending = [tree.root_node]
    offsets = set()
    while pending:
        node = pending.pop()
        if (node.is_missing and node.type == "}" and node.parent.type in {"interface_body", "object_type"}
                and node.prev_named_sibling and node.prev_named_sibling.type == "property_signature"
                and re.match(rb"[ \t]*\r?\n[ \t]*[a-zA-Z_$][\w$]*\??\s*:", raw[node.start_byte:])):
            offsets.add(node.start_byte)
        pending.extend(child for child in node.children if child.has_error)
    if not offsets:
        return tree
    pieces, start = [], 0
    for end in sorted(offsets):
        pieces.append(raw[start:end])
        start = end
    retry = parser.parse(b";".join([*pieces, raw[start:]]))
    return tree if retry.root_node.has_error else retry


def _part(data, part, bound, free):
    kind, code, offset = part["kind"], part["code"], part["line"]
    locals_ = set(part.get("locals", ()))
    template = kind not in SCRIPT
    if kind == "local":
        bound.add((code, offset))
        return
    if kind == "component":
        name = code.split(".")[0]
        (bound if name in locals_ else free).add((name, offset))
        if name not in locals_:
            data["calls"].append({"owner": "", "name": code, "line": offset, "kind": kind, "part": kind})
        return
    lang = _grammar(part.get("lang") in {"tsx", "jsx", "js", "mjs", "cjs"})[0]
    # A template binding is an expression. A bare object literal otherwise
    # parses as a block with labels. Keep source line numbers unchanged.
    tree = parse_script(lang, f"({code}\n)" if kind == "expression" else code)
    if tree.root_node.has_error:
        data["gaps"].append({"reason": "syntax_error", "part": kind, "line": offset})
        return

    def add_import(module, name, local, line, scope, op="import"):
        data["imports"].append({"module": module, "name": name, "local": local, "line": line,
                                "kind": op, "scope": scope, "part": kind})

    def names(pattern):
        if not pattern:
            return []
        if pattern.type in {"identifier", "shorthand_property_identifier_pattern"}:
            return [text(pattern)]
        if pattern.type in {"required_parameter", "optional_parameter"}:
            return names(field(pattern, "pattern"))
        if pattern.type in {"pair_pattern", "assignment_pattern"}:
            return names(field(pattern, "value") or field(pattern, "left"))
        return [n for child in pattern.named_children for n in names(child)]

    def walk(node, scope="", owner=None, exported=False, default=False):
        typ = node.type
        line = node.start_point.row + offset
        if template and typ in {"identifier", "shorthand_property_identifier"}:
            name = text(node)
            (bound if name in locals_ else free).add((name, line))
        if typ in {"import_statement", "export_statement"}:
            module = text(field(node, "source")).strip("'\"")
            if typ == "export_statement":
                default = any(c.type == "default" for c in node.children)
                decl = field(node, "declaration") or field(node, "value")
                if decl:
                    if decl.type == "identifier" and default:
                        data["aliases"]["default"] = text(decl)
                    walk(decl, scope, owner, True, default)
                    return
                if any(c.type == "*" for c in node.children):
                    add_import(module, "*", "*", line, scope, "reexport")
            for clause in node.named_children:
                if clause.type not in {"import_clause", "export_clause"}:
                    continue
                for item in clause.named_children:
                    if item.type == "identifier":
                        add_import(module, "default", text(item), line, scope)
                    elif item.type == "namespace_import":
                        add_import(module, "*", text(item.named_children[-1]), line, scope)
                    else:
                        specs = item.named_children if item.type == "named_imports" else [item]
                        for spec in specs:
                            name = text(field(spec, "name"))
                            local = text(field(spec, "alias")) or name
                            if not name:
                                continue
                            if module:
                                add_import(module, name, local, spec.start_point.row + offset, scope,
                                           "import" if typ == "import_statement" else "reexport")
                            else:
                                data["aliases"][local] = name
            return
        if typ == "variable_declarator":
            value, target = field(node, "value"), field(node, "name")
            init = value
            while init and init.type in {"parenthesized_expression", "as_expression", "satisfies_expression",
                                         "non_null_expression"}:
                init = init.named_child(0)
            if init and init.type == "new_expression" and target.type == "identifier":
                constructor = re.sub(r"\s+", "", text(field(init, "constructor")))
                # A block-local declaration cannot establish a binding outside its block.
                block = node.parent.parent
                nested = (block.type not in {"program", "export_statement"} and
                          not (block.type == "statement_block" and block.parent.type in FUNCTIONS))
                data["instances"].append({"scope": scope, "local": text(target), "constructor": constructor,
                                          "part": kind, "line": line, "nested": nested})
            if value and value.type == "call_expression" and text(field(value, "function")) in {"require", "import"}:
                args = field(value, "arguments")
                arg = args.named_child(0) if args and args.named_child_count else None
                if arg and arg.type == "string":
                    module = text(arg).strip("'\"")
                    if target.type == "identifier":
                        add_import(module, "*", text(target), line, scope)
                    else:
                        for prop in target.named_children:
                            local = text(field(prop, "value") or prop)
                            add_import(module, text(field(prop, "key")) or local, local, line, scope)
                    return
            if not value or value.type not in FUNCTIONS:
                for name in names(target):
                    data["bindings"].append([scope, name])
        if typ in {"assignment_expression", "augmented_assignment_expression", "update_expression"}:
            lhs = field(node, "left") or field(node, "argument")
            if lhs and lhs.type in {"identifier", "array_pattern", "object_pattern"}:
                data["writes"].extend([scope, n] for n in names(lhs))
        if typ == "catch_clause":
            data["bindings"].extend([scope, n] for n in names(field(node, "parameter")))
        if typ == "assignment_expression":
            left, right = text(field(node, "left")), field(node, "right")
            if right and (left == "module.exports" or left.startswith(("exports.", "module.exports."))):
                key = "default" if left == "module.exports" else left.split(".")[-1]
                if right.type == "identifier":
                    data["aliases"][key] = text(right)
                elif right.type == "object":
                    for prop in right.named_children:
                        if prop.type == "shorthand_property_identifier":
                            data["aliases"][text(prop)] = text(prop)
                        elif prop.type == "pair":
                            data["aliases"][text(field(prop,"key"))] = text(field(prop,"value"))
                exported = True
                default = key == "default"
        if typ in FUNCTIONS:
            name = text(field(node, "name"))
            parent = node.parent
            if not name and parent.type == "assignment_expression" and exported:
                name = "default" if default else text(field(parent, "left")).split(".")[-1]
            if not name and parent.type in {"variable_declarator", "pair"}:
                name = text(field(parent, "name") or field(parent, "key"))
            name = name or ("default" if default else f"<callback@{line}>")
            symbol = (scope + "." + name).lstrip(".")
            params = field(node, "parameters") or field(node, "parameter")
            body = field(node, "body")
            owner = {"name": name, "symbol": symbol, "scope": scope, "line": line, "part": kind,
                     "node_kind": typ, "static": any(c.type == "static" for c in node.children),
                     "end": node.end_point.row + offset, "exported": exported,
                     "signature": re.sub(r"\s+", "", text(params) + text(field(node, "return_type"))), "returns": []}
            data["definitions"].append(owner)
            if default:
                data["aliases"]["default"] = symbol
            if typ == "arrow_function" and body and body.type != "statement_block":
                owner["returns"].append(shape(body))
            scope = symbol
            data["bindings"].extend([scope, n] for n in names(params))
            exported = default = False
        if typ == "return_statement" and owner is not None and node.named_child_count:
            owner["returns"].append(shape(node.named_child(0)))
        if typ in {"call_expression", "new_expression", "jsx_opening_element", "jsx_self_closing_element"}:
            tag = typ.startswith("jsx")
            ref = field(node, "name") if tag else field(node, "function") or field(node, "constructor")
            name = re.sub(r"\s+|!", "", text(ref)).replace("?.", ".")
            if re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", name):
                if name.split(".")[0] not in locals_ and not (tag and name[:1].islower()):
                    data["calls"].append({"name": name, "owner": scope, "line": line,
                                          "kind": "component" if tag else "call", "part": kind})
            else:
                data["gaps"].append({"reason": "dynamic_binding", "line": line})
        if typ == "jsx_attribute" and node.named_child_count >= 2 and text(node.named_child(0)).startswith("on"):
            expr = node.named_child(1)
            if expr.type == "jsx_expression" and expr.named_child_count == 1:
                handler = expr.named_child(0)
                if handler.type in {"identifier", "member_expression"}:
                    data["calls"].append({"name": text(handler), "owner": scope, "line": handler.start_point.row + offset,
                                          "kind": "event", "part": kind})
        for child in node.named_children:
            walk(child, scope, owner, exported, default)

    if template and kind == "event" and re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", code.strip()):
        if code.strip().split(".")[0] not in locals_:
            data["calls"].append({"owner": "", "name": code.strip(), "line": offset, "kind": "event", "part": kind})
    walk(tree.root_node)
