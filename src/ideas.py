"""Moduł obsługi skrzynki pomysłów Quick Capture (work/<repo>/inbox).

Standard Second Brain: SRP, atomowy zapis (atomic_write_text), limit <400 linii (AGP-065, AGP-073).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from src.git_ops import slugify
from src.io_utils import atomic_write_text
from src.prompts import build_idea_prompt
from src.second_brain_sync import resolve_second_brain_dir

logger = logging.getLogger("agentpulse.ideas")

TICKET_RE = re.compile(r"\b[A-Z][A-Z0-9]+-\d{3,}\b")
STATUS_RE = re.compile(r"^[-*>]?\s*\*{0,2}Status\*{0,2}\s*[:]\s*(.*)$", re.IGNORECASE)
TICKETS_RE = re.compile(r"^[-*>]?\s*\*{0,2}(?:Tickety|Zadania|Tickets)\*{0,2}\s*[:]\s*(.*)$", re.IGNORECASE)
DATE_RE = re.compile(r"^[-*>]?\s*\*{0,2}Data\*{0,2}\s*[:]\s*(.*)$", re.IGNORECASE)
TITLE_RE = re.compile(r"^#\s+(?:Pomysł:\s*)?(.*)$", re.IGNORECASE)
PROJECT_RE = re.compile(r"^[-*>]?\s*\*{0,2}Projekt\*{0,2}\s*[:]\s*(.*)$", re.IGNORECASE)
REPO_RE = re.compile(r"^[-*>]?\s*\*{0,2}Repozytorium\*{0,2}\s*[:]\s*(.*)$", re.IGNORECASE)

DONE_TOKENS = ("ZREALIZOWAN", "ZAMKNIET", "UKONCZON", "WDROZON", "GOTOW", "DONE", "CLOSED", "COMPLETED")
PLANNED_TOKENS = ("ZAPLANOWAN", "W_REALIZACJI", "W REALIZACJI", "ZATWIERDZON", "ROZPISAN", "PLANNED", "FENCED", "IN_PROGRESS")


@dataclass(frozen=True)
class IdeaItem:
    """Niemutowalna reprezentacja pomysłu w skrzynce Quick Capture."""
    id: str
    title: str
    date: str
    status: str
    status_category: str
    linked_tickets: tuple[str, ...]
    has_planner_analysis: bool
    content: str
    file_path: str
    prompt: str
    project: str = ""
    repo: str = ""


def normalize_idea_status(status: str, linked_tickets: list[str] | tuple[str, ...] | None = None) -> str:
    """Zwraca kategorię statusu: 'DONE', 'PLANNED' lub 'NEW' wg priorytetu DONE > PLANNED > NEW."""
    raw = (status or "").strip().upper()
    norm = raw.translate(str.maketrans("ĄĆĘŁŃÓŚŹŻ", "ACELNOSZZ"))
    if any(tok in norm for tok in DONE_TOKENS):
        return "DONE"
    return "PLANNED" if (any(tok in norm for tok in PLANNED_TOKENS) or linked_tickets) else "NEW"


def parse_idea_markdown(content: str, filename: str = "", repo_name: str = "") -> dict[str, Any]:
    """Parsuje dokument pomysłu Markdown z izolacją nagłówka od treści (AGP-065, AGP-073)."""
    header_lines, body_lines, first_h2 = [], [], False
    for line in content.splitlines():
        if not first_h2 and line.strip().startswith("## "):
            first_h2 = True
        (body_lines if first_h2 else header_lines).append(line)

    title, date_str, status_str, raw_tickets = Path(filename).stem if filename else "Pomysł", "", "NOWY_DO_ANALIZY", []
    proj_str, repo_str = "", ""
    for line in header_lines:
        s = line.strip()
        if m := TITLE_RE.match(s):
            title = m.group(1).strip() or title
        elif m := STATUS_RE.match(s):
            status_str = m.group(1).strip().strip("`* ").strip() or status_str
            raw_tickets.extend(TICKET_RE.findall(s))
        elif m := TICKETS_RE.match(s):
            raw_tickets.extend(TICKET_RE.findall(m.group(1)))
        elif m := DATE_RE.match(s):
            date_str = m.group(1).strip().strip("`* ").strip()
        elif m := PROJECT_RE.match(s):
            proj_str = m.group(1).strip().strip("`* ").strip()
        elif m := REPO_RE.match(s):
            repo_str = m.group(1).strip().strip("`* ").strip()

    seen: set[str] = set()
    linked_tickets = [t for t in raw_tickets if not (t in seen or seen.add(t))]
    has_planner = bool(re.search(r"^##\s+Analiza Planisty", content, re.MULTILINE | re.IGNORECASE))

    extracted_body, in_desc = [], False
    for bl in body_lines:
        if not in_desc and (bl.strip().startswith("## Opis Właściciela") or bl.strip().startswith("## Opis")):
            in_desc = True
        elif in_desc:
            extracted_body.append(bl)

    raw_body = "\n".join(extracted_body).strip() if in_desc else ("\n".join(body_lines).strip() if body_lines else content.strip())
    eff_proj = proj_str or repo_name or "AgentPulse"
    eff_repo = repo_str or (repo_name if (repo_name and repo_name != eff_proj) else "wszystkie")
    prompt = build_idea_prompt(repo_name or eff_proj, title, filename, target_repo=eff_repo) if filename else ""

    return {
        "id": filename, "title": title, "date": date_str, "status": status_str,
        "status_category": normalize_idea_status(status_str, linked_tickets),
        "linked_tickets": linked_tickets, "has_planner_analysis": has_planner,
        "content": raw_body, "prompt": prompt, "project": eff_proj, "repo": eff_repo,
    }


def get_ideas_dir(repo_name: str, second_brain_dir: Path | str | None = None, ensure_exists: bool = False) -> Path:
    """Zwraca ścieżkę do skrzynki (work/<repo_name>/inbox). mkdir tylko przy ensure_exists=True (AGP-073)."""
    inbox = resolve_second_brain_dir(second_brain_dir) / "work" / repo_name / "inbox"
    if ensure_exists:
        inbox.mkdir(parents=True, exist_ok=True)
    return inbox


def _collect_project_context(
    repo_name: str,
    repo_path: Path | str | None = None,
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
    product: Any | None = None,
) -> tuple[Any, dict[str, Any], list[tuple[str, str]]]:
    """Wspólny pomocnik wyznaczania produktu, zadań cross-repo i listy skrzynek (AGP-073)."""
    from src.product_registry import product_for_label, product_for_repo
    from src.scanner import scan_tasks

    prod = product
    if prod is None:
        prod = product_for_label(repo_name, second_brain_dir=second_brain_dir, workspace=workspace)
    if prod is None and repo_path:
        prod = product_for_repo(repo_path, second_brain_dir=second_brain_dir, workspace=workspace)

    tasks_by_ticket: dict[str, Any] = {}
    if prod is not None:
        for r in prod.repos:
            p = r.get("path")
            if p and Path(p).is_dir():
                try:
                    tasks_by_ticket.update({t["ticket"]: t for t in scan_tasks(Path(p)) if "ticket" in t})
                except Exception as e:
                    logger.warning("Błąd skanu zadań dla %s: %s", r.get("name"), e)
        specs = [(prod.id, "wszystkie")] + [(r["name"], r["name"]) for r in prod.repos if r.get("name") and r["name"] != prod.id]
    else:
        if repo_path:
            try:
                tasks_by_ticket = {t["ticket"]: t for t in scan_tasks(Path(repo_path)) if "ticket" in t}
            except Exception as e:
                logger.warning("Błąd skanu zadań dla %s: %s", repo_name, e)
        specs = [(repo_name, repo_name)]
    return prod, tasks_by_ticket, specs


def list_ideas(
    repo_name: str,
    second_brain_dir: Path | str | None = None,
    repo_path: Path | str | None = None,
    target_repo: str | None = None,
    workspace: Path | str | None = None,
    product: Any | None = None,
) -> list[dict[str, Any]]:
    """Zwraca listę zapisanych pomysłów w skrzynkach projektu lub repozytorium (AGP-065, AGP-073)."""
    prod, tasks_by_ticket, inbox_specs = _collect_project_context(
        repo_name, repo_path, second_brain_dir, workspace, product=product
    )
    filter_repo = (target_repo or "").strip()
    apply_filter = bool(filter_repo and filter_repo not in ("wszystkie", "Cały projekt", "all", "*"))
    seen_ids, ideas = set(), []

    for box_name, default_repo in inbox_specs:
        inbox_dir = get_ideas_dir(box_name, second_brain_dir=second_brain_dir, ensure_exists=False)
        if not inbox_dir.is_dir():
            continue
        for file_path in sorted(inbox_dir.glob("*.md"), reverse=True):
            if file_path.name in seen_ids:
                continue
            try:
                p = parse_idea_markdown(file_path.read_text(encoding="utf-8"), filename=file_path.name, repo_name=box_name)
                idea_repo = p.get("repo") or default_repo
                if apply_filter and idea_repo != filter_repo:
                    continue
                seen_ids.add(file_path.name)
                date_val = p["date"] or datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
                tickets, curr_status, curr_cat = p["linked_tickets"], p["status"], p["status_category"]

                if tasks_by_ticket and tickets:
                    all_closed = all(t in tasks_by_ticket and tasks_by_ticket[t].get("status") == "CLOSED" for t in tickets)
                    if all_closed and curr_cat != "DONE":
                        curr_status, curr_cat = f"ZREALIZOWANY ({', '.join(tickets)})", "DONE"
                        update_idea_status(box_name, file_path.name, curr_status, second_brain_dir=second_brain_dir)
                    elif any(t in tasks_by_ticket for t in tickets) and normalize_idea_status(curr_status) == "NEW":
                        curr_status, curr_cat = f"ZAPLANOWANY ({', '.join(tickets)})", "PLANNED"
                        update_idea_status(box_name, file_path.name, curr_status, second_brain_dir=second_brain_dir)

                ideas.append({
                    **p, "date": date_val, "status": curr_status, "status_category": curr_cat,
                    "file_path": str(file_path),
                    "prompt": p["prompt"] or build_idea_prompt(box_name, p["title"], file_path.name, target_repo=idea_repo),
                    "project": p.get("project") or (prod.id if prod else repo_name), "repo": idea_repo,
                })
            except Exception as e:
                logger.warning("Błąd odczytu pliku pomysłu %s: %s", file_path, e)

    ideas.sort(key=lambda x: (x.get("date") or "", x.get("id") or ""), reverse=True)
    return ideas


def save_idea(
    repo_name: str,
    title: str,
    content: str,
    idea_id: str | None = None,
    second_brain_dir: Path | str | None = None,
    status: str | None = None,
    tickets: list[str] | None = None,
    target_repo: str | None = None,
    project_name: str | None = None,
    product: Any | None = None,
) -> dict[str, Any]:
    """Zapisuje nowy pomysł lub aktualizuje istniejący w skrzynce work/<repo_name>/inbox (AGP-065, AGP-073)."""
    clean_title, clean_content = title.strip(), content.strip()
    if not clean_title or not clean_content:
        raise ValueError("Tytuł oraz treść pomysłu są wymagane.")

    from src.product_registry import product_for_label
    prod = product or product_for_label(repo_name, second_brain_dir=second_brain_dir)
    clean_target = (target_repo or "").strip()
    is_multi = bool(clean_target and clean_target not in ("wszystkie", "Cały projekt", "all", "*", repo_name))
    dest_repo = clean_target if is_multi else (prod.id if prod else repo_name)
    inbox_dir = get_ideas_dir(dest_repo, second_brain_dir, ensure_exists=True)
    proj_hdr = (project_name or (prod.title if prod else repo_name)).strip()
    repo_hdr = clean_target if is_multi else ("Cały projekt" if prod is not None else (clean_target or repo_name))

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    status_str = status.strip() if (status and status.strip()) else ""
    clean_tickets = [t.strip() for t in tickets if t and t.strip()] if tickets else []
    if clean_tickets and status_str and not any(t in status_str for t in clean_tickets):
        status_str = f"{status_str} ({', '.join(clean_tickets)})"

    extra_sections, file_path = "", None
    if idea_id:
        cand = inbox_dir / idea_id
        file_path = cand if cand.is_file() else (get_ideas_dir(repo_name, second_brain_dir) / idea_id)

    if file_path and file_path.is_file():
        try:
            old_raw = file_path.read_text(encoding="utf-8")
            old_p = parse_idea_markdown(old_raw, filename=file_path.name, repo_name=dest_repo)
            status_str = status_str or old_p["status"]
            repo_hdr = old_p["repo"] if (not clean_target and old_p.get("repo")) else repo_hdr
            proj_hdr = old_p["project"] if (not project_name and old_p.get("project")) else proj_hdr
            if "## Analiza Planisty" in old_raw and "## Analiza Planisty" not in clean_content:
                parts = old_raw.split("## Analiza Planisty", 1)
                if len(parts) > 1:
                    extra_sections = "\n\n## Analiza Planisty" + parts[1]
        except Exception as e:
            logger.warning("Błąd odczytu statusu z %s: %s", file_path, e)
    else:
        date_pfx, slug = datetime.now().strftime("%Y-%m-%d"), slugify(clean_title)[:40] or "pomysl"
        candidate, counter = f"{date_pfx}_{slug}.md", 1
        while (inbox_dir / candidate).is_file():
            candidate = f"{date_pfx}_{slug}_{counter}.md"
            counter += 1
        file_path = inbox_dir / candidate

    status_str = status_str or "NOWY_DO_ANALIZY"
    tickets_line = f"- **Tickety:** {', '.join(clean_tickets)}\n" if clean_tickets else ""
    desc_body = clean_content if clean_content.startswith("## ") else f"## Opis Właściciela\n{clean_content}"

    file_content = (
        f"# Pomysł: {clean_title}\n"
        f"- **Projekt:** {proj_hdr}\n"
        f"- **Repozytorium:** {repo_hdr}\n"
        f"- **Data:** {timestamp}\n"
        f"- **Status:** {status_str}\n"
        f"{tickets_line}\n"
        f"{desc_body}{extra_sections}\n"
    )
    atomic_write_text(file_path, file_content)
    parsed = parse_idea_markdown(file_content, filename=file_path.name, repo_name=dest_repo)
    return {**parsed, "file_path": str(file_path)}


def update_idea_status(
    repo_name: str,
    idea_id: str,
    status: str,
    tickets: list[str] | None = None,
    second_brain_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Atomowo aktualizuje wyłącznie linię statusu w nagłówku pliku pomysłu (AGP-065, AGP-073)."""
    clean_id = (idea_id or "").strip()
    if not clean_id or not clean_id.endswith(".md"):
        raise ValueError(f"Nieprawidłowy identyfikator pomysłu: {clean_id}")
    if "/" in clean_id or "\\" in clean_id or ".." in clean_id:
        raise PermissionError(f"Próba wyjścia poza katalog inbox (path traversal): {clean_id}")

    inbox_dir = get_ideas_dir(repo_name, second_brain_dir, ensure_exists=False)
    target_file = (inbox_dir / clean_id).resolve()
    if not (target_file.is_file() and target_file.is_relative_to(inbox_dir.resolve())):
        from src.product_registry import product_for_label
        prod = product_for_label(repo_name, second_brain_dir=second_brain_dir)
        found = False
        for r in (getattr(prod, "repos", []) if prod else []):
            r_name = r.get("name", "") if isinstance(r, dict) else getattr(r, "name", "")
            r_box = get_ideas_dir(r_name, second_brain_dir, ensure_exists=False)
            cand = (r_box / clean_id).resolve()
            if cand.is_file() and cand.is_relative_to(r_box.resolve()):
                target_file, inbox_dir, found = cand, r_box, True
                break
        if not found:
            if not target_file.is_relative_to(inbox_dir.resolve()):
                raise PermissionError(f"Ścieżka poza katalogiem inbox: {clean_id}")
            raise FileNotFoundError(f"Nie znaleziono pliku pomysłu: {clean_id}")

    old_content = target_file.read_text(encoding="utf-8")
    clean_status = (status or "").strip() or "NOWY_DO_ANALIZY"
    clean_tickets = [t.strip() for t in tickets if t and t.strip()] if tickets else []
    if clean_tickets and not any(t in clean_status for t in clean_tickets):
        clean_status = f"{clean_status} ({', '.join(clean_tickets)})"

    new_lines, replaced, first_h2 = [], False, False
    for line in old_content.splitlines(keepends=True):
        sline = line.strip()
        if not first_h2 and sline.startswith("## "):
            first_h2 = True
            if not replaced:
                new_lines.append(f"- **Status:** {clean_status}\n\n")
                replaced = True
        if not first_h2 and not replaced and STATUS_RE.match(sline):
            new_lines.append(f"- **Status:** {clean_status}\n")
            replaced = True
            continue
        new_lines.append(line)

    if not replaced:
        new_lines.append(f"\n- **Status:** {clean_status}\n")

    new_content = "".join(new_lines)
    atomic_write_text(target_file, new_content)
    parsed = parse_idea_markdown(new_content, filename=clean_id, repo_name=repo_name)
    return {**parsed, "file_path": str(target_file)}


def delete_idea(repo_name: str, idea_id: str, second_brain_dir: Path | str | None = None) -> bool:
    """Usuwa plik pomysłu z katalogu inbox."""
    target = get_ideas_dir(repo_name, second_brain_dir, ensure_exists=False) / idea_id
    if target.is_file():
        target.unlink()
        return True
    from src.product_registry import product_for_label
    if prod := product_for_label(repo_name, second_brain_dir=second_brain_dir):
        for r in getattr(prod, "repos", []):
            name = r.get("name", "") if isinstance(r, dict) else getattr(r, "name", "")
            r_target = get_ideas_dir(name, second_brain_dir, ensure_exists=False) / idea_id
            if r_target.is_file():
                r_target.unlink()
                return True
    return False


def mark_linked_ideas_completed(
    repo_name: str,
    ticket: str,
    repo_path: Path | str | None = None,
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
    product: Any | None = None,
) -> list[str]:
    """Aktualizuje status powiązanych pomysłów na ZREALIZOWANY po zamknięciu zadań (AGP-065, AGP-073)."""
    _, tasks_by_ticket, inbox_specs = _collect_project_context(
        repo_name, repo_path, second_brain_dir, workspace, product=product
    )
    updated_ids: list[str] = []

    for box_name, _ in inbox_specs:
        inbox_dir = get_ideas_dir(box_name, second_brain_dir=second_brain_dir, ensure_exists=False)
        if not inbox_dir.is_dir():
            continue
        for file_path in inbox_dir.glob("*.md"):
            try:
                p = parse_idea_markdown(file_path.read_text(encoding="utf-8"), filename=file_path.name, repo_name=box_name)
                linked: list[str] = p["linked_tickets"]
                if ticket not in linked:
                    continue

                closed_set = {t for t, td in tasks_by_ticket.items() if td.get("status") == "CLOSED"} | {ticket}
                if all(t in closed_set for t in linked) and p["status_category"] != "DONE":
                    new_status = f"ZREALIZOWANY ({', '.join(linked)})"
                    update_idea_status(box_name, file_path.name, new_status, second_brain_dir=second_brain_dir)
                    updated_ids.append(file_path.name)
                    logger.info("Oznaczono pomysł %s jako zrealizowany (%s)", file_path.name, new_status)
            except Exception as e:
                logger.warning("Błąd aktualizacji statusu pomysłu %s podczas odbioru %s: %s", file_path.name, ticket, e)
    return updated_ids
