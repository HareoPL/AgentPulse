"""Trwała konfiguracja widoku Web Terminala (AGP-090).

Zarządza ustawieniami interfejsu Web Terminala (.apcfg/terminal_ui_config.json):
- ukrywanie paska przestrzeni Herdr Spaces (hide_spaces_bar),
- personalizacja stałych przycisków dolnego paska statusu (bottom_actions).
"""

from __future__ import annotations

import copy
import logging
import re
from pathlib import Path
from typing import Any

from src.herdr_ops import get_workspace_root
from src.io_utils import atomic_read_json, atomic_write_json, resolve_apcfg_path

logger = logging.getLogger("agentpulse.terminal_config")

TERMINAL_UI_CONFIG_FILENAME = "terminal_ui_config.json"

ALLOWED_PAYLOAD_KEYS = frozenset({"hide_spaces_bar", "bottom_actions", "reset_defaults"})
ALLOWED_ACTION_KEYS = frozenset({"id", "label", "kind", "command", "enter", "variant", "title"})
ALLOWED_KINDS = frozenset({"command", "ctrl_c", "restart_pty"})
ALLOWED_VARIANTS = frozenset({"default", "purple", "danger", "action"})

DEFAULT_BOTTOM_ACTIONS: list[dict[str, Any]] = [
    {
        "id": "git-graph", "label": "🌿 Git Graph", "kind": "command",
        "command": "tig --all || git log --graph --all --decorate --oneline",
        "enter": True, "variant": "purple", "title": "🌿 Git Graph",
    },
    {
        "id": "pytest-q", "label": "▶ pytest -q", "kind": "command",
        "command": "pytest -q", "enter": True, "variant": "default", "title": "▶ pytest -q",
    },
    {
        "id": "git-status", "label": "🔍 git status", "kind": "command",
        "command": "git status", "enter": True, "variant": "default", "title": "🔍 git status",
    },
    {
        "id": "git-diff", "label": "📝 git diff", "kind": "command",
        "command": "git diff", "enter": True, "variant": "default", "title": "📝 git diff",
    },
    {
        "id": "ctrl-c", "label": "🛑 Przerwij (Ctrl+C)", "kind": "ctrl_c",
        "command": "", "enter": False, "variant": "danger", "title": "🛑 Przerwij (Ctrl+C)",
    },
    {
        "id": "restart-pty", "label": "🔄 Restart Sesji", "kind": "restart_pty",
        "command": "", "enter": False, "variant": "action", "title": "🔄 Restart Sesji",
    },
]


def _get_terminal_ui_config_file(workspace_root: Path | None = None) -> Path:
    """Wyznacza ścieżkę do pliku konfiguracji terminala w ukrytym katalogu .apcfg."""
    root = workspace_root or get_workspace_root()
    return resolve_apcfg_path(root, TERMINAL_UI_CONFIG_FILENAME)


def _normalize_bottom_action(raw: dict[str, Any], existing_ids: set[str]) -> dict[str, Any]:
    """Waliduje i normalizuje pojedynczy element dolnego przycisku."""
    if not isinstance(raw, dict):
        raise ValueError("Każdy element bottom_actions musi być słownikiem JSON")

    extra_keys = set(raw.keys()) - ALLOWED_ACTION_KEYS
    if extra_keys:
        raise ValueError(f"Nieznane klucze w przycisku stopki: {sorted(extra_keys)}")

    label = raw.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ValueError("Pole 'label' przycisku jest wymagane i musi być niepustym tekstem")
    clean_label = label.strip()

    kind = raw.get("kind", "command")
    if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
        raise ValueError(f"Nieprawidłowa wartość 'kind': {kind} (dozwolone: {sorted(ALLOWED_KINDS)})")

    variant = raw.get("variant")
    if variant is None:
        clean_variant = "danger" if kind == "ctrl_c" else ("action" if kind == "restart_pty" else "default")
    elif isinstance(variant, str) and variant in ALLOWED_VARIANTS:
        clean_variant = variant
    else:
        raise ValueError(f"Nieprawidłowa wartość 'variant': {variant} (dozwolone: {sorted(ALLOWED_VARIANTS)})")

    enter = raw.get("enter")
    if enter is None:
        clean_enter = kind == "command"
    elif type(enter) is bool:
        clean_enter = enter
    else:
        raise ValueError("Pole 'enter' przycisku musi być wartością logiczną (boolean)")

    command = raw.get("command")
    if kind == "command":
        if not isinstance(command, str) or not command.strip():
            raise ValueError("Pole 'command' jest wymagane i musi być niepustym tekstem dla kind='command'")
        clean_command = command.strip()
    else:
        clean_command = ""

    title = raw.get("title")
    clean_title = title.strip() if isinstance(title, str) and title.strip() else clean_label

    item_id = raw.get("id")
    if isinstance(item_id, str) and item_id.strip():
        clean_id = item_id.strip()
    else:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", clean_label.lower()).strip("-") or "action"
        candidate = slug
        idx = 1
        while candidate in existing_ids:
            candidate = f"{slug}-{idx}"
            idx += 1
        clean_id = candidate

    existing_ids.add(clean_id)
    return {
        "id": clean_id,
        "label": clean_label,
        "kind": kind,
        "command": clean_command,
        "enter": clean_enter,
        "variant": clean_variant,
        "title": clean_title,
    }


def get_terminal_ui_config(workspace_root: Path | None = None) -> dict[str, Any]:
    """Zwraca znormalizowaną konfigurację UI Web Terminala."""
    config_file = _get_terminal_ui_config_file(workspace_root)
    if not config_file.is_file():
        return {"hide_spaces_bar": False, "bottom_actions": copy.deepcopy(DEFAULT_BOTTOM_ACTIONS)}

    try:
        data = atomic_read_json(config_file)
    except Exception as e:
        logger.warning("Nie udało się odczytać pliku %s: %s", config_file, e)
        return {"hide_spaces_bar": False, "bottom_actions": copy.deepcopy(DEFAULT_BOTTOM_ACTIONS)}

    if not isinstance(data, dict):
        return {"hide_spaces_bar": False, "bottom_actions": copy.deepcopy(DEFAULT_BOTTOM_ACTIONS)}

    hide_spaces_bar = data.get("hide_spaces_bar")
    clean_hide_spaces = hide_spaces_bar if type(hide_spaces_bar) is bool else False

    raw_actions = data.get("bottom_actions")
    if not isinstance(raw_actions, list):
        clean_actions = copy.deepcopy(DEFAULT_BOTTOM_ACTIONS)
    else:
        existing_ids: set[str] = set()
        clean_actions = []
        for raw_item in raw_actions:
            if not isinstance(raw_item, dict):
                continue
            try:
                clean_actions.append(_normalize_bottom_action(raw_item, existing_ids))
            except ValueError as e:
                logger.warning("Pominięto niepoprawny przycisk w %s: %s", config_file, e)
                continue

    return {"hide_spaces_bar": clean_hide_spaces, "bottom_actions": clean_actions}


def save_terminal_ui_config(
    payload: dict[str, Any],
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Waliduje i atomowo zapisuje trwałą konfigurację UI Web Terminala."""
    if not isinstance(payload, dict):
        raise ValueError("Ciało konfiguracji musi być słownikiem JSON")

    extra_keys = set(payload.keys()) - ALLOWED_PAYLOAD_KEYS
    if extra_keys:
        raise ValueError(f"Nieznane klucze w konfiguracji terminala: {sorted(extra_keys)}")

    reset_defaults = payload.get("reset_defaults")
    if reset_defaults is not None and type(reset_defaults) is not bool:
        raise ValueError("Pole 'reset_defaults' musi być wartością logiczną (boolean)")

    if reset_defaults is True:
        clean_config = {"hide_spaces_bar": False, "bottom_actions": copy.deepcopy(DEFAULT_BOTTOM_ACTIONS)}
        atomic_write_json(_get_terminal_ui_config_file(workspace_root), clean_config)
        return copy.deepcopy(clean_config)

    current_config = get_terminal_ui_config(workspace_root)
    clean_config = copy.deepcopy(current_config)

    if "hide_spaces_bar" in payload:
        hide_val = payload["hide_spaces_bar"]
        if type(hide_val) is not bool:
            raise ValueError("Pole 'hide_spaces_bar' musi być wartością logiczną (boolean)")
        clean_config["hide_spaces_bar"] = hide_val

    if "bottom_actions" in payload:
        actions_val = payload["bottom_actions"]
        if not isinstance(actions_val, list):
            raise ValueError("Pole 'bottom_actions' musi być listą")
        existing_ids: set[str] = set()
        clean_config["bottom_actions"] = [
            _normalize_bottom_action(item, existing_ids) for item in actions_val
        ]

    atomic_write_json(_get_terminal_ui_config_file(workspace_root), clean_config)
    return copy.deepcopy(clean_config)
