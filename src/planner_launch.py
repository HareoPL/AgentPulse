"""Uruchamianie terminala Planera Second Brain (CLI) z promptem z `src.prompts` (AGP-040)."""
from __future__ import annotations

import logging
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from src.agent_command import AgentCommandBuilder
from src.cli_tool import resolve_cli_tool
from src.prompts import build_planner_prompt, planner_prompt_context
from src.second_brain_sync import resolve_second_brain_dir

logger = logging.getLogger("agentpulse.launcher")  # nazwa sprzed AGP-040: te same logi


def launch_planner_cli(
    ticket: str = "",
    feature_description: str = "",
    ai_tool: str = "",
    model: str = "",
    mode: str = "",
    effort: str = "",
    interactive: bool = True,
    sandbox: bool = False,
    skip_permissions: bool = False,
    repo_name: str = "",
    repo_key: str = "",
    second_brain_dir: Path | str | None = None,
    target_repo_path: Path | str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Uruchamia terminal Planera Second Brain (CLI) w oparciu o wzorzec AgentCommandBuilder."""
    sb_dir = resolve_second_brain_dir(second_brain_dir)
    target_path = Path(target_repo_path).resolve() if target_repo_path else None
    req_tool = (ai_tool or "").strip().lower()
    cli_tool = resolve_cli_tool(req_tool)
    canon_file = "GEMINI.md" if cli_tool == "agy" else "CLAUDE.md"

    if not dry_run:
        if not shutil.which(cli_tool):
            raise RuntimeError(f"Narzędzie CLI '{cli_tool}' nie zostało odnalezione w zmiennej PATH systemu.")
        if not sb_dir.is_dir():
            raise RuntimeError(f"Katalog Second Brain '{sb_dir}' nie istnieje.")

    ctx = planner_prompt_context(sb_dir, target_path, canon_file, repo_name=repo_name, repo_key=repo_key)
    target_repo = ctx.target_repo
    prompt_text = build_planner_prompt(ctx, ticket=ticket, feature_description=feature_description)

    builder = AgentCommandBuilder(cli_tool).with_model(model).with_effort(effort).with_mode(mode).with_sandbox(sandbox).with_skip_permissions(skip_permissions).with_interactive(interactive).with_prompt(prompt_text).with_work_dir(sb_dir)

    backup_sb = sb_dir / "docs" / "plans" / ".last_planner_prompt.md"
    backup_target_f = (target_path / "docs" / "plans" / ".last_planner_prompt.md") if target_path and target_path.is_dir() else None
    if not dry_run:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        content = (
            f"# Ostatni prompt Planera Second Brain\n\n"
            f"- **Data:** {ts}\n- **Projekt:** {target_repo}\n- **Narzędzie:** {cli_tool}\n- **Ticket:** {ticket or 'Nowy feature'}\n\n"
            f"## Oryginalny opis Właściciela\n\n{feature_description.strip() or '(brak dodatkowego opisu)'}\n\n"
            f"## Pełny wygenerowany prompt CLI\n\n```markdown\n{builder.prompt}\n```\n"
        )
        try:
            backup_sb.parent.mkdir(parents=True, exist_ok=True)
            backup_sb.write_text(content, encoding="utf-8")
            if backup_target_f:
                backup_target_f.parent.mkdir(parents=True, exist_ok=True)
                backup_target_f.write_text(content, encoding="utf-8")
        except Exception as e:
            logger.warning("Nie udało się zapisać backupu promptu: %s", e)

    cmd = builder.build_terminal_command()
    if not dry_run:
        try:
            proc = subprocess.Popen(cmd, cwd=str(sb_dir))
            try:
                if proc.wait(timeout=0.2) != 0:
                    raise RuntimeError(f"Terminal zakończył się błędem (kod: {proc.returncode}).")
            except subprocess.TimeoutExpired:
                pass
        except Exception as e:
            logger.warning("Nie udało się uruchomić terminala planera: %s", e)
            return {"status": "warning", "command": cmd, "prompt": builder.prompt, "saved_to": str(backup_sb), "message": f"Błąd otwarcia terminala: {e}"}

    return {"status": "ok", "verified": True, "command": cmd, "prompt": builder.prompt, "saved_to": str(backup_sb), "message": f"Uruchomiono terminal Planera dla {ticket or target_repo}."}
