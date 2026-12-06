"""Testy AGP-192: domyślne `discover_directories` pochodzi z `AGENTPULSE_WORKSPACE_ROOT`, nigdy z `"../"`.

Wyrocznia: płot `docs/tasks/AGP-192.md` (pkt 5–6 „Zachowania po zmianie”), incydent 2026-11-30 (wpis `"../"` przy
`cwd=/workspace` skanował `/`); oczekiwane wartości zapisane jawnie.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.api.server.config_routes import (
    DEFAULT_CONFIG,
    default_discover_directories,
    get_merged_config,
    save_config,
)

_EXAMPLE = Path(__file__).resolve().parent.parent / "agentpulse.example.json"
_ENV = "AGENTPULSE_WORKSPACE_ROOT"


def test_n_workspace_root_env_is_the_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing_file = tmp_path / "brak.json"
    monkeypatch.setenv(_ENV, str(tmp_path))
    assert get_merged_config(missing_file)["discover_directories"] == [str(tmp_path)]
    assert save_config({"effort": "low"}, tmp_path / "cfg.json")["discover_directories"] == [str(tmp_path)]
    assert "discover_directories" not in json.loads((tmp_path / "cfg.json").read_text(encoding="utf-8"))

    monkeypatch.setenv(_ENV, str(tmp_path / "nie-istnieje"))
    assert get_merged_config(missing_file)["discover_directories"] == []

    monkeypatch.delenv(_ENV)
    assert get_merged_config(missing_file)["discover_directories"] == []
    assert default_discover_directories({}) == []


def test_n_key_in_file_takes_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_ENV, str(tmp_path))
    cfg = tmp_path / "agentpulse.json"
    cfg.write_text(json.dumps({"discover_directories": ["/z/pliku"]}), encoding="utf-8")

    assert get_merged_config(cfg)["discover_directories"] == ["/z/pliku"]


def test_o_parent_dir_is_not_a_default_anywhere() -> None:
    example = json.loads(_EXAMPLE.read_text(encoding="utf-8"))

    assert DEFAULT_CONFIG["discover_directories"] == []
    assert "../" not in example["discover_directories"]
    assert example["discover_directories"] == ["/workspace"]
