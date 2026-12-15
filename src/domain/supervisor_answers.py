"""Czysta logika odpowiedzi Agenta Zarządcy na pytanie workera (etap Z2, część 2; AGP-185, D-26).

Moduł bez I/O: walidacja ciała `POST /api/supervisor/answers` (odpowiedź z cytatem `<plik>#<Nagłówek H2>` albo
eskalacja do Właściciela z opcjami A/B/C), kształt argumentów nakładki `ap-answer`, tekst dostarczany do karty
workera oraz zapis i odczyt kolumny `supervisor_payload` magazynu pytań. Z `src` importuje wyłącznie
`src.domain.supervisor_review` (postać `ap-answer review` szkicu odbioru, AGP-180).

Tekst trafia do okna pytania karty workera (`blocked`), więc odmawiamy znaków sterujących (`Cc`, w tym nowej linii
i tabulatora). W odpowiedzi Zarządcy `#` i `@` są zwykłym tekstem w oknach pytań (pomiar `DZ-59`), a `/` i `!`
zostają odrzucane (ryzyko szczątkowe przy zamknięciu okna przed zapisem). Opcje eskalacji nadal odrzucają `/ ! # @`.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from src.domain.supervisor_escalation import ACTION_DIAGNOSE, DIAGNOSE_COMMAND, diagnosis_request_from_argv
from src.domain.supervisor_review import ACTION_REVIEW, REVIEW_COMMAND, review_request_from_argv

ACTION_ANSWER = "answer"
ACTION_ESCALATE = "escalate"

REASON_INVALID_REQUEST = "invalid_request"
REASON_CITATION_MISSING = "citation_missing"
REASON_INVALID_ANSWER = "invalid_answer"
REASON_INVALID_OPTIONS = "invalid_options"
REQUEST_REASONS: tuple[str, ...] = (
    REASON_INVALID_REQUEST, REASON_CITATION_MISSING, REASON_INVALID_ANSWER, REASON_INVALID_OPTIONS,
)

QUESTION_ID_RE = re.compile(r"^q-[A-Z][A-Z0-9]*-[0-9]+-[0-9a-f]{6}$")
MAX_TEXT_CHARS = 4000
FORBIDDEN_PREFIXES: tuple[str, ...] = ("/", "!", "#", "@")
ANSWER_FORBIDDEN_PREFIXES: tuple[str, ...] = ("/", "!")
OPTION_LETTERS: tuple[str, ...] = ("A", "B", "C")
MIN_OPTIONS = 2
CITATION_SEPARATOR = "#"
SOURCE_SUFFIX = " (Źródło: {citation})"
_OPTION_DIGIT_RE = re.compile(r"^[1-9]$")

ANSWER_ARGC = 4
ESCALATE_MIN_ARGC = 3 + MIN_OPTIONS
ESCALATE_MAX_ARGC = 3 + len(OPTION_LETTERS)
USAGE = (
    'ap-answer answer <id> <ścieżka#Nagłówek H2> "<odpowiedź>" | '
    'ap-answer escalate <id> <A|B|C> "A) …" "B) …" ["C) …"] | '
    f"{REVIEW_COMMAND} | {DIAGNOSE_COMMAND}"
)

PAYLOAD_FIELDS: tuple[str, ...] = ("citation", "options", "recommended", "supervisor_answer")


@dataclass(frozen=True)
class SupervisorAnswer:
    """Odpowiedź Zarządcy z cytatem `<citation_path>#<citation_heading>`."""

    question_id: str
    citation_path: str
    citation_heading: str
    answer: str

    @property
    def citation(self) -> str:
        return f"{self.citation_path}{CITATION_SEPARATOR}{self.citation_heading}"


@dataclass(frozen=True)
class SupervisorEscalation:
    """Eskalacja do Właściciela: 2–3 opcje `A) …`, `B) …`, `C) …` i litera opcji zalecanej."""

    question_id: str
    recommended: str
    options: tuple[str, ...]


ParsedRequest = SupervisorAnswer | SupervisorEscalation | str


def is_valid_question_id(value: Any) -> bool:
    """Identyfikator pytania z bufora: `q-<TICKET>-<6 znaków hex>`."""
    return isinstance(value, str) and bool(QUESTION_ID_RE.match(value))


def _has_control_char(text: str) -> bool:
    return any(unicodedata.category(ch) == "Cc" for ch in text)


def is_safe_line(text: str, *, forbidden: tuple[str, ...] = FORBIDDEN_PREFIXES) -> bool:
    """Niepusty tekst jednej linii: bez znaków `Cc`, bez zakazanych przedrostków na początku, do 4000 znaków."""
    return bool(text) and len(text) <= MAX_TEXT_CHARS and not _has_control_char(text) and not text.startswith(forbidden)


def _parse_answer(question_id: str, body: Mapping[str, Any]) -> ParsedRequest:
    raw_citation = body.get("citation")
    if not isinstance(raw_citation, str):
        return REASON_CITATION_MISSING
    citation = raw_citation.strip()
    path, sep, heading = citation.partition(CITATION_SEPARATOR)
    if not sep or not path.strip() or not heading.strip():
        return REASON_CITATION_MISSING
    if len(citation) > MAX_TEXT_CHARS or _has_control_char(citation):
        return REASON_INVALID_ANSWER
    raw_answer = body.get("answer")
    answer = raw_answer.strip() if isinstance(raw_answer, str) else ""
    if not is_safe_line(answer, forbidden=ANSWER_FORBIDDEN_PREFIXES):
        return REASON_INVALID_ANSWER
    return SupervisorAnswer(question_id, path.strip(), heading.strip(), answer)


def _option_error(index: int, option: Any) -> str | None:
    prefix = f"{OPTION_LETTERS[index]}) "
    if not isinstance(option, str) or not option.startswith(prefix):
        return REASON_INVALID_OPTIONS
    if _has_control_char(option) or not is_safe_line(option[len(prefix):].strip()):
        return REASON_INVALID_ANSWER
    return None


def _parse_escalation(question_id: str, body: Mapping[str, Any]) -> ParsedRequest:
    options = body.get("options")
    if not isinstance(options, list) or not MIN_OPTIONS <= len(options) <= len(OPTION_LETTERS):
        return REASON_INVALID_OPTIONS
    for index, option in enumerate(options):
        error = _option_error(index, option)
        if error is not None:
            return error
    recommended = body.get("recommended")
    if recommended not in OPTION_LETTERS[: len(options)]:
        return REASON_INVALID_OPTIONS
    return SupervisorEscalation(question_id, str(recommended), tuple(options))


def parse_answer_request(body: Any) -> ParsedRequest:
    """Ciało `POST /api/supervisor/answers` ⇒ odpowiedź, eskalacja albo kod powodu odmowy."""
    if not isinstance(body, Mapping):
        return REASON_INVALID_REQUEST
    question_id = body.get("question_id")
    action = body.get("action")
    if not is_valid_question_id(question_id) or action not in (ACTION_ANSWER, ACTION_ESCALATE):
        return REASON_INVALID_REQUEST
    if action == ACTION_ANSWER:
        return _parse_answer(str(question_id), body)
    return _parse_escalation(str(question_id), body)


def _escalate_from_argv(args: list[str]) -> dict[str, Any] | None:
    if not (ESCALATE_MIN_ARGC <= len(args) <= ESCALATE_MAX_ARGC) or args[2] not in OPTION_LETTERS:
        return None
    return {"action": ACTION_ESCALATE, "question_id": args[1], "recommended": args[2], "options": args[3:]}


def request_from_argv(argv: Sequence[str]) -> dict[str, Any] | None:
    """Ciało żądania z argumentów `ap-answer`; zły kształt (liczba argumentów, litera) ⇒ `None`."""
    args = list(argv)
    if not args:
        return None
    action = args[0]
    if action == ACTION_REVIEW:
        return review_request_from_argv(args)
    if action == ACTION_DIAGNOSE:
        return diagnosis_request_from_argv(args)
    if action == ACTION_ANSWER and len(args) == ANSWER_ARGC:
        return {"action": ACTION_ANSWER, "question_id": args[1], "citation": args[2], "answer": args[3]}
    return _escalate_from_argv(args) if action == ACTION_ESCALATE else None


def delivery_text(answer: str, citation: str, option_text: str, option_numbers: Collection[str]) -> str:
    """Tekst do karty workera: sam numer opcji (z `option_numbers`) albo `<answer> (Źródło: <citation>)`."""
    if _OPTION_DIGIT_RE.match(option_text) and option_text in option_numbers and answer.startswith(option_text):
        return option_text
    return answer + SOURCE_SUFFIX.format(citation=citation)


def option_number_error(answer: str, option_numbers: Collection[str]) -> str | None:
    """Powód niedostarczenia, gdy `answer` (już po `strip()` z `_parse_answer`) to cyfra spoza niepustej listy opcji."""
    if not option_numbers or not _OPTION_DIGIT_RE.match(answer) or answer in option_numbers:
        return None
    return f"numer opcji {answer} jest spoza listy opcji pytania ({', '.join(sorted(option_numbers))})"


def answer_payload(citation: str, supervisor_answer: str | None = None) -> str:
    """JSON kolumny `supervisor_payload` dla odpowiedzi; `supervisor_answer` tylko po dostarczeniu."""
    data: dict[str, Any] = {"citation": citation}
    if supervisor_answer is not None:
        data["supervisor_answer"] = supervisor_answer
    return json.dumps(data, ensure_ascii=False)


def escalation_payload(options: Sequence[str], recommended: str) -> str:
    """JSON kolumny `supervisor_payload` dla eskalacji: opcje i litera zalecanej."""
    return json.dumps({"options": list(options), "recommended": recommended}, ensure_ascii=False)


def unpack_payload(raw: str | None) -> dict[str, Any]:
    """Kolumna `supervisor_payload` ⇒ cztery pola `citation`, `options`, `recommended`, `supervisor_answer`.

    Brak kolumny albo uszkodzony JSON ⇒ cztery `None` (pytanie nadal widoczne w GUI).
    """
    empty: dict[str, Any] = {name: None for name in PAYLOAD_FIELDS}
    if not raw:
        return empty
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    return {name: data.get(name) for name in PAYLOAD_FIELDS}
