"""Testy sekretu instancji (`src/adapters/instance_token.py`, D-19, AGP-104) — wyrocznia (e)."""
from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

import pytest

from src.adapters.instance_token import load_or_create_token, read_token


def test_missing_file_creates_secret_with_mode_0600(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / ".apcfg" / "instance_token"
    with caplog.at_level(logging.DEBUG, logger="agentpulse.security"):
        token = load_or_create_token(path)
    assert len(token) >= 43
    assert path.read_text(encoding="utf-8").strip() == token
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (tmp_path / ".apcfg" / "instance_token.tmp").exists()
    assert str(path) in caplog.text
    assert token not in caplog.text


def test_mode_0600_does_not_depend_on_umask(tmp_path: Path) -> None:
    previous = os.umask(0)
    try:
        path = tmp_path / "instance_token"
        load_or_create_token(path)
    finally:
        os.umask(previous)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_second_start_reads_existing_secret_without_change(tmp_path: Path) -> None:
    path = tmp_path / "instance_token"
    first = load_or_create_token(path)
    mtime = path.stat().st_mtime_ns
    assert load_or_create_token(path) == first
    assert path.stat().st_mtime_ns == mtime
    assert read_token(path) == first


def test_existing_secret_written_by_owner_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "instance_token"
    path.write_text("sekret-wlasciciela-fikcyjny\n", encoding="utf-8")
    assert load_or_create_token(path) == "sekret-wlasciciela-fikcyjny"
    assert path.read_text(encoding="utf-8") == "sekret-wlasciciela-fikcyjny\n"


def test_empty_file_is_replaced_by_new_secret(tmp_path: Path) -> None:
    path = tmp_path / "instance_token"
    path.write_text("  \n", encoding="utf-8")
    assert read_token(path) is None
    token = load_or_create_token(path)
    assert token and read_token(path) == token


def test_read_token_never_creates_file(tmp_path: Path) -> None:
    path = tmp_path / "instance_token"
    assert read_token(path) is None
    assert not path.exists()


def test_two_instances_get_different_secrets(tmp_path: Path) -> None:
    assert load_or_create_token(tmp_path / "a") != load_or_create_token(tmp_path / "b")
