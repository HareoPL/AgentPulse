"""Plan odpowiedzi dla ekranu karty workera w stanie `blocked` (AGP-108, AGP-187, AGP-217; czysta logika bez I/O)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from src.domain.question_windows import classify_blocked_screen, max_option_number, write_in_option

_SINGLE_DIGIT_RE = re.compile(r"^[1-9]$")


@dataclass(frozen=True)
class ReplyStep:
    kind: Literal["keys", "input"]
    value: str


@dataclass(frozen=True)
class BlockedReplyPlan:
    steps: tuple[ReplyStep, ...] = ()
    needs_human: str | None = None


def _out_of_range_error(screen: str, digit: str) -> str | None:
    max_opt = max_option_number(screen)
    if max_opt is None:
        return f"numer opcji {digit} jest spoza listy (brak opcji na ekranie)"
    return f"numer opcji {digit} jest spoza listy na ekranie (1–{max_opt})" if int(digit) > max_opt else None


def _plan_question_tool(text: str, write_in: str, is_digit: bool) -> BlockedReplyPlan:
    stripped = text.strip()
    if is_digit:
        if stripped == write_in:
            return BlockedReplyPlan(needs_human="okno pytania agy — opcja Write-in wymaga tekstu odpowiedzi")
        return BlockedReplyPlan(steps=(ReplyStep("keys", stripped),))
    if not stripped or "\n" in stripped or "\r" in stripped:
        return BlockedReplyPlan(needs_human="okno pytania agy — odpowiedź: numer opcji albo jedna linia tekstu")
    return BlockedReplyPlan(steps=(ReplyStep("keys", write_in), ReplyStep("input", stripped), ReplyStep("keys", "enter")))


def _plan_option_window(text: str, kind: str, *, allow_option: bool, is_digit: bool) -> BlockedReplyPlan:
    stripped = text.strip()
    if is_digit:
        if kind == "options" and not allow_option:
            return BlockedReplyPlan(needs_human="okno zgody na narzędzie — wymagany numer opcji od człowieka")
        return BlockedReplyPlan(steps=(ReplyStep("keys", stripped),))
    if kind == "options":
        return BlockedReplyPlan(needs_human="okno zgody na narzędzie — wymagany numer opcji od człowieka")
    return BlockedReplyPlan(steps=(ReplyStep("input", text.rstrip("\r\n")), ReplyStep("keys", "enter")))


def plan_blocked_reply(screen: str, text: str, *, allow_option: bool) -> BlockedReplyPlan:
    """Buduje plan odpowiedzi dla ekranu w stanie `blocked` bez wywołań I/O."""
    stripped = text.strip()
    is_digit = bool(_SINGLE_DIGIT_RE.match(stripped))
    if is_digit and (range_err := _out_of_range_error(screen, stripped)) is not None:
        return BlockedReplyPlan(needs_human=range_err)
    kind = classify_blocked_screen(screen)
    if kind == "question_tool":
        return _plan_question_tool(text, write_in_option(screen) or "", is_digit)
    if kind == "none":
        return BlockedReplyPlan(needs_human="brak rozpoznanego bloku opcji na ekranie")
    return _plan_option_window(text, kind, allow_option=allow_option, is_digit=is_digit)
