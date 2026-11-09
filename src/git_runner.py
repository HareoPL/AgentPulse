"""Jedno miejsce uruchamiania gita dla skanera i ścieżki odbioru zadania (AGP-056).

- `run_git_read` — polecenia tylko do odczytu z `GIT_OPTIONAL_LOCKS=0`: `git status` nie odświeża indeksu i nie
  bierze `.git/index.lock`, więc skaner nie blokuje równoległego odbioru.
- `run_git_write` — polecenia zapisujące pod blokadą per repozytorium (jedna kolejka git na repozytorium w procesie
  AgentPulse; worktree dzielą kolejkę z repozytorium głównym, bo dzielą refy). Przy blokadzie trzymanej przez inny
  proces (`Unable to create '….lock'`) ponawia z rosnącym odstępem, a po wyczerpaniu prób rzuca `GitLockedError`
  z treścią gita.

Niezmiennik: moduł **nigdy nie usuwa** plików `*.lock` — blokadę trzyma cudzy proces, jej usunięcie grozi
uszkodzeniem indeksu (decyzja Właściciela w płocie AGP-056). Kolejka działa tylko w obrębie procesu; między
procesami (host ↔ kontener) wystarcza ponawianie.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger("agentpulse.git_runner")

__all__ = [
    "GIT_IDENTITY_KEYS",
    "GIT_IDENTITY_MISSING_REASON",
    "GIT_LOCKED_REASON",
    "LOCK_RETRY_DELAYS_S",
    "GitLockedError",
    "SignoffError",
    "apply_global_git_identity",
    "ensure_repo_git_identity",
    "git_output",
    "is_lock_error",
    "read_global_git_identity",
    "repo_write_lock",
    "run_git_read",
    "run_git_write",
    "validate_git_identity",
]

GIT_LOCKED_REASON = "git_locked"
# Odstępy między próbami zapisu: 5 prób, łącznie 3,75 s czekania (≤ 5 s wg płotu AGP-056).
LOCK_RETRY_DELAYS_S: tuple[float, ...] = (0.25, 0.5, 1.0, 2.0)
_LOCK_ERROR_RE = re.compile(r"index\.lock|Unable to create '[^']+\.lock'", re.IGNORECASE)

# Klucze `agentpulse.json` z tożsamością commitów; `docker/entrypoint.sh` (AGP-038) ustawia z nich
# `git config --global user.name/user.email` przy starcie kontenera (AGP-056: edycja w Ustawieniach GUI).
GIT_IDENTITY_KEYS: dict[str, str] = {"git_user_name": "user.name", "git_user_email": "user.email"}
GIT_IDENTITY_MAX_LEN = 200
GIT_IDENTITY_MISSING_REASON = "git_identity_missing"
# Te same zmienne, z których git składa autora i zatwierdzającego commita (`git var`).
_IDENT_VARS = ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")
_EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+$")

# Punkt wstrzyknięcia zegara (testy podmieniają na wirtualny, bez realnego czekania).
_sleep = time.sleep

_registry_guard = threading.Lock()
_repo_locks: dict[str, threading.RLock] = {}


class SignoffError(RuntimeError):
    """Błąd odbioru inny niż konflikt rebase; `reason` trafia do `signoff_error_response` (AGP-036).

    Definicja żyje tutaj, aby `GitLockedError` był `SignoffError` bez cyklu importów; `src.git_ops` re-eksportuje.
    """

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class GitLockedError(SignoffError):
    """Repozytorium zajęte przez inny proces git mimo ponowień (powód `git_locked`, AGP-056)."""

    def __init__(self, message: str, git_text: str) -> None:
        super().__init__(message, reason=GIT_LOCKED_REASON)
        self.git_text = git_text


def git_output(res: subprocess.CompletedProcess[str]) -> str:
    """Treść komunikatu gita: stderr, a gdy pusty — stdout."""
    return (res.stderr or "").strip() or (res.stdout or "").strip()


def is_lock_error(res: subprocess.CompletedProcess[str]) -> bool:
    """True, gdy polecenie padło na blokadzie pliku `*.lock` trzymanej przez inny proces."""
    if res.returncode == 0:
        return False
    return bool(_LOCK_ERROR_RE.search(f"{res.stderr or ''}\n{res.stdout or ''}"))


def _queue_key(repo: Path) -> str:
    """Klucz kolejki: wspólny katalog gita (`commondir`), żeby worktree i repozytorium główne miały jedną kolejkę."""
    dot_git = repo / ".git"
    try:
        if dot_git.is_file():
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("gitdir:"):
                gitdir = Path(raw[len("gitdir:"):].strip())
                if not gitdir.is_absolute():
                    gitdir = repo / gitdir
                commondir_file = gitdir / "commondir"
                if commondir_file.is_file():
                    common = Path(commondir_file.read_text(encoding="utf-8", errors="replace").strip())
                    return str((common if common.is_absolute() else gitdir / common).resolve())
                return str(gitdir.resolve())
        if dot_git.is_dir():
            return str(dot_git.resolve())
    except OSError as exc:
        logger.debug("Nie udało się wyznaczyć katalogu gita dla %s: %s", repo, exc)
    return str(repo.resolve())


@contextmanager
def repo_write_lock(repo: Path | str) -> Iterator[None]:
    """Blokada kolejki zapisu repozytorium (reentrant — sekwencja zapisów może ją objąć w całości)."""
    key = _queue_key(Path(repo))
    with _registry_guard:
        lock = _repo_locks.setdefault(key, threading.RLock())
    with lock:
        yield


def _run(repo: Path | str, args: Sequence[str], env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(env),
        check=False,
    )


def run_git_read(
    repo: Path | str, args: Sequence[str], extra_env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Polecenie tylko do odczytu: `GIT_OPTIONAL_LOCKS=0`, bez kolejki i bez ponowień."""
    env = {**os.environ, **(extra_env or {}), "GIT_OPTIONAL_LOCKS": "0"}
    return _run(repo, args, env)


def run_git_write(
    repo: Path | str, args: Sequence[str], extra_env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Polecenie zapisujące pod blokadą repozytorium; ponawia przy `*.lock`, po wyczerpaniu prób `GitLockedError`.

    Inne błędy gita zwraca bez zmian w `CompletedProcess` — ocenę zostawia wywołującemu.
    """
    env = {**os.environ, **(extra_env or {})}
    delays = LOCK_RETRY_DELAYS_S
    with repo_write_lock(repo):
        res = _run(repo, args, env)
        for attempt, delay in enumerate(delays, start=2):
            if not is_lock_error(res):
                return res
            logger.info("git %s w %s: blokada innego procesu, próba %d za %.2f s", " ".join(args), repo, attempt, delay)
            _sleep(delay)
            res = _run(repo, args, env)
    if not is_lock_error(res):
        return res
    text = git_output(res)
    logger.warning("git %s w %s: repozytorium zajęte po %d próbach: %s", " ".join(args), repo, len(delays) + 1, text)
    raise GitLockedError(
        f"Repozytorium {Path(repo).name} zajęte przez inny proces git (git {' '.join(args)}): {text}",
        git_text=text,
    )


def read_global_git_identity(cwd: Path | str) -> dict[str, str | None]:
    """Bieżące `git config --global user.name/user.email` procesu (tylko do odczytu, brak ⇒ `None`)."""
    identity: dict[str, str | None] = {}
    for config_key, git_key in GIT_IDENTITY_KEYS.items():
        try:
            res = run_git_read(cwd, ["config", "--global", "--get", git_key])
            value = (res.stdout or "").strip() if res.returncode == 0 else ""
        except OSError as exc:
            logger.debug("Nie udało się odczytać git config --global %s: %s", git_key, exc)
            value = ""
        identity[config_key] = value or None
    return identity


def validate_git_identity(body: Mapping[str, object]) -> str | None:
    """Walidacja pól tożsamości z `POST /api/config` na granicy systemu; `None` = poprawne lub nieobecne."""
    for key in GIT_IDENTITY_KEYS:
        if key not in body:
            continue
        value = body[key]
        if not isinstance(value, str):
            return f"Pole {key} musi być tekstem."
        text = value.strip()
        if len(text) > GIT_IDENTITY_MAX_LEN or any(ord(ch) < 32 for ch in value):
            return f"Pole {key}: maksymalnie {GIT_IDENTITY_MAX_LEN} znaków, bez znaków sterujących."
        if key == "git_user_email" and text and not _EMAIL_RE.match(text):
            return "Pole git_user_email musi być adresem e-mail (np. jan@example.com)."
    return None


def apply_global_git_identity(cwd: Path | str, values: Mapping[str, object]) -> dict[str, object]:
    """Ustawia od razu `git config --global user.name/user.email` z zapisanych pól (AGP-056 (C)).

    Reguła jak w `docker/entrypoint.sh`: tylko niepusta wartość i tylko przy różnicy; pusta = „bez zmian”
    (bez `--unset`). Błąd gita nie jest wyjątkiem — zwraca `applied: False` i `warning` z treścią gita,
    bo plik `agentpulse.json` jest już zapisany.
    """
    current = read_global_git_identity(cwd)
    changed: list[str] = []
    errors: list[str] = []
    for config_key, git_key in GIT_IDENTITY_KEYS.items():
        raw = values.get(config_key)
        wanted = raw.strip() if isinstance(raw, str) else ""
        if not wanted or wanted == current.get(config_key):
            continue
        try:
            res = run_git_write(cwd, ["config", "--global", git_key, wanted])
        except GitLockedError as exc:
            errors.append(f"git config --global {git_key}: {exc.git_text}")
            continue
        if res.returncode == 0:
            changed.append(git_key)
            logger.info("git config --global %s ustawione z Ustawień GUI", git_key)
        else:
            errors.append(f"git config --global {git_key}: {git_output(res)}")
    warning = "; ".join(errors) or None
    if warning:
        logger.warning("Nie udało się ustawić tożsamości gita: %s", warning)
    return {"applied": not errors, "changed": changed, "warning": warning, "git_identity": read_global_git_identity(cwd)}


def ensure_repo_git_identity(repo: Path | str) -> None:
    """Przed pierwszą operacją git odbioru: git musi znać autora i zatwierdzającego (AGP-056 (D3)).

    Wyrocznią jest `git var GIT_AUTHOR_IDENT` / `GIT_COMMITTER_IDENT` — ta sama reguła, której używają
    `commit` i `rebase` (konfiguracja repozytorium, globalna, zmienne środowiskowe, `user.useConfigOnly`).
    Brak ⇒ `SignoffError(git_identity_missing)` bez żadnej zmiany w repozytorium.
    """
    for var in _IDENT_VARS:
        res = run_git_read(repo, ["var", var])
        if res.returncode == 0:
            continue
        missing = [git_key for git_key in GIT_IDENTITY_KEYS.values() if run_git_read(repo, ["config", "--get", git_key]).returncode != 0]
        keys = " / ".join(missing) if missing else "user.name / user.email"
        raise SignoffError(
            f"Brak tożsamości gita ({keys}) w repozytorium {Path(repo).name} — odbiór nie wykonał żadnej operacji git. "
            f"Ustaw nazwę i e-mail do commitów w Ustawieniach → Git / Tożsamość. Git: {git_output(res)}",
            reason=GIT_IDENTITY_MISSING_REASON,
        )
