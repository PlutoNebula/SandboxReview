"""Source positions and lexical bindings. No module is imported from the target."""
import ast

FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def binding(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = binding(node.value)
        if prefix:
            return prefix + "." + node.attr
    return ""


def parse(text):
    data = {"definitions": [], "imports": [], "calls": [], "aliases": {}, "bindings": [], "gaps": []}
    tree = ast.parse(text)

    class Visitor(ast.NodeVisitor):
        scope = ""
        current = None

        def define(self, node, args=None):
            previous, parent = self.current, self.scope
            name = node.name
            self.scope = (parent + "." + name).lstrip(".")
            self.current = {"name": name, "symbol": self.scope, "scope": parent,
                            "line": min([node.lineno, *(d.lineno for d in node.decorator_list)]),
                            "end": node.end_lineno, "signature": ast.dump(args) if args else "class",
                            "returns": [], "exported": not parent and not name.startswith("_")}
            data["definitions"].append(self.current)
            if args:
                for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                    if arg:
                        data["bindings"].append([self.scope, arg.arg])
            self.generic_visit(node)
            self.current, self.scope = previous, parent

        def visit_FunctionDef(self, node):
            self.define(node, node.args)

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = define

        def visit_Return(self, node):
            value = node.value
            if self.current is not None:
                fields = []
                if isinstance(value, ast.Dict):
                    fields = [k.value for k in value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
                if isinstance(value, ast.Call) and binding(value.func) == "dict":
                    fields = [k.arg for k in value.keywords if k.arg]
                self.current["returns"].append([type(value).__name__, sorted(fields)])
            self.generic_visit(node)

        def visit_Call(self, node):
            name = binding(node.func)
            if name and not name.startswith("self."):
                data["calls"].append({"name": name, "owner": self.scope, "line": node.lineno, "kind": "call"})
            elif name.startswith("self.") and "." in self.scope:
                data["calls"].append({"name": self.scope.rsplit(".", 1)[0] + name[4:],
                                      "owner": self.scope, "line": node.lineno, "kind": "call"})
            else:
                data["gaps"].append({"reason": "dynamic_binding", "line": node.lineno})
            self.generic_visit(node)

        def visit_Name(self, node):
            if isinstance(node.ctx, ast.Store):
                data["bindings"].append([self.scope, node.id])

        def visit_Import(self, node):
            for alias in node.names:
                plain = isinstance(node, ast.Import)
                local = alias.asname or alias.name
                data["imports"].append({"local": local, "name": "*" if plain else alias.name,
                                        "module": alias.name if plain else node.module or "",
                                        "level": 0 if plain else node.level, "scope": self.scope,
                                        "line": alias.lineno, "kind": "import"})
                if alias.name == "*":
                    data["gaps"].append({"reason": "star_import", "line": node.lineno})

        visit_ImportFrom = visit_Import

    Visitor().visit(tree)
    return data
