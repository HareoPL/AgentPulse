"""Generatory promptów w kontekście produktu i Sprintu (AGP-070, D-11).

Odpowiada za:
- budowanie promptu planowania kolejnego Sprintu (`build_sprint_planning_prompt`)
  dla Głównego Architekta i Planisty Second Brain z pełnym kontekstem parasola
  produktu, repozytoriów, kontraktów, reguł Scrum i procedury metodycznej;
- wyszukiwanie kontekstu aktywnego Sprintu dla ticketu wykonawcy (`find_ticket_sprint_context`).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from src.herdr_ops import get_workspace_root
from src.product_registry import Product, load_all_products
from src.second_brain_sync import resolve_second_brain_dir

logger = logging.getLogger(__name__)


def find_ticket_sprint_context(
    ticket: str,
    workspace: Path | str | None = None,
    second_brain_dir: Path | str | None = None,
) -> dict[str, str] | None:
    """Wyszukuje kontekst aktywnego Sprintu dla ticketu w rejestrze produktów (AGP-070)."""
    try:
        products = load_all_products(second_brain_dir=second_brain_dir, workspace=workspace)
        for p in products:
            act_sprint = p.active_sprint()
            if not act_sprint:
                continue
            for item in act_sprint.get("items", []):
                if item.get("ticket") == ticket:
                    epic_id = str(item.get("epic", "")).strip()
                    epic_title = ""
                    for ep in p.epics:
                        if ep.get("id") == epic_id:
                            epic_title = str(ep.get("title", "")).strip()
                            break
                    epic_label = f"{epic_id} ({epic_title})" if epic_id and epic_title else (epic_id or epic_title or "brak")
                    return {
                        "sprint": str(act_sprint.get("id", "")).strip(),
                        "goal": str(act_sprint.get("goal", "")).strip(),
                        "epic": epic_label,
                    }
    except Exception as exc:
        logger.warning("Błąd ustalania kontekstu Sprintu dla ticketu %s: %s", ticket, exc)
    return None


def _format_hub_and_spoke_paths(
    product: Product | dict[str, Any],
    sb_dir: Path,
    ws: Path,
) -> list[str]:
    """Formatuje sekcję ścieżek bezwzględnych wzorca Hub-and-Spoke dla produktu."""
    prod_id = product.id if isinstance(product, Product) else str(product.get("id", ""))
    sb_str = sb_dir.resolve().as_posix()
    proj_dir = sb_dir / "01_Projects" / prod_id
    readme_path = (proj_dir / "README.md").resolve().as_posix()
    manifest_path = (proj_dir / "product.json").resolve().as_posix()
    scrum_proc_path = sb_dir / "00_System" / "Product_Scrum_Procedure.md"

    lines = [
        "WZORZEC HUB-AND-SPOKE DLA PRODUKTU (ŚCIEŻKI BEZWZGLĘDNE):",
        f"- HUB (Centrala Second Brain): '{sb_str}'",
        f"- PARASOL PRODUKTU: '{proj_dir.resolve().as_posix()}'",
        f"  * Notatka README: '{readme_path}'",
        f"  * Manifest produktu: '{manifest_path}'",
    ]
    if scrum_proc_path.is_file():
        lines.append(f"  * Procedura Scrum: '{scrum_proc_path.resolve().as_posix()}'")

    lines.append("- REPOZYTORIA SKŁADOWE PRODUKTU:")
    repos_list = product.repos if isinstance(product, Product) else list(product.get("repos", []))
    for r in repos_list:
        r_name = str(r.get("name", ""))
        r_key = str(r.get("key", ""))
        r_domain = str(r.get("domain", ""))
        r_path = r.get("path")
        if r_path is None:
            r_path = (ws / r_name) if ws else Path(r_name)
        p_str = Path(r_path).resolve().as_posix()
        domain_tag = f"[{r_domain}] " if r_domain else ""
        lines.extend([
            f"  * REPOZYTORIUM {domain_tag}'{r_name}' (klucz: {r_key}): '{p_str}'",
            f"    - Płoty zadań: '{p_str}/docs/tasks/'",
            f"    - Backlog: '{p_str}/docs/plans/backlog.md'",
            f"    - Kontrakty: '{p_str}/contracts/'",
        ])
    return lines


def _format_product_state(
    product: Product | dict[str, Any],
    live_detail: dict[str, Any] | None = None,
) -> list[str]:
    """Formatuje aktualny stan produktu: Sprint, niezamknięte pozycje, poza Sprintem, Epiki, kontrakty i ostrzeżenia."""
    lines = ["AKTUALNY STAN PRODUKTU:"]

    prod_detail = live_detail.get("product") if (live_detail and isinstance(live_detail.get("product"), dict)) else None
    active_sprint: dict[str, Any] | None = None
    if prod_detail:
        for s in prod_detail.get("sprints", []):
            if s.get("state") == "active":
                active_sprint = s
                break
    elif isinstance(product, Product):
        active_sprint = product.active_sprint()
    else:
        for s in product.get("sprints", []):
            if s.get("state") == "active":
                active_sprint = s
                break

    if active_sprint:
        s_id = str(active_sprint.get("id", ""))
        s_goal = str(active_sprint.get("goal", ""))
        s_start = str(active_sprint.get("start", "—"))
        s_end = str(active_sprint.get("end", "—"))
        s_done = active_sprint.get("done", 0)
        s_items = active_sprint.get("items", [])
        s_total = active_sprint.get("total", len(s_items))
        lines.extend([
            f"- AKTYWNY SPRINT: {s_id}",
            f"  * Sprint Goal: „{s_goal}”",
            f"  * Termin: {s_start} → {s_end}",
            f"  * Postęp: {s_done}/{s_total} zadań zamkniętych",
        ])
        unclosed = [it for it in s_items if it.get("status") != "CLOSED"]
        if unclosed:
            lines.append("  * Pozycje niezamknięte w aktywnym Sprincie:")
            for it in unclosed:
                t_ticket = it.get("ticket", "")
                t_repo = it.get("repo", "")
                t_role = it.get("role", "")
                t_status = it.get("status", "")
                t_col = it.get("column", "")
                t_title = it.get("title", "")
                blocked = it.get("is_blocked", False)
                blocked_by = it.get("blocked_by", [])
                blocked_str = f" [ZABLOKOWANE przez: {', '.join(blocked_by)}]" if blocked else ""
                repo_str = f" [{t_repo}]" if t_repo else ""
                role_str = f" ({t_role})" if t_role else ""
                col_str = f", kolumna={t_col}" if t_col else ""
                status_str = f"status={t_status}" if t_status else ""
                title_str = f" — '{t_title}'" if t_title else ""
                lines.append(f"    - {t_ticket}{repo_str}{role_str}: {status_str}{col_str}{title_str}{blocked_str}")
        else:
            lines.append("  * Pozycje niezamknięte: wszystkie zadania w Sprincie zostały zamknięte!")
    else:
        lines.append("- AKTYWNY SPRINT: brak aktywnego Sprintu (Sprint ukończony lub oczekuje na zaplanowanie)")

    outside_items = prod_detail.get("outside_sprint", []) if prod_detail else []
    if outside_items:
        lines.append("- POZYCJE POZA SPRINTEM (BACKLOG / TECH-DEBT):")
        for it in outside_items:
            t_ticket = it.get("ticket", "")
            t_repo = it.get("repo", "")
            t_status = it.get("status", "")
            t_title = it.get("title", "")
            lines.append(f"  - {t_ticket} [{t_repo}]: status={t_status} — '{t_title}'")
    else:
        lines.append("- POZYCJE POZA SPRINTEM: brak")

    epics_list = prod_detail.get("epics", []) if prod_detail else (
        product.epics if isinstance(product, Product) else list(product.get("epics", []))
    )
    if epics_list:
        lines.append("- EPIKI PRODUKTU:")
        for ep in epics_list:
            e_id = ep.get("id", "")
            e_title = ep.get("title", "")
            e_kind = ep.get("kind", "product")
            e_done = ep.get("done")
            e_total = ep.get("total")
            prog_str = f" — {e_done}/{e_total} zamkniętych" if e_done is not None and e_total is not None else ""
            lines.append(f"  - {e_id}: '{e_title}' ({e_kind}){prog_str}")
    else:
        lines.append("- EPIKI PRODUKTU: brak zdefiniowanych Epików")

    contracts_list = prod_detail.get("contracts", []) if prod_detail else (
        product.contracts if isinstance(product, Product) else list(product.get("contracts", []))
    )
    if contracts_list:
        lines.append("- STAN KONTRAKTÓW MIĘDZY REPOZYTORIAMI (WARSTWA 2):")
        for c in contracts_list:
            c_name = c.get("name", "")
            c_owner = c.get("owner", "")
            c_status = c.get("status", "CLEAN")
            consumers = c.get("consumers", [])
            cons_str = ", ".join(f"{co.get('repo')} ({co.get('status')})" for co in consumers) if consumers else "brak"
            lines.append(f"  - {c_name} (producent: {c_owner}, status: {c_status}): konsumenci: {cons_str}")
    else:
        lines.append("- STAN KONTRAKTÓW: brak kontraktów między-repozytoryjnych")

    warnings_list = prod_detail.get("warnings", []) if prod_detail else (
        product.warnings if isinstance(product, Product) else list(product.get("warnings", []))
    )
    if warnings_list:
        lines.append("- OSTRZEŻENIA REJESTRU I STRUKTURY PRODUKTU:")
        for w in warnings_list:
            lines.append(f"  * ⚠ {w}")
    else:
        lines.append("- OSTRZEŻENIA REJESTRU: brak ostrzeżeń (struktura spójna)")

    return lines


def build_sprint_planning_prompt(
    product: Product | dict[str, Any],
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
    canon_file: str = "GEMINI.md",
    live_detail: dict[str, Any] | None = None,
) -> str:
    """Prompt Planera Second Brain dla planowania Sprintu w kontekście produktu (AGP-070, D-11)."""
    prod_id = product.id if isinstance(product, Product) else str(product.get("id", ""))
    prod_title = product.title if isinstance(product, Product) else str(product.get("title", prod_id))

    sb_dir = resolve_second_brain_dir(second_brain_dir)
    ws = Path(workspace).resolve() if workspace else get_workspace_root()

    proj_dir = sb_dir / "01_Projects" / prod_id
    readme_path = (proj_dir / "README.md").resolve().as_posix()
    scrum_proc_path = sb_dir / "00_System" / "Product_Scrum_Procedure.md"
    scrum_proc_ref = ""
    if scrum_proc_path.is_file():
        scrum_proc_ref = f" oraz procedurę metodyczną: '{scrum_proc_path.resolve().as_posix()}'"

    intro = (
        f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem Prowadzenia Projektu. "
        f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil produktu: '{readme_path}'{scrum_proc_ref}.\n\n"
        f"Właściciel planuje kolejny Sprint dla produktu '{prod_title}' ({prod_id})."
    )

    paths_section = "\n".join(_format_hub_and_spoke_paths(product, sb_dir, ws))
    state_section = "\n".join(_format_product_state(product, live_detail))

    rules_text = (
        "ZASADY I REGUŁY PLANOWANIA KOLEJNEGO SPRINTU (METODYKA AGILE SCRUM W MULTIREPO):\n"
        "1. FORMUŁOWANIE PŁOTÓW (USER / ENABLER STORY & GIVEN-WHEN-THEN):\n"
        "   - W sekcji `## Cel` płotu zadania formułuj wymaganie w duchu Story: 'Jako <rola>, chcę <funkcjonalność>, aby <wartość/cel>'.\n"
        "   - W sekcji `## Wyrocznia` precyzuj kryteria akceptacji w konwencji Given-When-Then (Mając/Gdy..., Kiedy/Po..., Wtedy/Oczekiwany rezultat...).\n"
        "2. PŁOTY ZADAŃ Just-in-Time:\n"
        "   - Płoty zadań (`docs/tasks/*.md`) generuj i commituj na aktualnej gałęzi `main` WYŁĄCZNIE dla startującego Sprintu.\n"
        "   - Zadania przyszłych Sprintów utrzymuj wyłącznie w backlogu i w manifeście jako Epiki/pozycje bez przedwczesnych płotów.\n"
        "3. PIONOWY PRZYROST (VERTICAL SLICING):\n"
        "   - Każdy Sprint planuj pionowo (Tracer Bullet): powinien przecinać potrzebne domeny (np. Hardware -> Firmware -> Serwer -> UI) i dawać mierzalny, integrowalny przyrost realizujący Sprint Goal.\n"
        "4. POLE WYMAGA (CROSS-REPO DAG):\n"
        "   - W nagłówku płotu pole `> **Wymaga:**` zawiera wyłącznie identyfikatory zadań (w tym z innych repozytoriów produktu, np. `PUI-002` wymaga `PSRV-001`) oddzielone przecinkami lub słowo `brak`.\n"
        "   - Objaśnienia zależności umieszczaj w osobnym akapicie pod nagłówkiem płotu, nigdy w nawiasie w tej linii.\n"
        "5. UNIKALNE KLUCZE REPOZYTORIÓW:\n"
        "   - Klucze repozytoriów i prefixy ticketów w formacie `<PRODUKT><DOMENA>` muszą być ściśle unikalne w całej przestrzeni workspace.\n"
        "6. KONTRAKTY KANONICZNE NA STYKACH:\n"
        "   - Kanoniczny kontrakt JSON Schema znajduje się u producenta w `contracts/`.\n"
        "   - Repozytoria konsumentów przechowują wierne kopie w `contracts/vendor/<producent>/`.\n"
        "7. ZAKAZ ZAPISU STATUSÓW W MANIFEŚCIE:\n"
        "   - Plik `product.json` przechowuje wyłącznie strukturę produktu (epics, sprints, items, contracts). Statusy zadań (`status`, `column`) są liczone wyłącznie na żywo z repozytoriów Git. Zakaz wpisywania statusów do manifestu.\n"
        "8. BEZWZGLĘDNY ZAKAZ WYPEŁNIANIA SEKCJI ODBIORU:\n"
        "   - Nagłówek `## Odbiór (po zmianie, pisze człowiek)` oraz jego pola wypełnia WYŁĄCZNIE CZŁOWIEK podczas odbioru technicznego w GUI AgentPulse. Płot tworzony przez Planistę ma tę sekcję pustą.\n"
        "9. ZATWIERDZENIE I OBUSTRONNY COMMIT PLANISTYCZNY (REGUŁA 12):\n"
        "   - W trakcie wywiadu planowania NIE wykonuj żadnych commitów bez wyraźnego polecenia. Zaproponuj cel, Epiki i podział na zadania, po czym czekaj na 'Zatwierdzam' od Właściciela.\n"
        "   - Po zatwierdzeniu utrwal pliki na dysku i wykonaj commit planistyczny ze stopką `Refs: <KLUCZ>-001` w każdym dotkniętym repozytorium oraz commit synchronizacji w Second Brain."
    )

    outro = (
        f"KONTRAKT WYWIADU PLANOWANIA SPRINTU:\n"
        f"- Zaproponuj Właścicielowi propozycję celu kolejnego Sprintu (Sprint Goal), listę zadań w podziale na domeny/repozytoria oraz przypisane Epiki.\n"
        f"- KAŻDĄ decyzję dotyczącą zakresu lub architektury sformatuj jako pole wyboru (opcje A, B, C...) z adnotacją `(Zalecane)` przy najbardziej optymalnej technicznie opcji wraz z krótkim uzasadnieniem.\n"
        f"- Rozpocznij wywiad planowania kolejnego Sprintu dla produktu '{prod_title}'."
    )

    return f"{intro}\n\n{paths_section}\n\n{state_section}\n\n{rules_text}\n\n{outro}"
