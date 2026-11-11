"""Testy jednostkowe konfiguracji UI terminala (AGP-090).

Weryfikuje trwały moduł src/terminal_config.py:
- domyślną konfigurację przy braku pliku w .apcfg/,
- częściową aktualizację (hide_spaces_bar vs bottom_actions),
- normalizację pól i unikalność identyfikatorów,
- resetowanie do wartości domyślnych,
- ścisłą walidację typów (w tym pułapkę bool/int) oraz odrzucanie nieznanych kluczy,
- brak pozostawiania plików tymczasowych .tmp po zapisie atomowym.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from src.terminal_config import (
    DEFAULT_BOTTOM_ACTIONS,
    _get_terminal_ui_config_file,
    get_terminal_ui_config,
    save_terminal_ui_config,
)


@pytest.fixture
def isolated_workspace(tmp_path: Path) -> Path:
    """Tworzy izolowane środowisko robocze z podkatalogiem .apcfg/."""
    apcfg_dir = tmp_path / ".apcfg"
    apcfg_dir.mkdir(parents=True, exist_ok=True)
    return tmp_path


def test_default_config_when_file_missing(isolated_workspace: Path) -> None:
    """Odczyt konfiguracji przy braku pliku zwraca stan domyślny."""
    cfg = get_terminal_ui_config(isolated_workspace)
    assert cfg["hide_spaces_bar"] is False
    assert cfg["bottom_actions"] == DEFAULT_BOTTOM_ACTIONS
    assert len(cfg["bottom_actions"]) == 6

    # Sprawdzenie zmienną środowiskową AGENTPULSE_WORKSPACE_ROOT
    with patch.dict(os.environ, {"AGENTPULSE_WORKSPACE_ROOT": str(isolated_workspace)}):
        cfg_env = get_terminal_ui_config()
        assert cfg_env["hide_spaces_bar"] is False
        assert cfg_env["bottom_actions"] == DEFAULT_BOTTOM_ACTIONS


def test_partial_update_hide_spaces_bar_preserves_actions(isolated_workspace: Path) -> None:
    """Zapis samego hide_spaces_bar zachowuje istniejące przyciski stopki."""
    cfg_file = _get_terminal_ui_config_file(isolated_workspace)
    assert not cfg_file.is_file()

    saved = save_terminal_ui_config({"hide_spaces_bar": True}, isolated_workspace)
    assert saved["hide_spaces_bar"] is True
    assert saved["bottom_actions"] == DEFAULT_BOTTOM_ACTIONS
    assert cfg_file.is_file()

    read_back = get_terminal_ui_config(isolated_workspace)
    assert read_back["hide_spaces_bar"] is True
    assert read_back["bottom_actions"] == DEFAULT_BOTTOM_ACTIONS


def test_partial_update_actions_preserves_hide_spaces_bar(isolated_workspace: Path) -> None:
    """Zapis samych bottom_actions nie kasuje wcześniej zapisanego hide_spaces_bar."""
    save_terminal_ui_config({"hide_spaces_bar": True}, isolated_workspace)

    custom_actions = [
        {"label": "Kompilacja", "command": "make build"},
    ]
    saved = save_terminal_ui_config({"bottom_actions": custom_actions}, isolated_workspace)
    assert saved["hide_spaces_bar"] is True
    assert len(saved["bottom_actions"]) == 1
    assert saved["bottom_actions"][0]["label"] == "Kompilacja"

    read_back = get_terminal_ui_config(isolated_workspace)
    assert read_back["hide_spaces_bar"] is True
    assert len(read_back["bottom_actions"]) == 1


def test_action_normalization_and_unique_ids(isolated_workspace: Path) -> None:
    """Minimalny element wejściowy otrzymuje wygenerowane pola domyślne."""
    items = [
        {"label": "Test 1", "command": "pytest -k 1"},
        {"label": "Test 1", "command": "pytest -k 2"},  # ten sam label -> unikalny id
        {"label": "Zatrzymaj", "kind": "ctrl_c"},       # kind ctrl_c -> variant danger, enter False, command ""
        {"label": "Restart", "kind": "restart_pty"},    # kind restart_pty -> variant action
    ]
    saved = save_terminal_ui_config({"bottom_actions": items}, isolated_workspace)
    actions = saved["bottom_actions"]

    assert len(actions) == 4
    # Test 1
    assert actions[0]["id"] == "test-1"
    assert actions[0]["kind"] == "command"
    assert actions[0]["command"] == "pytest -k 1"
    assert actions[0]["enter"] is True
    assert actions[0]["variant"] == "default"
    assert actions[0]["title"] == "Test 1"

    # Test 1 zdublowany label -> unikalny id
    assert actions[1]["id"] == "test-1-1"
    assert actions[1]["command"] == "pytest -k 2"

    # Zatrzymaj (ctrl_c)
    assert actions[2]["id"] == "zatrzymaj"
    assert actions[2]["kind"] == "ctrl_c"
    assert actions[2]["command"] == ""
    assert actions[2]["enter"] is False
    assert actions[2]["variant"] == "danger"

    # Restart (restart_pty)
    assert actions[3]["id"] == "restart"
    assert actions[3]["kind"] == "restart_pty"
    assert actions[3]["command"] == ""
    assert actions[3]["enter"] is False
    assert actions[3]["variant"] == "action"


def test_reset_defaults(isolated_workspace: Path) -> None:
    """Flaga reset_defaults=True przywraca fabryczną konfigurację."""
    save_terminal_ui_config({
        "hide_spaces_bar": True,
        "bottom_actions": [{"label": "Tylko jeden", "command": "ls"}],
    }, isolated_workspace)

    saved = save_terminal_ui_config({"reset_defaults": True}, isolated_workspace)
    assert saved["hide_spaces_bar"] is False
    assert saved["bottom_actions"] == DEFAULT_BOTTOM_ACTIONS

    read_back = get_terminal_ui_config(isolated_workspace)
    assert read_back["hide_spaces_bar"] is False
    assert read_back["bottom_actions"] == DEFAULT_BOTTOM_ACTIONS


def test_atomic_write_leaves_no_tmp_files(isolated_workspace: Path) -> None:
    """Po zapisie konfiguracji w katalogu .apcfg nie pozostają żadne pliki .tmp."""
    apcfg_dir = isolated_workspace / ".apcfg"
    save_terminal_ui_config({"hide_spaces_bar": True}, isolated_workspace)

    tmp_files = list(apcfg_dir.glob("*.tmp*"))
    assert tmp_files == []


def test_validation_rejects_invalid_types_and_keys(isolated_workspace: Path) -> None:
    """Ścisła walidacja parametrów i zapobieganie pułapce bool/int."""
    # Niepoprawne ciało
    with pytest.raises(ValueError, match="słownikiem"):
        save_terminal_ui_config(["nie_slownik"], isolated_workspace)  # type: ignore[arg-type]

    # Nieznane klucze w payload
    with pytest.raises(ValueError, match="Nieznane klucze"):
        save_terminal_ui_config({"unknown_key": 123}, isolated_workspace)

    # Pułapka bool/int: int zamiast bool dla hide_spaces_bar
    with pytest.raises(ValueError, match="hide_spaces_bar.*boolean"):
        save_terminal_ui_config({"hide_spaces_bar": 1}, isolated_workspace)

    with pytest.raises(ValueError, match="hide_spaces_bar.*boolean"):
        save_terminal_ui_config({"hide_spaces_bar": "true"}, isolated_workspace)

    # Pułapka bool/int: int zamiast bool dla reset_defaults
    with pytest.raises(ValueError, match="reset_defaults.*boolean"):
        save_terminal_ui_config({"reset_defaults": 1}, isolated_workspace)

    # bottom_actions nie jest listą
    with pytest.raises(ValueError, match="bottom_actions.*listą"):
        save_terminal_ui_config({"bottom_actions": "nie_lista"}, isolated_workspace)

    # Element nie jest słownikiem
    with pytest.raises(ValueError, match="Każdy element.*słownikiem"):
        save_terminal_ui_config({"bottom_actions": ["nie_slownik"]}, isolated_workspace)

    # Nieznany klucz w elemencie
    with pytest.raises(ValueError, match="Nieznane klucze"):
        save_terminal_ui_config({"bottom_actions": [{"label": "X", "extra": 1}]}, isolated_workspace)

    # Pusty label
    with pytest.raises(ValueError, match="label.*wymagane"):
        save_terminal_ui_config({"bottom_actions": [{"label": "   "}]}, isolated_workspace)

    # Pusta komenda przy kind=command
    with pytest.raises(ValueError, match="command.*wymagane"):
        save_terminal_ui_config({"bottom_actions": [{"label": "X", "kind": "command", "command": "  "}]}, isolated_workspace)

    # Nieznany kind
    with pytest.raises(ValueError, match="Nieprawidłowa wartość 'kind'"):
        save_terminal_ui_config({"bottom_actions": [{"label": "X", "kind": "invalid_kind"}]}, isolated_workspace)

    # Nieznany variant
    with pytest.raises(ValueError, match="Nieprawidłowa wartość 'variant'"):
        save_terminal_ui_config({"bottom_actions": [{"label": "X", "command": "ls", "variant": "neon"}]}, isolated_workspace)

    # Pułapka bool/int dla item.enter
    with pytest.raises(ValueError, match="enter.*boolean"):
        save_terminal_ui_config({"bottom_actions": [{"label": "X", "command": "ls", "enter": 1}]}, isolated_workspace)
