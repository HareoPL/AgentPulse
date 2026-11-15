"""Przybliżone metryki funkcji JS i C z oczyszczonego kodu (nawiasy i słowa kluczowe, bez parsera).

Definicje wg ``quality-limits.md`` („Definicje liczenia”), ``quality-js-html-css.md`` i ``quality-c.md``.
Wynik jest przybliżeniem: wg ``quality-new-vs-existing.md`` metryki funkcji JS / C tylko ostrzegają.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from .model import COMPLEXITY, FUNC_LINES, NESTING, PARAMS, FunctionMetrics
from .js_defs import js_definitions
from .tokens import Definition, Token, bracket_pairs, count_top_level_items, own_indices, qualify, text_at

DECISION_WORDS = {"if", "for", "while", "case", "catch"}
DECISION_OPERATORS = {"&&", "||", "??", "&&=", "||=", "??=", "?"}
CONTROL_WORDS = {"if", "for", "while", "switch", "try", "do", "with"}
BLOCK_AFTER_PAREN = {"if", "for", "while", "switch", "catch", "with"}
BLOCK_AFTER_WORD = {"else", "try", "finally", "do", "catch"}
C_NOT_FUNCTIONS = {"if", "for", "while", "switch", "return", "sizeof", "do", "else", "case", "defined"}
C_NOT_BEFORE = {"=", ".", "->", "&&", "||", "!", "?", ":", "return"}


def js_functions(tokens: Sequence[Token]) -> List[FunctionMetrics]:
    pairs, reverse = bracket_pairs(tokens)
    return _measure_all(tokens, js_definitions(tokens, pairs, reverse), pairs, reverse)


def c_functions(tokens: Sequence[Token]) -> List[FunctionMetrics]:
    pairs, reverse = bracket_pairs(tokens)
    return _measure_all(tokens, _c_definitions(tokens, pairs), pairs, reverse)


def _c_definitions(tokens: Sequence[Token], pairs: Dict[int, int]) -> List[Definition]:
    """Definicje funkcji C: ``nazwa ( … ) {`` poza ciałem innej funkcji."""
    found: List[Definition] = []
    index = 0
    while index < len(tokens):
        definition = _c_definition_at(tokens, pairs, index)
        if definition is None:
            index += 1
            continue
        found.append(definition)
        index = definition.end + 1
    return found


def _c_definition_at(tokens: Sequence[Token], pairs: Dict[int, int], index: int) -> Optional[Definition]:
    if not _c_function_name(tokens, index):
        return None
    close = pairs.get(index + 1)
    if close is None or text_at(tokens, close + 1) != "{" or (close + 1) not in pairs:
        return None
    params = count_top_level_items(tokens, index + 1, close)
    if params == 1 and tokens[index + 2].text == "void" and close == index + 3:
        params = 0
    return Definition(tokens[index].text, index, close + 1, pairs[close + 1], params)


def _c_function_name(tokens: Sequence[Token], index: int) -> bool:
    """Identyfikator przed ``(``, który może być nazwą definiowanej funkcji (nie słowo kluczowe, nie wywołanie)."""
    name = tokens[index].text
    if not (name[0].isalpha() or name[0] == "_") or name in C_NOT_FUNCTIONS:
        return False
    return text_at(tokens, index - 1) not in C_NOT_BEFORE and text_at(tokens, index + 1) == "("


def _measure_all(
    tokens: Sequence[Token], definitions: List[Definition], pairs: Dict[int, int], reverse: Dict[int, int]
) -> List[FunctionMetrics]:
    result: List[FunctionMetrics] = []
    for definition, qualified in qualify(definitions):
        if not definition.is_function:
            continue
        own = list(own_indices(definition, definitions))
        values = {
            COMPLEXITY: 1 + _decisions(tokens, own),
            NESTING: _nesting(tokens, own, reverse),
            FUNC_LINES: tokens[definition.end].line - tokens[definition.head].line + 1,
        }
        if definition.params is not None:
            values[PARAMS] = definition.params
        result.append(FunctionMetrics(qualified, tokens[definition.head].line, values, True))
    return result


def _decisions(tokens: Sequence[Token], own: Sequence[int]) -> int:
    points = 0
    for index in own:
        text = tokens[index].text
        if text in DECISION_OPERATORS:
            points += 1
        elif text in DECISION_WORDS and text_at(tokens, index - 1) != ".":
            points += 1
    return points


def _nesting(tokens: Sequence[Token], own: Sequence[int], reverse: Dict[int, int]) -> int:
    """Głębokość bloków sterujących; ``else`` / ``catch`` / ``finally`` na poziomie swojego bloku."""
    frames: List[bool] = []
    depth = 0
    best = 0
    for index in own:
        text = tokens[index].text
        if text in CONTROL_WORDS and text_at(tokens, index - 1) != ".":
            best = max(best, depth + 1)
        elif text == "{":
            frames.append(_opens_control_block(tokens, index, reverse))
            depth += int(frames[-1])
        elif text == "}" and frames:
            depth -= int(frames.pop())
    return best


def _opens_control_block(tokens: Sequence[Token], brace: int, reverse: Dict[int, int]) -> bool:
    previous = text_at(tokens, brace - 1)
    if previous in BLOCK_AFTER_WORD:
        return True
    if previous != ")" or (brace - 1) not in reverse:
        return False
    keyword_index = reverse[brace - 1] - 1
    if text_at(tokens, keyword_index) == "await":
        keyword_index -= 1
    return text_at(tokens, keyword_index) in BLOCK_AFTER_PAREN and text_at(tokens, keyword_index - 1) != "."
