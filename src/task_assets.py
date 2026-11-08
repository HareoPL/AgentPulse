"""Obsługa serwowania assetów graficznych powiązanych z zadaniami (AGP-065).

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Bezpieczeństwo: blokada path traversal (is_relative_to), biała lista rozszerzeń
- Standardowe nagłówki Content-Security-Policy i X-Content-Type-Options
- Rozmiar modułu poniżej 400 linii
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("agentpulse.task_assets")

ALLOWED_IMAGE_EXTENSIONS: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}


class AssetSecurityError(PermissionError):
    """Zgłaszany przy próbie path traversal lub nieautoryzowanego dostępu."""


class AssetMediaTypeError(ValueError):
    """Zgłaszany przy próbie pobrania pliku o niedozwolonym rozszerzeniu."""


class AssetNotFoundError(FileNotFoundError):
    """Zgłaszany, gdy żądany plik assetu nie istnieje na dysku."""


def resolve_asset_file(repo_path: Path | str, relative_path: str) -> tuple[Path, str]:
    """Weryfikuje i rozwiązuje ścieżkę assetu wewnątrz katalogu bazowego repozytorium.

    Zwraca krotkę (bezwzględna_ścieżka_pliku, mime_type).
    Podnosi AssetSecurityError (403), AssetMediaTypeError (415) lub AssetNotFoundError (404).
    """
    clean_rel = (relative_path or "").strip()
    if not clean_rel:
        raise AssetNotFoundError("Ścieżka assetu nie może być pusta.")

    norm_rel = clean_rel.replace("\\", "/")
    # Blokada jawnych ścieżek bezwzględnych POSIX/Windows
    if clean_rel.startswith("/") or clean_rel.startswith("\\") or (len(clean_rel) > 1 and clean_rel[1] == ":"):
        raise AssetSecurityError(f"Ścieżka bezwzględna jest niedozwolona: {clean_rel}")

    # Blokada wychodzenia przez .. w segmentach ścieżki
    segments = norm_rel.split("/")
    if ".." in segments:
        raise AssetSecurityError(f"Niedozwolony path traversal ('..'): {clean_rel}")

    base_dir = Path(repo_path).resolve()
    if not base_dir.is_dir():
        raise AssetNotFoundError(f"Katalog bazowy repozytorium nie istnieje: {base_dir}")

    target_file = (base_dir / clean_rel).resolve()
    try:
        is_safe = target_file.is_relative_to(base_dir)
    except AttributeError:
        # Fallback dla starszych wersji Pythona bez is_relative_to
        try:
            target_file.relative_to(base_dir)
            is_safe = True
        except ValueError:
            is_safe = False

    if not is_safe:
        raise AssetSecurityError(f"Ścieżka '{clean_rel}' wykracza poza katalog bazowy {base_dir}")

    ext = target_file.suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise AssetMediaTypeError(
            f"Niedozwolone rozszerzenie pliku '{ext}'. Dozwolone formaty graficzne: "
            f"{', '.join(sorted(ALLOWED_IMAGE_EXTENSIONS.keys()))}"
        )

    if not target_file.is_file():
        raise AssetNotFoundError(f"Plik assetu nie istnieje: {clean_rel}")

    mime_type = ALLOWED_IMAGE_EXTENSIONS[ext]
    return target_file, mime_type


def get_asset_bytes_and_headers(repo_path: Path | str, relative_path: str) -> tuple[bytes, dict[str, str]]:
    """Odczytuje zawartość pliku graficznego oraz przygotowuje bezpieczne nagłówki HTTP."""
    file_path, mime_type = resolve_asset_file(repo_path, relative_path)
    data = file_path.read_bytes()

    headers = {
        "Content-Type": mime_type,
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "public, max-age=3600",
    }
    return data, headers
