"""AGP-246: monit `Herder>` pulpitu Zarządcy nie przekazuje nieznanego wpisu do powłoki.

Pętla `run_herder_tui()` z atrapą wejścia (`builtins.input`), atrapą `render_herder_dashboard` i atrapą
`subprocess.run` — bez sieci i bez prawdziwych procesów.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src import herder_tui


def _run_tui(inputs: list[str], tmp_path: Path) -> MagicMock:
    """Uruchamia pętlę pulpitu na podanych wpisach i zwraca atrapę `subprocess.run`."""
    fake_run = MagicMock(return_value=MagicMock(returncode=0))
    with patch("src.herder_tui.render_herder_dashboard", return_value="[pulpit]\r\n"), \
            patch("builtins.input", side_effect=inputs), \
            patch("src.herder_tui.subprocess.run", fake_run), \
            patch("src.herder_tui.shutil.which", return_value="/bin/bash"), \
            patch("src.herder_tui.herdr_ops.get_workspace_root", return_value=tmp_path):
        herder_tui.run_herder_tui()
    return fake_run


def test_unknown_entry_runs_nothing_and_hints_bash_option(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """(i) Wpis spoza skrótów (`echo PWNED > /tmp/x`) nie uruchamia procesu, a wyjście podpowiada `[4/bash]`."""
    fake_run = _run_tui(["echo PWNED > /tmp/x", "", "q"], tmp_path)

    fake_run.assert_not_called()
    out = capsys.readouterr().out
    assert "[4/bash]" in out
    assert "echo PWNED > /tmp/x" in out


def test_bash_option_runs_subshell_as_list_without_shell(tmp_path: Path) -> None:
    """(ii) Opcja `4` uruchamia podpowłokę raz: lista jako pierwszy argument, bez `shell`."""
    fake_run = _run_tui(["4", "q"], tmp_path)

    assert fake_run.call_count == 1
    args, kwargs = fake_run.call_args
    assert args[0] == ["/bin/bash"]
    assert "shell" not in kwargs
