"""Czysta logika domeny sekcji bezpieczeństwa w zleceniu recenzenta QA (AGP-112).

Moduł warstwy `domain/` bez I/O i bez importów spoza biblioteki standardowej:
rozpoznaje poziom ryzyka z nagłówka płotu (`> **Ryzyko:**`, SB D-15 p. 5), wykrywa
ścieżki ryzyka w diffie (w tym zmiany nazwy i ścieżki w cudzysłowie gita) oraz
wywołania procesów w dodanych liniach diffu, a następnie składa treść kryterium 5
„Bezpieczeństwo” dla promptu recenzenta QA.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

RISK_PATH_PATTERNS: tuple[str, ...] = (
    r"^src/server\.py$",
    r"^src/pty_ws\.py$",
    r"^docker/",
    r"^scripts/hooks/",
    r"^contracts/",
    r"^src/fence_parser\.py$",
    r"^src/domain/fences/",
    r"^src/api/",
    r"^src/domain/request_guard\.py$",
    r"^src/domain/sessions\.py$",
    r"^src/adapters/instance_token\.py$",
    r"^src/(agent|claude|agy)_trust\.py$",
    r"^src/prompts\.py$",
)

RISK_CONTENT_RE = re.compile(
    r"\b(?:subprocess\b|os\.system\b|os\.popen\b|os\.exec|pty\.spawn\b)"
)

_RISK_LEVELS: frozenset[str] = frozenset({"brak", "niskie", "wysokie"})
_RISK_LINE_RE = re.compile(r"^[ \t]*>[ \t]*\*\*Ryzyko:\*\*[ \t]*(.*)$")
_DIFF_GIT_PREFIX = "diff --git "
_OCTAL_FIRST = frozenset("0123")
_OCTAL_DIGITS = frozenset("01234567")
_GIT_ESCAPES: dict[str, int] = {
    "a": 0x07,
    "b": 0x08,
    "t": 0x09,
    "n": 0x0A,
    "v": 0x0B,
    "f": 0x0C,
    "r": 0x0D,
    '"': 0x22,
    "\\": 0x5C,
}

_SECURITY_CHECKLIST: tuple[str, ...] = (
    "wywołania procesów (`shell=True`, polecenie jako napis, argumenty od użytkownika lub z ekranu terminala)",
    "ścieżki plików z wejścia (wyjście poza katalog)",
    "uwierzytelnienie i `Origin` endpointów (D-19)",
    "sekrety w logach, diffie i odpowiedziach",
    "deserializacja (`pickle`, `yaml.load`, `eval`, `exec`)",
    "prawa i atomowość zapisu plików",
    "obejście bramek gita (`--no-verify`, edycja hooków)",
)


def fence_risk_level(fence_text: str) -> str | None:
    """Odczytuje poziom ryzyka z pierwszej linii `> **Ryzyko:** <poziom>[ …]` przed pierwszym `## `."""
    if not fence_text:
        return None
    for line in fence_text.splitlines():
        if line.startswith("## "):
            break
        match = _RISK_LINE_RE.match(line)
        if match is None:
            continue
        parts = match.group(1).strip().split(maxsplit=1)
        level = parts[0].lower() if parts else ""
        return level if level in _RISK_LEVELS else None
    return None


def _decode_git_escape(inner: str, index: int) -> tuple[bytes, int]:
    """Dekoduje sekwencję ucieczki gita zaczynającą się od `\\` pod `index`."""
    length = len(inner)
    if index + 1 >= length:
        return b"\\", index + 1
    nxt = inner[index + 1]
    if (
        index + 3 < length
        and nxt in _OCTAL_FIRST
        and inner[index + 2] in _OCTAL_DIGITS
        and inner[index + 3] in _OCTAL_DIGITS
    ):
        return bytes([int(inner[index + 1 : index + 4], 8)]), index + 4
    if nxt in _GIT_ESCAPES:
        return bytes([_GIT_ESCAPES[nxt]]), index + 2
    return nxt.encode("utf-8"), index + 2


def _unquote_git_path(raw: str) -> str:
    """Zdejmuje cudzysłów gita i dekoduje ucieczki (ósemkowe UTF-8 oraz `\\n`, `\\t`, `\\\"`, `\\\\`)."""
    if len(raw) < 2 or raw[0] != '"' or raw[-1] != '"':
        return raw
    inner = raw[1:-1]
    buf = bytearray()
    index = 0
    length = len(inner)
    while index < length:
        ch = inner[index]
        if ch == "\\":
            decoded, index = _decode_git_escape(inner, index)
            buf.extend(decoded)
        else:
            buf.extend(ch.encode("utf-8"))
            index += 1
    return buf.decode("utf-8", errors="replace")


def _find_quoted_end(text: str, start: int) -> int:
    """Indeks zamykającego nieucieczkowego `\"` od pozycji `start` albo `-1`."""
    index = start + 1
    length = len(text)
    while index < length:
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return index
        index += 1
    return -1


def _split_quoted_right(rest: str) -> tuple[str, str] | None:
    idx = rest.find(' "')
    while idx >= 0:
        if _find_quoted_end(rest, idx + 1) == len(rest) - 1:
            return rest[:idx], rest[idx + 1 :]
        idx = rest.find(' "', idx + 1)
    return None


def _split_unquoted_pair(rest: str) -> tuple[str, str] | None:
    mid = len(rest) // 2
    same_len = len(rest) % 2 == 1 and rest[mid] == " "
    if same_len and rest.startswith("a/") and rest[mid + 1 :].startswith("b/") and rest[2:mid] == rest[mid + 3 :]:
        return rest[:mid], rest[mid + 1 :]
    left, sep, right = rest.partition(" b/")
    if sep:
        return left, f"b/{right}"
    parts = rest.split(" ", 1)
    return (parts[0], parts[1]) if len(parts) == 2 else None


def _parse_diff_git_header(line: str) -> tuple[str, str] | None:
    """Wyodrębnia ścieżki `(a_path, b_path)` z linii `diff --git ...` bez prefiksów `a/` i `b/`."""
    rest = line[len(_DIFF_GIT_PREFIX) :]
    if rest.startswith('"'):
        end = _find_quoted_end(rest, 0)
        pair = (rest[: end + 1], rest[end + 2 :]) if end > 0 and rest[end + 1 : end + 2] == " " else None
    elif rest.endswith('"'):
        pair = _split_quoted_right(rest)
    else:
        pair = _split_unquoted_pair(rest)
    if pair is None:
        return None
    raw_a, raw_b = pair
    return _unquote_git_path(raw_a).removeprefix("a/"), _unquote_git_path(raw_b).removeprefix("b/")


def _append_unique(items: list[str], seen: set[str], value: str) -> None:
    if value not in seen:
        seen.add(value)
        items.append(value)


def _matches_risk_path(path: str) -> bool:
    return any(re.search(pattern, path) for pattern in RISK_PATH_PATTERNS)


def _path_from_plus_header(line: str) -> str:
    raw = line[4:].strip()
    if raw == "/dev/null":
        return ""
    return _unquote_git_path(raw).removeprefix("b/")


def _record_risk_paths(
    paths: tuple[str, str], risk_paths: list[str], seen_risk: set[str],
) -> None:
    for candidate in paths:
        if _matches_risk_path(candidate):
            _append_unique(risk_paths, seen_risk, candidate)


def _scan_diff(diff_text: str) -> tuple[list[str], list[str]]:
    """Zwraca pary list bez duplikatów w kolejności diffu: `(ścieżki_ryzyka, pliki_z_wywołaniem_procesu)`."""
    risk_paths: list[str] = []
    seen_risk: set[str] = set()
    process_files: list[str] = []
    seen_process: set[str] = set()
    current_file = ""
    has_diff_git = False
    for line in diff_text.splitlines():
        if line.startswith(_DIFF_GIT_PREFIX):
            parsed = _parse_diff_git_header(line)
            if parsed is not None:
                current_file = parsed[1]
                has_diff_git = True
                _record_risk_paths(parsed, risk_paths, seen_risk)
        elif line.startswith("+++ ") and not has_diff_git:
            current_file = _path_from_plus_header(line)
        elif line.startswith("+") and not line.startswith("+++") and RISK_CONTENT_RE.search(line[1:]):
            _append_unique(process_files, seen_process, current_file or "(diff)")
    return risk_paths, process_files


def security_triggers(fence_text: str, diff_text: str) -> list[str]:
    """Wyznacza powody włączenia kryterium 5 „Bezpieczeństwo” w stałej kolejności i bez duplikatów."""
    triggers: list[str] = []
    if fence_risk_level(fence_text) == "wysokie":
        triggers.append("Ryzyko: wysokie w płocie")
    if diff_text:
        risk_paths, process_files = _scan_diff(diff_text)
        triggers.extend(f"ścieżka ryzyka: {path}" for path in risk_paths)
        triggers.extend(f"wywołanie procesu w dodanej linii {path}" for path in process_files)
    return triggers


def render_security_section(triggers: Sequence[str]) -> str:
    """Renderuje kryterium 5 „Bezpieczeństwo” z powodami włączenia, listą kontrolną i zasadą FAIL."""
    if not triggers:
        return ""
    reasons = "\n".join(f"   - {reason}" for reason in triggers)
    checklist = "\n".join(f"   - {item}" for item in _SECURITY_CHECKLIST)
    return (
        "5. Bezpieczeństwo (sekcja włączona automatycznie):\n"
        "   Powody włączenia:\n"
        f"{reasons}\n"
        "   Lista kontrolna:\n"
        f"{checklist}\n"
        "   Zasada werdyktu: każde ustalenie bezpieczeństwa P0 albo P1 oznacza werdykt FAIL."
    )
