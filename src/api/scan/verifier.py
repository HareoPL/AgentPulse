"""Rozpoznawanie rodzaju recenzenta (`writer` vs `readonly`) z pliku profilu agenta (AGP-174)."""
from __future__ import annotations

from pathlib import Path

from src.domain.fences.roles import _WRITER_TOOLS, _frontmatter_tools


def resolve_verifier_kind(agents_dir: Path | None, verifier_role: str | None) -> str | None:
    """`writer`, gdy profil `.claude/agents/<rola>.md` ma `Write`/`Edit`; brak profilu lub narzędzi ⇒ `readonly`."""
    if not verifier_role:
        return None
    profile = agents_dir / f"{verifier_role}.md" if agents_dir is not None else None
    if profile is None or not profile.is_file():
        return "readonly"
    tools = _frontmatter_tools(profile.read_text(encoding="utf-8"))
    return "writer" if tools & _WRITER_TOOLS else "readonly"
