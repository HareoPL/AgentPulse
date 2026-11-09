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
