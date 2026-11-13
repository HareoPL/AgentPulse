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
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from src import herdr_layout, herdr_ops, herdr_spaces, herdr_workers
from src.git_ops import resolve_base_repo
from src.io_utils import atomic_read_json, resolve_apcfg_path
from src.workspace_repos import workspace_monitored_repos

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
# Karty „Terminala Gita” (`git-NNNN`, `git·<repo>`) nigdy nie są agentami, nawet w katalogu worktree.
GIT_TAB_RE = re.compile(r"^git([·-].+)?$", re.IGNORECASE)
QA_LABEL_SUFFIX = "-QA"


@dataclass(frozen=True)
class LimitDecision:
    """Jedna decyzja startu agenta (AGP-072): czy wolno startować, poziom blokady (produkt/repozytorium) i liczby."""

    allowed: bool
    reason: str | None = None
    level: str | None = None
    message: str = ""
    product_name: str | None = None
    repo_name: str | None = None
    product_limit: int | None = None
    product_used: int = 0
    product_starting: list[str] = field(default_factory=list)
    product_cards: list[str] = field(default_factory=list)
    repo_limit: int | None = None
    repo_used: int = 0
    repo_starting: list[str] = field(default_factory=list)
    repo_cards: list[str] = field(default_factory=list)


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


def _slot_key(label: str) -> str:
    """Klucz slotu: karty `<TICKET>` i `<TICKET>-qa` zajmują jeden slot limitu (AGP-092)."""
    name = label.strip().lower()
    suffix = QA_LABEL_SUFFIX.lower()
    return name[: -len(suffix)] if name.endswith(suffix) else name


def worker_repo(worker: dict[str, Any], workspace: Path | str) -> Path | None:
    """Repozytorium bazowe karty workera albo None (przestrzeń produktu: AGP-072; repozytorium: AGP-061)."""
    label, space = str(worker.get("label") or ""), str(worker.get("space") or "")
    space_prod = herdr_spaces.product_for_label(space, workspace_root=workspace)
    worktree = herdr_layout.strip_deleted_suffix(str(worker.get("worktree") or ""))
    if space_prod is not None:
        if worktree:
            return resolve_base_repo(Path(worktree))
        ticket = _fence_ticket(worker)
        repos = [r.get("path") or find_repo(str(r.get("name", "")), workspace) for r in getattr(space_prod, "repos", [])]
        matches = [Path(p).resolve() for p in repos if p and ticket and (Path(p) / "docs" / "tasks" / f"{ticket}.md").is_file()]
        return matches[0] if len(matches) == 1 else None

    space_repo = herdr_spaces.repo_for_label(space, workspace)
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
    matches = [d.resolve() for d in workspace_monitored_repos(workspace) if ticket and (d / "docs" / "tasks" / f"{ticket}.md").is_file()]
    if len(matches) == 1:
        return matches[0]
    logger.warning(
        "Karta %s: płot %s.md znaleziony w %d repozytoriach — karta liczona do każdego repozytorium.", label, ticket, len(matches)
    )
    return None


def repo_workers(workers: list[dict[str, Any]], repo: Path | str, exclude_ticket: str | None = None) -> list[str]:
    """Etykiety kart workerów przypisanych do repozytorium bazowego `repo` (albo nieprzypisanych)."""
    base = resolve_base_repo(repo)
    excl = _slot_key(exclude_ticket or "")
    labels: list[str] = []
    seen: set[str] = set()
    for w in workers:
        label = str(w.get("label") or "").strip()
        if not label or GIT_TAB_RE.match(label) or (excl and _slot_key(label) == excl):
            continue
        owner = worker_repo(w, base.parent)
        if (owner is None or owner == base) and _slot_key(label) not in seen:
            seen.add(_slot_key(label))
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


def agent_limit_message(
    name: str,
    labels: list[str],
    limit: int,
    starting: list[str] | None = None,
    level: str = "repozytorium",
) -> str:
    """Treść 409 `agent_limit` (kontrakt `pulse-api`: zmienia się tylko `message`); `level`: produkt albo repozytorium."""
    pending = list(starting or [])
    usage = f"{len(labels) + len(pending)}/{limit}"
    if pending:
        usage += f", w tym {len(pending)} uruchamiane: {', '.join(pending)}"
    if level == "produkt":
        return (
            f"Osiągnięto limit równoległych agentów ({usage}) dla produktu {name}: {', '.join([*labels, *pending])} — "
            "(poziom: produkt) zamknij kartę agenta w Herdr albo zwiększ WIP produktu w ustawieniach Demona."
        )
    return (
        f"Osiągnięto limit równoległych agentów ({usage}) dla {name}: {', '.join([*labels, *pending])} — "
        "(poziom: repozytorium) zamknij kartę agenta tego repozytorium w Herdr albo zwiększ „Max agentów” (tryb worktree) w ustawieniach Demona."
    )


# AGP-079: rezerwacja starsza niż tyle sekund przestaje się liczyć (start zawieszony albo wątek zginął bez `finally`).
RESERVATION_TTL_S = 120.0


@dataclass(frozen=True)
class SlotReservation:
    """Miejsce zajęte w limicie repozytorium bazowego na czas startu jednego zadania."""

    repo_key: str
    ticket: str
    started_at: float


@dataclass(frozen=True)
class SlotCheck:
    """Wynik próby rezerwacji: `reservation` None ⇒ brak miejsca (`cards` + `starting` ≥ `limit`)."""

    reservation: SlotReservation | None
    limit: int
    cards: list[str] = field(default_factory=list)
    starting: list[str] = field(default_factory=list)
    decision: LimitDecision | None = None


def list_product_workers(
    product: Any,
    workers: list[dict[str, Any]],
    exclude_ticket: str | None = None,
    workspace: Path | str | None = None,
) -> list[str]:
    """Etykiety kart workerów przypisanych do produktu `product`."""
    excl = _slot_key(exclude_ticket or "")
    ws = Path(workspace).resolve() if workspace else herdr_ops.get_workspace_root()
    prod_id = getattr(product, "id", str(product))
    prod_repo_names = {r["name"] for r in getattr(product, "repos", []) if isinstance(r, dict) and "name" in r}
    labels: list[str] = []
    seen: set[str] = set()
    for w in workers:
        label = str(w.get("label") or "").strip()
        if not label or GIT_TAB_RE.match(label) or (excl and _slot_key(label) == excl) or _slot_key(label) in seen:
            continue
        space = str(w.get("space") or "")
        owner = worker_repo(w, ws) if space != prod_id else None
        if space == prod_id or (owner is not None and owner.name in prod_repo_names):
            seen.add(_slot_key(label))
            labels.append(label)
    return labels


def list_product_starting(
    product: Any,
    slots: LaunchSlots | None = None,
    exclude_ticket: str | None = None,
) -> list[str]:
    """Tickety startów w toku dla wszystkich repozytoriów produktu."""
    slots = slots if slots is not None else LAUNCH_SLOTS
    excl = (exclude_ticket or "").strip().upper()
    prod_repos = getattr(product, "repos", [])
    prod_repo_names = {r["name"].lower() for r in prod_repos if isinstance(r, dict) and "name" in r}
    with slots._guard:
        slots._drop_expired(slots._clock())
        starting: set[str] = set()
        for (repo_key, tkt), res in slots._active.items():
            if tkt == excl:
                continue
            key_name = Path(repo_key).name.lower()
            if key_name in prod_repo_names:
                starting.add(res.ticket)
        return sorted(starting)


def can_start(
    repo: Path | str,
    ticket: str | None = None,
    exclude_ticket: str | None = None,
    client: SnapshotClient | None = None,
    control: dict[str, Any] | None = None,
    slots: LaunchSlots | None = None,
    workspace: Path | str | None = None,
    second_brain_dir: Path | str | None = None,
    workers: list[dict[str, Any]] | None = None,
    max_agents: int | None = None,
) -> LimitDecision:
    """Jedna decyzja startu agenta (AGP-072): produkt i repo włączone, karty produktu < WIP, karty repo < limit."""
    from src.product_registry import product_for_repo

    base = resolve_base_repo(repo)
    ctrl = control if control is not None else load_control()
    ws = Path(workspace).resolve() if workspace else herdr_ops.get_workspace_root()
    excl = (exclude_ticket or ticket or "").strip().lower()
    slots = slots if slots is not None else LAUNCH_SLOTS

    prod = product_for_repo(base, second_brain_dir=second_brain_dir, workspace=ws)
    product_id = prod.id if prod else None

    prod_configs = ctrl.get("products", {}) if isinstance(ctrl, dict) else {}
    prod_cfg = prod_configs.get(product_id) if (product_id and isinstance(prod_configs, dict)) else None
    prod_enabled = bool(prod_cfg.get("enabled", True)) if prod_cfg is not None else True
    prod_wip = max(1, int(prod_cfg["max_concurrent_agents"])) if (prod_cfg is not None and prod_cfg.get("max_concurrent_agents") is not None) else None

    repo_cfg = effective_repo_config(ctrl, base.name)
    repo_enabled = bool(repo_cfg.get("enabled", True))
    repos_dict = ctrl.get("repositories", {}) if isinstance(ctrl, dict) else {}
    repo_entry = repos_dict.get(base.name) if isinstance(repos_dict, dict) else None

    if max_agents is not None:
        repo_limit: int | None = max_agents
    elif prod is not None:
        if repo_entry is not None and repo_entry.get("max_concurrent_agents") is not None:
            repo_limit = max(1, int(repo_entry["max_concurrent_agents"]))
        elif execution_mode_from_config(repo_cfg) == SEQUENTIAL_MODE:
            repo_limit = 1
        else:
            repo_limit = None
    else:
        repo_limit = agent_limit_from_config(repo_cfg)

    if not prod_enabled:
        return LimitDecision(False, "agent_limit", "produkt", f"Produkt {product_id} jest wyłączony (poziom: produkt) w ustawieniach Demona.", product_id, base.name, prod_wip, repo_limit=repo_limit)
    if not repo_enabled:
        return LimitDecision(False, "agent_limit", "repozytorium", f"Repozytorium {base.name} jest wyłączone (poziom: repozytorium) w ustawieniach Demona.", product_id, base.name, prod_wip, repo_limit=repo_limit)

    if workers is None:
        workers = snapshot_workers(client) if herdr_ops.is_herdr_available() else []

    if prod is not None and prod_wip is not None:
        p_cards = list_product_workers(prod, workers, exclude_ticket=excl, workspace=ws)
        p_starting = [t for t in list_product_starting(prod, slots=slots, exclude_ticket=excl) if t.upper() not in {c.upper() for c in p_cards}]
        p_used = len(p_cards) + len(p_starting)
        if p_used >= prod_wip:
            msg = agent_limit_message(product_id, p_cards, prod_wip, p_starting, level="produkt")
            return LimitDecision(False, "agent_limit", "produkt", msg, product_id, base.name, prod_wip, p_used, p_starting, p_cards, repo_limit)

    if repo_limit is not None:
        r_cards = repo_workers(workers, base, exclude_ticket=excl)
        r_starting = [t for t in (slots.starting(base, exclude_ticket=excl) if slots else []) if t.upper() not in {c.upper() for c in r_cards}]
        r_used = len(r_cards) + len(r_starting)
        if r_used >= repo_limit:
            msg = agent_limit_message(base.name, r_cards, repo_limit, r_starting, level="repozytorium")
            return LimitDecision(False, "agent_limit", "repozytorium", msg, product_id, base.name, prod_wip, 0, [], [], repo_limit, r_used, r_starting, r_cards)

    return LimitDecision(True, product_name=product_id, repo_name=base.name, product_limit=prod_wip, repo_limit=repo_limit)


class LaunchSlots:
    """Rezerwacje miejsc w limicie „Max agentów” na czas startu (AGP-079), jedna instancja na proces.

    `zajęte = karty Herdr (bez tego zadania) + rezerwacje innych zadań tego repozytorium bazowego`. Zdjęcie kart
    jest robione pod blokadą, więc sprawdzenie i zajęcie miejsca są jedną operacją także wobec startu, który
    właśnie zwolnił rezerwację po powstaniu swojej karty.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl_s: float = RESERVATION_TTL_S) -> None:
        self._clock = clock
        self._ttl_s = ttl_s
        self._guard = threading.Lock()
        self._active: dict[tuple[str, str], SlotReservation] = {}

    @staticmethod
    def repo_key(repo: Path | str) -> str:
        return str(resolve_base_repo(repo)).lower()

    def _drop_expired(self, now: float) -> None:
        for key, res in list(self._active.items()):
            age = now - res.started_at
            if age > self._ttl_s:
                logger.warning("Rezerwacja miejsca startu %s wygasła po %.0f s (limit %.0f s) — przestaje się liczyć.", res.ticket, age, self._ttl_s)
                del self._active[key]

    def starting(self, repo: Path | str, exclude_ticket: str | None = None) -> list[str]:
        """Tickety startów w toku repozytorium bazowego `repo` (bez wygasłych i bez `exclude_ticket`)."""
        key = self.repo_key(repo)
        excl = (exclude_ticket or "").strip().upper()
        with self._guard:
            self._drop_expired(self._clock())
            return sorted(r.ticket for (k, t), r in self._active.items() if k == key and t != excl)

    def try_reserve(
        self,
        repo: Path | str,
        ticket: str,
        limit: int | None = None,
        list_cards: Callable[[], list[str]] | None = None,
    ) -> SlotCheck:
        """Atomowo: zdjęcie kart, policzenie rezerwacji innych zadań i zajęcie miejsca, gdy jest wolne."""
        key = self.repo_key(repo)
        tkt = ticket.strip().upper()
        with self._guard:
            now = self._clock()
            self._drop_expired(now)
            if limit is not None and list_cards is not None:
                cards = list(list_cards())
                starting = sorted(r.ticket for (k, t), r in self._active.items() if k == key and t != tkt)
                if len(cards) + len(starting) >= limit:
                    return SlotCheck(None, limit, cards, starting)
                reservation = SlotReservation(key, tkt, now)
                self._active[(key, tkt)] = reservation
                return SlotCheck(reservation, limit, cards, starting)
            decision = can_start(repo, ticket=ticket, slots=self)
            if not decision.allowed:
                lim = decision.repo_limit or decision.product_limit or 1
                cards = decision.repo_cards if decision.level == "repozytorium" else decision.product_cards
                starting = decision.repo_starting if decision.level == "repozytorium" else decision.product_starting
                return SlotCheck(None, lim, cards, starting, decision=decision)
            reservation = SlotReservation(key, tkt, now)
            self._active[(key, tkt)] = reservation
            return SlotCheck(reservation, decision.repo_limit or 1, decision.repo_cards, decision.repo_starting, decision=decision)

    def release(self, reservation: SlotReservation) -> None:
        """Zwalnia rezerwację (sukces, 409, 503, wyjątek); wygasła albo zastąpiona — bez skutku."""
        with self._guard:
            if self._active.get((reservation.repo_key, reservation.ticket)) is reservation:
                del self._active[(reservation.repo_key, reservation.ticket)]


LAUNCH_SLOTS = LaunchSlots()


def slot_workers_snapshot() -> list[dict[str, Any]] | None:
    """Jedno zdjęcie kart Herdr na żądanie `/api/pulse` (AGP-079); Herdr niedostępny albo błąd ⇒ None."""
    if not herdr_ops.is_herdr_available():
        return None
    try:
        return snapshot_workers()
    except Exception as exc:  # noqa: BLE001  Herdr poza procesem: każdy błąd zdjęcia ⇒ GUI niczego nie wyłącza
        logger.warning("Nie udało się pobrać kart Herdr dla agent_slots: %s", exc)
        return None


def agent_slots(
    repo: Path | str, control: dict[str, Any], workers: list[dict[str, Any]] | None, slots: LaunchSlots | None = None
) -> dict[str, int] | None:
    """Pole `repositories[].agent_slots` (AGP-079): `limit`, `used` (karty), `starting` (rezerwacje bez własnej karty)."""
    if workers is None:
        return None
    slots = slots if slots is not None else LAUNCH_SLOTS
    base = resolve_base_repo(repo)
    labels = repo_workers(workers, base)
    with_card = {label.upper() for label in labels}
    starting = [t for t in slots.starting(base) if t not in with_card]
    limit = agent_limit_from_config(effective_repo_config(control, base.name))
    return {"limit": limit, "used": len(labels), "starting": len(starting)}
