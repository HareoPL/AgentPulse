"""Jednorazowa migracja zaufanych folderów `claude` z profilu hosta do `.apcfg/home/.claude.json` (AGP-038, D-10).

Uruchamiana NA HOŚCIE (Windows/Linux), nie w kontenerze. Domyślnie tylko podgląd; `--apply` zapisuje plik.

Z `~/.claude.json` hosta przenoszone są wyłącznie wpisy `projects` repozytoriów leżących w workspace —
ścieżka przemapowana na kontener (`C:/.Code/0_AI_Workspace/Repo` -> `/workspace/Repo`) i jedynie pole
`hasTrustDialogAccepted`. Tokeny, konto, identyfikator użytkownika, sesje i historia nie są kopiowane.
Plik hosta jest tylko czytany. Istniejący plik docelowy jest scalany: dopisywane jest wyłącznie zaufanie,
inne klucze zostają bez zmian. Zapis atomowy (`.tmp` + `os.replace`).

Przykład:
    python scripts/migrate_host_profile.py --workspace-root C:/.Code/0_AI_Workspace
    python scripts/migrate_host_profile.py --workspace-root C:/.Code/0_AI_Workspace --apply
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentpulse.migrate_host_profile")

CONTAINER_WORKSPACE = "/workspace"
TRUST_KEY = "hasTrustDialogAccepted"
PROJECTS_KEY = "projects"
TARGET_RELATIVE = Path(".apcfg") / "home" / ".claude.json"


def normalize_path(path: str) -> str:
    """Ścieżka w postaci porównywalnej: `/` zamiast `\\`, bez końcowego `/`, mała litera dysku Windows."""
    text = path.replace("\\", "/").rstrip("/")
    if len(text) >= 2 and text[1] == ":":
        text = text[0].lower() + text[1:]
    return text


def map_to_container(host_path: str, workspace_root: str, container_root: str = CONTAINER_WORKSPACE) -> str | None:
    """Ścieżka kontenera dla `host_path` wewnątrz workspace; None, gdy ścieżka leży poza workspace."""
    path_norm = normalize_path(host_path)
    root_norm = normalize_path(workspace_root)
    is_windows = len(root_norm) >= 2 and root_norm[1] == ":"
    path_cmp = path_norm.lower() if is_windows else path_norm
    root_cmp = root_norm.lower() if is_windows else root_norm
    if path_cmp == root_cmp:
        return container_root
    if not path_cmp.startswith(root_cmp + "/"):
        return None
    return container_root.rstrip("/") + path_norm[len(root_norm):]


def select_trusted_projects(
    host_profile: Mapping[str, Any], workspace_root: str, container_root: str = CONTAINER_WORKSPACE
) -> dict[str, dict[str, bool]]:
    """Wpisy `projects` z zaakceptowanym zaufaniem, przemapowane na kontener; tylko pole zaufania."""
    projects = host_profile.get(PROJECTS_KEY)
    if not isinstance(projects, Mapping):
        return {}
    selected: dict[str, dict[str, bool]] = {}
    for host_path, entry in projects.items():
        if not isinstance(host_path, str) or not isinstance(entry, Mapping):
            continue
        if entry.get(TRUST_KEY) is not True:
            continue
        container_path = map_to_container(host_path, workspace_root, container_root)
        if container_path is not None:
            selected[container_path] = {TRUST_KEY: True}
    return selected


def merge_trust(target_profile: Mapping[str, Any], trusted: Mapping[str, Mapping[str, bool]]) -> dict[str, Any]:
    """Nowy profil docelowy: dotychczasowa treść + zaufanie dla `trusted` (inne pola wpisów zostają)."""
    merged: dict[str, Any] = dict(target_profile)
    existing = merged.get(PROJECTS_KEY)
    projects: dict[str, Any] = dict(existing) if isinstance(existing, Mapping) else {}
    for path, trust in trusted.items():
        current = projects.get(path)
        entry = dict(current) if isinstance(current, Mapping) else {}
        entry.update(trust)
        projects[path] = entry
    merged[PROJECTS_KEY] = projects
    return merged


def read_json_object(path: Path) -> dict[str, Any]:
    """Obiekt JSON z pliku; {} przy braku pliku. Błędny JSON lub nie-obiekt -> ValueError z nazwą pliku."""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: oczekiwano obiektu JSON")
    return data


def atomic_write_json(path: Path, data: Mapping[str, Any]) -> None:
    """Zapis atomowy: plik `.tmp` obok celu, potem `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Migracja zaufanych folderów claude do .apcfg/home/.claude.json")
    parser.add_argument("--workspace-root", required=True, help="katalog WORKSPACE_ROOT na hoście")
    parser.add_argument("--host-claude-json", default=None, help="profil hosta (domyślnie ~/.claude.json)")
    parser.add_argument("--target", default=None, help="plik docelowy (domyślnie <workspace>/.apcfg/home/.claude.json)")
    parser.add_argument("--container-root", default=CONTAINER_WORKSPACE, help="workspace w kontenerze")
    parser.add_argument("--apply", action="store_true", help="zapisz plik docelowy (bez flagi: tylko podgląd)")
    return parser


def run(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    host_file = Path(args.host_claude_json) if args.host_claude_json else Path.home() / ".claude.json"
    target_file = Path(args.target) if args.target else Path(args.workspace_root) / TARGET_RELATIVE
    if not host_file.is_file():
        logger.error("Brak profilu hosta: %s", host_file)
        return 2
    try:
        trusted = select_trusted_projects(read_json_object(host_file), args.workspace_root, args.container_root)
        merged = merge_trust(read_json_object(target_file), trusted)
    except (OSError, ValueError) as exc:
        logger.error("Nie można odczytać profilu: %s", exc)
        return 2
    logger.info("Zaufane foldery workspace do przeniesienia (%d) -> %s:", len(trusted), target_file)
    for path in sorted(trusted):
        logger.info("  %s", path)
    if not args.apply:
        logger.info("Podgląd — nic nie zapisano. Uruchom z --apply, aby zapisać.")
        return 0
    atomic_write_json(target_file, merged)
    logger.info("Zapisano %s (profil hosta bez zmian).", target_file)
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    return run()


if __name__ == "__main__":
    sys.exit(main())
