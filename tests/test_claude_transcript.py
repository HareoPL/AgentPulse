"""Testy adaptera odczytu transkryptu sesji `claude` (src/adapters/claude_transcript.py, AGP-137).

Wyrocznia: układ plików Claude Code `~/.claude/projects/<katalog>/<agent_session>.jsonl` (sonda Planisty 2026-11-18),
katalog tymczasowy jako katalog główny; rekordy zapisane przez `json.dumps` (drugi koniec kanału).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from src.adapters.claude_transcript import TAIL_BYTES, find_transcript, read_session_records

SESSION = "5b0f6a2e-1c3d-4e5f-8a9b-0c1d2e3f4a5b"  # identyfikator fikcyjny


def write_jsonl(path: Path, records: list[dict], *, extra: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records) + extra, encoding="utf-8")
    return path


def test_finds_file_by_session_id_in_project_dir(tmp_path: Path) -> None:
    target = write_jsonl(tmp_path / "-workspace-Repo" / f"{SESSION}.jsonl", [{"type": "user", "n": 1}])
    write_jsonl(tmp_path / "-workspace-Other" / "inna-sesja.jsonl", [{"type": "user"}])
    assert find_transcript(SESSION, tmp_path) == target
    assert read_session_records(SESSION, tmp_path) == [{"type": "user", "n": 1}]


def test_several_matches_newest_by_mtime_wins(tmp_path: Path) -> None:
    old = write_jsonl(tmp_path / "a" / f"{SESSION}.jsonl", [{"type": "user", "src": "old"}])
    new = write_jsonl(tmp_path / "b" / f"{SESSION}.jsonl", [{"type": "user", "src": "new"}])
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))
    assert read_session_records(SESSION, tmp_path) == [{"type": "user", "src": "new"}]


def test_symlinked_file_and_dir_are_skipped(tmp_path: Path) -> None:
    outside = write_jsonl(tmp_path / "outside" / f"{SESSION}.jsonl", [{"type": "user"}])
    root = tmp_path / "root"
    (root / "proj").mkdir(parents=True)
    (root / "proj" / f"{SESSION}.jsonl").symlink_to(outside)
    (root / "linked-dir").symlink_to(outside.parent, target_is_directory=True)
    assert find_transcript(SESSION, root) is None
    assert read_session_records(SESSION, root) is None


def test_reads_only_tail_and_skips_cut_first_line(tmp_path: Path) -> None:
    filler = {"type": "user", "pad": "x" * 1000}
    count = TAIL_BYTES // 1000 + 50
    records = [dict(filler, i=i) for i in range(count)] + [{"type": "assistant", "last": True}]
    write_jsonl(tmp_path / "p" / f"{SESSION}.jsonl", records)
    got = read_session_records(SESSION, tmp_path)
    assert got is not None and got[-1] == {"type": "assistant", "last": True}
    assert all(r.get("type") in ("user", "assistant") for r in got)
    assert got[0]["i"] > 0, "początek pliku spoza ostatnich 256 KiB nie jest czytany"
    assert sum(len(json.dumps(r)) + 1 for r in got) <= TAIL_BYTES


def test_damaged_line_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "p" / f"{SESSION}.jsonl"
    write_jsonl(path, [{"type": "user", "n": 1}], extra='{"type": "assist\n[1, 2]\n{"type": "assistant", "n": 2}\n')
    assert read_session_records(SESSION, tmp_path) == [{"type": "user", "n": 1}, {"type": "assistant", "n": 2}]


def test_missing_file_or_root_is_none(tmp_path: Path) -> None:
    assert read_session_records(SESSION, tmp_path) is None
    assert read_session_records(SESSION, tmp_path / "brak") is None
    assert read_session_records(None, tmp_path) is None


@pytest.mark.parametrize("bad", ["../x", "a/b", "..", "*", "?", "[a]", "a" * 65, "", "sesja.jsonl"])
def test_invalid_session_id_is_none(tmp_path: Path, bad: str) -> None:
    write_jsonl(tmp_path / "p" / "a.jsonl", [{"type": "user"}])
    write_jsonl(tmp_path / "x.jsonl", [{"type": "user"}])
    assert find_transcript(bad, tmp_path) is None
    assert read_session_records(bad, tmp_path) is None
