"""Metryki jednego pliku: długość pliku (wszystkie języki, dokładnie) i metryki funkcji wg języka.

Python — dokładnie przez ``ast``; JS (także bloki ``<script>`` w HTML), C i powłoka — przybliżenie;
CSS — tylko długość pliku (``quality-js-html-css.md``).
"""

from __future__ import annotations

import logging
import re
from typing import Callable, Dict, List

from .clike_lexer import clean_c, clean_js
from .clike_metrics import c_functions, js_functions
from .model import FileMetrics, FunctionMetrics
from .py_metrics import analyze_python
from .scope import C, CSS, HTML, JS, PYTHON, SHELL
from .shell_lexer import clean_shell
from .shell_metrics import shell_functions
from .tokens import tokenize

LOG = logging.getLogger(__name__)
SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
TYPE_RE = re.compile(r"\btype\s*=\s*[\"']?([^\"'\s>]+)", re.IGNORECASE)
JS_TYPES = {"text/javascript", "application/javascript", "module", "text/ecmascript", "application/ecmascript"}
NOT_NEWLINE_RE = re.compile(r"[^\n]")
APPROXIMATION_ERRORS = (IndexError, KeyError, ValueError, RecursionError)


def count_lines(text: str) -> int:
    """Linie fizyczne; ostatnia linia bez ``\\n`` też jest linią (``quality-limits.md``)."""
    return text.count("\n") + int(bool(text) and not text.endswith("\n"))


def html_scripts(text: str) -> str:
    """Tekst HTML, w którym zostaje tylko JS z bloków ``<script>`` (reszta = spacje, linie bez zmian)."""
    pieces: List[str] = []
    last = 0
    for match in SCRIPT_RE.finditer(text):
        type_match = TYPE_RE.search(match.group(1))
        if type_match and type_match.group(1).lower() not in JS_TYPES:
            continue
        pieces.append(NOT_NEWLINE_RE.sub(" ", text[last:match.start(2)]))
        pieces.append(match.group(2))
        last = match.end(2)
    pieces.append(NOT_NEWLINE_RE.sub(" ", text[last:]))
    return "".join(pieces)


def _js(text: str) -> List[FunctionMetrics]:
    return js_functions(tokenize(clean_js(text)))


def _html(text: str) -> List[FunctionMetrics]:
    return _js(html_scripts(text))


def _c(text: str) -> List[FunctionMetrics]:
    return c_functions(tokenize(clean_c(text)))


def _shell(text: str) -> List[FunctionMetrics]:
    return shell_functions(clean_shell(text))


def _no_functions(text: str) -> List[FunctionMetrics]:
    return []


APPROXIMATE: Dict[str, Callable[[str], List[FunctionMetrics]]] = {
    JS: _js, HTML: _html, C: _c, SHELL: _shell, CSS: _no_functions,
}


def analyze_text(path: str, text: str, language: str) -> FileMetrics:
    metrics = FileMetrics(path, count_lines(text), language)
    if language == PYTHON:
        metrics.functions, metrics.unparsed = analyze_python(text)
        return metrics
    try:
        metrics.functions = APPROXIMATE[language](text)
    except APPROXIMATION_ERRORS as exc:
        LOG.warning("%s: przybliżone metryki funkcji pominięte (%s: %s)", path, type(exc).__name__, exc)
    return metrics


def analyze_bytes(path: str, data: bytes, language: str) -> FileMetrics:
    return analyze_text(path, data.decode("utf-8", errors="replace"), language)
