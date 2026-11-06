"""Testy wykrywania modeli Claude Code i agy w Globalnym Panelu Ustawień (AGP-031).

Wyrocznia: specyfikacja aliasów Claude Code (`claude --model <alias>`) oraz format Anthropic
`GET /v1/models` (`data[].id`, `data[].display_name`). Sieć jest zawsze zamockowana (pr-safe).
"""
from __future__ import annotations

import io
import json
import logging
import urllib.error
from typing import Any

import pytest

from src import launcher
from src.launcher import discover_available_models, fetch_available_models

ALIASES = {"default", "opus", "sonnet", "haiku", "opusplan", "sonnet[1m]", "opus[1m]"}
FAKE_KEY = "sk-ant-test-SECRET-123"


class _FakeResponse(io.BytesIO):
    """Minimalna odpowiedź HTTP zgodna z kontekstem `with urlopen(...)`."""

    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        super().__init__(json.dumps(payload).encode("utf-8"))
        self.status = status

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Domyślnie brak klucza i blokada sieci — test sam włącza mock, jeśli go potrzebuje."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def _forbidden(*_a: object, **_k: object) -> None:
        raise AssertionError("Nieoczekiwane wywołanie sieci w teście")

    monkeypatch.setattr(launcher.urllib.request, "urlopen", _forbidden)


def test_a_no_api_key_returns_aliases_and_current_family() -> None:
    models, source = discover_available_models("claude")
    ids = [m["id"] for m in models]
    assert source == "static"
    assert ids[: len(ALIASES)] == [m["id"] for m in launcher.CLAUDE_MODEL_ALIASES], "aliasy muszą być na początku"
    assert ALIASES.issubset(ids)
    assert "claude-opus-5-5" in ids and "claude-fable-5-1" in ids
    assert not any(i.startswith("claude-3") for i in ids), "wycofane modele 3.x nie mogą wracać"
    assert len(ids) == len(set(ids))
    assert fetch_available_models("claude") == models


def test_b_api_models_merged_without_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    captured: dict[str, Any] = {}

    def _fake_urlopen(req: Any, timeout: float) -> _FakeResponse:
        captured["headers"] = {k.lower(): v for k, v in req.header_items()}
        captured["url"] = req.full_url
        captured["timeout"] = timeout
        return _FakeResponse({"data": [
            {"id": "claude-opus-5-5", "display_name": "Claude Opus 5.5"},
            {"id": "claude-opus-6-0", "display_name": "Claude Opus 6"},
        ], "has_more": False})

    monkeypatch.setattr(launcher.urllib.request, "urlopen", _fake_urlopen)
    models, source = discover_available_models("claude")
    ids = [m["id"] for m in models]
    assert source == "api"
    assert "claude-opus-6-0" in ids, "model z API musi zostać scalony z listą"
    assert ids.count("claude-opus-5-5") == 1
    assert next(m for m in models if m["id"] == "claude-opus-6-0")["name"] == "Claude Opus 6"
    assert captured["url"].startswith("https://api.anthropic.com/v1/models")
    assert captured["headers"]["x-api-key"] == FAKE_KEY
    assert captured["headers"]["anthropic-version"]
    assert captured["timeout"] <= 5


@pytest.mark.parametrize("error", [
    urllib.error.HTTPError("https://api.anthropic.com/v1/models", 401, "Unauthorized", {}, None),  # type: ignore[arg-type]
    TimeoutError("timed out"),
    urllib.error.URLError("no route"),
])
def test_c_api_failure_falls_back_to_static(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)

    def _failing(*_a: object, **_k: object) -> None:
        raise error

    monkeypatch.setattr(launcher.urllib.request, "urlopen", _failing)
    with caplog.at_level(logging.WARNING, logger="agentpulse.launcher"):
        models, source = discover_available_models("claude")
    assert source == "static"
    assert "claude-opus-5-5" in [m["id"] for m in models]
    assert caplog.records, "błąd API musi zostać zalogowany jako warning"
    assert FAKE_KEY not in caplog.text, "klucz API nie może trafić do logów"


def test_c_non_200_status_falls_back_to_static(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setattr(launcher.urllib.request, "urlopen", lambda *_a, **_k: _FakeResponse({"data": []}, status=500))
    assert discover_available_models("claude")[1] == "static"


def test_d_extra_models_appended_at_end() -> None:
    extra = {
        "claude": [{"id": "claude-private-x", "name": "Model prywatny"}, {"id": "opus", "name": "duplikat"}, {"id": ""}],
        "agy": [{"id": "gemini-extra"}],
    }
    models, source = discover_available_models("claude", extra)
    assert source == "static+config"
    assert models[-1] == {"id": "claude-private-x", "name": "Model prywatny"}
    assert [m["id"] for m in models].count("opus") == 1
    assert "gemini-extra" not in [m["id"] for m in models]


def test_d_extra_models_for_agy_and_invalid_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher.shutil, "which", lambda _cmd: None)
    models, source = discover_available_models("agy", {"agy": [{"id": "gemini-extra"}]})
    assert source == "static+config"
    assert models[-1] == {"id": "gemini-extra", "name": "gemini-extra"}
    assert discover_available_models("agy", {"agy": "nie-lista"})[1] == "static"
    assert discover_available_models("claude", {"claude": [{"id": "opus"}]})[1] == "static", "same duplikaty nie zmieniają źródła"
