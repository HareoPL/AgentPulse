"""Moduł konsultacji technicznej z Planistą Second Brain bez zgadywania (AGP-029).

Weryfikuje pytania zadawane przez agentów wykonawczych w runtime Herdr w oparciu
o sprawdzalne fakty i standardy w repozytorium Second Brain (01_Projects/, 02_Areas/,
docs/decisions.md, standard-prowadzenia-projektu-1.8.5). W przypadku braku faktu
zwraca token [BRAK_WIEDZY_W_SECOND_BRAIN] i eskaluje pytanie do Człowieka.
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from src.cli_tool import load_ai_config, resolve_cli_tool
from src.herdr_client import HerdrClient
from src.question_buffer import (
    STATE_PENDING_PLANNER,
    QuestionBuffer,
    get_question_buffer,
)
from src.second_brain_sync import resolve_second_brain_dir

logger = logging.getLogger("agentpulse.planner_consultant")

TOKEN_NO_KNOWLEDGE = "[BRAK_WIEDZY_W_SECOND_BRAIN]"


def resolve_second_brain_path(path_override: Path | str | None = None) -> Path:
    """Zwraca ścieżkę do katalogu Second Brain przez centralny resolver (AGP-030)."""
    return resolve_second_brain_dir(path_override)


def build_planner_consultation_prompt(ticket: str, question: str, context: dict[str, Any] | None = None) -> str:
    """Buduje pancerny prompt wykluczający konfabulację i wymuszający fact-grounding w Second Brain."""
    ctx_str = ""
    if context:
        ctx_parts = [f"- {k}: {v}" for k, v in context.items() if v]
        if ctx_parts:
            ctx_str = "KONTEKST ZADANIA:\n" + "\n".join(ctx_parts) + "\n\n"

    return f"""Jesteś Ekspertem Architektury i Weryfikatorem Wiedzy Second Brain w Standardzie 1.8.5.
Pracujesz jako automatyczny doradca techniczny dla pracującego agenta wykonawczego dla zadania {ticket}.

{ctx_str}ZADANE PYTANIE OD AGENTA:
"{question}"

TWOJE JEDYNE ŹRÓDŁO WIEDZY (FACT GROUNDING):
Wyrocznią faktów jest repozytorium Second Brain (pliki: 01_Projects/, 02_Areas/, docs/decisions.md, contracts/, standard-prowadzenia-projektu-1.8.5/).

ŻELAZNE ZASADY KONSULTACJI:
1. BEZWZGLĘDNY ZAKAZ ZGADYWANIA I KONFABULACJI: Nie domyślaj się intencji Właściciela, nie twórz nowych zasad architektonicznych i nie wybieraj arbitralnie rozwiązań, które nie są wprost zapisane w Second Brain.
2. ZAKAZ AUTONOMICZNYCH DECYZJI BIZNESOWYCH I ARBITRALNYCH: Jeśli pytanie dotyczy wyboru nowej biblioteki, zmiany zakresu, nowego kontraktu lub kwestii, o której Second Brain milczy — NIE PODEJMUJ TEJ DECYZJI.
3. KRYTERIUM WYJŚCIOWE:
   - Jeśli informacja ZNAJDUJE SIĘ w Second Brain: Odpowiedz krótko, precyzyjnie i technicznie, cytując konkretny plik źródłowy (np. "Wg 02_Areas/Python_Web/... sekcja 3...").
   - Jeśli informacji NIE MA w Second Brain: Zwróć DOKŁADNIE:
     {TOKEN_NO_KNOWLEDGE}
     Powód: <jedno zdanie dlaczego dokumentacja nie pozwala na rozstrzygnięcie>
     Pytanie do Właściciela: <sformatowane pytanie z opcjami wyboru dla człowieka>
"""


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


def process_pending_questions_cycle(
    herdr_client: HerdrClient,
    buffer: QuestionBuffer | None = None,
    second_brain_dir: Path | str | None = None,
) -> int:
    """Pojedynczy cykl nadzoru Zarządcy: skanuje zablokowane terminale, konsultuje Planistę i odblokowuje/buforuje."""
    buf = buffer or get_question_buffer()
    blocked_terminals = herdr_client.get_blocked_terminals()
    processed_count = 0

    for term in blocked_terminals:
        name = str(term.get("name", ""))
        if not name or name == "supervisor":
            continue

        ticket = name  # Nazwa terminala workera odpowiada ticketowi
        raw_out = herdr_client.read_terminal_output(name, lines=25)
        question_text = herdr_client.extract_question_prompt(raw_out)
        if not question_text:
            continue

        item = buf.add_or_update(
            ticket=ticket,
            worker_name=name,
            question=question_text,
            raw_output=raw_out,
            initial_state=STATE_PENDING_PLANNER,
        )

        if item.state != STATE_PENDING_PLANNER:
            continue

        is_resolved, answer_or_reason = consult_planner_headless(
            ticket=ticket,
            question=question_text,
            second_brain_dir=second_brain_dir,
            context={"worker_cwd": term.get("cwd", "")},
        )

        if is_resolved:
            buf.mark_resolved_by_planner(item.id, answer_or_reason)
            herdr_client.send_terminal_input(name, answer_or_reason)
        else:
            buf.mark_escalated_to_human(item.id, reason=answer_or_reason)

        processed_count += 1

    return processed_count
