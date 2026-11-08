"""Moduł obsługi skrzynki pomysłów Quick Capture (work/<repo>/inbox).

Standard Second Brain: SRP, atomowy zapis (atomic_write_text), limit <400 linii (AGP-065).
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


def normalize_idea_status(status: str, linked_tickets: list[str] | tuple[str, ...] | None = None) -> str:
    """Zwraca kategorię statusu: 'DONE', 'PLANNED' lub 'NEW' wg priorytetu DONE > PLANNED > NEW."""
    raw = (status or "").strip().upper()
    norm = raw.translate(str.maketrans("ĄĆĘŁŃÓŚŹŻ", "ACELNOSZZ"))
    if any(tok in norm for tok in DONE_TOKENS):
        return "DONE"
    if any(tok in norm for tok in PLANNED_TOKENS) or linked_tickets:
        return "PLANNED"
    return "NEW"


def parse_idea_markdown(content: str, filename: str = "", repo_name: str = "") -> dict[str, Any]:
    """Parsuje dokument pomysłu Markdown z izolacją nagłówka od treści (AGP-065)."""
    header_lines, body_lines = [], []
    first_h2 = False
    for line in content.splitlines():
        if not first_h2 and line.strip().startswith("## "):
            first_h2 = True
        (body_lines if first_h2 else header_lines).append(line)

    title = Path(filename).stem if filename else "Pomysł"
    date_str, status_str, raw_tickets = "", "NOWY_DO_ANALIZY", []
    for line in header_lines:
        s = line.strip()
        if m := TITLE_RE.match(s):
            title = m.group(1).strip() or title
        elif m := STATUS_RE.match(s):
            val = m.group(1).strip().strip("`* ").strip()
            if val:
                status_str = val
            raw_tickets.extend(TICKET_RE.findall(s))
        elif m := TICKETS_RE.match(s):
            raw_tickets.extend(TICKET_RE.findall(m.group(1)))
        elif m := DATE_RE.match(s):
            date_str = m.group(1).strip().strip("`* ").strip()

    seen: set[str] = set()
    linked_tickets = [t for t in raw_tickets if not (t in seen or seen.add(t))]
    has_planner_analysis = bool(re.search(r"^##\s+Analiza Planisty", content, re.MULTILINE | re.IGNORECASE))

    extracted_body, in_desc = [], False
    for bl in body_lines:
        sbl = bl.strip()
        if sbl.startswith("## Opis Właściciela") or sbl.startswith("## Opis"):
            in_desc = True
            continue
        if in_desc:
            extracted_body.append(bl)

    raw_body = "\n".join(extracted_body).strip() if in_desc else ("\n".join(body_lines).strip() if body_lines else content.strip())
    prompt = build_idea_prompt(repo_name or "AgentPulse", title, filename) if filename else ""

    return {
        "id": filename,
        "title": title,
        "date": date_str,
        "status": status_str,
        "status_category": normalize_idea_status(status_str, linked_tickets),
        "linked_tickets": linked_tickets,
        "has_planner_analysis": has_planner_analysis,
        "content": raw_body,
        "prompt": prompt,
    }


def get_ideas_dir(repo_name: str, second_brain_dir: Path | str | None = None) -> Path:
    """Zwraca ścieżkę do katalogu inbox w Second Brain (work/<repo_name>/inbox)."""
    inbox = resolve_second_brain_dir(second_brain_dir) / "work" / repo_name / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    return inbox


def list_ideas(repo_name: str, second_brain_dir: Path | str | None = None, repo_path: Path | str | None = None) -> list[dict[str, Any]]:
    """Zwraca listę zapisanych pomysłów w skrzynce work/<repo_name>/inbox posortowaną od najnowszych."""
    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    if not inbox_dir.is_dir():
        return []

    tasks_by_ticket = {}
    if repo_path:
        try:
            from src.scanner import scan_tasks
            tasks_by_ticket = {t["ticket"]: t for t in scan_tasks(Path(repo_path)) if "ticket" in t}
        except Exception as e:
            logger.warning("Błąd skanowania zadań w list_ideas dla %s: %s", repo_name, e)

    ideas = []
    for file_path in sorted(inbox_dir.glob("*.md"), reverse=True):
        try:
            p = parse_idea_markdown(file_path.read_text(encoding="utf-8"), filename=file_path.name, repo_name=repo_name)
            date_val = p["date"] or datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            tickets, curr_status, curr_cat = p["linked_tickets"], p["status"], p["status_category"]
            header_cat = normalize_idea_status(curr_status)

            if tasks_by_ticket and tickets:
                all_closed = all(t in tasks_by_ticket and tasks_by_ticket[t].get("status") == "CLOSED" for t in tickets)
                if all_closed and curr_cat != "DONE":
                    curr_status, curr_cat = f"ZREALIZOWANY ({', '.join(tickets)})", "DONE"
                    update_idea_status(repo_name, file_path.name, curr_status, second_brain_dir=second_brain_dir)
                elif any(t in tasks_by_ticket for t in tickets) and header_cat == "NEW":
                    curr_status, curr_cat = f"ZAPLANOWANY ({', '.join(tickets)})", "PLANNED"
                    update_idea_status(repo_name, file_path.name, curr_status, second_brain_dir=second_brain_dir)

            prompt_val = p["prompt"] or build_idea_prompt(repo_name, p["title"], file_path.name)
            ideas.append({
                "id": file_path.name,
                "title": p["title"],
                "date": date_val,
                "status": curr_status,
                "status_category": curr_cat,
                "linked_tickets": tickets,
                "has_planner_analysis": p["has_planner_analysis"],
                "content": p["content"],
                "file_path": str(file_path),
                "prompt": prompt_val,
            })
        except Exception as e:
            logger.warning("Błąd odczytu pliku pomysłu %s: %s", file_path, e)
    return ideas


def save_idea(
    repo_name: str,
    title: str,
    content: str,
    idea_id: str | None = None,
    second_brain_dir: Path | str | None = None,
    status: str | None = None,
    tickets: list[str] | None = None,
) -> dict[str, Any]:
    """Zapisuje nowy pomysł lub aktualizuje istniejący w skrzynce work/<repo_name>/inbox."""
    clean_title, clean_content = title.strip(), content.strip()
    if not clean_title or not clean_content:
        raise ValueError("Tytuł oraz treść pomysłu są wymagane.")

    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    status_str = status.strip() if (status and status.strip()) else ""
    clean_tickets = [t.strip() for t in tickets if t and t.strip()] if tickets else []
    if clean_tickets and status_str and not any(t in status_str for t in clean_tickets):
        status_str = f"{status_str} ({', '.join(clean_tickets)})"

    extra_sections = ""
    if idea_id and (inbox_dir / idea_id).is_file():
        file_path = inbox_dir / idea_id
        try:
            old_raw = file_path.read_text(encoding="utf-8")
            if not status_str:
                status_str = parse_idea_markdown(old_raw, filename=idea_id, repo_name=repo_name)["status"]
            if "## Analiza Planisty" in old_raw and "## Analiza Planisty" not in clean_content:
                parts = old_raw.split("## Analiza Planisty", 1)
                if len(parts) > 1:
                    extra_sections = "\n\n## Analiza Planisty" + parts[1]
        except Exception as e:
            logger.warning("Błąd odczytu statusu z %s: %s", file_path, e)
    else:
        date_pfx = datetime.now().strftime("%Y-%m-%d")
        slug = slugify(clean_title)[:40] or "pomysl"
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
        f"- **Projekt:** {repo_name}\n"
        f"- **Data:** {timestamp}\n"
        f"- **Status:** {status_str}\n"
        f"{tickets_line}\n"
        f"{desc_body}{extra_sections}\n"
    )
    atomic_write_text(file_path, file_content)
    parsed = parse_idea_markdown(file_content, filename=file_path.name, repo_name=repo_name)
    return {
        "id": file_path.name,
        "title": clean_title,
        "date": timestamp,
        "status": parsed["status"],
        "status_category": parsed["status_category"],
        "linked_tickets": parsed["linked_tickets"],
        "has_planner_analysis": parsed["has_planner_analysis"],
        "content": parsed["content"],
        "file_path": str(file_path),
        "prompt": parsed["prompt"],
    }


def update_idea_status(
    repo_name: str,
    idea_id: str,
    status: str,
    tickets: list[str] | None = None,
    second_brain_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Atomowo aktualizuje wyłącznie linię statusu w nagłówku pliku pomysłu (AGP-065)."""
    clean_id = (idea_id or "").strip()
    if not clean_id or not clean_id.endswith(".md"):
        raise ValueError(f"Nieprawidłowy identyfikator pomysłu: {clean_id}")
    if "/" in clean_id or "\\" in clean_id or ".." in clean_id:
        raise PermissionError(f"Próba wyjścia poza katalog inbox (path traversal): {clean_id}")

    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    target_file = (inbox_dir / clean_id).resolve()
    if not target_file.is_relative_to(inbox_dir.resolve()):
        raise PermissionError(f"Ścieżka poza katalogiem inbox: {clean_id}")
    if not target_file.is_file():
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
    return {
        "id": clean_id,
        "title": parsed["title"],
        "date": parsed["date"],
        "status": parsed["status"],
        "status_category": parsed["status_category"],
        "linked_tickets": parsed["linked_tickets"],
        "has_planner_analysis": parsed["has_planner_analysis"],
        "content": parsed["content"],
        "file_path": str(target_file),
        "prompt": parsed["prompt"],
    }


def delete_idea(repo_name: str, idea_id: str, second_brain_dir: Path | str | None = None) -> bool:
    """Usuwa plik pomysłu z katalogu inbox."""
    target = get_ideas_dir(repo_name, second_brain_dir) / idea_id
    if target.is_file():
        target.unlink()
        return True
    return False


def mark_linked_ideas_completed(
    repo_name: str,
    ticket: str,
    repo_path: Path | str | None = None,
    second_brain_dir: Path | str | None = None,
) -> list[str]:
    """Aktualizuje status powiązanych pomysłów na ZREALIZOWANY po zamknięciu zadań (AGP-065)."""
    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    if not inbox_dir.is_dir():
        return []

    tasks_by_ticket = {}
    if repo_path:
        try:
            from src.scanner import scan_tasks
            tasks_by_ticket = {t["ticket"]: t for t in scan_tasks(Path(repo_path)) if "ticket" in t}
        except Exception as e:
            logger.warning("Błąd skanowania zadań w mark_linked_ideas_completed: %s", e)

    updated_ids: list[str] = []
    for file_path in inbox_dir.glob("*.md"):
        try:
            p = parse_idea_markdown(file_path.read_text(encoding="utf-8"), filename=file_path.name, repo_name=repo_name)
            linked: list[str] = p["linked_tickets"]
            if ticket not in linked:
                continue

            closed_set = {t for t, td in tasks_by_ticket.items() if td.get("status") == "CLOSED"} | {ticket}
            if all(t in closed_set for t in linked) and p["status_category"] != "DONE":
                new_status = f"ZREALIZOWANY ({', '.join(linked)})"
                update_idea_status(repo_name, file_path.name, new_status, second_brain_dir=second_brain_dir)
                updated_ids.append(file_path.name)
                logger.info("Oznaczono pomysł %s jako zrealizowany (%s)", file_path.name, new_status)
        except Exception as e:
            logger.warning("Błąd aktualizacji statusu pomysłu %s podczas odbioru %s: %s", file_path.name, ticket, e)
    return updated_ids
