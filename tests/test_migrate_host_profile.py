"""Testy AGP-038: jednorazowa migracja zaufanych folderów `claude` z profilu hosta (`scripts/migrate_host_profile.py`).

Wyrocznia: specyfikacja płotu `docs/tasks/AGP-038.md` pkt 6 — do `.apcfg/home/.claude.json` trafia wyłącznie
`projects[…].hasTrustDialogAccepted` repozytoriów workspace z przemapowaną ścieżką; bez tokenów, konta, sesji,
historii; bez `--apply` nie powstaje żaden plik; plik hosta bez zmian. Dane w testach są fikcyjne.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migrate_host_profile.py"
WORKSPACE = "C:/.Code/0_AI_Workspace"
FORBIDDEN_KEYS = ("oauthAccount", "userID", "history", "primaryApiKey", "customApiKeyResponses", "lastSessionId")


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migrate_host_profile", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migrate = _load_module()


def _host_profile() -> dict[str, Any]:
    return {
        "oauthAccount": {"emailAddress": "fikcyjny@example.invalid", "accountUuid": "00000000-fikcyjny"},
        "userID": "fikcyjny-user-id",
        "primaryApiKey": "fikcyjny-klucz",
        "numStartups": 42,
        "projects": {
            "C:\\.Code\\0_AI_Workspace\\AgentPulse": {
                "hasTrustDialogAccepted": True,
                "history": [{"display": "fikcyjna komenda"}],
                "lastSessionId": "fikcyjna-sesja",
                "allowedTools": ["Bash"],
            },
            "c:/.code/0_AI_Workspace/secound-brain/": {"hasTrustDialogAccepted": True},
            "C:/.Code/0_AI_Workspace/Nieufny": {"hasTrustDialogAccepted": False},
            "C:/.Code/0_AI_Workspace_Inny/Repo": {"hasTrustDialogAccepted": True},
            "C:/Users/Fikcyjny/Prywatne": {"hasTrustDialogAccepted": True},
        },
    }


def _write_host(tmp_path: Path) -> Path:
    host = tmp_path / "host" / ".claude.json"
    host.parent.mkdir()
    host.write_text(json.dumps(_host_profile()), encoding="utf-8")
    return host


def _all_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _all_keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _all_keys(v)}
    return set()


def test_e_selects_only_trusted_workspace_projects_remapped() -> None:
    selected = migrate.select_trusted_projects(_host_profile(), WORKSPACE)
    assert selected == {
        "/workspace/AgentPulse": {"hasTrustDialogAccepted": True},
        "/workspace/secound-brain": {"hasTrustDialogAccepted": True},
    }


def test_e_apply_writes_only_trust_without_tokens_sessions_history(tmp_path: Path) -> None:
    host = _write_host(tmp_path)
    host_before = host.read_bytes()
    target = tmp_path / "ws" / ".apcfg" / "home" / ".claude.json"
    code = migrate.run(["--workspace-root", WORKSPACE, "--host-claude-json", str(host), "--target", str(target), "--apply"])
    assert code == 0
    written = json.loads(target.read_text(encoding="utf-8"))
    assert set(written) == {"projects"}
    assert set(written["projects"]) == {"/workspace/AgentPulse", "/workspace/secound-brain"}
    assert all(entry == {"hasTrustDialogAccepted": True} for entry in written["projects"].values())
    assert not _all_keys(written) & set(FORBIDDEN_KEYS)
    assert "fikcyjn" not in target.read_text(encoding="utf-8")
    assert host.read_bytes() == host_before, "plik hosta zmieniony"
    assert not target.with_name(".claude.json.tmp").exists()


def test_e_apply_merges_into_existing_target_without_dropping_keys(tmp_path: Path) -> None:
    host = _write_host(tmp_path)
    target = tmp_path / ".claude.json"
    target.write_text(
        json.dumps({"numStartups": 3, "projects": {"/workspace/AgentPulse": {"allowedTools": ["Read"]}}}),
        encoding="utf-8",
    )
    assert migrate.run(["--workspace-root", WORKSPACE, "--host-claude-json", str(host), "--target", str(target), "--apply"]) == 0
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["numStartups"] == 3
    assert written["projects"]["/workspace/AgentPulse"] == {"allowedTools": ["Read"], "hasTrustDialogAccepted": True}


def test_f_preview_without_apply_writes_nothing(tmp_path: Path) -> None:
    host = _write_host(tmp_path)
    target = tmp_path / "ws" / ".apcfg" / "home" / ".claude.json"
    assert migrate.run(["--workspace-root", WORKSPACE, "--host-claude-json", str(host), "--target", str(target)]) == 0
    assert not target.exists()
    assert not (tmp_path / "ws").exists(), "podgląd utworzył katalog"


def test_f_missing_host_profile_returns_error(tmp_path: Path) -> None:
    code = migrate.run(["--workspace-root", WORKSPACE, "--host-claude-json", str(tmp_path / "brak.json"), "--target", str(tmp_path / "t.json"), "--apply"])
    assert code == 2
    assert not (tmp_path / "t.json").exists()


@pytest.mark.parametrize(
    ("host_path", "expected"),
    [
        ("/home/fikcyjny/ws/Repo", "/workspace/Repo"),
        ("/home/fikcyjny/ws", "/workspace"),
        ("/home/fikcyjny/ws2/Repo", None),
        ("/home/fikcyjny/WS/Repo", None),
    ],
)
def test_e_linux_host_paths_are_case_sensitive(host_path: str, expected: str | None) -> None:
    assert migrate.map_to_container(host_path, "/home/fikcyjny/ws") == expected
