"""Rozwiązywanie zależności „Wymaga” między monitorowanymi repozytoriami (AGP-067).

Czysty moduł domenowy (bez I/O) implementujący jedno źródło prawdy dla wyznaczania
blokad zadań, cykli i ostrzeżeń o zależnościach w architekturze wielorepozytoriowej (D-11).
Konsumowany przez:
- endpoint GET /api/pulse serwera (nakładka przed wysłaniem i liczeniem ETag),
- demona orkiestracji (przed decyzjami o dysponowaniu agentów),
- launcher agenta (przed uruchomieniem i weryfikacją blokad 409).
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from src.scanner import detect_task_cycles

logger = logging.getLogger(__name__)

WARNING_UNKNOWN_DEP = "nie znaleziono {ticket} w monitorowanych repozytoriach"
WARNING_AMBIGUOUS_DEP = "{ticket} występuje w kilku repozytoriach: {repos}"


def _unique(items: Iterable[str]) -> list[str]:
    """Zwraca elementy bez powtórzeń z zachowaniem kolejności pierwszego wystąpienia."""
    return list(dict.fromkeys(items))


def _repo_name(repo_key: Any) -> str:
    """Normalizuje identyfikator repozytorium do nazwy tekstowej."""
    if isinstance(repo_key, Path):
        return repo_key.name
    return str(repo_key)


def _is_location_warning(warning: str) -> bool:
    """Sprawdza, czy ostrzeżenie dotyczy lokalizacji/obecności ticketu w repozytorium.

    Ostrzeżenia tego typu podlegają zastąpieniu przez globalną nakładkę cross-repo.
    Ostrzeżenia dotyczące samego parsowania pola Wymaga (np. pominięte identyfikatory
    w objaśnieniu, samoodwołanie) są zachowywane.
    """
    if warning.startswith("nie znaleziono ") and (
        " w tym repozytorium" in warning or " w monitorowanych repozytoriach" in warning
    ):
        return True
    if " występuje w kilku repozytoriach:" in warning:
        return True
    return False


def resolve_cross_repo(
    tasks_by_repo: dict[Any, list[dict[str, Any]]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Wyznacza globalną nakładkę zależności dla wszystkich par (repozytorium, ticket).

    Algorytm:
    1. Buduje globalną mapę ticket -> {repo_name: status} ze wszystkich zadań
       wszystkich monitorowanych repozytoriów.
    2. Buduje globalny graf skierowany adj[ticket] -> list[dep] i wykrywa cykle
       za pomocą detect_task_cycles (DFS 3-kolorowanie), także przez granice repozytoriów.
    3. Dla każdego zadania wyznacza:
       - blocked_by: zależności o statusie innym niż CLOSED (lokalne i obce);
       - blocked_by_repo: mapa {ticket: repo} wyłącznie dla blokad z obcych repozytoriów;
       - has_dependency_cycle: czy zadanie uczestniczy w cyklu lub od niego zależy;
       - dependency_warnings: ostrzeżenia o nieznanych ("w monitorowanych repozytoriach")
         oraz niejednoznacznych ticketach ("występuje w kilku repozytoriach: A, B");
       - is_blocked: bool(blocked_by) or has_dependency_cycle.
    """
    # 1. Globalna mapa ticket -> {repo_name: status}
    global_tickets: dict[str, dict[str, str]] = {}
    for repo_key, tasks in tasks_by_repo.items():
        name = _repo_name(repo_key)
        for t in tasks:
            ticket = t.get("ticket")
            if not ticket:
                continue
            status = t.get("status", "")
            repo_statuses = global_tickets.setdefault(ticket, {})
            # Jeśli ticket już istnieje w tym repo (np. płot + wiersz backlogu), preferujemy stan nie-CLOSED
            if name not in repo_statuses:
                repo_statuses[name] = status
            elif repo_statuses[name] == "CLOSED" and status != "CLOSED":
                repo_statuses[name] = status

    # 2. Globalny graf zależności dla detekcji cykli
    global_adj: dict[str, list[str]] = {}
    for repo_key, tasks in tasks_by_repo.items():
        for t in tasks:
            ticket = t.get("ticket")
            if not ticket:
                continue
            deps = t.get("depends_on", [])
            adj_deps = global_adj.setdefault(ticket, [])
            for dep in deps:
                if dep not in adj_deps:
                    adj_deps.append(dep)

    cycle_tickets = detect_task_cycles(global_adj)

    # 3. Wyznaczenie nakładki dla każdego zadania
    overlay: dict[tuple[str, str], dict[str, Any]] = {}

    for repo_key, tasks in tasks_by_repo.items():
        current_repo = _repo_name(repo_key)
        for t in tasks:
            ticket = t.get("ticket")
            if not ticket:
                continue

            depends_on = t.get("depends_on", [])
            blocked_by: list[str] = []
            blocked_by_repo: dict[str, str] = {}
            new_warnings: list[str] = []

            for dep in depends_on:
                repos_with_dep = global_tickets.get(dep, {})
                num_repos = len(repos_with_dep)

                if num_repos == 0:
                    # Nieznana zależność — brak w jakimkolwiek monitorowanym repozytorium
                    blocked_by.append(dep)
                    new_warnings.append(WARNING_UNKNOWN_DEP.format(ticket=dep))
                elif num_repos > 1:
                    # Niejednoznaczna zależność — występuje w wielu repozytoriach (blokuje bez zgadywania)
                    blocked_by.append(dep)
                    sorted_repos = sorted(repos_with_dep.keys())
                    new_warnings.append(
                        WARNING_AMBIGUOUS_DEP.format(
                            ticket=dep, repos=", ".join(sorted_repos)
                        )
                    )
                else:
                    # Dokładnie jedno repozytorium zawiera ten ticket
                    target_repo, status = next(iter(repos_with_dep.items()))
                    if status != "CLOSED":
                        blocked_by.append(dep)
                        if target_repo != current_repo:
                            blocked_by_repo[dep] = target_repo

            has_cycle = ticket in cycle_tickets

            # Zachowanie oryginalnych ostrzeżeń parsowania pola Wymaga (AGP-063)
            base_warnings = [
                w for w in t.get("dependency_warnings", []) if not _is_location_warning(w)
            ]
            combined_warnings = _unique([*base_warnings, *new_warnings])

            is_blocked = bool(blocked_by) or has_cycle

            entry = {
                "is_blocked": is_blocked,
                "blocked_by": _unique(blocked_by),
                "blocked_by_repo": blocked_by_repo,
                "has_dependency_cycle": has_cycle,
                "dependency_warnings": combined_warnings,
            }

            overlay[(current_repo, ticket)] = entry
            # Dodatkowe zmapowanie dla klucza oryginalnego (np. Path), gdy różni się od nazwy tekstowej
            if str(repo_key) != current_repo:
                overlay[(str(repo_key), ticket)] = entry

    return overlay


def apply_cross_repo_overlay(
    tasks_by_repo: dict[Any, list[dict[str, Any]]],
) -> dict[Any, list[dict[str, Any]]]:
    """Aplikuje nakładkę zależności bezpośrednio na słowniki zadań w tasks_by_repo.

    Modyfikuje zadania w miejscu i zwraca ten sam słownik tasks_by_repo.
    Dla każdego zadania zapewnia obecność pola blocked_by_repo ({} przy braku blokad z zewnątrz).
    """
    overlay = resolve_cross_repo(tasks_by_repo)

    for repo_key, tasks in tasks_by_repo.items():
        name = _repo_name(repo_key)
        for t in tasks:
            ticket = t.get("ticket")
            if not ticket:
                t.setdefault("blocked_by_repo", {})
                continue
            entry = overlay.get((name, ticket)) or overlay.get((str(repo_key), ticket))
            if entry is not None:
                t.update(entry)
            else:
                t.setdefault("blocked_by_repo", {})

    return tasks_by_repo
