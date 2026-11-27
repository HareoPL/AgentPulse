"""Testy pamięci wyniku skanu i jednego przejścia historii Git (AGP-057).

Wyrocznia (prawdziwy git na `tmp_path`, licznik wywołań `subprocess.run`, zero `sleep`):
- (a) `scan_tasks` repozytorium z 30 płotami i wierszami backlogu ⇒ dokładnie jedno `git log`.
- (b) Parzystość `status`, `blocked_by`, `has_dependency_cycle`, `path_conflicts_with`, `worktree_path`
  dla wszystkich 8 przypadków brzegowych względem wartości referencyjnych sprzed zmiany.
- (c) Drugi skan bez zmian ⇒ zero `git log`; nowy commit, nowa gałąź, edycja płotu (bez commitu,
  także przy tym samym rozmiarze bajtowym — zmiana `mtime_ns`), edycja backlogu, `git worktree add`
  oraz jawne `invalidate` ⇒ ponowny skan.
- (d) `parse_task_file` przy ciepłej pamięci ⇒ zero `git log`, wynik równy zimnemu.
- (e) Pięć wątków (`threading.Barrier(5)`) przy zimnej pamięci ⇒ dokładnie jeden skan.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import src.api.scan.tasks as scan_tasks_mod
from src.fence_parser import parse_task_file
from src.scan_cache import compute_repo_fingerprint, invalidate, peek_cached_tasks
from src.scanner import scan_tasks


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test Agent")
    _git(repo, "config", "user.email", "agent@example.com")
    (repo / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "plans").mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(parents=True, exist_ok=True)


def _bump_mtime_ns(path: Path, delta_ns: int = 2_000_000_000) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + delta_ns))


class _GitLogCounter:
    """Licznik wywołań `git ... log ...` w `subprocess.run`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[list[str]] = []
        self._orig = subprocess.run
        monkeypatch.setattr(subprocess, "run", self._wrap)

    def _wrap(self, cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, list) and cmd and cmd[0] == "git" and "log" in cmd:
            self.calls.append([str(x) for x in cmd])
        return self._orig(cmd, *args, **kwargs)

    def reset(self) -> None:
        self.calls.clear()


# (a) 30 płotów + wiersze backlogu ⇒ dokładnie jedno wywołanie `git log`
def test_a_scan_tasks_30_fences_and_backlog_runs_single_git_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo30"
    _init_repo(repo)

    backlog_rows = ["# Backlog\n", "| Ticket | Temat | Zakres | Kryterium |\n", "|---|---|---|---|\n"]
    for idx in range(1, 36):
        ticket = f"AGP-{idx:03d}"
        closed_prefix = "**ZAMKNIĘTY 2026-11-01** — " if idx <= 3 else ""
        backlog_rows.append(f"| `{ticket}` | Zadanie {idx} | src/ | {closed_prefix}Kryterium |\n")
        if idx <= 30:
            # AGP-028: płoty 5–10 w formacie wielorolowym (recenzent), reszta jednorolowa
            role_line = (
                "> **Rola:** python-backend-developer ➔ contract-fence-reviewer\n"
                if 5 <= idx <= 10
                else "> **Rola:** python-backend-developer\n"
            )
            (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
                f"# {ticket} — Zadanie {idx}\n\n"
                f"{role_line}"
                "> **Wymaga:** brak\n\n"
                "## Cel\nCel\n\n"
                f"## Dozwolone ścieżki\n- `src/mod_{idx}\\.py`\n",
                encoding="utf-8",
            )

    (repo / "docs" / "plans" / "backlog.md").write_text("".join(backlog_rows), encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs: 30 plotow i 35 wierszy backlogu")

    # Pojedynczy commit implementacyjny dla jednego ticketu — pozostałe 34 tickety nie są w tym zbiorze
    (repo / "src" / "mod_4.py").write_text("VALUE = 4\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: implementacja AGP-004\n\nRefs: AGP-004")

    # Stopki weryfikacji płotów wielorolowych czytane w tym samym przejściu `git log` (AGP-028)
    for idx in (5, 6, 7):
        (repo / "src" / f"mod_{idx}.py").write_text(f"VALUE = {idx}\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"feat: AGP-{idx:03d}\n\nEtap: implementacja-gotowa\nRefs: AGP-{idx:03d}")
    _git(repo, "commit", "--allow-empty", "-m", "test: werdykt\n\nWeryfikacja: PASS\nRecenzent: contract-fence-reviewer\nRefs: AGP-006")
    _git(repo, "commit", "--allow-empty", "-m", "test: werdykt\n\nWeryfikacja: FAIL\nRecenzent: contract-fence-reviewer\nRefs: AGP-007")
    (repo / "src" / "mod_8.py").write_text("VALUE = 8\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: AGP-008 bez etapu\n\nRefs: AGP-008")

    invalidate(repo)
    counter = _GitLogCounter(monkeypatch)
    tasks = scan_tasks(repo)

    assert len(tasks) == 35
    assert len(counter.calls) == 1, f"Oczekiwano dokładnie 1 wywołania git log, otrzymano {len(counter.calls)}"
    by_ticket = {t["ticket"]: t["status"] for t in tasks}
    assert by_ticket["AGP-001"] == "CLOSED"
    assert by_ticket["AGP-004"] == "READY_FOR_REVIEW"
    assert by_ticket["AGP-010"] == "FENCED"
    assert by_ticket["AGP-035"] == "NEED_FENCE"
    assert by_ticket["AGP-005"] == "IN_VERIFICATION"
    assert by_ticket["AGP-006"] == "READY_FOR_REVIEW"
    assert by_ticket["AGP-007"] == "QA_FAILED"
    assert by_ticket["AGP-008"] == "IN_PROGRESS"
    assert by_ticket["AGP-009"] == "FENCED"


# (b) Parzystość statusów i pól DAG dla wszystkich 8 przypadków referencyjnych
def test_b_scan_tasks_parity_across_all_reference_cases(tmp_path: Path) -> None:
    repo = tmp_path / "parity_repo"
    _init_repo(repo)
    (repo / "docs" / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")

    # 1. Zamknięty w backlogu (AGP-201) — współdzieli ścieżkę src/shared.py, ale jako CLOSED nie generuje kolizji
    (repo / "docs" / "tasks" / "AGP-201.md").write_text(
        "# AGP-201 — Zamknięty w backlogu\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n- `src/shared\\.py`\n",
        encoding="utf-8",
    )
    # 2. Zamknięty odbiorem (AGP-202) — zależy od zamkniętego AGP-201
    (repo / "docs" / "tasks" / "AGP-202.md").write_text(
        "# AGP-202 — Zamknięty odbiorem\n\n> **Rola:** ui-developer\n> **Wymaga:** AGP-201\n\n"
        "## Dozwolone ścieżki\n- `web/app\\.js`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: Dodano widok\n- zmierzono: Testy 10/10\n- nie uruchomiono: brak\n- co by to obaliło: błąd\n",
        encoding="utf-8",
    )
    # 3. Commit implementacyjny na gałęzi głównej (AGP-203) — ścieżka src/shared.py (aktywna kolizja z AGP-205)
    (repo / "docs" / "tasks" / "AGP-203.md").write_text(
        "# AGP-203 — Commit implementacyjny\n\n> **Rola:** python-backend-developer\n> **Wymaga:** AGP-202\n\n"
        "## Dozwolone ścieżki\n- `src/shared\\.py`\n",
        encoding="utf-8",
    )
    # 4. Commit tylko płotu/backlogu/changeloga (AGP-204) — zablokowany przez niezamknięte AGP-203, kolizja ścieżek
    (repo / "docs" / "tasks" / "AGP-204.md").write_text(
        "# AGP-204 — Tylko płot\n\n> **Rola:** python-backend-developer\n> **Wymaga:** AGP-203\n\n"
        "## Dozwolone ścieżki\n- `src/shared\\.py`\n",
        encoding="utf-8",
    )
    # 5. Zadanie w worktree z commitem implementacyjnym (AGP-205) — koliduje z AGP-203 na src/shared.py
    (repo / "docs" / "tasks" / "AGP-205.md").write_text(
        "# AGP-205 — Worktree z commitem\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n- `src/shared\\.py`\n- `src/wt_mod\\.py`\n",
        encoding="utf-8",
    )
    # 7. Cykl zależności (AGP-208 <-> AGP-209)
    (repo / "docs" / "tasks" / "AGP-208.md").write_text(
        "# AGP-208 — Cykl A\n\n> **Rola:** fw-core-developer\n> **Wymaga:** AGP-209\n\n"
        "## Dozwolone ścieżki\n- `src/cycle_a\\.py`\n",
        encoding="utf-8",
    )
    (repo / "docs" / "tasks" / "AGP-209.md").write_text(
        "# AGP-209 — Cykl B\n\n> **Rola:** fw-core-developer\n> **Wymaga:** AGP-208\n\n"
        "## Dozwolone ścieżki\n- `src/cycle_b\\.py`\n",
        encoding="utf-8",
    )

    # 6. Wiersz backlogu bez płotu (AGP-207) + tabela porządku
    (repo / "docs" / "plans" / "backlog.md").write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-201` | Zamknięty w backlogu | src/ | **ZAMKNIĘTY 2026-11-01** |\n"
        "| `AGP-202` | Zamknięty odbiorem | web/ | OK |\n"
        "| `AGP-203` | Commit implementacyjny | src/ | OK |\n"
        "| `AGP-204` | Commit tylko płotu | src/ | OK |\n"
        "| `AGP-205` | Worktree z commitem | src/ | OK |\n"
        "| `AGP-207` | Wiersz bez płotu | docs/ | Do zaplanowania |\n"
        "| `AGP-208` | Cykl A | src/ | OK |\n"
        "| `AGP-209` | Cykl B | src/ | OK |\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: stan poczatkowy repozytorium")

    # Commit implementacyjny dla AGP-203
    (repo / "src" / "shared.py").write_text("SHARED = 1\n", encoding="utf-8")
    _git(repo, "add", "src/shared.py")
    _git(repo, "commit", "-m", "feat: modul wspolny\n\nRefs: AGP-203")

    # Commit wyłącznie płotu i changeloga dla AGP-204 (musi pozostać FENCED)
    (repo / "docs" / "CHANGELOG.md").write_text("# Changelog\n- plan AGP-204\n", encoding="utf-8")
    _git(repo, "add", "docs/CHANGELOG.md")
    _git(repo, "commit", "-m", "docs: doprecyzowanie AGP-204\n\nRefs: AGP-204")

    # Gałąź worktree z commitem implementacyjnym dla AGP-205
    wt_dir = tmp_path / ".worktrees" / "parity_repo-AGP-205"
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-b", "feat/AGP-205-wt", str(wt_dir), "main")
    try:
        (wt_dir / "src" / "wt_mod.py").write_text("WT = True\n", encoding="utf-8")
        _git(wt_dir, "add", "src/wt_mod.py")
        _git(wt_dir, "commit", "-m", "feat: implementacja w worktree\n\nRefs: AGP-205")

        invalidate(repo)
        tasks = scan_tasks(repo)
        actual = {
            t["ticket"]: {
                "status": t["status"],
                "blocked_by": t["blocked_by"],
                "has_dependency_cycle": t["has_dependency_cycle"],
                "path_conflicts_with": t["path_conflicts_with"],
                "worktree_path": t["worktree_path"],
            }
            for t in tasks
        }

        expected_wt = wt_dir.resolve().as_posix()
        expected = {
            "AGP-201": {
                "status": "CLOSED",
                "blocked_by": [],
                "has_dependency_cycle": False,
                "path_conflicts_with": [],
                "worktree_path": None,
            },
            "AGP-202": {
                "status": "CLOSED",
                "blocked_by": [],
                "has_dependency_cycle": False,
                "path_conflicts_with": [],
                "worktree_path": None,
            },
            "AGP-203": {
                "status": "READY_FOR_REVIEW",
                "blocked_by": [],
                "has_dependency_cycle": False,
                "path_conflicts_with": ["AGP-205"],
                "worktree_path": None,
            },
            "AGP-204": {
                "status": "FENCED",
                "blocked_by": ["AGP-203"],
                "has_dependency_cycle": False,
                "path_conflicts_with": ["AGP-203", "AGP-205"],
                "worktree_path": None,
            },
            "AGP-205": {
                "status": "READY_FOR_REVIEW",
                "blocked_by": [],
                "has_dependency_cycle": False,
                "path_conflicts_with": ["AGP-203"],
                "worktree_path": expected_wt,
            },
            "AGP-207": {
                "status": "NEED_FENCE",
                "blocked_by": [],
                "has_dependency_cycle": False,
                "path_conflicts_with": [],
                "worktree_path": None,
            },
            "AGP-208": {
                "status": "FENCED",
                "blocked_by": ["AGP-209"],
                "has_dependency_cycle": True,
                "path_conflicts_with": [],
                "worktree_path": None,
            },
            "AGP-209": {
                "status": "FENCED",
                "blocked_by": ["AGP-208"],
                "has_dependency_cycle": True,
                "path_conflicts_with": [],
                "worktree_path": None,
            },
        }
        assert actual == expected
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt_dir)], capture_output=True)


# (c) Trafienie pamięci (0 git log) i ponowny skan przy każdej zmianie odcisku + invalidate()
def test_c_cache_hit_and_fingerprint_invalidation_triggers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "cache_triggers"
    _init_repo(repo)

    for idx in range(1, 5):
        ticket = f"AGP-30{idx}"
        (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
            f"# {ticket} — Zadanie {idx}\n\n"
            "> **Rola:** python-backend-developer\n"
            "> **Wymaga:** AGP-301\n\n"
            f"## Dozwolone ścieżki\n- `src/f{idx}\\.py`\n"
            if idx > 1
            else f"# {ticket} — Zadanie {idx}\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
            f"## Dozwolone ścieżki\n- `src/f{idx}\\.py`\n",
            encoding="utf-8",
        )
    backlog_file = repo / "docs" / "plans" / "backlog.md"
    backlog_file.write_text(
        "# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n"
        "| `AGP-301` | T1 | src/ | Kryterium |\n"
        "| `AGP-302` | T2 | src/ | Kryterium |\n"
        "| `AGP-303` | T3 | src/ | Kryterium |\n"
        "| `AGP-304` | T4 | src/ | Kryterium |\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: init")

    invalidate(repo)
    counter = _GitLogCounter(monkeypatch)

    # 1. Pierwszy skan (zimny) => 1 git log; drugi skan bez zmian => 0 git log
    first = scan_tasks(repo)
    assert len(counter.calls) == 1
    assert peek_cached_tasks(repo) is not None

    counter.reset()
    second = scan_tasks(repo)
    assert len(counter.calls) == 0, "Drugi skan bez zmian nie może wywoływać git log"
    assert second == first

    # 2. Nowy commit => ponowny skan
    (repo / "src" / "f1.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", "src/f1.py")
    _git(repo, "commit", "-m", "feat: AGP-301\n\nRefs: AGP-301")
    counter.reset()
    after_commit = {t["ticket"]: t for t in scan_tasks(repo)}
    assert len(counter.calls) == 1
    assert after_commit["AGP-301"]["status"] == "READY_FOR_REVIEW"

    # 3. Nowa gałąź => ponowny skan
    _git(repo, "branch", "feat/AGP-302-branch", "main")
    counter.reset()
    after_branch = {t["ticket"]: t for t in scan_tasks(repo)}
    assert len(counter.calls) == 1
    assert after_branch["AGP-302"]["status"] == "IN_PROGRESS"

    # 4. Edycja płotu BEZ commitu o IDENTYCZNYM rozmiarze bajtowym (zmiana mtime_ns!) => ponowny skan
    fence_303 = repo / "docs" / "tasks" / "AGP-303.md"
    old_text = fence_303.read_text(encoding="utf-8")
    new_text = old_text.replace("> **Wymaga:** AGP-301", "> **Wymaga:** AGP-302")
    assert len(new_text.encode("utf-8")) == len(old_text.encode("utf-8")), "Rozmiar pliku musi pozostać identyczny"
    fence_303.write_text(new_text, encoding="utf-8")
    _bump_mtime_ns(fence_303)

    counter.reset()
    after_fence_edit = {t["ticket"]: t for t in scan_tasks(repo)}
    assert len(counter.calls) == 1, "Edycja płotu o tym samym rozmiarze (mtime_ns) musi wymusić ponowny skan"
    assert after_fence_edit["AGP-303"]["depends_on"] == ["AGP-302"]

    # 5. Edycja backlogu bez commitu => ponowny skan
    backlog_file.write_text(
        backlog_file.read_text(encoding="utf-8").replace(
            "| `AGP-301` | T1 | src/ | Kryterium |",
            "| `AGP-301` | T1 | src/ | **ZAMKNIĘTY 2026-11-07** |",
        ),
        encoding="utf-8",
    )
    _bump_mtime_ns(backlog_file)
    counter.reset()
    after_backlog = {t["ticket"]: t for t in scan_tasks(repo)}
    assert len(counter.calls) == 1
    assert after_backlog["AGP-301"]["status"] == "CLOSED"

    # 6. Dodanie worktree (`git worktree add`) => ponowny skan
    wt_dir = tmp_path / ".worktrees" / "cache_triggers-AGP-304"
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-b", "feat/AGP-304-wt", str(wt_dir), "main")
    try:
        counter.reset()
        after_wt = {t["ticket"]: t for t in scan_tasks(repo)}
        assert len(counter.calls) == 1
        assert after_wt["AGP-304"]["status"] == "IN_PROGRESS"
        assert after_wt["AGP-304"]["worktree_path"] == wt_dir.resolve().as_posix()

        # 7. Jawne `invalidate(repo)` => ponowny skan mimo braku zmian na dysku
        invalidate(repo)
        assert peek_cached_tasks(repo) is None
        counter.reset()
        _ = scan_tasks(repo)
        assert len(counter.calls) == 1
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt_dir)], capture_output=True)

    # Kontrola lekkiego odcisku
    fp = compute_repo_fingerprint(repo)
    assert len(fp.task_files) == 4
    assert fp.backlog is not None


# (d) `parse_task_file` przy ciepłej pamięci ⇒ zero `git log`, wynik identyczny z zimnym
def test_d_parse_task_file_uses_warm_cache_with_zero_git_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "parse_repo"
    _init_repo(repo)
    (repo / "docs" / "tasks" / "AGP-401.md").write_text(
        "# AGP-401 — Poprzednik\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n- `src/a\\.py`\n",
        encoding="utf-8",
    )
    task_file = repo / "docs" / "tasks" / "AGP-402.md"
    task_file.write_text(
        "# AGP-402 — Zadanie zależne\n\n> **Rola:** ui-developer\n> **Wymaga:** AGP-401\n\n"
        "## Dozwolone ścieżki\n- `src/a\\.py`\n",
        encoding="utf-8",
    )
    (repo / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: AGP-401 impl\n\nRefs: AGP-401")

    invalidate(repo)
    counter = _GitLogCounter(monkeypatch)

    # Zimne wywołanie parse_task_file — dokładnie 1 git log i zapis w pamięci
    cold_result = parse_task_file(task_file, repo_path=repo)
    assert len(counter.calls) == 1

    # Ciepłe wywołanie parse_task_file — 0 wywołań git log i identyczny wynik
    counter.reset()
    warm_result = parse_task_file(task_file, repo_path=repo)
    assert len(counter.calls) == 0
    assert warm_result == cold_result
    assert warm_result["is_blocked"] is True
    assert warm_result["blocked_by"] == ["AGP-401"]
    assert warm_result["path_conflicts_with"] == ["AGP-401"]


# (e) 5 równoczesnych wątków (`threading.Barrier`) przy zimnej pamięci ⇒ dokładnie jeden skan
def test_e_concurrent_threads_on_cold_cache_run_single_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "concurrent_repo"
    _init_repo(repo)
    for idx in range(1, 6):
        (repo / "docs" / "tasks" / f"AGP-50{idx}.md").write_text(
            f"# AGP-50{idx} — Współbieżny {idx}\n\n> **Rola:** python-backend-developer\n\n"
            f"## Dozwolone ścieżki\n- `src/c{idx}\\.py`\n",
            encoding="utf-8",
        )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: concurrent repo")

    invalidate(repo)
    counter = _GitLogCounter(monkeypatch)
    orig_uncached = scan_tasks_mod._scan_tasks_uncached
    uncached_calls = 0
    uncached_lock = threading.Lock()

    def spy_uncached(r_path: Path) -> list[dict[str, Any]]:
        nonlocal uncached_calls
        with uncached_lock:
            uncached_calls += 1
        return orig_uncached(r_path)

    monkeypatch.setattr(scan_tasks_mod, "_scan_tasks_uncached", spy_uncached)

    barrier = threading.Barrier(5)
    results: list[list[dict[str, Any]]] = [[] for _ in range(5)]
    errors: list[BaseException] = []

    def worker(slot: int) -> None:
        try:
            barrier.wait(timeout=5.0)
            results[slot] = scan_tasks(repo)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert not errors
    assert uncached_calls == 1, f"Oczekiwano 1 pełnego skanu dla 5 wątków, wykonano {uncached_calls}"
    assert len(counter.calls) == 1
    for res in results[1:]:
        assert res == results[0]
    assert len(results[0]) == 5


# (h) AGP-056: odcisk repozytorium czyta gita wyłącznie przez run_git_read (GIT_OPTIONAL_LOCKS=0)
def test_h_fingerprint_git_reads_go_through_run_git_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.scan_cache as scan_cache_mod

    _git(tmp_path, "init", "-q", "-b", "main")
    calls: list[list[str]] = []

    def counting_read(repo: Any, args: Any, extra_env: Any = None) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        return subprocess.CompletedProcess(["git", *args], 0, stdout="x", stderr="")

    monkeypatch.setattr(scan_cache_mod, "run_git_read", counting_read)
    compute_repo_fingerprint(tmp_path)

    assert calls and {c[0] for c in calls} <= {"for-each-ref", "worktree", "rev-parse"}
    assert any(c[0] == "for-each-ref" for c in calls) and any(c[0] == "worktree" for c in calls)
    assert "subprocess.run(" not in Path(scan_cache_mod.__file__).read_text(encoding="utf-8")


# (i) AGP-051: Zmiana mtime w .claude/agents/<rola>.md unieważnia pamięć skanu (kryterium d)
def test_oracle_d_agent_profile_mtime_invalidates_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kryterium (d) wyroczni AGP-051: Zmiana mtime w .claude/agents/<rola>.md unieważnia pamięć skanu."""
    repo = tmp_path / "repo_agent_mtime"
    _init_repo(repo)

    agents_dir = repo / ".claude" / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    agent_file = agents_dir / "qa-hil-engineer.md"
    agent_file.write_text("---\nname: qa-hil-engineer\n---\nProfil QA\n", encoding="utf-8")

    task_file = repo / "docs" / "tasks" / "AGP-100.md"
    task_file.write_text(
        "# AGP-100 — Test\n\n> **Rola:** python-backend-developer ➔ qa-hil-engineer\n> **Wymaga:** brak\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    backlog_file = repo / "docs" / "plans" / "backlog.md"
    backlog_file.write_text("# Backlog\n| `AGP-100` | Test | src/ | Kryterium |\n", encoding="utf-8")

    counter = _GitLogCounter(monkeypatch)

    # 1. Pierwszy skan -> zimny cache, jedno git log
    res1 = scan_tasks(repo)
    assert len(counter.calls) == 1
    assert peek_cached_tasks(repo) is not None

    # 2. Drugi skan bez zmian -> ciepły cache, zero git log
    counter.reset()
    res2 = scan_tasks(repo)
    assert len(counter.calls) == 0
    assert res2 == res1

    # 3. Zmiana mtime_ns pliku agenta w .claude/agents/
    _bump_mtime_ns(agent_file, delta_ns=5_000_000_000)

    # 4. Trzeci skan -> zmiana fingerprintu, ponowny skan (jedno git log)
    counter.reset()
    res3 = scan_tasks(repo)
    assert len(counter.calls) == 1
    assert res3 == res1
