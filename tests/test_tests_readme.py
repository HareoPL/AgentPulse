"""Parzystość `tests/README.md` z katalogiem `tests/` i strażnikiem terminala (AGP-098).

Wyrocznia: `GUARDED_MODULES` z `tests/conftest.py` i układ katalogu na dysku (niezależne od treści README).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import GUARDED_MODULES

TESTS_DIR = Path(__file__).resolve().parent
README = TESTS_DIR / "README.md"


@pytest.fixture(scope="module")
def readme_text() -> str:
    return README.read_text(encoding="utf-8")


@pytest.mark.parametrize("module", GUARDED_MODULES)
def test_readme_lists_every_guarded_module(readme_text: str, module: str) -> None:
    assert f"`{module}`" in readme_text, f"tests/README.md nie wymienia modułu strażnika {module}"


def _subdirectories() -> list[str]:
    return sorted(p.name for p in TESTS_DIR.iterdir() if p.is_dir() and p.name != "__pycache__" and not p.name.startswith("."))


@pytest.mark.parametrize("name", _subdirectories())
def test_readme_table_lists_every_subdirectory(readme_text: str, name: str) -> None:
    assert f"| `{name}/` |" in readme_text, f"tabela podkatalogów w tests/README.md nie ma wiersza `{name}/`"


def test_readme_has_no_fill_in_placeholders(readme_text: str) -> None:
    assert "<!-- WYPEŁNIJ" not in readme_text
