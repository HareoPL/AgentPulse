"""Szkic czterech pól odbioru złożony wyłącznie z faktów gałęzi zadania (AGP-195).

Czysta warstwa domenowa: bez I/O i bez importów `src`. Fakty (commity, `numstat`, tekst płotu) dostarcza adapter
`src/api/signoff/draft.py`. Szkic nie trafia do pliku płotu — Właściciel czyta go, poprawia i zatwierdza w GUI.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

TICKET_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")
"""Identyfikator zadania `KLUCZ-NNN`; inny `ticket` nie dociera do gita."""

SHORT_SHA_LEN = 7
MAX_LISTED_PATHS = 30
MINUS_SIGN = "−"

REASON_INVALID_TICKET = "nieprawidłowy identyfikator zadania (wzorzec KLUCZ-NNN)"
REASON_NO_BRANCH = "brak gałęzi zadania — szkic powstaje z commitów gałęzi"
REASON_NO_IMPL_COMMITS = "brak commitów implementacji na gałęzi zadania"

_LIVE_MARKERS = ("na żywo", "po odbiorze")
_WYROCZNIA_HEADER_RE = re.compile(r"^## Wyrocznia\b.*$", re.MULTILINE)
_NEXT_SECTION_RE = re.compile(r"^## ", re.MULTILINE)
_LABEL_RE = re.compile(r"^\(([a-z0-9]+)\)\s*", re.IGNORECASE)
_THEN_RE = re.compile(r"^\s+-\s*Then:\s*(.*)$")
_VERDICT_LINE_RE = re.compile(r"^Weryfikacja:", re.MULTILINE | re.IGNORECASE)


@dataclass(frozen=True)
class CommitFact:
    """Jeden commit gałęzi zadania: pełny SHA, temat i pełna treść komunikatu."""

    sha: str
    subject: str
    body: str


@dataclass(frozen=True)
class DraftFacts:
    """Fakty gałęzi zadania; `commits` od najstarszego, `numstat` jako `(dodane, usunięte, ścieżka)`."""

    ticket: str
    branch: str | None
    commits: tuple[CommitFact, ...]
    numstat: tuple[tuple[str, str, str], ...]
    fence_text: str | None


@dataclass(frozen=True)
class SignoffDraft:
    """Wynik składania szkicu; `fields` to cztery pola odbioru albo `None`, gdy szkic niedostępny."""

    available: bool
    reason: str | None
    fields: Mapping[str, str] | None
    verdict_stale: bool | None


def _footers(body: str, key: str) -> list[str]:
    """Wartości stopki `key:` (bez rozróżniania wielkości liter); stopka to jedna linia."""
    pattern = re.compile(rf"^{re.escape(key)}:[ \t]*(.*)$", re.MULTILINE | re.IGNORECASE)
    return [m.group(1).strip() for m in pattern.finditer(body)]


def _first_footer(body: str, key: str) -> str | None:
    values = [v for v in _footers(body, key) if v]
    return values[0] if values else None


def _is_verdict(commit: CommitFact) -> bool:
    return _VERDICT_LINE_RE.search(commit.body) is not None


def _short(sha: str) -> str:
    return sha[:SHORT_SHA_LEN]


def _unavailable_reason(facts: DraftFacts, impl: list[CommitFact]) -> str | None:
    if not TICKET_RE.match(facts.ticket):
        return REASON_INVALID_TICKET
    if facts.branch is None:
        return REASON_NO_BRANCH
    if not impl:
        return REASON_NO_IMPL_COMMITS
    return None


def _files_line(numstat: tuple[tuple[str, str, str], ...]) -> str:
    added = sum(int(a) for a, _, _ in numstat if a.isdigit())
    deleted = sum(int(d) for _, d, _ in numstat if d.isdigit())
    paths = [f"`{p}`" for _, _, p in numstat]
    listed = ", ".join(paths[:MAX_LISTED_PATHS])
    rest = len(paths) - MAX_LISTED_PATHS
    suffix = f" i {rest} innych" if rest > 0 else ""
    return f"- Pliki ({len(paths)}, +{added}/{MINUS_SIGN}{deleted}): {listed}{suffix}"


def _compose_zmieniono(impl: list[CommitFact], numstat: tuple[tuple[str, str, str], ...]) -> str:
    lines = [f"- {c.subject} (`{_short(c.sha)}`)" for c in impl]
    if numstat:
        lines.append(_files_line(numstat))
    return "\n".join(lines)


def _verdict_line(verdict: CommitFact | None, last_impl: CommitFact) -> tuple[str, bool | None]:
    if verdict is None:
        return "- Werdykt QA: brak", None
    raw = _first_footer(verdict.body, "Weryfikacja") or ""
    result = raw.split()[0].upper() if raw else "?"
    reviewer = _first_footer(verdict.body, "Recenzent")
    parts = [f"`{reviewer}`" if reviewer else "bez `Recenzent`"]
    review_head = _first_footer(verdict.body, "Recenzja-HEAD")
    head = review_head.split()[0].strip("`").lower() if review_head else ""
    stale: bool | None = None
    if head:
        stale = not last_impl.sha.lower().startswith(head)
        state = f"nieaktualny — ostatni commit implementacji `{_short(last_impl.sha)}`" if stale else "aktualny"
        parts += [f"`Recenzja-HEAD` `{_short(head)}`", state]
    else:
        parts.append("bez `Recenzja-HEAD`")
    return f"- Werdykt QA: {result} ({', '.join(parts)})", stale


def _compose_zmierzono(impl: list[CommitFact], verdict: CommitFact | None) -> tuple[str, bool | None]:
    lines: list[str] = []
    for commit in impl:
        lines += [f"- Wyrocznia (`{_short(commit.sha)}`): {v}" for v in _footers(commit.body, "Wyrocznia") if v]
        lines += [f"- Mutacja (`{_short(commit.sha)}`): {v}" for v in _footers(commit.body, "Mutacja") if v]
    verdict_text, stale = _verdict_line(verdict, impl[-1])
    lines.append(verdict_text)
    return "\n".join(lines), stale


def _oracle_points(fence_text: str) -> list[list[str]]:
    """Punkty najwyższego poziomu sekcji `## Wyrocznia` (linia `- ` w kolumnie 0 z wierszami kontynuacji)."""
    header = _WYROCZNIA_HEADER_RE.search(fence_text)
    if header is None:
        return []
    nxt = _NEXT_SECTION_RE.search(fence_text, header.end())
    section = fence_text[header.end():nxt.start() if nxt else len(fence_text)]
    points: list[list[str]] = []
    for line in section.splitlines():
        if line.startswith("- "):
            points.append([line[2:]])
        elif points and line.strip():
            points[-1].append(line)
    return points


def _one_line(lines: list[str]) -> str:
    return " ".join(part.strip() for part in lines if part.strip())


def _is_live(point: list[str]) -> bool:
    text = _one_line(point).lower()
    return any(marker in text for marker in _LIVE_MARKERS)


def _then_text(point: list[str]) -> str | None:
    for idx, line in enumerate(point[1:], start=1):
        m = _THEN_RE.match(line)
        if m:
            rest = [cont for cont in point[idx + 1:] if not cont.strip().startswith("- ")]
            return _one_line([m.group(1), *rest])
    return None


def _refutation(point: list[str], letter: str) -> str | None:
    then = _then_text(point)
    if then is not None:
        return f"- ({letter}) nie zachodzi: {then}"
    paragraph: list[str] = []
    for line in point:
        if paragraph and line.strip().startswith("- "):
            break
        paragraph.append(line)
    text = _LABEL_RE.sub("", _one_line(paragraph), count=1)
    if not text or text.endswith(":"):
        return None
    return f"- ({letter}) nie zachodzi: {text}"


def _point_letter(point: list[str], index: int) -> str:
    m = _LABEL_RE.match(point[0])
    return m.group(1) if m else chr(ord("a") + index)


def _compose_fence_fields(fence_text: str | None, ticket: str, impl: list[CommitFact]) -> tuple[str, str]:
    if fence_text is None:
        missing = f"- Nie odczytano płotu `docs/tasks/{ticket}.md` z gałęzi zadania."
        return missing, missing
    live: list[str] = []
    refuted: list[str] = []
    for index, point in enumerate(_oracle_points(fence_text)):
        if _is_live(point):
            live.append(f"- {_one_line(point)}")
            continue
        line = _refutation(point, _point_letter(point, index))
        if line is not None:
            refuted.append(line)
    for commit in impl:
        refuted += [
            f"- Mutacja (`{_short(commit.sha)}`) przestaje dawać czerwone testy: {v}"
            for v in _footers(commit.body, "Mutacja") if v
        ]
    not_run = "\n".join(live) if live else "- Płot nie ma punktów wyroczni na żywo."
    refute = "\n".join(refuted) if refuted else "- Płot nie podaje oczekiwanych wyników w `## Wyrocznia`."
    return not_run, refute


def compose_signoff_draft(facts: DraftFacts) -> SignoffDraft:
    """Składa szkic czterech pól odbioru z faktów gałęzi; bez modelu AI i bez zapisu."""
    impl = [c for c in facts.commits if not _is_verdict(c)]
    reason = _unavailable_reason(facts, impl)
    if reason is not None:
        return SignoffDraft(available=False, reason=reason, fields=None, verdict_stale=None)
    verdicts = [c for c in facts.commits if _is_verdict(c)]
    zmierzono, stale = _compose_zmierzono(impl, verdicts[-1] if verdicts else None)
    nie_uruchomiono, co_by_to_obaliło = _compose_fence_fields(facts.fence_text, facts.ticket, impl)
    fields = {
        "zmieniono": _compose_zmieniono(impl, facts.numstat),
        "zmierzono": zmierzono,
        "nie_uruchomiono": nie_uruchomiono,
        "co_by_to_obaliło": co_by_to_obaliło,
    }
    return SignoffDraft(available=True, reason=None, fields=fields, verdict_stale=stale)
