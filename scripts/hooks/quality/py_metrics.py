"""Dokładne metryki funkcji Pythona przez moduł ``ast`` wg „Definicji liczenia” normy jakości kodu.

Źródło definicji: ``02_Areas/Code_Quality/quality-limits.md`` (sekcja „Definicje liczenia”) i
``02_Areas/Code_Quality/quality-python.md``. Funkcja zagnieżdżona i ``lambda`` są liczone osobno.
"""

from __future__ import annotations

import ast
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from .model import COMPLEXITY, FUNC_LINES, NESTING, PARAMS, FunctionMetrics

ANON_TEMPLATE = "<anon>@{line}"
SELF_NAMES = ("self", "cls")

_OPTIONAL = (getattr(ast, "TryStar", None), getattr(ast, "Match", None))
CONTROL_BLOCKS = tuple(
    node for node in (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith) + _OPTIONAL
    if node is not None
)
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
SINGLE_POINT_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp, ast.ExceptHandler)
MATCH_CASE = getattr(ast, "match_case", None)
PARSE_ERRORS = (SyntaxError, ValueError, RecursionError)


def analyze_python(text: str) -> Tuple[List[FunctionMetrics], Optional[str]]:
    """Zwraca metryki funkcji albo pustą listę i opis błędu, gdy ``ast`` nie sparsuje tekstu."""
    try:
        tree = ast.parse(text)
    except PARSE_ERRORS as exc:
        return [], _describe_error(exc)
    collector = _Collector(text.splitlines())
    collector.visit(tree)
    return collector.functions, None


def _describe_error(exc: BaseException) -> str:
    if isinstance(exc, SyntaxError):
        return f"{exc.msg} (linia {exc.lineno})"
    return f"{type(exc).__name__}: {exc}"


class _Collector(ast.NodeVisitor):
    """Zbiera funkcje z nazwami kwalifikowanymi ``Klasa.metoda`` / ``zewnetrzna.wewnetrzna``."""

    def __init__(self, source_lines: Sequence[str]) -> None:
        self.source_lines = source_lines
        self.prefix: List[str] = []
        self.functions: List[FunctionMetrics] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scoped(node.name, node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node, node.name)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._function(node, ANON_TEMPLATE.format(line=node.lineno))

    def _function(self, node: ast.AST, name: str) -> None:
        qualified = ".".join(self.prefix + [name])
        values = measure_function(node, self.source_lines)
        self.functions.append(FunctionMetrics(qualified, node.lineno, values, False))
        self._scoped(name, node)

    def _scoped(self, name: str, node: ast.AST) -> None:
        self.prefix.append(name)
        self.generic_visit(node)
        self.prefix.pop()


def measure_function(node: ast.AST, source_lines: Sequence[str]) -> Dict[str, int]:
    """Złożoność, zagnieżdżenie, parametry i linie funkcji (``def`` / ``async def`` / ``lambda``)."""
    body = _body_of(node)
    return {
        COMPLEXITY: 1 + sum(_decision_points(child) for child in _own_nodes(body)),
        NESTING: _block_depth(body, 0, source_lines),
        PARAMS: _parameter_count(node.args),
        FUNC_LINES: node.end_lineno - node.lineno + 1,
    }


def _body_of(node: ast.AST) -> List[ast.AST]:
    return [node.body] if isinstance(node, ast.Lambda) else list(node.body)


def _own_nodes(body: List[ast.AST]) -> Iterator[ast.AST]:
    """Węzły ciała funkcji bez wnętrza funkcji zagnieżdżonych, ``lambda`` i klas."""
    stack = list(body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, SCOPE_NODES):
            stack.extend(ast.iter_child_nodes(node))


def _decision_points(node: ast.AST) -> int:
    if isinstance(node, SINGLE_POINT_NODES):
        return 1
    if isinstance(node, ast.BoolOp):
        return len(node.values) - 1
    if isinstance(node, ast.comprehension):
        return 1 + len(node.ifs)
    if MATCH_CASE is not None and isinstance(node, MATCH_CASE):
        return 0 if _is_default_case(node) else 1
    return 0


def _is_default_case(case: ast.AST) -> bool:
    pattern = case.pattern
    is_wildcard = isinstance(pattern, ast.MatchAs) and pattern.pattern is None and pattern.name is None
    return is_wildcard and case.guard is None


def _parameter_count(args: ast.arguments) -> int:
    positional = [arg.arg for arg in args.posonlyargs + args.args]
    if positional and positional[0] in SELF_NAMES:
        positional = positional[1:]
    starred = int(args.vararg is not None) + int(args.kwarg is not None)
    return len(positional) + len(args.kwonlyargs) + starred


def _block_depth(statements: Sequence[ast.AST], depth: int, source_lines: Sequence[str]) -> int:
    best = depth
    for statement in statements:
        if isinstance(statement, CONTROL_BLOCKS):
            best = max(best, _control_depth(statement, depth, source_lines))
    return best


def _control_depth(statement: ast.AST, depth: int, source_lines: Sequence[str]) -> int:
    inner = depth + 1
    best = inner
    for block, level in _child_blocks(statement, depth, source_lines):
        best = max(best, _block_depth(block, level, source_lines))
    return best


def _child_blocks(statement: ast.AST, depth: int, source_lines: Sequence[str]) -> Iterator[Tuple[list, int]]:
    """Bloki instrukcji wewnątrz bloku sterującego z poziomem, od którego się liczą.

    ``elif`` leży na poziomie swojego ``if``; ``except`` / ``finally`` / ``else`` na poziomie swojego ``try``,
    a ``case`` nie dodaje poziomu.
    """
    inner = depth + 1
    yield getattr(statement, "body", []), inner
    orelse = getattr(statement, "orelse", [])
    yield orelse, depth if _is_elif(statement, source_lines) else inner
    yield getattr(statement, "finalbody", []), inner
    for handler in getattr(statement, "handlers", []):
        yield handler.body, inner
    for case in getattr(statement, "cases", []):
        yield case.body, inner


def _is_elif(statement: ast.AST, source_lines: Sequence[str]) -> bool:
    orelse = getattr(statement, "orelse", [])
    if not isinstance(statement, ast.If) or len(orelse) != 1 or not isinstance(orelse[0], ast.If):
        return False
    nested = orelse[0]
    line = source_lines[nested.lineno - 1] if nested.lineno <= len(source_lines) else ""
    return line[nested.col_offset:].startswith("elif")
