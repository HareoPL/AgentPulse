"""Wszystkie buildery promptów AgentPulse w jednym miejscu (AGP-040).

Agent wykonawczy (`build_agent_prompt`), Planer Second Brain (`build_planner_*`, wydzielone z `launch_planner_cli`),
skrzynka pomysłów (`build_idea_prompt`) i konsultacja Planisty (`build_planner_consultation_prompt`). Treść promptów
Planera i pomysłów jest bajt w bajt ta sama co przed przeniesieniem, a zdjęcia `agent_*` pochodzą z AGP-081 — pilnują tego migawki `tests/snapshots/prompts/`.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.product_prompts import build_sprint_planning_prompt

TOKEN_NO_KNOWLEDGE = "[BRAK_WIEDZY_W_SECOND_BRAIN]"


def build_agent_prompt(
    ticket: str,
    target_branch: str,
    effective_role: str,
    agent_file_path: str,
    canon_file: str,
    allowed_paths: list[str] | None = None,
    sprint_context: dict[str, Any] | None = None,
    verifier_role: str | None = None,
) -> str:
    """Buduje ustrukturyzowany prompt dla agenta wykonawczego zgodny ze Standardem Prowadzenia Projektu."""
    paths_str = ", ".join(f"`{p}`" for p in allowed_paths) if allowed_paths else f"zadeklarowanych w docs/tasks/{ticket}.md"

    sprint_section = ""
    if sprint_context:
        s_id = str(sprint_context.get("sprint") or sprint_context.get("id") or sprint_context.get("sprint_id") or "").strip()
        s_goal = str(sprint_context.get("goal") or sprint_context.get("sprint_goal") or "").strip()
        s_epic = str(sprint_context.get("epic") or sprint_context.get("epic_title") or sprint_context.get("epic_id") or "").strip()
        parts: list[str] = []
        if s_id:
            parts.append(f"- Sprint: {s_id}")
        if s_goal:
            parts.append(f"- Sprint Goal: {s_goal}")
        if s_epic:
            parts.append(f"- Epik: {s_epic}")
        if parts:
            sprint_section = "KONTEKST SPRINTU:\n" + "\n".join(parts) + "\n\n"

    stage_footer = ""
    clean_verifier = (verifier_role or "").strip()
    if clean_verifier:
        stage_footer = (
            f"   - Etap: implementacja-gotowa (zadanie posiada recenzenta '{clean_verifier}' "
            f"— stopka przekazuje zadanie do weryfikacji QA; w treści commita wpisz dokładnie 'Etap: implementacja-gotowa' w osobnej linii)\n"
            "   - Stopkę 'Etap: implementacja-gotowa' dajesz wyłącznie na ostatnim commicie zadania; po nim nie zmieniasz już plików w worktree.\n"
        )

    return (
        f"Zrealizuj zadanie zdefiniowane w płocie docs/tasks/{ticket}.md zgodnie ze Standardem Prowadzenia Projektu.\n\n"
        f"{sprint_section}"
        f"INSTRUKCJE ROLI I ZASADY:\n"
        f"0. PRE-FLIGHT PŁOTU (przed pierwszą zmianą pliku): przeczytaj cały `docs/tasks/{ticket}.md` i porównaj z kodem gałęzi; gdy (a) wymaganie potrzebuje pliku spoza „Dozwolonych ścieżek”, (b) „Decyzje, których asystent nie podejmuje” zabraniają tego, czego wymaga „Zachowanie po zmianie” albo „Wyrocznia”, (c) „Stan obecny” opisuje inne zachowanie niż kod (inne numery linii to nie rozbieżność), (d) zadanie z „Wymaga” nie jest zamknięte — zatrzymaj się bez zmian w plikach, opisz rozbieżność i zapytaj Właściciela; płot zmienia tylko człowiek. Brak rozbieżności ⇒ jedno zdanie „Pre-flight: płot spójny” i praca jak dziś.\n"
        f"1. Twoja rola to '{effective_role}'. Bezwzględnie załaduj i stosuj instrukcje z pliku profilu agenta: {agent_file_path} oraz nadrzędne zasady z pliku kanonu: {canon_file}.\n"
        f"2. Płot zadania: Realizuj wyłącznie zadanie techniczne w ramach dozwolonych ścieżek: {paths_str}. Zmiany poza płotem zostaną odrzucone przez bramkę git!\n"
        f"3. Wyrocznia i testy: Upewnij się, że wszystkie testy jednostkowe/kontraktowe są w 100% zielone ('Wyrocznia').\n"
        f"4. Dokumentacja i Changelog: Przed wykonaniem commita bezwzględnie zaktualizuj `docs/CHANGELOG.md`, opisując wprowadzone zmiany wraz z identyfikatorem ticketu ({ticket}).\n"
        f"5. Commit: Wykonaj commit zmian na gałęzi {target_branch} ze sprawdzalnymi stopkami:\n"
        f"   - Refs: {ticket}\n   - Wyrocznia: <kontrakt | pomiar | norma | specyfikacja>\n"
        f"   - Mutacja: <opis próby zepsucia kodu i zachowania testu> (jeśli dodano lub zmodyfikowano testy)\n"
        f"{stage_footer}"
        f"6. Pytania do Właściciela (także z pre-flightu w pkt 0): zadawaj wyłącznie narzędziem pytania z opcjami do wyboru (w `claude` — `AskUserQuestion`, w `agy` — narzędzie pytania użytkownika), nigdy zwykłym tekstem na końcu odpowiedzi — AgentPulse odczytuje tylko okno pytania; potem czekaj na odpowiedź.\n\n"
        f"BEZWZGLĘDNE ZAKAZY DLA AGENTA WYKONAWCZEGO (STANDARD PROWADZENIA PROJEKTU, REGUŁA 8):\n"
        f"- ZAKAZ wypełniania sekcji '## Odbiór (po zmianie, pisze człowiek)' w docs/tasks/{ticket}.md — tę sekcję wypełnia WYŁĄCZNIE CZŁOWIEK w panelu GUI AgentPulse!\n"
        f"- ZAKAZ oznaczania zadania jako ZAMKNIĘTY w docs/plans/backlog.md — zamknięcia dokonuje wyłącznie Właściciel podczas odbioru technicznego w AgentPulse!\n"
        f"- ZAKAZ wykonywania commita ze stopką 'Wyrocznia: odbiór właściciela' — to prawo przysługuje wyłącznie człowiekowi.\n"
        f"- ZAKAZ wychodzenia poza dozwolone ścieżki płotu zadania."
    )


@dataclass(frozen=True)
class PlannerPromptContext:
    """Ścieżki i nazwy wspólne dla promptów Planera (wzorzec Hub-and-Spoke)."""

    canon_file: str
    target_repo: str
    key_info: str
    repo_key: str
    sb_str: str
    t_str: str
    sb_note: str
    task_target: str
    backlog_target: str
    contracts_target: str
    decisions_target: str
    spoke_section: str


def planner_prompt_context(sb_dir: Path, target_path: Path | None, canon_file: str, repo_name: str = "", repo_key: str = "") -> PlannerPromptContext:
    """Wyznacza kontekst promptu Planera; `target_path` = repozytorium docelowe (Spoke) albo None (sam Hub)."""
    t_str = target_path.as_posix() if target_path else ""
    sb_str = sb_dir.as_posix()
    target_repo = repo_name or "projektu"
    key_info = f" (klucz: {repo_key})" if repo_key else ""
    sb_note = f"{sb_str}/01_Projects/{target_repo}/README.md"
    task_target = f"{t_str}/docs/tasks/{repo_key or 'KLUCZ'}-NNN.md" if target_path else f"docs/tasks/{repo_key or 'KLUCZ'}-NNN.md"
    backlog_target = f"{t_str}/docs/plans/backlog.md" if target_path else "docs/plans/backlog.md"
    contracts_target = f"{t_str}/contracts/*.json" if target_path else "contracts/*.json"
    decisions_target = f"{t_str}/docs/decisions.md" if target_path else "docs/decisions.md"

    if target_path:
        spoke_section = (
            f"WZORZEC HUB-AND-SPOKE (ŚCIEŻKI BEZWZGLĘDNE):\n"
            f"- HUB (Centrala Second Brain): '{sb_str}'\n"
            f"- NOTATKA ARCHITEKTONICZNA PROJEKTU: '{sb_note}'\n"
            f"- REPOZYTORIUM DOCELOWE (SPOKE): '{t_str}'\n"
            f"- DOCELOWY PŁOT ZADANIA: '{task_target}'\n"
            f"- DOCELOWY BACKLOG: '{backlog_target}'\n"
            f"- DOCELOWE KONTRAKTY: '{contracts_target}'\n"
            f"- DOCELOWY REJESTR DECYZJI: '{decisions_target}'\n\n"
        )
    else:
        spoke_section = f"KONTEKST PROJEKTU:\n- Centrala Second Brain: '{sb_str}'\n- Profil projektu: '{sb_note}'\n\n"
    return PlannerPromptContext(
        canon_file=canon_file, target_repo=target_repo, key_info=key_info, repo_key=repo_key, sb_str=sb_str, t_str=t_str,
        sb_note=sb_note, task_target=task_target, backlog_target=backlog_target, contracts_target=contracts_target,
        decisions_target=decisions_target, spoke_section=spoke_section,
    )


def build_planner_feature_prompt(ctx: PlannerPromptContext, feature_description: str) -> str:
    """Prompt Planera dla nowego pomysłu Właściciela: wywiad 3 Warstw i obustronny commit planistyczny."""
    return (
        f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem Prowadzenia Projektu. "
        f"Przeczytaj najpierw {ctx.canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{ctx.target_repo}/README.md.\n\n"
        f"{ctx.spoke_section}Właściciel zgłasza nowy pomysł / feature dla projektu '{ctx.target_repo}'{ctx.key_info}:\n\n"
        f"POMYSŁ WŁAŚCICIELA:\n{feature_description.strip()}\n\n"
        f"Twoim zadaniem jest przeprowadzenie z Właścicielem ustrukturyzowanego wywiadu metodą 3 Warstw (DLACZEGO -> CO -> JAK):\n"
        f"1. WARSTWA 1 (DLACZEGO): Ustal cel biznesowy i kryteria sukcesu. Wpis D-NN w {ctx.decisions_target} zaproponuj WYŁĄCZNIE, jeśli feature wymaga nietrywialnego wyboru technologicznego (alternatywy o wysokim koszcie zmiany), nowego kontraktu lub zmiany procesu Git. Zwykłe zadania i ulepszenia NIE wymagają wpisu D-NN.\n"
        f"2. WARSTWA 2 (CO): Zaprojektuj lub zaktualizuj kontrakty maszynowe w {ctx.contracts_target} i ich schematy JSON Schema wraz z testami parzystości.\n"
        f"3. WARSTWA 3 (JAK): Dokonaj dekompozycji na zadania w {ctx.backlog_target} i przygotuj Płot Zadania {ctx.task_target} z przypisaniem roli agenta wykonawczego (> **Rola:** <rola>), zależności (> **Wymaga:** <!-- WYPEŁNIJ: TICKET lub brak -->; pole Wymaga zawiera wyłącznie identyfikatory zadań oddzielone przecinkami, np. `AGP-012, AGP-013`, albo słowo `brak` — bez nawiasów i komentarzy w tej linii, bo AgentPulse traktuje każdy identyfikator z niej jako blokadę; objaśnienia zależności zapisz w osobnym akapicie pod nagłówkiem płotu), bezwzględnym wpisaniem do sekcji '## Dozwolone ścieżki' ścieżek `docs/CHANGELOG\\.md` oraz `docs/plans/backlog\\.md` (ponieważ procedura odbioru w AgentPulse aktualizuje status w backlogu pod stopką Refs: <TICKET>) oraz pustą sekcją odbioru.\n\n"
        f"KONTRAKT WYWIADU ARCHITEKTONICZNEGO:\n"
        f"- Zadając pytania doprecyzowujące, KAŻDE pytanie techniczne i UX sformatuj jako pole wyboru (opcje A, B, C...). Przy najbardziej optymalnej technicznie opcji ZAWSZE dodaj adnotację `(Zalecane)` wraz z 1-zdaniowym uzasadnieniem dlaczego.\n"
        f"- Pytania otwarte umieszczaj na samym końcu i tylko jeśli są absolutnie niezbędne.\n\n"
        f"KROK ZATWIERDZENIA I OBUSTRONNY COMMIT PLANISTY (ZASADA REFS: <KLUCZ>-001):\n"
        f"1. Czekaj na człowieka: W trakcie wywiadu NIE commituj samowolnie. Zaproponuj architekturę i czekaj, aż Właściciel napisze 'Zatwierdzam' (lub wskaże wybrane opcje).\n"
        f"2. Zapis dyskowy: Po uzyskaniu zatwierdzenia FIZYCZNIE zapisz pliki na dysku przy użyciu narzędzi zapisu (nie tylko wyświetl markdown w czacie!):\n"
        f"   * Płot zadania: {ctx.task_target}\n"
        f"   * Backlog projektu: {ctx.backlog_target}\n"
        f"   * Rejestr w Second Brain: {ctx.sb_note} (sekcja Warstwa 3)\n"
        f"   * Rejestr decyzji: {ctx.decisions_target} (jeśli dotyczy).\n"
        f"3. Obustronny commit planistyczny (Hub & Spoke):\n"
        f"   a) W docelowym repozytorium (Spoke) wykonaj commit planowania na gałęzi main ze stopką bazową projektu:\n"
        f"      git -C '{ctx.t_str or '.'}' add docs/tasks/ docs/plans/backlog.md {('docs/decisions.md' if ctx.t_str else '')}\n"
        f"      git -C '{ctx.t_str or '.'}' commit -m 'docs(tasks): definicja zadan dla nowego feature oraz aktualizacja backlogu' --trailer 'Refs: {ctx.repo_key or 'KLUCZ'}-001' --trailer 'Wyrocznia: standard-prowadzenia-projektu'\n"
        f"      (PAMIĘTAJ: Commit planowania ZAWSZE ma stopkę Refs: {ctx.repo_key or 'KLUCZ'}-001, niezależnie od tego ile zadań powołał naraz).\n"
        f"   b) W repozytorium Second Brain (Hub) wykonaj commit aktualizacji notatki projektu:\n"
        f"      git -C '{ctx.sb_str}' add '01_Projects/{ctx.target_repo}/README.md'\n"
        f"      git -C '{ctx.sb_str}' commit -m 'docs(projects): synchronizacja zadan {ctx.target_repo} w Second Brain'\n"
        f"   (Dzięki temu oba repozytoria pozostają czyste i zsynchronizowane, bez niescommitowanych zmian!).\n\n"
        f"Zadaj Właścicielowi pierwsze ustrukturyzowane pytania precyzujące i rozpocznij wywiad architektoniczny."
    )


def build_planner_ticket_prompt(ctx: PlannerPromptContext, ticket: str) -> str:
    """Prompt Planera po zamknięciu zadania `ticket`: kolejny krok w backlogu."""
    repo_ctx = f" dla projektu '{ctx.target_repo}'" if ctx.target_repo else ""
    return (
        f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem Prowadzenia Projektu. "
        f"Przeczytaj najpierw {ctx.canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{ctx.target_repo}/README.md.\n\n"
        f"{ctx.spoke_section}Zadanie {ticket} zostało zamknięte{repo_ctx}. Zaplanujmy kolejny krok i następne zadanie w backlogu metodą 3 Warstw."
    )


def build_planner_next_step_prompt(ctx: PlannerPromptContext) -> str:
    """Prompt Planera bez zadania i pomysłu: kolejny krok architektoniczny projektu."""
    return (
        f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem Prowadzenia Projektu. "
        f"Przeczytaj najpierw {ctx.canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{ctx.target_repo}/README.md.\n\n"
        f"{ctx.spoke_section}Zaplanujmy kolejny krok i zadanie architektoniczne dla projektu '{ctx.target_repo}'{ctx.key_info} metodą 3 Warstw (DLACZEGO -> CO -> JAK)."
    )


def build_planner_prompt(ctx: PlannerPromptContext, ticket: str = "", feature_description: str = "") -> str:
    """Wybór promptu Planera jak w `launch_planner_cli`: pomysł > zamknięte zadanie > kolejny krok."""
    if feature_description.strip():
        return build_planner_feature_prompt(ctx, feature_description)
    if ticket:
        return build_planner_ticket_prompt(ctx, ticket)
    return build_planner_next_step_prompt(ctx)


def build_idea_prompt(
    repo_name: str,
    title: str,
    filename: str,
    *,
    product: Any | None = None,
    target_repo: str | None = None,
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
) -> str:
    """Buduje ustandaryzowany prompt dla Architekta w Second Brain (AGP-040, AGP-073)."""
    base_prompt = (
        f"Działasz jako Główny Architekt w Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem Prowadzenia Projektu. "
        f"Przeanalizuj pomysł '{title}' z pliku 'work/{repo_name}/inbox/{filename}' dla projektu '{repo_name}' "
        f"i przeprowadź ze mną ustrukturyzowany wywiad metodą 3 Warstw (DLACZEGO -> CO -> JAK)."
    )
    if product is not None:
        if target_repo and target_repo not in ("", "wszystkie", "Cały projekt"):
            return f"{base_prompt}\n\nRepozytorium docelowe dla realizacji: '{target_repo}'."
        from src.herdr_ops import get_workspace_root
        from src.product_prompts import _format_hub_and_spoke_paths
        from src.second_brain_sync import resolve_second_brain_dir
        sb_dir = Path(second_brain_dir).resolve() if second_brain_dir else resolve_second_brain_dir()
        ws = Path(workspace).resolve() if workspace else get_workspace_root()
        hub_paths = _format_hub_and_spoke_paths(product, sb_dir, ws)
        return f"{base_prompt}\n\n" + "\n".join(hub_paths)
    return base_prompt


def build_planner_consultation_prompt(ticket: str, question: str, context: dict[str, Any] | None = None) -> str:
    """Buduje pancerny prompt wykluczający konfabulację i wymuszający fact-grounding w Second Brain."""
    ctx_str = ""
    if context:
        ctx_parts = [f"- {k}: {v}" for k, v in context.items() if v]
        if ctx_parts:
            ctx_str = "KONTEKST ZADANIA:\n" + "\n".join(ctx_parts) + "\n\n"

    return f"""Jesteś Ekspertem Architektury i Weryfikatorem Wiedzy Second Brain w Standardzie Prowadzenia Projektu.
Pracujesz jako automatyczny doradca techniczny dla pracującego agenta wykonawczego dla zadania {ticket}.

{ctx_str}ZADANE PYTANIE OD AGENTA:
"{question}"

TWOJE JEDYNE ŹRÓDŁO WIEDZY (FACT GROUNDING):
Wyrocznią faktów jest repozytorium Second Brain (pliki: 01_Projects/, 02_Areas/, docs/decisions.md, contracts/, standard-prowadzenia-projektu/).

ŻELAZNE ZASADY KONSULTACJI:
1. BEZWZGLĘDNY ZAKAZ ZGADYWANIA I KONFABULACJI: Nie domyślaj się intencji Właściciela, nie twórz nowych zasad architektonicznych i nie wybieraj arbitralnie rozwiązań, które nie są wprost zapisane w Second Brain.
2. ZAKAZ AUTONOMICZNYCH DECYZJI BIZNESOWYCH I ARBITRALNYCH: Jeśli pytanie dotyczy wyboru nowej biblioteki, zmiany zakresu, nowego kontraktu lub kwestii, o której Second Brain milczy — NIE PODEJMUJ TEJ DECYZJI.
3. KRYTERIUM WYJŚCIOWE:
   - Jeśli informacja ZNAJDUJE SIĘ w Second Brain: Odpowiedz krótko, precyzyjnie i technicznie, cytując konkretny plik źródłowy (np. "Wg 02_Areas/Python_Web/... sekcja 3...").
   - Jeśli informacji NIE MA w Second Brain: Zwróć DOKŁADNIE:
     {TOKEN_NO_KNOWLEDGE}
     Powód: <jedno zdanie dlaczego dokumentacja nie pozwala na rozstrzygnięcie>
     Pytanie do Właściciela: <sformatowane pytanie z opcjami wyboru dla człowieka>
4. PYTANIE Z NUMEROWANYMI OPCJAMI: Jeśli pytanie zawiera opcje 1., 2., … i Second Brain rozstrzyga wybór, pierwsza linia odpowiedzi to wyłącznie numer opcji (jedna cyfra), a źródło (plik Second Brain) podaj w następnej linii.
"""


# AGP-092 / AGP-109: ostatnia linia promptu recenzenta i wzorce linii werdyktu — jedyne źródło dla promptu i parsera (`qa_handoff`).
REVIEW_END_MARKER = "--- KONIEC ZLECENIA RECENZJI ---"
VERDICT_LINE_RE = re.compile(
    r"^[ \t]*(?:[-*\u2022\u25cf\u23fa][ \t]+)?\*{0,2}WERDYKT:\*{0,2}[ \t]*(PASS|FAIL)\*{0,2}[ \t]*$", re.MULTILINE
)
NONCE_VERDICT_LINE_RE = re.compile(
    r"^[ \t]*(?:[-*\u2022\u25cf\u23fa][ \t]+)?`?\*{0,2}`?WERDYKT-(?P<nonce>[0-9a-f]{8}):\*{0,2}[ \t]*(PASS|FAIL)`?\*{0,2}`?[ \t]*$",
    re.MULTILINE,
)
DEFAULT_DIFF_MAX_CHARS = 40_000


def new_verdict_nonce() -> str:
    """Losowy kod próby (8 znaków szesnastkowych) wiążący werdykt recenzenta z jedną próbą."""
    return secrets.token_hex(4)


def parse_verdict(screen: str, nonce: str | None = None) -> str | None:
    """Ostatnia linia werdyktu po ostatnim znaczniku końca zlecenia (albo z całego odczytu przy zwiniętym prompcie).

    Z `nonce`: przyjmuje wyłącznie linię z tym kodem próby (linie bez kodu albo z obcym kodem są pomijane).
    Z `nonce=None`: dawny format (`VERDICT_LINE_RE`) wyłącznie dla adopcji rekordu sprzed AGP-109.
    """
    idx = screen.rfind(REVIEW_END_MARKER)
    tail = screen[idx + len(REVIEW_END_MARKER):] if idx >= 0 else screen
    if nonce is None:
        found = VERDICT_LINE_RE.findall(tail)
        return found[-1] if found else None
    found = [verdict for code, verdict in NONCE_VERDICT_LINE_RE.findall(tail) if code == nonce]
    return found[-1] if found else None


def _defang(text: str) -> str:
    """Cytowany tekst (płot, commity, diff) nie może zawierać linii werdyktu ani znacznika końca zlecenia."""
    text = VERDICT_LINE_RE.sub(lambda m: m.group(0).replace("WERDYKT:", "WERDYKT (cytat):"), text)
    text = NONCE_VERDICT_LINE_RE.sub(
        lambda m: m.group(0).replace(f"WERDYKT-{m.group('nonce')}:", f"WERDYKT-{m.group('nonce')} (cytat):"),
        text,
    )
    return text.replace(REVIEW_END_MARKER, REVIEW_END_MARKER.replace("---", "(cytat)"))


def _truncate_diff(diff: str, max_chars: int) -> str:
    """Diff ograniczony do `max_chars` znaków z adnotacją o obcięciu."""
    if len(diff) <= max_chars:
        return diff
    note = (
        f"\n[... diff obcięty: pokazano {max_chars} z {len(diff)} znaków; resztę ocenisz ze statystyki powyżej "
        "i plików odczytanych narzędziem Read w bieżącym katalogu ...]"
    )
    return diff[:max_chars] + note


def build_reviewer_prompt(
    task_fence: str,
    ticket: str,
    diff_text: str,
    role: str,
    *,
    commit_log: str = "",
    diff_stat: str = "",
    diff_max_chars: int = DEFAULT_DIFF_MAX_CHARS,
    nonce: str | None = None,
) -> str:
    """Buduje ustrukturyzowany prompt dla recenzenta w trybie tylko do odczytu (AGP-051, AGP-092, AGP-109, D-09, D-15)."""
    fence_clean = _defang(task_fence.strip()) if task_fence else f"(brak treści płotu docs/tasks/{ticket}.md)"
    diff_clean = _defang(_truncate_diff(diff_text.strip(), diff_max_chars)) if diff_text else "(brak zmian w diff)"
    log_clean = _defang(commit_log.strip()) if commit_log and commit_log.strip() else "(brak commitów gałęzi)"
    stat_clean = _defang(diff_stat.strip()) if diff_stat and diff_stat.strip() else "(brak statystyki diffu)"
    format_rule = (
        f"Ostatnia linia odpowiedzi: słowo WERDYKT, łącznik, kod próby `{nonce}`, dwukropek, spacja "
        if nonce is not None
        else "Ostatnia linia odpowiedzi: słowo WERDYKT, dwukropek, spacja "
    )
    return (
        f"Działasz jako niezależny Recenzent ({role}) weryfikujący zadanie {ticket} w trybie TYLKO DO ODCZYTU.\n\n"
        f"ZASADY BEZWZGLĘDNE (STANDARD PROWADZENIA PROJEKTU, DECYZJA D-09):\n"
        f"1. Działasz wyłącznie w trybie odczytu — NIE modyfikujesz ani NIE zatwierdzasz (commit) żadnego kodu produkcyjnego.\n"
        f"2. Twój werdykt zostanie utrwalony deterministycznie przez kod AgentPulse.\n"
        f"3. NIE uruchamiasz testów i nie czytasz plików poza bieżącym katalogiem; całą potrzebną treść masz poniżej.\n\n"
        f"KRYTERIA WERYFIKACJI:\n"
        f"1. Płot zadania: Czy zmiany w diffie mieszczą się ściśle w dozwolonych ścieżkach zadania {ticket}?\n"
        f"2. Wyrocznia: Oceń dowody pomiaru ze stopek 'Wyrocznia:' / 'Mutacja:' w commitach i treść testów w diffie — nie uruchamiasz testów.\n"
        f"3. Próba mutacyjna: Czy wykonawca przedstawił poprawną stopkę 'Mutacja:' i czy testy obalają błędy?\n"
        f"4. Standard architektoniczny: Czy zachowano reguły Second Brain (SRP, limity modułów 150-350 linii, brak surowych print, atomowy zapis)?\n\n"
        f"PŁOT ZADANIA (docs/tasks/{ticket}.md):\n"
        f"{fence_clean}\n\n"
        f"COMMITY GAŁĘZI ZADANIA (treść i stopki):\n"
        f"{log_clean}\n\n"
        f"STATYSTYKA DIFFU (git diff --stat):\n"
        f"{stat_clean}\n\n"
        f"DIFF ZMIAN GAŁĘZI ZADANIA:\n"
        f"{diff_clean}\n\n"
        f"FORMAT ODPOWIEDZI:\n"
        f"Przedstaw zwięzłą analizę każdego z 4 kryteriów. {format_rule}"
        f"i jedno ze słów PASS albo FAIL; uzasadnienie (zwłaszcza dla FAIL) podaj przed tą linią.\n"
        f"{REVIEW_END_MARKER}"
    )
