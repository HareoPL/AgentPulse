"""Adapter I/O odczytów plików kontraktów i wykrywania repozytoriów Git w katalogu roboczym (AGP-174)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _read_contract_entry(contract_file: Path, repo_path: Path) -> dict[str, Any] | None:
    """Odczytuje i normalizuje pojedynczy plik kontraktu `contracts/*.json`."""
    try:
        data = json.loads(contract_file.read_text(encoding="utf-8"))
        name = data.get("name", contract_file.stem)
        version = data.get("version", "1.0.0")
        deviations = data.get("deviations", [])
        dev_count = len(deviations)
        status = "CLEAN" if dev_count == 0 else "HAS_DEVIATIONS"
        rel_path = contract_file.relative_to(repo_path).as_posix()
        return {
            "name": name,
            "path": rel_path,
            "version": version,
            "status": status,
            "deviations_count": dev_count,
        }
    except Exception:
        return None


def scan_contracts(repo_path: Path) -> list[dict[str, Any]]:
    """Ekstrahuje maszynowe kontrakty z contracts/*.json."""
    contracts: list[dict[str, Any]] = []
    contracts_dir = repo_path / "contracts"
    if not contracts_dir.is_dir():
        return contracts

    for contract_file in sorted(contracts_dir.glob("*.json")):
        if contract_file.name.endswith(".schema.json"):
            continue
        entry = _read_contract_entry(contract_file, repo_path)
        if entry is not None:
            contracts.append(entry)

    return contracts


def _is_dir_safe(path: Path) -> bool:
    """Sprawdza, czy ścieżka jest katalogiem, zwracając `False` przy `OSError`."""
    try:
        return path.is_dir()
    except OSError:
        return False


def _has_git_dir(path: Path) -> bool:
    """Sprawdza, czy katalog zawiera wpis `.git`, zwracając `False` przy `OSError`."""
    try:
        return (path / ".git").exists()
    except OSError:
        return False


def git_repository_state(path: Path) -> bool | None:
    """True: katalog z wpisem `.git`; False: brak katalogu albo `.git`; None: `OSError` przy sprawdzeniu (stan nieznany)."""
    try:
        return path.is_dir() and (path / ".git").exists()
    except OSError:
        return None


def _iter_visible_dirs(current: Path) -> list[Path]:
    """Zwraca widoczne podkatalogi bez ukrytych (`.`), pomijając wpisy z błędem `OSError`."""
    try:
        entries = list(current.iterdir())
    except OSError:
        return []
    return [item for item in entries if not item.name.startswith(".") and _is_dir_safe(item)]


def _walk_repositories(current: Path, depth: int, max_depth: int, discovered: set[Path]) -> None:
    """Rekurencyjnie zbiera ścieżki repozytoriów Git do głębokości `max_depth`."""
    if depth > max_depth:
        return
    for item in _iter_visible_dirs(current):
        if _has_git_dir(item):
            discovered.add(item.resolve())
        elif depth < max_depth:
            _walk_repositories(item, depth + 1, max_depth, discovered)


def discover_repositories(search_dir: str | Path, max_depth: int = 2) -> list[Path]:
    """Wyszukuje katalogi będące repozytoriami Git (zawierające .git) w zadanym folderze nadrzędnym.

    Args:
        search_dir: Katalog startowy do przeszukania.
        max_depth: Maksymalna głębokość przeszukiwania podfolderów (domyślnie 2).

    Returns:
        Posortowana lista unikalnych ścieżek do wykrytych repozytoriów.
    """
    try:
        root = Path(search_dir).resolve()
    except (OSError, RuntimeError):
        return []
    if root == root.parent or not _is_dir_safe(root):
        return []

    if _has_git_dir(root):
        return [root]

    discovered: set[Path] = set()
    _walk_repositories(root, 1, max_depth, discovered)
    return sorted(discovered)
