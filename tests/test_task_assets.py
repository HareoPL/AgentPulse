"""Testy jednostkowe i bezpieczeństwa serwowania assetów graficznych (AGP-065)."""
from __future__ import annotations

from pathlib import Path
import pytest

from src.task_assets import (
    ALLOWED_IMAGE_EXTENSIONS,
    AssetMediaTypeError,
    AssetNotFoundError,
    AssetSecurityError,
    get_asset_bytes_and_headers,
    resolve_asset_file,
)


def test_resolve_and_serve_valid_png_and_svg(tmp_path: Path):
    """Poprawne rozwiązywanie i pobieranie plików .png i .svg z nagłówkami CSP."""
    repo = tmp_path / "TestRepo"
    assets_dir = repo / "docs" / "tasks" / "images"
    assets_dir.mkdir(parents=True)

    png_file = assets_dir / "diagram.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-data")

    svg_file = assets_dir / "arch.svg"
    svg_file.write_text("<svg><text>Arch</text></svg>", encoding="utf-8")

    path_png, mime_png = resolve_asset_file(repo, "docs/tasks/images/diagram.png")
    assert path_png == png_file.resolve()
    assert mime_png == "image/png"

    data_png, headers_png = get_asset_bytes_and_headers(repo, "docs/tasks/images/diagram.png")
    assert data_png.startswith(b"\x89PNG")
    assert headers_png["Content-Type"] == "image/png"
    assert "default-src 'none'" in headers_png["Content-Security-Policy"]
    assert headers_png["X-Content-Type-Options"] == "nosniff"

    data_svg, headers_svg = get_asset_bytes_and_headers(repo, "docs/tasks/images/arch.svg")
    assert b"<svg>" in data_svg
    assert headers_svg["Content-Type"] == "image/svg+xml"


def test_reject_path_traversal(tmp_path: Path):
    """Próby wyjścia poza katalog repozytorium (path traversal) podnoszą AssetSecurityError."""
    repo = tmp_path / "MyRepo"
    repo.mkdir(parents=True)
    secret_file = tmp_path / "secrets.env"
    secret_file.write_text("API_KEY=secret", encoding="utf-8")

    traversal_paths = [
        "../secrets.env",
        "../../etc/passwd",
        r"..\secrets.env",
        "/etc/passwd",
        r"C:\Windows\System32\drivers\etc\hosts",
        "docs/../../secrets.env",
    ]
    for bad_path in traversal_paths:
        with pytest.raises(AssetSecurityError):
            resolve_asset_file(repo, bad_path)


def test_reject_disallowed_extensions(tmp_path: Path):
    """Niedozwolone rozszerzenia (np. .py, .json, .sh, .exe) podnoszą AssetMediaTypeError (415)."""
    repo = tmp_path / "MyRepo"
    repo.mkdir(parents=True)
    bad_code = repo / "script.py"
    bad_code.write_text("print('hello')", encoding="utf-8")

    bad_json = repo / "config.json"
    bad_json.write_text("{}", encoding="utf-8")

    for bad in ["script.py", "config.json"]:
        with pytest.raises(AssetMediaTypeError):
            resolve_asset_file(repo, bad)


def test_asset_not_found(tmp_path: Path):
    """Brakujący plik podnosi AssetNotFoundError (404)."""
    repo = tmp_path / "MyRepo"
    repo.mkdir(parents=True)

    with pytest.raises(AssetNotFoundError):
        resolve_asset_file(repo, "docs/tasks/images/missing.png")

    with pytest.raises(AssetNotFoundError):
        resolve_asset_file(repo, "")
