"""Testy AGP-123 (Wyrocznia b): adapter `src/adapters/supervisor_workspace.py`.

Wyrocznia: pomiar Planisty 2026-11-23 (Claude Code 2.1.319, pkt 9–10 „Stanu obecnego” płotu AGP-123)
oraz zasady pkt 3, 4, 8 i 9 płotu `docs/tasks/AGP-123.md`. Testy wołają prawdziwą funkcję
`prepare_supervisor_workspace` zaimportowaną na poziomie modułu, wyłącznie na `tmp_path`
z podmienionym `claude_config_path`.
"""
from __future__ import annotations

import ast
import json
import logging
import os
from pathlib import Path
from typing import Any

import pytest

from src import claude_trust
from src.adapters import supervisor_workspace as sw_mod
from src.adapters.supervisor_workspace import prepare_supervisor_workspace
from src.domain.supervisor_session import build_supervisor_settings, supervisor_dir, supervisor_profile_source

REPO_ROOT = Path(__file__).resolve().parent.parent


def _setup_workspace(tmp_path: Path) -> tuple[Path, Path, Path, dict[str, Any]]:
    ws = tmp_path / "workspace"
    repos = [ws / "AgentPulse", ws / "monthly_report", ws / "secound-brain"]
    for repo in repos:
        (repo / ".git").mkdir(parents=True)
    profile_src = supervisor_profile_source(ws)
    profile_src.parent.mkdir(parents=True, exist_ok=True)
    real_profile = REPO_ROOT / ".claude" / "agents" / "supervisor.md"
    profile_src.write_bytes(real_profile.read_bytes())

    home = tmp_path / "home"
    home.mkdir()
    cfg_path = home / ".claude.json"
    cfg_path.write_text(json.dumps({"numStartups": 2}, indent=2) + "\n", encoding="utf-8")

    settings = build_supervisor_settings(ws, repos)
    return ws, profile_src, cfg_path, settings


def test_b_prepare_writes_settings_profile_and_trust_atomically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, profile_src, cfg_path, settings = _setup_workspace(tmp_path)
    sup_dir = supervisor_dir(ws)
    monkeypatch.setattr(claude_trust, "claude_config_path", lambda: cfg_path)

    replaced: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def spy_replace(src: Any, dst: Any) -> None:
        replaced.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(sw_mod.os, "replace", spy_replace)

    assert prepare_supervisor_workspace(sup_dir, profile_src, settings) is True

    settings_file = sup_dir / ".claude" / "settings.json"
    profile_dst = sup_dir / ".claude" / "agents" / "supervisor.md"
    assert json.loads(settings_file.read_text(encoding="utf-8")) == settings
    assert profile_dst.read_bytes() == profile_src.read_bytes()
    assert not settings_file.with_name("settings.json.tmp").exists()
    assert not profile_dst.with_name("supervisor.md.tmp").exists()
    assert {(src.name, dst) for src, dst in replaced} == {
        ("settings.json.tmp", settings_file),
        ("supervisor.md.tmp", profile_dst),
        (".claude.json.tmp", cfg_path),
    }

    cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
    key = sup_dir.resolve().as_posix()
    assert cfg_data["numStartups"] == 2
    assert cfg_data["projects"][key] == {"hasTrustDialogAccepted": True}

    assert claude_trust.sweep_orphan_trust(config=cfg_path) == []
    after_sweep = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert after_sweep["projects"][key]["hasTrustDialogAccepted"] is True


def test_b_missing_profile_source_fails_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws, profile_src, cfg_path, settings = _setup_workspace(tmp_path)
    profile_src.unlink()
    sup_dir = supervisor_dir(ws)
    monkeypatch.setattr(claude_trust, "claude_config_path", lambda: cfg_path)
    before_cfg = cfg_path.read_text(encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        ok = prepare_supervisor_workspace(sup_dir, profile_src, settings)

    assert ok is False
    assert not (sup_dir / ".claude" / "settings.json").exists()
    assert cfg_path.read_text(encoding="utf-8") == before_cfg
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_b_write_error_fails_with_warning_and_cleans_tmp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws, profile_src, cfg_path, settings = _setup_workspace(tmp_path)
    sup_dir = supervisor_dir(ws)
    monkeypatch.setattr(claude_trust, "claude_config_path", lambda: cfg_path)

    def fail_replace(src: Any, dst: Any) -> None:
        raise PermissionError("brak praw zapisu")

    monkeypatch.setattr(sw_mod.os, "replace", fail_replace)

    with caplog.at_level(logging.WARNING):
        ok = prepare_supervisor_workspace(sup_dir, profile_src, settings)

    assert ok is False
    assert not (sup_dir / ".claude" / "settings.json").exists()
    assert not (sup_dir / ".claude" / "settings.json.tmp").exists()
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_b_missing_claude_config_fails_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws, profile_src, cfg_path, settings = _setup_workspace(tmp_path)
    cfg_path.unlink()
    sup_dir = supervisor_dir(ws)
    monkeypatch.setattr(claude_trust, "claude_config_path", lambda: cfg_path)

    with caplog.at_level(logging.WARNING):
        ok = prepare_supervisor_workspace(sup_dir, profile_src, settings)

    assert ok is False
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_b_warns_when_user_settings_has_permissions_allow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws, profile_src, cfg_path, settings = _setup_workspace(tmp_path)
    sup_dir = supervisor_dir(ws)
    user_settings = cfg_path.parent / ".claude" / "settings.json"
    user_settings.parent.mkdir(parents=True, exist_ok=True)
    user_settings.write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}}), encoding="utf-8")
    monkeypatch.setattr(claude_trust, "claude_config_path", lambda: cfg_path)

    with caplog.at_level(logging.WARNING):
        ok = prepare_supervisor_workspace(sup_dir, profile_src, settings)

    assert ok is True
    assert any(r.levelno == logging.WARNING and "permissions.allow" in r.getMessage() for r in caplog.records)


def test_b_no_warning_when_user_settings_has_no_allow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws, profile_src, cfg_path, settings = _setup_workspace(tmp_path)
    sup_dir = supervisor_dir(ws)
    user_settings = cfg_path.parent / ".claude" / "settings.json"
    user_settings.parent.mkdir(parents=True, exist_ok=True)
    user_settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    monkeypatch.setattr(claude_trust, "claude_config_path", lambda: cfg_path)

    with caplog.at_level(logging.WARNING):
        ok = prepare_supervisor_workspace(sup_dir, profile_src, settings)

    assert ok is True
    assert not any("permissions.allow" in r.getMessage() for r in caplog.records)


def test_b_adapter_does_not_import_domain_layer() -> None:
    tree = ast.parse((REPO_ROOT / "src" / "adapters" / "supervisor_workspace.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("src.domain"), f"Niedozwolony import z domeny: {node.module}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("src.domain"), f"Niedozwolony import z domeny: {alias.name}"
