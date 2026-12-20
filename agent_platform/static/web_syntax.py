"""Map changed JavaScript and TypeScript arguments to the callable's local binding."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from functools import lru_cache

from tree_sitter import Language, Node, Parser, Query, QueryCursor
from tree_sitter_typescript import language_tsx, language_typescript


@lru_cache(maxsize=2)
def _grammar(jsx: bool):
    language = Language(language_tsx() if jsx else language_typescript())
    return language, Query(language, """
        [(identifier) (type_identifier) (shorthand_property_identifier)] @symbol
        (arguments) @arguments
    """)


def _callee(call: Node) -> str | None:
    """Follow the receiver of api.client.price(), never a sibling argument."""
    node = call.child_by_field_name("function") or call.child_by_field_name("constructor")
    while node:
        if node.type in {"identifier", "type_identifier"}:
            return node.text.decode("utf-8")
        if node.type in {"member_expression", "subscript_expression"}:
            node = node.child_by_field_name("object")
        elif node.type in {"parenthesized_expression", "non_null_expression", "as_expression",
                           "satisfies_expression", "instantiation_expression"}:
            node = node.named_child(0)
        else:
            break
    return None


def syntax_uses(path: str, text: str, changed: set[int], code_lines: list[str]):
    language, query = _grammar(path.endswith((".tsx", ".jsx", ".js", ".mjs", ".cjs")))
    tree = Parser(language).parse(text.encode("utf-8"))
    captures = QueryCursor(query).captures(tree.root_node)
    uses = defaultdict(set)
    for node in captures.get("symbol", ()):
        line = node.start_point.row + 1
        if line in changed:
            uses[node.text.decode("utf-8")].add(line)

    # Preserve actual diff line numbers even when the callee is much earlier.
    lines = sorted(n for n in changed if code_lines[n - 1].strip())
    for args in captures.get("arguments", ()):
        call = args.parent
        if call.type not in {"call_expression", "new_expression"} or call.start_point.row == call.end_point.row:
            continue
        if not (symbol := _callee(call)):
            continue
        for arg in args.named_children:
            if arg.type == "comment":
                continue
            start = bisect_left(lines, arg.start_point.row + 1)
            end = bisect_right(lines, arg.end_point.row + 1)
            if start < end:
                uses[symbol].update(lines[start:end])
    return uses
