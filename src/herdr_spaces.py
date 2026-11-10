"""Przestrzenie robocze Herdr (Spaces / Workspaces): jedna na monitorowane repozytorium i `Supervisor` (AGP-061).

Jedno źródło mapowania karta ↔ przestrzeń ↔ repozytorium. Kształt API zmierzony na Herdr 0.9.5 (protocol 22,
2026-11-07, izolowany `herdr server`):

- `tab.create` przyjmuje `workspace_id`; nieznany identyfikator ⇒ błąd `workspace_not_found`;
- `workspace.create` tworzy przestrzeń razem z kartą główną (etykieta „1”) i zwraca `workspace` / `tab` /
  `root_pane`; tej samej etykiety nie deduplikuje (dwa wywołania ⇒ dwie przestrzenie „Supervisor”);
- `workspace.rename` (`workspace_id`, `label`) istnieje;
- `session.snapshot` podaje `tabs[].workspace_id`, `panes[].workspace_id` i `workspaces[].label`;
- `pane.move` z `destination: {"type": "new_workspace", "label", "tab_label"}` tworzy przestrzeń z przeniesionym
  kaflem (kafel dostaje nowy `pane_id`), a zamknięcie ostatniej karty zamyka przestrzeń;
- świeży `herdr server` nie ma przestrzeni; pierwsze podłączenie TUI tworzy domyślną „~” z jedną kartą „1”
  (cwd klienta), która zostaje po odłączeniu — taką pustą przestrzeń przejmuje `Supervisor`.

Sprawdzenie i utworzenie przestrzeni to jedna sekcja krytyczna (`_SPACE_LOCK`): Herdr nie deduplikuje etykiet,
więc dwa równoległe starty (demon + GUI) bez blokady tworzyłyby dwie przestrzenie o tej samej nazwie.

Moduł nie importuje klienta Herdr — dostaje go przez port `SpaceClient`; błąd przestrzeni nigdy nie przerywa
startu karty (degradacja do przestrzeni z fokusem z `WARNING`).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Protocol

from src.git_ops import resolve_base_repo
from src.workspace_repos import find_repo

logger = logging.getLogger("agentpulse.herdr_spaces")

SUPERVISOR_SPACE = "Supervisor"
SUPERVISOR_TAB = "supervisor"
# AGP-039: karty systemowe nigdy nie są workerami (reeksport w `herdr_layout`, jedno źródło).
SYSTEM_TABS: frozenset[str] = frozenset({SUPERVISOR_TAB, "planner"})
ROOT_TAB_LABELS: frozenset[str] = frozenset({"1", ""})  # etykieta karty głównej nowej przestrzeni (pomiar 0.9.5)
_SPACE_LOCK = threading.Lock()


class SpaceClient(Protocol):
    """Port klienta Herdr potrzebny przestrzeniom (podzbiór `src.herdr_client.HerdrClient`)."""

    def get_snapshot(self) -> dict[str, Any] | None: ...

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any] | None: ...


def space_label_for_repo(
    repo: Path | str,
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
) -> str:
    """Etykieta przestrzeni: nazwa produktu (rejestr AGP-068), gdy repo należy do produktu, inaczej nazwa katalogu."""
    from src.product_registry import product_for_repo

    base = resolve_base_repo(repo)
    prod = product_for_repo(base, second_brain_dir=second_brain_dir, workspace=workspace)
    if prod is not None:
        return prod.id
    return base.name


def _dicts(snap: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    items = (snap or {}).get(key)
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def space_ids(snap: dict[str, Any] | None) -> set[str]:
    """Identyfikatory przestrzeni z kartami w snapshocie (karty bez `workspace_id` — snapshot sprzed przestrzeni)."""
    return {str(t["workspace_id"]) for t in _dicts(snap, "tabs") if t.get("workspace_id")}


def is_multi_space(snap: dict[str, Any] | None) -> bool:
    """True, gdy karty sesji leżą w więcej niż jednej przestrzeni."""
    return len(space_ids(snap)) > 1


def find_space(snap: dict[str, Any] | None, label: str) -> str | None:
    """`workspace_id` pierwszej przestrzeni o etykiecie `label` albo None."""
    for w in _dicts(snap, "workspaces"):
        if str(w.get("label") or "") == label and w.get("workspace_id"):
            return str(w["workspace_id"])
    return None


def space_label(snap: dict[str, Any] | None, workspace_id: str | None) -> str | None:
    """Etykieta przestrzeni `workspace_id` albo None."""
    for w in _dicts(snap, "workspaces"):
        if workspace_id and str(w.get("workspace_id") or "") == workspace_id:
            return str(w.get("label") or "")
    return None


def space_of_tab(snap: dict[str, Any] | None, tab_id: str) -> str | None:
    """`workspace_id` karty `tab_id` albo None (snapshot bez przestrzeni)."""
    for t in _dicts(snap, "tabs"):
        if str(t.get("tab_id") or "") == tab_id:
            return str(t.get("workspace_id") or "") or None
    return None


def panes_in_space(snap: dict[str, Any] | None, workspace_id: str | None) -> list[dict[str, Any]]:
    """Kafle przestrzeni `workspace_id`; snapshot bez przestrzeni ⇒ wszystkie kafle (zgodność wstecz)."""
    panes = _dicts(snap, "panes")
    if not workspace_id or not space_ids(snap):
        return panes
    tab_space = {str(t.get("tab_id")): str(t.get("workspace_id") or "") for t in _dicts(snap, "tabs")}
    return [p for p in panes if str(p.get("workspace_id") or tab_space.get(str(p.get("tab_id")), "")) == workspace_id]


def product_for_label(
    label: str | None,
    workspace_root: Path | str | None = None,
    second_brain_dir: Path | str | None = None,
) -> Any | None:
    """Zwraca Product o etykiecie przestrzeni produktu albo None."""
    if not label or label == SUPERVISOR_SPACE or "/" in label or "\\" in label or label.startswith("."):
        return None
    from src.product_registry import product_for_label as _pfl

    return _pfl(label, second_brain_dir=second_brain_dir, workspace=workspace_root)


def space_cwd_for_label(label: str, fallback_cwd: Path | str, workspace_root: Path | str | None = None) -> Path:
    """Katalog startowy przestrzeni: dla produktu <ws>/<root> (nested) lub <ws> (flat), inaczej fallback_cwd."""
    prod = product_for_label(label, workspace_root=workspace_root)
    if prod is not None:
        from src.herdr_ops import get_workspace_root

        ws = Path(workspace_root).resolve() if workspace_root else get_workspace_root()
        if getattr(prod, "layout", "flat") == "nested" and getattr(prod, "root", None):
            return (ws / prod.root).resolve()
        return ws
    return Path(fallback_cwd).resolve()


def repo_for_label(label: str | None, workspace_root: Path | str) -> Path | None:
    """Repozytorium monitorowane o nazwie przestrzeni `label` albo None (`Supervisor`, „~”, brak repozytorium, przestrzeń produktu).

    AGP-066: także repozytorium zagnieżdżone `<workspace>/<produkt>/<label>` (`workspace_repos.find_repo`).
    AGP-072: przestrzeń produktu zwraca None (dla przestrzeni produktu użyj `product_for_label`).
    """
    if not label or label == SUPERVISOR_SPACE or "/" in label or "\\" in label or label.startswith("."):
        return None
    if product_for_label(label, workspace_root=workspace_root) is not None:
        return None
    return find_repo(label, workspace_root)


def repo_for_space(snap: dict[str, Any] | None, workspace_id: str | None, workspace_root: Path | str) -> Path | None:
    """Repozytorium bazowe przestrzeni `workspace_id` (po etykiecie) albo None."""
    return repo_for_label(space_label(snap, workspace_id), workspace_root)


def _result(res: dict[str, Any] | None) -> dict[str, Any] | None:
    result = (res or {}).get("result")
    return result if isinstance(result, dict) and "error" not in (res or {}) else None


def _create_space(client: SpaceClient, label: str, cwd: Path | str, focus: bool = False) -> dict[str, Any] | None:
    """`workspace.create`; zwraca wynik z `workspace.workspace_id` albo None (z `WARNING`)."""
    res = client.send_socket_request("workspace.create", {"cwd": str(cwd), "label": label, "focus": focus})
    result = _result(res)
    if result and isinstance(result.get("workspace"), dict) and result["workspace"].get("workspace_id"):
        return result
    logger.warning("Herdr nie utworzył przestrzeni %s (%s) — karta w przestrzeni z fokusem.", label, (res or {}).get("error") or "brak odpowiedzi")
    return None


def _adopt_root_tab(client: SpaceClient, created: dict[str, Any], tab_label: str) -> dict[str, Any]:
    """Karta główna nowej przestrzeni (etykieta „1”) przejmuje etykietę `tab_label` — bez pustej karty obok."""
    tab = dict(created.get("tab") or {})
    if tab.get("tab_id"):
        client.send_socket_request("tab.rename", {"tab_id": tab["tab_id"], "label": tab_label})
        tab["label"] = tab_label
    return {"tab": tab, "root_pane": created.get("root_pane") or {}, "workspace": created.get("workspace") or {}}


def ensure_space(client: SpaceClient, label: str, cwd: Path | str) -> str | None:
    """`workspace_id` istniejącej przestrzeni `label` albo nowo utworzonej; bez duplikatów; błąd ⇒ None."""
    with _SPACE_LOCK:
        existing = find_space(client.get_snapshot(), label)
        if existing:
            return existing
        scwd = space_cwd_for_label(label, cwd)
        created = _create_space(client, label, scwd)
        return str(created["workspace"]["workspace_id"]) if created else None


def open_tab_in_space(client: SpaceClient, tab_label: str, cwd: Path | str, space: str, focus: bool) -> dict[str, Any] | None:
    """Karta `tab_label` w przestrzeni `space` (wynik w kształcie `tab_created`: `tab`, `root_pane`) albo None.

    Nowa przestrzeń ⇒ jej karta główna przejmuje etykietę. Błąd przestrzeni ⇒ `WARNING` i `tab.create` bez
    `workspace_id` (przestrzeń z fokusem, zachowanie sprzed AGP-061). Sesja z kartami bez `workspace_id`
    (Herdr sprzed przestrzeni) ⇒ `tab.create` bez przestrzeni i bez `workspace.create`.
    """
    with _SPACE_LOCK:
        snap = client.get_snapshot()
        result = _open_in_space(client, snap, tab_label, cwd, space, focus) if not _dicts(snap, "tabs") or space_ids(snap) else None
    if result is not None:
        return result
    return _result(client.send_socket_request("tab.create", {"label": tab_label, "cwd": str(cwd), "focus": focus}))


def _open_in_space(client: SpaceClient, snap: dict[str, Any] | None, tab_label: str, cwd: Path | str, space: str, focus: bool) -> dict[str, Any] | None:
    """Karta w przestrzeni `space` (istniejącej albo nowej); wołana wyłącznie pod `_SPACE_LOCK`."""
    ws_id = find_space(snap, space)
    if ws_id is None:
        scwd = space_cwd_for_label(space, cwd)
        created = _create_space(client, space, scwd, focus)
        return _adopt_root_tab(client, created, tab_label) if created else None
    res = client.send_socket_request("tab.create", {"label": tab_label, "cwd": str(cwd), "focus": focus, "workspace_id": ws_id})
    result = _result(res)
    if result is None:
        logger.warning("Herdr nie utworzył karty %s w przestrzeni %s (%s) — karta w przestrzeni z fokusem.", tab_label, space, (res or {}).get("error") or "brak odpowiedzi")
    return result


def root_pane_id(result: dict[str, Any] | None) -> str:
    """`pane_id` kafla głównego z wyniku `tab_created` / `open_tab_in_space` (także starszy kształt `pane_id`)."""
    result = result or {}
    return str((result.get("root_pane") or {}).get("pane_id") or result.get("pane_id") or "")


def supervisor_pane_ids(snap: dict[str, Any] | None) -> set[str]:
    """Kafle karty `supervisor` w przestrzeni `Supervisor` — rozpoznanie po etykiecie, nie po pozycji (AGP-055).

    Karta bez `workspace_id` (snapshot Herdr sprzed przestrzeni) też jest chroniona: jedyna przestrzeń to ta Zarządcy.
    """
    tab_ids = {
        str(t["tab_id"]) for t in _dicts(snap, "tabs")
        if t.get("tab_id") and str(t.get("label") or "").strip() == SUPERVISOR_TAB
        and (not t.get("workspace_id") or space_label(snap, str(t["workspace_id"])) == SUPERVISOR_SPACE)
    }
    return {str(p.get("pane_id")) for p in _dicts(snap, "panes") if str(p.get("tab_id")) in tab_ids}


def _supervisor_tab(snap: dict[str, Any] | None) -> dict[str, Any] | None:
    return next((t for t in _dicts(snap, "tabs") if str(t.get("label") or "").strip() == SUPERVISOR_TAB), None)


def _migrate_supervisor(client: SpaceClient, snap: dict[str, Any], sup_tab: dict[str, Any]) -> str | None:
    """Karta Zarządcy w obcej przestrzeni: zmiana nazwy przestrzeni albo `pane.move` do nowej `Supervisor`."""
    ws_id = str(sup_tab.get("workspace_id") or "")
    others = [t for t in _dicts(snap, "tabs") if str(t.get("workspace_id")) == ws_id and str(t.get("label") or "").strip().lower() not in SYSTEM_TABS]
    if not others:
        res = client.send_socket_request("workspace.rename", {"workspace_id": ws_id, "label": SUPERVISOR_SPACE})
        if _result(res):
            logger.info("Przestrzeń %s z kartą Zarządcy przemianowana na %s.", ws_id, SUPERVISOR_SPACE)
            return ws_id
        logger.warning("Herdr nie przemianował przestrzeni %s (%s) — przenoszę kartę Zarządcy.", ws_id, (res or {}).get("error") or "brak odpowiedzi")
    sup_panes = [p for p in _dicts(snap, "panes") if str(p.get("tab_id")) == str(sup_tab.get("tab_id"))]
    if not sup_panes:
        return None
    dest = {"type": "new_workspace", "label": SUPERVISOR_SPACE, "tab_label": SUPERVISOR_TAB}
    res = client.send_socket_request("pane.move", {"pane_id": str(sup_panes[0]["pane_id"]), "destination": dest, "focus": False})
    created = ((_result(res) or {}).get("move_result") or {}).get("created_workspace") or {}
    if created.get("workspace_id"):
        logger.info("Karta Zarządcy przeniesiona z przestrzeni %s do nowej przestrzeni %s.", ws_id, SUPERVISOR_SPACE)
        return str(created["workspace_id"])
    logger.warning("Nie przeniesiono karty Zarządcy do przestrzeni %s (%s).", SUPERVISOR_SPACE, (res or {}).get("error") or "brak odpowiedzi")
    return None


def ensure_supervisor_space(client: SpaceClient, cwd: Path | str) -> str | None:
    """Przestrzeń `Supervisor` z kartą Zarządcy: istniejąca, zmigrowana z innej przestrzeni albo nowa.

    Pusta przestrzeń domyślna (jedna karta „1”, nazwa spoza repozytoriów `cwd`) ⇒ przemianowana na `Supervisor`;
    nowa przestrzeń ⇒ jej karta główna dostaje etykietę `supervisor` (start Zarządcy w `ensure_herdr_supervisor`).
    Snapshot bez przestrzeni (`tabs[].workspace_id`) ⇒ None bez zmian w sesji.
    """
    with _SPACE_LOCK:
        return _ensure_supervisor_space_locked(client, cwd)


def _empty_default_space(snap: dict[str, Any], workspace_root: Path | str) -> dict[str, Any] | None:
    """Karta „1” jedynej karty przestrzeni bez repozytorium (domyślna „~” z TUI) albo None."""
    for w in _dicts(snap, "workspaces"):
        ws_id = str(w.get("workspace_id") or "")
        tabs = [t for t in _dicts(snap, "tabs") if str(t.get("workspace_id")) == ws_id]
        panes = [p for p in _dicts(snap, "panes") if tabs and str(p.get("tab_id")) == str(tabs[0].get("tab_id"))]
        if len(tabs) == 1 and len(panes) == 1 and str(tabs[0].get("label") or "").strip() in ROOT_TAB_LABELS:
            if repo_for_label(str(w.get("label") or ""), workspace_root) is None:
                return tabs[0]
    return None


def _ensure_supervisor_space_locked(client: SpaceClient, cwd: Path | str) -> str | None:
    snap = client.get_snapshot() or {}
    existing = find_space(snap, SUPERVISOR_SPACE)
    if existing:
        return existing
    sup_tab = _supervisor_tab(snap)
    if sup_tab is not None:
        return _migrate_supervisor(client, snap, sup_tab) if sup_tab.get("workspace_id") else None
    default_tab = _empty_default_space(snap, cwd)
    if default_tab is not None:
        ws_id = str(default_tab["workspace_id"])
        if _result(client.send_socket_request("workspace.rename", {"workspace_id": ws_id, "label": SUPERVISOR_SPACE})):
            client.send_socket_request("tab.rename", {"tab_id": str(default_tab["tab_id"]), "label": SUPERVISOR_TAB})
            logger.info("Pusta przestrzeń domyślna %s przemianowana na %s.", ws_id, SUPERVISOR_SPACE)
            return ws_id
        logger.warning("Herdr nie przemianował pustej przestrzeni %s — tworzę nową %s.", ws_id, SUPERVISOR_SPACE)
    created = _create_space(client, SUPERVISOR_SPACE, cwd, focus=True)
    if not created:
        return None
    _adopt_root_tab(client, created, SUPERVISOR_TAB)
    return str(created["workspace"]["workspace_id"])
