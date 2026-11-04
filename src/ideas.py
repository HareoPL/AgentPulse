"""Moduł obsługi skrzynki pomysłów Quick Capture (work/<repo>/inbox).

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Czysta domena i bezpieczny zapis atomowy (atomic_write_text)
- Niezmienne struktury danych (@dataclass(frozen=True))
- Pełne logowanie przez standardowy moduł logging
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from src.git_ops import slugify
from src.io_utils import atomic_write_text
from src.second_brain_sync import DEFAULT_SECOND_BRAIN_DIR

logger = logging.getLogger("agentpulse.ideas")


@dataclass(frozen=True)
class IdeaItem:
    """Niemutowalna reprezentacja pomysłu w skrzynce Quick Capture."""

    id: str
    title: str
    date: str
    status: str
    content: str
    file_path: str
    prompt: str


def get_ideas_dir(repo_name: str, second_brain_dir: Path | str | None = None) -> Path:
    """Zwraca ścieżkę do katalogu inbox w Second Brain (work/<repo_name>/inbox)."""
    sb_dir = Path(second_brain_dir or DEFAULT_SECOND_BRAIN_DIR).resolve()
    inbox_dir = sb_dir / "work" / repo_name / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    return inbox_dir


def build_idea_prompt(repo_name: str, title: str, filename: str) -> str:
    """Buduje ustandaryzowany prompt dla Architekta w Second Brain."""
    return (
        f"Działasz jako Główny Architekt w Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
        f"Przeanalizuj pomysł '{title}' z pliku 'work/{repo_name}/inbox/{filename}' dla projektu '{repo_name}' "
        f"i przeprowadź ze mną ustrukturyzowany wywiad metodą 3 Warstw (DLACZEGO -> CO -> JAK)."
    )


def list_ideas(repo_name: str, second_brain_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Zwraca listę zapisanych pomysłów w skrzynce work/<repo_name>/inbox posortowaną od najnowszych."""
    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    if not inbox_dir.is_dir():
        return []

    ideas: list[dict[str, Any]] = []
    for file_path in sorted(inbox_dir.glob("*.md"), reverse=True):
        try:
            content = file_path.read_text(encoding="utf-8")
            title = file_path.stem
            date_str = ""
            status_str = "NOWY_DO_ANALIZY"

            lines = content.splitlines()
            body_lines = []
            is_body = False
            for line in lines:
                if line.startswith("# Pomysł:"):
                    title = line.replace("# Pomysł:", "").strip()
                elif line.startswith("- **Data:**"):
                    date_str = line.replace("- **Data:**", "").strip()
                elif line.startswith("- **Status:**"):
                    status_str = line.replace("- **Status:**", "").strip()
                elif line.startswith("## Opis Właściciela") or line.startswith("## Opis"):
                    is_body = True
                elif is_body:
                    body_lines.append(line)

            raw_body = "\n".join(body_lines).strip() if is_body else content.strip()
            prompt = build_idea_prompt(repo_name, title, file_path.name)

            idea = IdeaItem(
                id=file_path.name,
                title=title,
                date=date_str or datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                status=status_str,
                content=raw_body,
                file_path=str(file_path),
                prompt=prompt,
            )

            ideas.append({
                "id": idea.id,
                "title": idea.title,
                "date": idea.date,
                "status": idea.status,
                "content": idea.content,
                "file_path": idea.file_path,
                "prompt": idea.prompt,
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
) -> dict[str, Any]:
    """Zapisuje nowy pomysł lub aktualizuje istniejący w skrzynce work/<repo_name>/inbox."""
    clean_title = title.strip()
    clean_content = content.strip()
    if not clean_title or not clean_content:
        raise ValueError("Tytuł oraz treść pomysłu są wymagane.")

    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    status_str = status.strip() if (status and status.strip()) else ""

    if idea_id and (inbox_dir / idea_id).is_file():
        file_path = inbox_dir / idea_id
        if not status_str:
            try:
                old_content = file_path.read_text(encoding="utf-8")
                for line in old_content.splitlines():
                    if line.startswith("- **Status:**"):
                        extracted = line.replace("- **Status:**", "").strip()
                        if extracted:
                            status_str = extracted
                        break
            except Exception as e:
                logger.warning("Błąd odczytu dotychczasowego statusu z %s: %s", file_path, e)
    else:
        date_prefix = datetime.now().strftime("%Y-%m-%d")
        slug = slugify(clean_title)[:40] or "pomysl"
        filename = f"{date_prefix}_{slug}.md"
        counter = 1
        candidate = filename
        while (inbox_dir / candidate).is_file():
            candidate = f"{date_prefix}_{slug}_{counter}.md"
            counter += 1
        file_path = inbox_dir / candidate

    if not status_str:
        status_str = "NOWY_DO_ANALIZY"

    file_content = (
        f"# Pomysł: {clean_title}\n"
        f"- **Projekt:** {repo_name}\n"
        f"- **Data:** {timestamp}\n"
        f"- **Status:** {status_str}\n\n"
        f"## Opis Właściciela\n"
        f"{clean_content}\n"
    )

    atomic_write_text(file_path, file_content)
    prompt = build_idea_prompt(repo_name, clean_title, file_path.name)

    return {
        "id": file_path.name,
        "title": clean_title,
        "date": timestamp,
        "status": status_str,
        "content": clean_content,
        "file_path": str(file_path),
        "prompt": prompt,
    }


def delete_idea(
    repo_name: str,
    idea_id: str,
    second_brain_dir: Path | str | None = None,
) -> bool:
    """Usuwa plik pomysłu z katalogu inbox."""
    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    target = inbox_dir / idea_id
    if target.is_file():
        target.unlink()
        return True
    return False
