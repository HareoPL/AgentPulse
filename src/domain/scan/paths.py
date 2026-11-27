"""Czysta logika domenowa klasyfikacji ścieżek płotu, nakładania ścieżek i zależności (AGP-174)."""
from __future__ import annotations

from src.task_dependencies import parse_dependencies


def is_fence_or_backlog_path(file_path: str) -> bool:
    """Sprawdza, czy ścieżka dotyczy wyłącznie pliku płotu zadania, backlogu, changeloga lub decyzji architektonicznych."""
    norm = file_path.replace("\\", "/").strip().lstrip("./")
    norm_lower = norm.lower()
    return (
        norm.startswith("docs/tasks/")
        or norm.startswith("docs/plans/")
        or norm_lower in ("docs/changelog.md", "docs/decisions.md")
    )


def extract_task_dependencies(text: str) -> list[str]:
    """Zwraca zależności z nagłówka '> **Wymaga:** <TICKET-1, TICKET-2>' (nakładka na `parse_dependencies`, AGP-063).

    Pusta lista dla braku pola lub wartości 'brak', 'none', '-', 'n/a'; objaśnienia i samoodwołanie pomijane.
    """
    return parse_dependencies(text).tickets


def normalize_fence_path(path_str: str) -> str:
    """Normalizuje ścieżkę z sekcji dozwolonych ścieżek płotu do jednolitej postaci POSIX."""
    p = path_str.strip().strip("`").replace(r"\.", ".").replace("\\", "/")
    return p.strip("/")


def is_metadata_path(norm_path: str) -> bool:
    """Sprawdza, czy ścieżka jest wspólnym plikiem metadanych pomijanym w analizie kolizji."""
    p_lower = norm_path.lower()
    if p_lower in ("docs/plans/backlog.md", "docs/changelog.md"):
        return True
    return p_lower.startswith("docs/tasks/") and p_lower.endswith(".md")


def _filter_comparable_paths(paths: list[str]) -> list[str]:
    """Normalizuje i filtruje ścieżki płotu, odrzucając puste oraz pliki metadanych."""
    return [
        norm.lower()
        for p in paths
        if (norm := normalize_fence_path(p)) and not is_metadata_path(norm)
    ]


def _single_paths_overlap(p1_lower: str, p2_lower: str) -> bool:
    """Sprawdza, czy dwie znormalizowane ścieżki (małe litery) są równe lub jedna jest prefiksem katalogu drugiej."""
    return (
        p1_lower == p2_lower
        or p2_lower.startswith(p1_lower + "/")
        or p1_lower.startswith(p2_lower + "/")
    )


def paths_overlap(paths1: list[str], paths2: list[str]) -> bool:
    """Sprawdza, czy dwa zbiory ścieżek nakładają się na siebie (z pominięciem plików metadanych)."""
    filtered1 = _filter_comparable_paths(paths1)
    filtered2 = _filter_comparable_paths(paths2)
    return any(_single_paths_overlap(p1, p2) for p1 in filtered1 for p2 in filtered2)
