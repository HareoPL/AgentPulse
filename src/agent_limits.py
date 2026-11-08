"""Limit „Max agentów” per repozytorium z jednego źródła konfiguracji (AGP-059).

Jedno źródło prawdy dla trzech miejsc porównania limitu z licznikiem kart workerów Herdr
(launcher, `_herdr_open_worker_locked`, `sync_active_worktrees_to_herdr`):

- limit: wyłącznie `<przestrzeń robocza>/.apcfg/daemon_control.json` (ten sam plik, który zapisuje GUI
  przez `POST /api/daemon/control` i czyta demon), reguła `TaskDaemon._get_repo_config`
  (repozytorium → `default` → `DEFAULT_REPO_CONFIG`); `sequential` ⇒ 1;
- licznik: karty workerów (kryterium `is_worker_tab`, AGP-039) przypisane do repozytorium bazowego —
  najpierw po przestrzeni Herdr karty (AGP-061), potem po ścieżce worktree i po płocie; karta, której
  repozytorium nie da się ustalić, liczy się zachowawczo do każdego repozytorium.

Globalny licznik `count_active_herdr_workers` (zmiana AI, AGP-035) żyje w `herdr_workers`. Moduł nie uruchamia
procesów; Herdr i przestrzeń robocza pochodzą wprost z modułów docelowych (`herdr_ops`, `herdr_layout`,
`herdr_workers` — te importują `agent_limits` dopiero w funkcjach, więc cyklu nie ma), nie z fasady `terminal_bridge`.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Protocol

from src import herdr_layout, herdr_ops, herdr_spaces, herdr_workers
from src.git_ops import resolve_base_repo
from src.io_utils import atomic_read_json, resolve_apcfg_path

logger = logging.getLogger("agentpulse.agent_limits")

CONTROL_FILENAME = "daemon_control.json"
SEQUENTIAL_MODE = "sequential"
WORKTREE_MODE = "worktree"
# Kopia `src.daemon.DEFAULT_REPO_CONFIG`: import demona tworzyłby cykl `daemon` → `launcher` → `agent_limits`.
# Zgodność obu reguł pilnuje test parzystości (j) w `tests/test_agent_limits.py`.
DEFAULT_REPO_CONFIG: dict[str, Any] = {
    "enabled": True,
    "execution_mode": SEQUENTIAL_MODE,
    "max_concurrent_agents": 1,
}
# Karty „Terminala Gita” (`git-NNNN`, `herdr_open_git_terminal`) nigdy nie są agentami, nawet w katalogu worktree.
GIT_TAB_RE = re.compile(r"^git-\d+$", re.IGNORECASE)
QA_LABEL_SUFFIX = "-QA"


class SnapshotClient(Protocol):
    """Port klienta Herdr potrzebny do policzenia kart (podzbiór `src.herdr_client.HerdrClient`)."""

    def get_snapshot(self) -> dict[str, Any] | None: ...


def effective_repo_config(ctrl: dict[str, Any], repo_name: str) -> dict[str, Any]:
    """Efektywna konfiguracja repozytorium — ta sama reguła co `TaskDaemon._get_repo_config`."""
    repos = ctrl.get("repositories", {}) if isinstance(ctrl, dict) else {}
    cfg = dict(DEFAULT_REPO_CONFIG)
    if isinstance(repos, dict):
        entry = repos.get(repo_name) if repo_name in repos else repos.get("default")
        if isinstance(entry, dict):
            cfg.update(entry)
    return cfg


def execution_mode_from_config(cfg: dict[str, Any]) -> str:
    """Tryb repozytorium dla limitu i blokady kolizji (AGP-074): `sequential` albo `worktree` (każda inna wartość)."""
    return SEQUENTIAL_MODE if str(cfg.get("execution_mode", SEQUENTIAL_MODE)).lower() == SEQUENTIAL_MODE else WORKTREE_MODE


def agent_limit_from_config(cfg: dict[str, Any]) -> int:
    """Limit równoległych agentów z konfiguracji repozytorium: `sequential` ⇒ 1, inaczej `max(1, max_concurrent_agents)`."""
    if execution_mode_from_config(cfg) == SEQUENTIAL_MODE:
        return 1
    try:
        return max(1, int(cfg.get("max_concurrent_agents", 1)))
    except (TypeError, ValueError):
        logger.warning("Niepoprawne max_concurrent_agents=%r w %s — przyjęto 1.", cfg.get("max_concurrent_agents"), CONTROL_FILENAME)
        return 1


def control_file_path() -> Path:
    """Plik sterujący demona, który zapisuje GUI: `<przestrzeń robocza>/.apcfg/daemon_control.json`."""
    return resolve_apcfg_path(herdr_ops.get_workspace_root(), CONTROL_FILENAME)


def load_control() -> dict[str, Any]:
    """Zawartość pliku sterującego (lista `repositories` normalizowana do słownika jak w `load_daemon_control`)."""
    data = atomic_read_json(control_file_path(), default={})
    if not isinstance(data, dict):
        return {}
    repos = data.get("repositories")
    if isinstance(repos, list):
        data = {**data, "repositories": {r["name"]: r for r in repos if isinstance(r, dict) and "name" in r}}
    return data


def get_repo_agent_limit(repo: Path | str) -> int:
    """Limit „Max agentów” repozytorium bazowego (`repo` może być katalogiem worktree)."""
    base = resolve_base_repo(repo)
    return agent_limit_from_config(effective_repo_config(load_control(), base.name))


def get_repo_execution_mode(repo: Path | str) -> str:
    """Tryb repozytorium bazowego z tego samego źródła co limit (`effective_repo_config`, AGP-074)."""
    base = resolve_base_repo(repo)
    return execution_mode_from_config(effective_repo_config(load_control(), base.name))


def _fence_ticket(worker: dict[str, Any]) -> str:
    ticket = str(worker.get("ticket") or worker.get("label") or "").strip().upper()
    return ticket[: -len(QA_LABEL_SUFFIX)] if ticket.endswith(QA_LABEL_SUFFIX) else ticket


def _monitored_repos(workspace: Path) -> list[Path]:
    if not workspace.is_dir():
        return []
    return [d for d in sorted(workspace.iterdir()) if d.is_dir() and not d.name.startswith(".") and (d / ".git").exists()]


def worker_repo(worker: dict[str, Any], workspace: Path | str) -> Path | None:
    """Repozytorium bazowe karty workera albo None, gdy nie da się go jednoznacznie ustalić.

    Przestrzeń Herdr karty (`space`, AGP-061) nazwana jak repozytorium monitorowane ⇒ to repozytorium; kafel
    w `.worktrees/` innego repozytorium wygrywa (karta z płaskiej sesji sprzed przestrzeni, z `WARNING`).
    Karta z kaflem w `.worktrees/` ⇒ `resolve_base_repo` (działa też dla usuniętego katalogu „ (deleted)”).
    Karta bez kafla ⇒ jedyne repozytorium monitorowane w `workspace` z płotem `docs/tasks/<TICKET>.md`.
    """
    label = str(worker.get("label") or "")
    space_repo = herdr_spaces.repo_for_label(str(worker.get("space") or ""), workspace)
    worktree = herdr_layout.strip_deleted_suffix(str(worker.get("worktree") or ""))
    if worktree:
        path = Path(worktree)
        base = resolve_base_repo(path)
        if base != path.resolve():
            if space_repo is not None and space_repo != base:
                logger.warning("Karta %s: przestrzeń %s, a worktree %s — liczona do %s.", label, space_repo.name, worktree, base.name)
            return base
        if space_repo is not None:
            return space_repo
        logger.warning("Karta %s: nie ustalono repozytorium bazowego worktree %s — liczona do każdego repozytorium.", label, worktree)
        return None
    if space_repo is not None:
        return space_repo
    ticket = _fence_ticket(worker)
    matches = [d for d in _monitored_repos(Path(workspace)) if ticket and (d / "docs" / "tasks" / f"{ticket}.md").is_file()]
    if len(matches) == 1:
        return matches[0].resolve()
    logger.warning(
        "Karta %s: płot %s.md znaleziony w %d repozytoriach — karta liczona do każdego repozytorium.", label, ticket, len(matches)
    )
    return None


def repo_workers(workers: list[dict[str, Any]], repo: Path | str, exclude_ticket: str | None = None) -> list[str]:
    """Etykiety kart workerów przypisanych do repozytorium bazowego `repo` (albo nieprzypisanych)."""
    base = resolve_base_repo(repo)
    excl = (exclude_ticket or "").strip().lower()
    labels: list[str] = []
    for w in workers:
        label = str(w.get("label") or "").strip()
        if not label or GIT_TAB_RE.match(label) or (excl and label.lower() == excl):
            continue
        owner = worker_repo(w, base.parent)
        if owner is None or owner == base:
            labels.append(label)
    return labels


def snapshot_workers(client: SnapshotClient | None = None) -> list[dict[str, Any]]:
    """Karty workerów Herdr (`worker_tabs_from_snapshot`); bez gniazda — terminale z `herdr_list_terminals`."""
    client = client if client is not None else herdr_workers._live_herdr_client()
    snap = client.get_snapshot() if client is not None else None
    if snap and isinstance(snap.get("tabs"), list):
        herdr_layout.repair_herdr_tab_labels(client)
        return herdr_layout.worker_tabs_from_snapshot(client.get_snapshot() or snap)
    workers: list[dict[str, Any]] = []
    for t in herdr_layout.herdr_list_terminals():
        label = str(t.get("name") or t.get("id") or "").strip()
        pane = {"cwd": str(t.get("cwd") or "")}
        if herdr_layout.is_worker_tab(label, [pane]):
            dirs = herdr_layout._pane_worktree_dirs(pane)
            workers.append({"label": label, "ticket": label.upper(), "worktree": dirs[0] if dirs else ""})
    return workers


def list_repo_workers(repo: Path | str, exclude_ticket: str | None = None, client: SnapshotClient | None = None) -> list[str]:
    """Etykiety otwartych kart workerów repozytorium `repo`; `SYSTEM_TABS` i `git-NNNN` nigdy."""
    return repo_workers(snapshot_workers(client), repo, exclude_ticket)


def agent_limit_message(repo_name: str, labels: list[str], limit: int) -> str:
    """Treść 409 `agent_limit` (kontrakt `pulse-api`: zmienia się tylko `message`)."""
    return (
        f"Osiągnięto limit równoległych agentów ({len(labels)}/{limit}) dla {repo_name}: {', '.join(labels)} — "
        "zamknij kartę agenta tego repozytorium w Herdr albo zwiększ „Max agentów” (tryb worktree) w ustawieniach Demona."
    )
