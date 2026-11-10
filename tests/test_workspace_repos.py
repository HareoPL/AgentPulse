"""Testy AGP-066: jedno źródło listy monitorowanych repozytoriów (płaskich i `<produkt>/<repo>`).

Wyrocznia: specyfikacja D-11 i płot AGP-066 — układ `ws/AgentPulse/.git`, `ws/prod/prod_fw/.git`, `ws/prod/prod_ui/.git`,
`ws/prod/.worktrees/prod_fw-PFW-001`; oczekiwane ścieżki zapisane jawnie, niezależnie od `discover_repositories`.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src import workspace_repos

PROFILE_NAME_ROW = "| ⛔ Nazwa projektu | {name} |\n"


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Wirtualny zegar pamięci list i czysta pamięć/ostrzeżenia w każdym teście."""
    now = [1000.0]
    monkeypatch.setattr(workspace_repos, "_clock", lambda: now[0])
    monkeypatch.setattr(workspace_repos, "_logged_warnings", set())
    workspace_repos.clear_cache()
    yield now
    workspace_repos.clear_cache()


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    for repo in ("AgentPulse", "prod/prod_fw", "prod/prod_ui"):
        (root / repo / ".git").mkdir(parents=True)
    wt = root / "prod" / ".worktrees" / "prod_fw-PFW-001"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: ../../prod_fw/.git/worktrees/prod_fw-PFW-001\n", encoding="utf-8")
    return root.resolve()


def _expected(ws: Path) -> list[Path]:
    return [ws / "AgentPulse", ws / "prod" / "prod_fw", ws / "prod" / "prod_ui"]


# (a) repozytoria płaskie i zagnieżdżone, bez `.worktrees`
def test_a_monitored_repos_flat_and_nested_without_worktrees(ws: Path) -> None:
    assert workspace_repos.workspace_monitored_repos(ws) == _expected(ws)
    assert workspace_repos.monitored_repos(discover=[str(ws)], default_root=ws) == _expected(ws)


def test_a_monitored_repos_keeps_agp036_rules(ws: Path, tmp_path: Path) -> None:
    not_repo = tmp_path / "plain"
    not_repo.mkdir()
    cfg = {"repositories": [str(not_repo), str(ws / "AgentPulse")], "discover_directories": [str(ws / "prod")]}
    assert workspace_repos.monitored_repos(config=cfg, default_root=tmp_path) == _expected(ws)
    assert workspace_repos.monitored_repos(repos=[str(not_repo)], default_root=tmp_path) == [not_repo.resolve()]
    assert workspace_repos.monitored_repos(default_root=tmp_path) == []


# (b) wyszukanie po nazwie katalogu, niezależnie od głębokości
def test_b_find_repo_returns_nested_repository(ws: Path) -> None:
    assert workspace_repos.find_repo("prod_fw", ws) == ws / "prod" / "prod_fw"
    assert workspace_repos.find_repo("AgentPulse", ws) == ws / "AgentPulse"
    assert workspace_repos.find_repo("prod", ws) is None
    assert workspace_repos.find_repo("prod_fw-PFW-001", ws) is None


# (c) zdublowana nazwa i nazwa z profilu różna od katalogu
def test_c_duplicate_name_and_profile_mismatch_warn_once(ws: Path, caplog: pytest.LogCaptureFixture) -> None:
    (ws / "inny" / "prod_fw" / ".git").mkdir(parents=True)
    profile = ws / "prod" / "prod_ui" / "docs" / "PROJECT_PROFILE.md"
    profile.parent.mkdir(parents=True)
    profile.write_text(PROFILE_NAME_ROW.format(name="ProdInterfejs"), encoding="utf-8")
    (ws / "AgentPulse" / "docs").mkdir()
    (ws / "AgentPulse" / "docs" / "PROJECT_PROFILE.md").write_text(PROFILE_NAME_ROW.format(name="AgentPulse"), encoding="utf-8")

    warnings = workspace_repos.workspace_warnings(workspace_repos.workspace_monitored_repos(ws))

    assert len(warnings) == 2
    assert "prod_fw" in warnings[0] and "inny/prod_fw" in warnings[0] and "prod/prod_fw" in warnings[0]
    assert "ProdInterfejs" in warnings[1] and "prod_ui" in warnings[1]
    logged = [r for r in caplog.records if r.levelno == logging.WARNING and r.name == workspace_repos.__name__]
    assert [r.getMessage() for r in logged] == warnings
    workspace_repos.clear_cache()
    caplog.clear()
    workspace_repos.workspace_monitored_repos(ws)
    assert not [r for r in caplog.records if r.name == workspace_repos.__name__]


def test_c_duplicate_names_stay_monitored(ws: Path) -> None:
    (ws / "inny" / "prod_fw" / ".git").mkdir(parents=True)
    repos = workspace_repos.workspace_monitored_repos(ws)
    assert ws / "inny" / "prod_fw" in repos and ws / "prod" / "prod_fw" in repos


# (d) repozytorium dodane po pierwszym wywołaniu widoczne po wygaśnięciu pamięci
def test_d_new_repository_visible_after_cache_expiry(ws: Path, fresh_cache: list[float]) -> None:
    assert workspace_repos.find_repo("prod_ui2", ws) is None
    sources = {"discover": [str(ws)], "default_root": ws}
    assert ws / "prod" / "prod_ui2" not in workspace_repos.monitored_repos(**sources)
    (ws / "prod" / "prod_ui2" / ".git").mkdir(parents=True)

    assert workspace_repos.find_repo("prod_ui2", ws) is None
    fresh_cache[0] += workspace_repos.DEFAULT_MAX_AGE_S

    assert workspace_repos.find_repo("prod_ui2", ws) == ws / "prod" / "prod_ui2"
    assert ws / "prod" / "prod_ui2" in workspace_repos.monitored_repos(**sources)


def test_d_removed_repository_disappears_and_zero_age_disables_cache(ws: Path) -> None:
    sources = {"discover": [str(ws)], "default_root": ws}
    assert workspace_repos.monitored_repos(**sources, max_age_s=0) == _expected(ws)
    (ws / "prod" / "prod_ui" / ".git").rmdir()
    assert workspace_repos.monitored_repos(**sources, max_age_s=0) == _expected(ws)[:2]


def test_missing_workspace_gives_empty_list(tmp_path: Path) -> None:
    assert workspace_repos.workspace_monitored_repos(tmp_path / "brak") == []
    assert workspace_repos.find_repo("", tmp_path) is None


# AGP-076 (D-14): czyszczenie wierszy repozytoriów niemonitorowanych — oba warunki naraz, przy wątpliwości wiersz zostaje
def _db_with_rows(tmp_path: Path, rows: dict[str, Path]):
    from src.db import init_schema, open_db, save_repository_scan

    conn = open_db(tmp_path / "prune.db")
    init_schema(conn)
    for name, path in rows.items():
        save_repository_scan(conn, {
            "name": name, "path": path.as_posix(), "branch": "main", "clean": True,
            "last_sync": "2026-11-06T13:17:40Z",
            "tasks": [{"ticket": "T-001", "title": "t", "status": "OPEN", "allowed_paths": []}],
        })
    return conn


def _row_names(conn) -> list[str]:
    return [r["name"] for r in conn.execute("SELECT name FROM repositories ORDER BY name;")]


def _module_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and r.name == workspace_repos.__name__]


def test_agp076_prune_removes_dir_without_git_and_missing_dir(ws: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=workspace_repos.__name__)
    conn = _db_with_rows(tmp_path, {"AgentPulse": ws / "AgentPulse", "workspace": ws, "stary": tmp_path / "usuniety"})

    assert workspace_repos.prune_unmonitored_repositories(conn, [ws / "AgentPulse"]) == ["stary", "workspace"]

    assert _row_names(conn) == ["AgentPulse"]
    infos = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert any("'workspace'" in m and ws.as_posix() in m and "2026-11-06T13:17:40Z" in m for m in infos)
    assert any("'stary'" in m and "usuniety" in m for m in infos)
    conn.close()


def test_agp076_prune_keeps_unmonitored_git_repo_and_warns_once(ws: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    conn = _db_with_rows(tmp_path, {"AgentPulse": ws / "AgentPulse", "prod_fw": ws / "prod" / "prod_fw"})

    for _ in range(2):
        assert workspace_repos.prune_unmonitored_repositories(conn, [ws / "AgentPulse"]) == []

    assert _row_names(conn) == ["AgentPulse", "prod_fw"]
    kept = [m for m in _module_warnings(caplog) if "'prod_fw'" in m]
    assert len(kept) == 1 and "nadal jest repozytorium Git" in kept[0]
    conn.close()


def test_agp076_prune_empty_list_removes_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    conn = _db_with_rows(tmp_path, {"workspace": tmp_path, "stary": tmp_path / "usuniety"})

    assert workspace_repos.prune_unmonitored_repositories(conn, []) == []

    assert _row_names(conn) == ["stary", "workspace"]
    assert workspace_repos.EMPTY_LIST_WARNING in _module_warnings(caplog)
    conn.close()


def test_agp076_prune_keeps_row_named_by_profile_or_matching_path(ws: Path, tmp_path: Path) -> None:
    profile = ws / "prod" / "prod_ui" / "docs" / "PROJECT_PROFILE.md"
    profile.parent.mkdir(parents=True)
    profile.write_text(PROFILE_NAME_ROW.format(name="ProdInterfejs"), encoding="utf-8")
    moved = tmp_path / "przeniesiony"
    moved.mkdir()
    conn = _db_with_rows(tmp_path, {"ProdInterfejs": tmp_path / "stara_sciezka_prod_ui", "staraNazwa": moved})

    assert workspace_repos.prune_unmonitored_repositories(conn, [ws / "prod" / "prod_ui", moved]) == []
    assert _row_names(conn) == ["ProdInterfejs", "staraNazwa"]
    conn.close()


def test_agp076_is_git_repository_states(ws: Path, tmp_path: Path) -> None:
    assert workspace_repos.is_git_repository(ws / "AgentPulse") is True
    assert workspace_repos.is_git_repository(ws) is False
    assert workspace_repos.is_git_repository(tmp_path / "brak") is False
    assert workspace_repos.is_git_repository("") is None


def test_agp084_scan_workspace_skips_filesystem_root(caplog: pytest.LogCaptureFixture) -> None:
    """AGP-084: skanowanie roota systemu operacyjnego jest natychmiast pomijane z ostrzeżeniem."""
    root_path = Path("/").resolve()
    assert workspace_repos._scan_workspace(root_path) == []
    assert any("Pominięto skanowanie katalogu głównego" in r.message for r in caplog.records)
    assert workspace_repos.workspace_monitored_repos(root_path) == []


def test_agp084_scan_workspace_handles_permission_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """AGP-084: błędy uprawnień (PermissionError / OSError) na podkatalogach są pomijane bez przerywania skanu."""
    root = tmp_path / "test_ws"
    good_repo = root / "GoodRepo"
    (good_repo / ".git").mkdir(parents=True)
    restricted = root / "restricted_dir"
    restricted.mkdir(parents=True)

    orig_stat = Path.stat

    def restricted_stat(self: Path, *args, **kwargs):
        if "restricted_dir" in str(self):
            raise PermissionError(13, "Permission denied: restricted_dir")
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", restricted_stat)
    found = workspace_repos._scan_workspace(root)

    assert good_repo.resolve() in found
    assert any("Pominięto niedostępny podkatalog" in r.message for r in caplog.records)


def test_workspace_repos_ignores_dot_archive(ws: Path) -> None:
    """AGP-077: katalog .archive oraz znajdujące się w nim repozytoria są w 100% pomijane przy skanowaniu."""
    archived_repo = ws / ".archive" / "archived_project"
    (archived_repo / ".git").mkdir(parents=True)
    nested_archived = ws / "prod" / ".archive" / "nested_archived"
    (nested_archived / ".git").mkdir(parents=True)

    repos = workspace_repos.workspace_monitored_repos(ws)
    assert archived_repo not in repos
    assert nested_archived not in repos

    monitored = workspace_repos.monitored_repos(discover=[str(ws)], default_root=ws)
    assert archived_repo not in monitored
    assert nested_archived not in monitored

    assert workspace_repos.find_repo("archived_project", ws) is None
    assert workspace_repos.find_repo("nested_archived", ws) is None

    # Nawet przy jawnej próbie przekazania w repositories z .archive
    cfg = {"repositories": [str(archived_repo)]}
    assert archived_repo not in workspace_repos.monitored_repos(config=cfg, default_root=ws)
