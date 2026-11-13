"""Tożsamość i etykiety kart Herdr, układ siatki oraz lista terminali (AGP-039, AGP-040).

Czyste kryterium karty workera (`is_worker_tab`, `worker_tabs_from_snapshot`, `find_worker_tab`) żyje tu,
bo naprawa etykiet (`repair_herdr_tab_labels`) z niego korzysta, a moduły Zarządcy i workerów stoją wyżej.
"""
from __future__ import annotations

import json
import logging
import math
import re
import subprocess
from pathlib import Path
from typing import Any

from src import herdr_ops, herdr_spaces
from src.herdr_spaces import SYSTEM_TABS  # noqa: F401  reeksport: jedno źródło w `herdr_spaces` (AGP-061)

logger = logging.getLogger("agentpulse.terminal_bridge")  # nazwa sprzed AGP-040: te same logi


# AGP-039: worker = kafel w `.worktrees/` albo etykieta ticketu; karty `SYSTEM_TABS` nigdy.
WORKER_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d{3}(-qa)?$")
GIT_TAB_RE = re.compile(r"^git([·-].+)?$", re.IGNORECASE)
DELETED_SUFFIX = " (deleted)"
QA_LABEL_SUFFIX = "-qa"


def strip_deleted_suffix(path: str) -> str:
    """Obcina sufiks „ (deleted)”, który Linux dopisuje do `cwd` procesu po usunięciu katalogu."""
    text = str(path or "").replace("\\", "/").rstrip()
    while text.endswith(DELETED_SUFFIX.strip()):
        text = text[: -len(DELETED_SUFFIX.strip())].rstrip()
    return text.rstrip("/")


def _pane_worktree_dirs(pane: dict[str, Any]) -> list[str]:
    """Katalogi `.worktrees/<nazwa>` z `cwd` / `foreground_cwd` kafla (bez sufiksu „ (deleted)”)."""
    dirs: list[str] = []
    for key in ("cwd", "foreground_cwd"):
        raw = strip_deleted_suffix(str(pane.get(key) or ""))
        if "/.worktrees/" in raw:
            head, tail = raw.split("/.worktrees/", 1)
            dirs.append(f"{head}/.worktrees/{tail.split('/')[0]}")
    return dirs


def is_worker_tab(label: str, panes: list[dict[str, Any]]) -> bool:
    """Jedno kryterium workera (AGP-039): kafel w `.worktrees/` albo etykieta ticketu; nigdy `SYSTEM_TABS` ani Terminal Gita."""
    name = str(label or "").strip()
    if name.lower() in SYSTEM_TABS or bool(GIT_TAB_RE.match(name)):
        return False
    if any(_pane_worktree_dirs(p) for p in panes):
        return True
    return bool(WORKER_LABEL_RE.match(name))


def worker_tabs_from_snapshot(snap: dict[str, Any]) -> list[dict[str, Any]]:
    """Karty workerów ze snapshotu Herdr: `tab_id`, `label`, `ticket`, `worktree` (katalog lub ''),
    `workspace_id` i `space` (etykieta przestrzeni karty, AGP-061; '' w snapshocie bez przestrzeni)."""
    panes = [p for p in snap.get("panes", []) if isinstance(p, dict)]
    workers: list[dict[str, Any]] = []
    for tab in snap.get("tabs", []):
        if not isinstance(tab, dict):
            continue
        t_id = str(tab.get("tab_id") or "")
        label = str(tab.get("label") or "").strip()
        t_panes = [p for p in panes if str(p.get("tab_id")) == t_id]
        if not t_id or not is_worker_tab(label, t_panes):
            continue
        wt_dirs = [d for p in t_panes for d in _pane_worktree_dirs(p)]
        ticket = next((_extract_worktree_ticket(p) for p in t_panes if _extract_worktree_ticket(p)), "")
        ws_id = str(tab.get("workspace_id") or "")
        workers.append({
            "tab_id": t_id, "label": label, "ticket": ticket or label.upper(), "worktree": wt_dirs[0] if wt_dirs else "",
            "workspace_id": ws_id, "space": herdr_spaces.space_label(snap, ws_id) or "",
        })
    return workers


def is_qa_label(label: str) -> bool:
    """Karta recenzenta ma etykietę `<TICKET>-qa` (AGP-092); relaunch wykonawcy i recenzent nie dzielą karty."""
    return str(label or "").strip().lower().endswith(QA_LABEL_SUFFIX)


def find_worker_tab(snap: dict[str, Any] | None, ticket: str, worktree_path: Path | str | None = None) -> str | None:
    """`tab_id` karty zadania: najpierw kafel z `cwd` równym katalogowi worktree, potem etykieta ticketu."""
    if not snap:
        return None
    want_qa = is_qa_label(ticket)
    workers = [w for w in worker_tabs_from_snapshot(snap) if is_qa_label(str(w["label"])) == want_qa]
    if worktree_path:
        want = strip_deleted_suffix(str(worktree_path)).lower()
        for w in workers:
            if w["worktree"] and w["worktree"].lower() == want:
                return str(w["tab_id"])
    want_label = (ticket or "").strip().lower()
    for w in workers:
        if want_label and w["label"].lower() == want_label:
            return str(w["tab_id"])
    return None


_PANE_TAB_LABELS: dict[str, str] = {}


def _extract_worktree_ticket(pane_info: dict[str, Any]) -> str:
    """Wyciąga identyfikator zadania (np. AGP-029) ze ścieżki cwd/foreground_cwd kafelka w .worktrees/."""
    for key in ("foreground_cwd", "cwd"):
        raw = strip_deleted_suffix(str(pane_info.get(key) or ""))
        if "/.worktrees/" in raw:
            wt_part = raw.split("/.worktrees/", 1)[1].split("/")[0]
            m = re.search(r"([A-Z0-9]+-\d+)$", wt_part, re.IGNORECASE)
            return m.group(1).upper() if m else wt_part
    return ""


def _keep_qa_label(wt_ticket: str, *known_labels: str) -> str:
    """Etykieta `<TICKET>-qa` (z karty albo z pamięci kafla po `herdr_arrange_layout`) zostaje; inaczej ticket z worktree (AGP-092)."""
    qa_label = f"{wt_ticket}{QA_LABEL_SUFFIX}".lower()
    return next((lbl for lbl in known_labels if lbl.lower() == qa_label), wt_ticket)


def _infer_pane_label(pane_info: dict[str, Any], tabs_by_id: dict[str, dict[str, Any]], tab_pane_counts: dict[str, int]) -> str:
    """Wyznacza oryginalną etykietę karty dla kafelka (priorytet: ścieżka worktree -> pojedyncza karta -> pamięć)."""
    pid = str(pane_info.get("pane_id") or "")
    tid = str(pane_info.get("tab_id") or "")
    wt_ticket = _extract_worktree_ticket(pane_info)
    if wt_ticket:
        tab_label = str(tabs_by_id.get(tid, {}).get("label") or "").strip()
        wt_ticket = _keep_qa_label(wt_ticket, tab_label, _PANE_TAB_LABELS.get(pid, ""))
        _PANE_TAB_LABELS[pid] = wt_ticket
        return wt_ticket
    if tid in tabs_by_id and tab_pane_counts.get(tid, 1) == 1:
        lbl = str(tabs_by_id[tid].get("label") or "").strip()
        if lbl and lbl != "1":
            _PANE_TAB_LABELS[pid] = lbl
            return lbl
    if pid in _PANE_TAB_LABELS and _PANE_TAB_LABELS[pid]:
        return _PANE_TAB_LABELS[pid]
    title = str(pane_info.get("title") or "").strip()
    if title and not title.startswith("/") and title not in ("bash", "sh", "git-bash"):
        return title
    return ""


def repair_herdr_tab_labels(client: Any) -> None:
    """Naprawia nazwy kart w Herdr: karty w .worktrees/* otrzymują nazwę zadania (np. AGP-029), a duplikaty supervisor są usuwane."""
    snap = client.get_snapshot()
    if not snap or not isinstance(snap.get("tabs"), list) or not isinstance(snap.get("panes"), list):
        return
    tabs = snap.get("tabs", [])
    panes = snap.get("panes", [])
    # AGP-061: przy przestrzeni `Supervisor` kartą Zarządcy może być wyłącznie karta tej przestrzeni.
    sup_space = herdr_spaces.find_space(snap, herdr_spaces.SUPERVISOR_SPACE)
    supervisor_seen = False
    for idx, tab in enumerate(tabs):
        t_id = str(tab.get("tab_id") or "")
        if not t_id:
            continue
        may_be_supervisor = sup_space is None or str(tab.get("workspace_id") or "") == sup_space
        cur_lbl = str(tab.get("label") or "").strip()
        t_panes = [p for p in panes if str(p.get("tab_id")) == t_id]
        if len(t_panes) == 1:
            p0 = t_panes[0]
            pid = str(p0.get("pane_id") or "")
            wt_ticket = _extract_worktree_ticket(p0)
            if wt_ticket:
                wt_ticket = _keep_qa_label(wt_ticket, cur_lbl, _PANE_TAB_LABELS.get(pid, ""))
                _PANE_TAB_LABELS[pid] = wt_ticket
                if cur_lbl != wt_ticket:
                    client.send_socket_request("tab.rename", {"tab_id": t_id, "label": wt_ticket})
                continue
            if cur_lbl in ("1", "", "supervisor") or cur_lbl.startswith("AGP-10"):
                if not supervisor_seen and may_be_supervisor:
                    supervisor_seen = True
                    _PANE_TAB_LABELS[pid] = "supervisor"
                    if cur_lbl != "supervisor":
                        client.send_socket_request("tab.rename", {"tab_id": t_id, "label": "supervisor"})
                else:
                    saved = _PANE_TAB_LABELS.get(pid)
                    fallback_lbl = saved if (saved and saved != "supervisor") else f"terminal-{idx + 1}"
                    _PANE_TAB_LABELS[pid] = fallback_lbl
                    if cur_lbl != fallback_lbl:
                        client.send_socket_request("tab.rename", {"tab_id": t_id, "label": fallback_lbl})
            else:
                _PANE_TAB_LABELS[pid] = cur_lbl
        elif len(t_panes) > 1 and not supervisor_seen and cur_lbl == "supervisor":
            supervisor_seen = True


def herdr_arrange_layout(client: Any, layout: str = "tiled", workspace_id: str | None = None) -> bool:
    """Układa aktualnie otwarte okna w Herdr (2D Auto-Siatka, Master-Detail, Proporcjonalne Kolumny/Wiersze, Przywrócenie Kart)."""
    if layout in ("zoom", "resize-pane -Z"):
        res = client.send_socket_request("pane.zoom", {"mode": "toggle"})
        return bool(res and "result" in res)

    client.send_socket_request("pane.zoom", {"mode": "off"})
    snap = client.get_snapshot()
    if not snap or not isinstance(snap.get("panes"), list):
        return False

    all_panes_info = snap.get("panes", [])
    if not all_panes_info:
        return True
    ws_id = None
    if workspace_id:
        valid_ws = any(str(w.get("workspace_id")) == str(workspace_id) for w in snap.get("workspaces", [])) or any(str(t.get("workspace_id")) == str(workspace_id) for t in snap.get("tabs", []))
        if valid_ws:
            ws_id = str(workspace_id)
    if not ws_id:
        ws_id = str(snap.get("focused_workspace_id") or herdr_spaces.space_of_tab(snap, str(snap.get("focused_tab_id") or "")) or "w1")
    # AGP-061: układ wyłącznie w przestrzeni z fokusem (lub wskazanej) — kafle innych przestrzeni zostają na miejscu.
    space_panes = herdr_spaces.panes_in_space(snap, ws_id)
    if not space_panes:
        return True
    space_tab_ids = {str(p.get("tab_id")) for p in space_panes}

    tabs_list = snap.get("tabs", []) if isinstance(snap.get("tabs"), list) else []
    tabs_by_id = {str(t.get("tab_id")): t for t in tabs_list if isinstance(t, dict) and t.get("tab_id")}
    tab_pane_counts: dict[str, int] = {}
    for p in all_panes_info:
        tid = str(p.get("tab_id") or "")
        tab_pane_counts[tid] = tab_pane_counts.get(tid, 0) + 1

    # Zapamiętaj etykiety kart przed łączeniem/rozdzielaniem okien
    for p in all_panes_info:
        _infer_pane_label(p, tabs_by_id, tab_pane_counts)

    focused_tab_id = str(snap.get("focused_tab_id") or space_panes[0].get("tab_id") or "w1:t1")
    sup_tab_id = client.resolve_tab_id("supervisor")
    sup_pane_id = client.resolve_pane_id("supervisor") if sup_tab_id in space_tab_ids else None
    # Kafel główny: Zarządca w jego przestrzeni, w przestrzeni repozytorium — pierwszy kafel przestrzeni.
    sup_tab_id = sup_tab_id if sup_tab_id in space_tab_ids else str(space_panes[0].get("tab_id") or focused_tab_id)
    if sup_pane_id and sup_pane_id not in _PANE_TAB_LABELS:
        _PANE_TAB_LABELS[str(sup_pane_id)] = "supervisor"

    if layout == "disperse-tabs":
        # Rozdziel wszystkie podzielone karty z powrotem do osobnych kart i przywróć ich nazwy
        split_tab_ids = [tid for tid, cnt in tab_pane_counts.items() if cnt > 1 and tid in space_tab_ids]
        if not split_tab_ids and focused_tab_id in tab_pane_counts:
            split_tab_ids = [focused_tab_id]
        for s_tid in split_tab_ids:
            t_panes = [p for p in all_panes_info if str(p.get("tab_id")) == s_tid]
            if len(t_panes) <= 1:
                continue
            primary_p = next(
                (p for p in t_panes if str(p.get("pane_id")) == sup_pane_id and not _extract_worktree_ticket(p)),
                next((p for p in t_panes if not _extract_worktree_ticket(p)), t_panes[0]),
            )
            primary_pid = str(primary_p.get("pane_id"))
            primary_lbl = _PANE_TAB_LABELS.get(primary_pid) or _infer_pane_label(primary_p, tabs_by_id, tab_pane_counts) or ("supervisor" if sup_pane_id else "")
            if primary_lbl:
                client.send_socket_request("tab.rename", {"tab_id": s_tid, "label": primary_lbl})
            for p_other in t_panes:
                pid = str(p_other.get("pane_id"))
                if pid == primary_pid:
                    continue
                saved_lbl = _infer_pane_label(p_other, tabs_by_id, tab_pane_counts) or _PANE_TAB_LABELS.get(pid)
                mv_res = client.send_socket_request("pane.move", {"pane_id": pid, "destination": {"type": "new_tab", "workspace_id": ws_id}})
                new_tid = None
                if mv_res and isinstance(mv_res.get("result"), dict):
                    res_obj = mv_res["result"]
                    new_tid = str(res_obj.get("tab_id") or (res_obj.get("tab") or {}).get("tab_id") or "") or None
                if not new_tid:
                    snap_after = client.get_snapshot()
                    if snap_after and isinstance(snap_after.get("panes"), list):
                        new_tid = next((str(px.get("tab_id")) for px in snap_after["panes"] if str(px.get("pane_id")) == pid), None)
                if new_tid and saved_lbl:
                    client.send_socket_request("tab.rename", {"tab_id": new_tid, "label": saved_lbl})
        repair_herdr_tab_labels(client)
        final_sup_tid = client.resolve_tab_id("supervisor") if sup_pane_id else None
        final_sup_tid = final_sup_tid or sup_tab_id
        client.send_socket_request("tab.focus", {"tab_id": final_sup_tid})
        return True

    target_tab_id = sup_tab_id
    tab_panes_info = [p for p in space_panes if str(p.get("tab_id")) == focused_tab_id]

    # Jeśli w bieżącej karcie jest tylko 1 okno (lub wybrano gather-all / main-vertical), zbierz wszystkie aktualnie otwarte okna do karty supervisor
    if layout in ("gather-all", "main-vertical") or len(tab_panes_info) <= 1:
        selected_info = list(space_panes)
        target_tab_id = sup_tab_id
    else:
        selected_info = list(tab_panes_info)
        target_tab_id = focused_tab_id

    if len(selected_info) <= 1:
        return True

    # Ustal główny kafel (Zarządca / pierwszy kafel w docelowej karcie)
    primary = next((p for p in selected_info if str(p.get("pane_id")) == sup_pane_id), None)
    if primary is None:
        primary = next((p for p in selected_info if str(p.get("tab_id")) == target_tab_id), selected_info[0])

    p0 = str(primary["pane_id"])
    others = [str(p["pane_id"]) for p in selected_info if str(p["pane_id"]) != p0]

    # Jeśli p0 nie jest jeszcze w target_tab_id, przenieś go tam
    if str(primary.get("tab_id")) != target_tab_id:
        t_first = next((str(p["pane_id"]) for p in all_panes_info if str(p.get("tab_id")) == target_tab_id), None)
        if t_first:
            client.send_socket_request(
                "pane.move",
                {"pane_id": p0, "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": t_first, "split": "right", "ratio": 0.5}},
            )

    # Wyizoluj pozostałe kafelki z target_tab_id do tymczasowych kart, aby przebudować drzewo podziału od czystego p0
    snap_cur = client.get_snapshot() or snap
    cur_in_target = {str(p["pane_id"]) for p in snap_cur.get("panes", []) if str(p.get("tab_id")) == target_tab_id and str(p["pane_id"]) != p0}
    for pid in others:
        if pid in cur_in_target:
            client.send_socket_request("pane.move", {"pane_id": pid, "destination": {"type": "new_tab", "workspace_id": ws_id}})

    ordered = [p0] + others
    n = len(ordered)

    if layout == "main-vertical":
        # Master-Detail: p0 (Zarządca) po lewej (45% szerokości), pozostałe otwarte okna równo w pionie po prawej (55%)
        client.send_socket_request(
            "pane.move",
            {"pane_id": others[0], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": p0, "split": "right", "ratio": 0.45}},
        )
        for i in range(1, len(others)):
            ratio = round(1.0 / (len(others) - i + 1), 3)
            client.send_socket_request(
                "pane.move",
                {"pane_id": others[i], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": others[i - 1], "split": "down", "ratio": ratio}},
            )
    elif layout in ("even-horizontal", "rebalance"):
        # Proporcjonalny podział w poziomie (N równych kolumn obok siebie)
        for i in range(1, n):
            ratio = round(1.0 / (n - i + 1), 3)
            client.send_socket_request(
                "pane.move",
                {"pane_id": ordered[i], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": ordered[i - 1], "split": "right", "ratio": ratio}},
            )
    elif layout in ("even-vertical", "main-horizontal"):
        # Proporcjonalny podział w pionie (N równych wierszy jeden pod drugim)
        for i in range(1, n):
            ratio = round(1.0 / (n - i + 1), 3)
            client.send_socket_request(
                "pane.move",
                {"pane_id": ordered[i], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": ordered[i - 1], "split": "down", "ratio": ratio}},
            )
    else:
        # Auto-Siatka 2D (tiled / gather-all): zbalansowana siatka ceil(sqrt(N)) kolumn x wierszy
        cols = math.ceil(math.sqrt(n))
        top_cols = min(cols, n)
        for col in range(1, top_cols):
            ratio = round(1.0 / (top_cols - col + 1), 3)
            client.send_socket_request(
                "pane.move",
                {"pane_id": ordered[col], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": ordered[col - 1], "split": "right", "ratio": ratio}},
            )
        for col in range(top_cols):
            col_list = [ordered[idx] for idx in range(col, n, top_cols)]
            m_c = len(col_list)
            for r in range(1, m_c):
                ratio = round(1.0 / (m_c - r + 1), 3)
                client.send_socket_request(
                    "pane.move",
                    {"pane_id": col_list[r], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": col_list[r - 1], "split": "down", "ratio": ratio}},
                )

    client.send_socket_request("tab.focus", {"tab_id": target_tab_id})
    client.send_socket_request("pane.focus", {"pane_id": p0})
    return True


def herdr_list_terminals() -> list[dict[str, Any]]:
    """Pobiera listę aktywnych kart/terminali zarządzanych przez Herdr (session.snapshot lub hc ls)."""
    if not herdr_ops.is_herdr_available():
        return []
    hc = herdr_ops.get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            repair_herdr_tab_labels(client)
            return client.list_terminals()
    try:
        res = subprocess.run([hc, "ls"], capture_output=True, text=True, check=False, timeout=3.0)
        if res.returncode == 0 and res.stdout.strip().startswith("{"):
            data = json.loads(res.stdout)
            return data.get("terminals", [])
        return []
    except Exception:
        return []
