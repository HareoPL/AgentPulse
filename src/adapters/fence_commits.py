"""Adapter I/O gita sprawdzający zacommitowanie plików płotów w gałęzi bazowej (AGP-139, D-28).

Porównuje bloby plików zadań na dysku (`git hash-object -- <ścieżki>`) z blobami zapisanymi
w gałęzi bazowej (`main` lub `master`, `git ls-tree <baza> -- docs/tasks/`). Wszystkie
odczyty gita przechodzą przez `run_git_read` (`GIT_OPTIONAL_LOCKS=0`).
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from src.git_runner import run_git_read

__all__ = ["uncommitted_fences"]


def _choose_base_branch(repo: Path) -> str | None:
    """Zwraca `main`, gdy istnieje `refs/heads/main`, inaczej `master`, gdy istnieje, albo `None`."""
    res = run_git_read(
        repo,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads/main", "refs/heads/master"],
    )
    if res.returncode != 0:
        return None
    branches = {line.strip() for line in (res.stdout or "").splitlines() if line.strip()}
    if "main" in branches:
        return "main"
    if "master" in branches:
        return "master"
    return None


def _relative_repo_paths(repo: Path, files: Sequence[Path]) -> list[str] | None:
    """Przelicza ścieżki plików na ścieżki względne POSIX od korzenia repozytorium."""
    repo_resolved = repo.resolve()
    rel_paths: list[str] = []
    for file_path in files:
        candidate = Path(file_path)
        try:
            rel_paths.append(candidate.relative_to(repo).as_posix())
        except ValueError:
            try:
                rel_paths.append(candidate.resolve().relative_to(repo_resolved).as_posix())
            except ValueError:
                return None
    return rel_paths


def _parse_ls_tree_blobs(stdout: str) -> dict[str, str]:
    """Parsuje wynik `git ls-tree` do mapy `ścieżka_względna -> sha_bloba`."""
    blobs: dict[str, str] = {}
    for line in stdout.splitlines():
        if "\t" not in line:
            continue
        meta, tree_path = line.split("\t", 1)
        parts = meta.split()
        if len(parts) >= 3 and parts[1] == "blob":
            blobs[tree_path.strip()] = parts[2]
    return blobs


def _read_base_blobs(repo: Path, base: str) -> dict[str, str] | None:
    """Odczytuje bloby `docs/tasks/` z gałęzi bazowej `base` jednym wywołaniem `git ls-tree`."""
    res_tree = run_git_read(repo, ["ls-tree", base, "--", "docs/tasks/"])
    if res_tree.returncode != 0:
        return None
    return _parse_ls_tree_blobs(res_tree.stdout or "")


def _read_disk_hashes(repo: Path, rel_paths: Sequence[str]) -> list[str] | None:
    """Oblicza bloby wskazanych plików na dysku jednym wywołaniem `git hash-object -- <ścieżki>`."""
    res_hash = run_git_read(repo, ["hash-object", "--", *rel_paths])
    if res_hash.returncode != 0:
        return None
    hashes = [line.strip() for line in (res_hash.stdout or "").splitlines() if line.strip()]
    return hashes if len(hashes) == len(rel_paths) else None


def _diff_filenames(
    files: Sequence[Path], rel_paths: Sequence[str], disk_hashes: Sequence[str], base_blobs: dict[str, str]
) -> frozenset[str]:
    """Zwraca zbiór nazw plików, których hash na dysku różni się od bloba w gałęzi bazowej."""
    return frozenset(
        Path(file_path).name
        for file_path, rel_path, disk_sha in zip(files, rel_paths, disk_hashes)
        if base_blobs.get(rel_path) != disk_sha
    )


def uncommitted_fences(repo: Path, files: Sequence[Path]) -> frozenset[str] | None:
    """Zwraca nazwy plików (`Path.name`) z `files`, których blob na dysku różni się od gałęzi bazowej.

    - Pusta sekwencja `files` zwraca `frozenset()` bez wywołania gita.
    - Katalog bez `.git`, brak `refs/heads/main` i `refs/heads/master` lub błąd gita zwraca `None`.
    """
    if not files:
        return frozenset()
    repo_path = Path(repo)
    if not (repo_path / ".git").exists():
        return None
    rel_paths = _relative_repo_paths(repo_path, files)
    base = _choose_base_branch(repo_path) if rel_paths else None
    if not rel_paths or not base:
        return None
    base_blobs = _read_base_blobs(repo_path, base)
    disk_hashes = _read_disk_hashes(repo_path, rel_paths) if base_blobs is not None else None
    if base_blobs is None or disk_hashes is None:
        return None
    return _diff_filenames(files, rel_paths, disk_hashes, base_blobs)
