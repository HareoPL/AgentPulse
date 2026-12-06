"""Testy AGP-192: błąd przetwarzania historii commitów daje wynik częściowy albo `False`, nie wyjątek.

Wyrocznia: zachowanie sprzed `AGP-174` (`e0b2bed^:src/scanner.py:287-327`, `:336-358`) i płot `docs/tasks/AGP-192.md` pkt 4.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.api.scan import commit_map

_ENTRIES = [
    ("feat: a\n\nRefs: AGP-001\n", ["src/a.py"]),
    ("feat: b\n\nRefs: AGP-002\n", ["src/b.py"]),
]


def test_l_error_in_event_extraction_returns_partial_map(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commit_map, "read_commit_log_entries", lambda *a, **k: iter(_ENTRIES))
    real = commit_map.extract_verification_events
    calls: list[str] = []

    def _extract(body: str) -> list[str]:
        calls.append(body)
        if len(calls) == 2:
            raise ValueError("uszkodzony commit")
        return real(body)

    monkeypatch.setattr(commit_map, "extract_verification_events", _extract)

    result = commit_map.scan_commit_ticket_map(Path("."))

    assert list(result) == ["AGP-001"]
    assert result["AGP-001"]["has_impl"] is True


def test_m_error_in_has_implementation_commits_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commit_map, "read_ticket_commit_log_entries", lambda *a, **k: iter(_ENTRIES))

    def _boom(path: str) -> bool:
        raise ValueError("uszkodzona ścieżka")

    monkeypatch.setattr(commit_map, "is_fence_or_backlog_path", _boom)

    assert commit_map.has_implementation_commits(Path("."), "AGP-001") is False
