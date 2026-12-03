"""Moduł konsultacji technicznej z Planistą Second Brain bez zgadywania (AGP-029).

Weryfikuje pytania zadawane przez agentów wykonawczych w runtime Herdr w oparciu
o sprawdzalne fakty i standardy w repozytorium Second Brain (01_Projects/, 02_Areas/,
docs/decisions.md, standard-prowadzenia-projektu/). W przypadku braku faktu
zwraca token [BRAK_WIEDZY_W_SECOND_BRAIN] i eskaluje pytanie do Człowieka.
"""
from __future__ import annotations

import itertools
import logging
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from src.cli_tool import load_ai_config, resolve_cli_tool
from src.domain.question_windows import SCREEN_READ_LINES
from src.herdr_agents import AgentChannel, AgentResult, HerdrAgentChannel
from src.herdr_client import HerdrClient
from src.question_buffer import (
    STATE_PENDING_PLANNER,
    STATE_PENDING_SUPERVISOR,
    QuestionBuffer,
    QuestionItem,
    get_question_buffer,
)
from src.prompts import TOKEN_NO_KNOWLEDGE, build_planner_consultation_prompt  # builder żyje w src.prompts (AGP-040)
from src.second_brain_sync import resolve_second_brain_dir
from src.terminal_bridge import WORKER_LABEL_RE

logger = logging.getLogger("agentpulse.planner_consultant")


def resolve_second_brain_path(path_override: Path | str | None = None) -> Path:
    """Zwraca ścieżkę do katalogu Second Brain przez centralny resolver (AGP-030)."""
    return resolve_second_brain_dir(path_override)


def parse_planner_response(response_text: str) -> tuple[bool, str]:
    """Analizuje odpowiedź Planisty: sprawdza czy wiedza została znaleziona czy wymagana jest eskalacja."""
    if not response_text or not response_text.strip():
        return False, "Pusta odpowiedź od modelu Planisty."

    text = response_text.strip()
    if TOKEN_NO_KNOWLEDGE in text:
        # Wyciągamy powód eskalacji
        reason_match = re.search(r"Powód:\s*(.+)", text, re.IGNORECASE)
        reason = reason_match.group(1).strip() if reason_match else text
        return False, reason

    # Odpowiedź znaleziona w faktach Second Brain
    return True, text


def consult_planner_headless(
    ticket: str,
    question: str,
    second_brain_dir: Path | str | None = None,
    context: dict[str, Any] | None = None,
    timeout: float = 30.0,
    ai_config: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Wywołuje model Planisty CLI w trybie bezgłowym (`<cli> -p <prompt>`) w katalogu Second Brain.

    Narzędzie i model pochodzą z Ustawień Globalnych (`default_ai_tool`, `default_model`) — AGP-032.
    """
    sb_dir = resolve_second_brain_path(second_brain_dir)
    prompt = build_planner_consultation_prompt(ticket, question, context)

    cfg = ai_config if ai_config is not None else load_ai_config()
    cli_tool = resolve_cli_tool(cfg=cfg)
    cli_cmd: list[str] | None = None
    if shutil.which(cli_tool):
        cli_cmd = [cli_tool, "-p", prompt]
        model = str(cfg.get("default_model") or "").strip()
        if model:
            cli_cmd.extend(["--model", model])

    if not cli_cmd or not sb_dir.is_dir():
        # Środowisko testowe / brak zainstalowanego CLI w danym procesie
        logger.debug("Brak CLI agy/claude lub katalogu second-brain, fallback do reguł lokalnych")
        return False, f"Brak dostępnego narzędzia CLI Planisty w środowisku (wymaga interwencji człowieka: {question})"

    try:
        proc = subprocess.run(
            cli_cmd,
            cwd=str(sb_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            return parse_planner_response(proc.stdout)
        return False, f"Błąd wykonania CLI Planisty (kod: {proc.returncode}): {proc.stderr[:100]}"
    except Exception as e:
        logger.warning("Wyjątek podczas konsultacji z Planistą: %s", e)
        return False, f"Błąd komunikacji z modelem Planisty: {e}"


_NUMBERED_OPTION_RE = re.compile(r"^([1-9])\. (.*)$")
_OWN_TEXT_OPTIONS = frozenset({"Write-in...", "Type something.", "Chat about this"})


def option_reply(question: str, answer: str) -> str:
    """Tekst do workera: sam numer opcji, gdy pierwsza linia odpowiedzi to numer opcji pytania; inaczej cała odpowiedź.

    Opcje tekstu własnego (`Write-in...`, `Type something.`, `Chat about this`) dostają całą odpowiedź (AGP-187).
    """
    options: dict[str, str] = {}
    for line in (question or "").splitlines():
        match = _NUMBERED_OPTION_RE.match(line.strip())
        if match is not None:
            options[match.group(1)] = match.group(2).strip()
    stripped = (answer or "").strip()
    first = stripped.splitlines()[0].strip() if stripped else ""
    if len(options) < 2 or first not in options or options[first] in _OWN_TEXT_OPTIONS:
        return answer
    return first


ConsultFn = Callable[..., tuple[bool, str]]
SpawnFn = Callable[[Callable[[], None]], None]
RouteFn = Callable[[QuestionItem], str]

_consultation_counter = itertools.count(1)
_counter_lock = threading.Lock()


def _next_consultation_number() -> int:
    with _counter_lock:
        return next(_consultation_counter)


def spawn_daemon_thread(job: Callable[[], None]) -> None:
    """Uruchamia konsultację w wątku tła, aby cykl demona nie czekał na `claude -p`."""
    threading.Thread(target=job, name="planner-consultation", daemon=True).start()


def _deliver_planner_answer(
    herdr_client: HerdrClient,
    buf: QuestionBuffer,
    item: QuestionItem,
    answer: str,
    channel: AgentChannel | None = None,
) -> None:
    """Wysyła odpowiedź Planisty (sam numer opcji wg `option_reply`) przez `reply(allow_option=False)`; porażka ⇒ eskalacja."""
    ch = channel if channel is not None else HerdrAgentChannel(herdr_client)
    pane_id = herdr_client.resolve_pane_id(item.worker_name)
    res = ch.reply(pane_id, option_reply(item.question, answer), allow_option=False) if pane_id else AgentResult(
        status="not_found", error=f"Nie znaleziono panelu dla {item.worker_name}"
    )
    if res.status == "sent":
        buf.mark_resolved_by_planner(item.id, answer)
        return
    if res.status == "needs_human":
        cause = res.error or "okno zgody na narzędzie — decyzja człowieka"
        buf.mark_escalated_to_human(item.id, reason=f"{cause}; propozycja Planisty: {answer}")
        return
    detail = "agent zajęty" if res.status == "busy" else f"błąd kanału ({res.status})"
    buf.mark_escalated_to_human(item.id, reason=f"{detail} — odpowiedź niedostarczona: {answer}")


def _run_consultation(
    herdr_client: HerdrClient,
    buf: QuestionBuffer,
    item: QuestionItem,
    cwd: str,
    consult: ConsultFn,
    second_brain_dir: Path | str | None,
    channel: AgentChannel | None = None,
) -> None:
    """Konsultuje przejęte pytanie i kończy je stanem `RESOLVED_BY_PLANNER` albo `PENDING_HUMAN`."""
    number = _next_consultation_number()
    started = time.monotonic()
    try:
        is_resolved, answer_or_reason = consult(
            ticket=item.ticket,
            question=item.question,
            second_brain_dir=second_brain_dir,
            context={"worker_cwd": cwd},
        )
    except Exception as e:  # noqa: BLE001 — wątek tła nie może zostawić pytania w CONSULTING
        logger.warning("Wyjątek konsultacji pytania %s: %s", item.id, e)
        is_resolved, answer_or_reason = False, f"Błąd konsultacji Planisty: {e}"
    logger.info(
        "Konsultacja Planisty #%d: pytanie %s (%s), %.2f s, wynik: %s",
        number, item.id, item.ticket, time.monotonic() - started,
        "rozwiązane" if is_resolved else "eskalacja",
    )
    if not is_resolved:
        buf.mark_escalated_to_human(item.id, reason=answer_or_reason)
        return
    _deliver_planner_answer(herdr_client, buf, item, answer_or_reason, channel)


@dataclass(frozen=True)
class ConsultationRunner:
    """Start konsultacji pytania już przejętego `claim_for_consultation` (zapas skrzynki Zarządcy, AGP-048)."""

    consult: ConsultFn | None = None
    spawn: SpawnFn | None = None
    second_brain_dir: Path | str | None = None

    def start(self, herdr_client: HerdrClient, buf: QuestionBuffer, item: QuestionItem, cwd: str) -> None:
        """Konsultacja w tle jak w `process_pending_questions_cycle`; nie czeka na jej wynik."""
        consult_fn = self.consult or consult_planner_headless
        spawn_fn = self.spawn or spawn_daemon_thread
        sb_dir = self.second_brain_dir
        spawn_fn(lambda: _run_consultation(herdr_client, buf, item, cwd, consult_fn, sb_dir))


def _move_to_supervisor_inbox(buf: QuestionBuffer, item: QuestionItem, route: RouteFn | None) -> None:
    """Przy `route(item) == PENDING_SUPERVISOR` nowe pytanie trafia do skrzynki Zarządcy zamiast do konsultacji."""
    if route is None or route(item) != STATE_PENDING_SUPERVISOR:
        return
    if buf.claim_for_consultation(item.id, from_states=(STATE_PENDING_PLANNER,), to_state=STATE_PENDING_SUPERVISOR):
        logger.info("Pytanie %s (%s) w skrzynce Zarządcy — konsultacja Planisty czeka na zapas.", item.id, item.ticket)


def process_pending_questions_cycle(
    herdr_client: HerdrClient,
    buffer: QuestionBuffer | None = None,
    second_brain_dir: Path | str | None = None,
    consult: ConsultFn | None = None,
    spawn: SpawnFn | None = None,
    route: RouteFn | None = None,
) -> int:
    """Cykl nadzoru: karty workerów `blocked` ⇒ nowe pytania przejęte do konsultacji w tle (AGP-058).

    `route` (AGP-048, tylko przy `Z2`) wskazuje stan nowego pytania; `None` ⇒ zachowanie sprzed skrzynki Zarządcy.
    Zwraca liczbę pytań przekazanych do konsultacji w tym cyklu; nie czeka na jej wynik.
    """
    buf = buffer or get_question_buffer()
    consult_fn = consult or consult_planner_headless
    spawn_fn = spawn or spawn_daemon_thread
    blocked_terminals = herdr_client.get_blocked_terminals()
    blocked_names = {str(t.get("name", "")) for t in blocked_terminals}
    buf.release_workers_except(blocked_names)
    started_count = 0

    for term in blocked_terminals:
        name = str(term.get("name", ""))
        if not WORKER_LABEL_RE.match(name):
            logger.debug("Karta %r pominięta: nie jest kartą workera", name)
            continue

        raw_out = herdr_client.read_terminal_output(name, lines=SCREEN_READ_LINES)
        question_text = herdr_client.extract_question_prompt(raw_out)
        if not question_text:
            continue

        item = buf.add_or_update(
            ticket=name,
            worker_name=name,
            question=question_text,
            raw_output=raw_out,
            initial_state=STATE_PENDING_PLANNER,
        )
        _move_to_supervisor_inbox(buf, item, route)
        if not buf.claim_for_consultation(item.id):
            logger.debug("Pytanie %s (%s) pominięte: już przejęte lub rozpatrzone", item.id, name)
            continue

        cwd = str(term.get("cwd", ""))
        spawn_fn(lambda it=item, wd=cwd: _run_consultation(herdr_client, buf, it, wd, consult_fn, second_brain_dir))
        started_count += 1

    return started_count
