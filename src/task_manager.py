"""Fasada zarządzania zadaniami, sign-offu oraz punkt wejścia modułów domenowych.

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Wzorzec Fasady: importuje i re-eksportuje wyspecjalizowane moduły domenowe dla pełnej kompatybilności wstecznej
- Odwrócenie zależności (DIP) i izolacja operacji I/O
- Orkiestracja deterministycznego procesu sign-offu (signoff_task)
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Protocol

# Re-eksporty z modułów domenowych (Fasada kompatybilności wstecznej)
from src.agent_trust import release_task_dir
from src.fence_parser import (
    ensure_backlog_in_task_fence,
    format_odbiór_section,
    parse_task_file,
    update_backlog,
    write_task_signoff,
)
from src.git_ops import (
    GitOpsPort,
    RebaseConflictError,
    SignoffError,
    SubprocessGitAdapter,
    WorktreePathMismatchError,
    abort_rebase,
    branch_checked_out_elsewhere,
    ensure_worktree_usable,
    resolve_task_worktree,
    safe_prune_worktrees,
    cleanup_worktree,
    commit_task_signoff,
    configure_worktree_hooks,
    create_worktree_for_task,
    detect_base_branch,
    find_task_branch,
    get_conflicted_files,
    is_ancestor,
    is_rebase_in_progress,
    is_repo_clean,
    is_tree_clean,
    merge_changelog_contents,
    merge_to_main_if_needed,
    prepare_branch,
    prepare_worktree,
    rebase_onto_base,
    resolve_changelog_conflict,
    slugify,
)
from src.ideas import (
    build_idea_prompt,
    delete_idea,
    get_ideas_dir,
    list_ideas,
    mark_linked_ideas_completed,
    save_idea,
    update_idea_status,
)
from src.io_utils import (
    atomic_write_json,
    atomic_write_text,
)
from src.launcher import (
    DEFAULT_AGY_MODELS,
    DEFAULT_CLAUDE_MODELS,
    ROLE_ALIASES,
    AgentCommandBuilder,
    TaskBlockedError,
    build_agent_prompt,
    fetch_available_models,
    launch_agent_cli,
    launch_planner_cli,
    resolve_agent_file,
)
from src.scan_cache import invalidate as invalidate_scan_cache
from src.scanner import scan_worktrees  # noqa: F401  re-eksport zgodności wstecznej
from src.second_brain_sync import (
    DEFAULT_SECOND_BRAIN_DIR,
    resolve_second_brain_dir,
    commit_second_brain_sync,
    update_second_brain,
)

logger = logging.getLogger("agentpulse.task_manager")


class TerminalPort(Protocol):
    """Port terminala zadania (AGP-039); implementacja: `src.terminal_bridge.HerdrTaskTerminalPort`."""

    def close_task_terminal(self, ticket: str, worktree_path: Path | None) -> bool: ...


def _close_terminal(terminal: TerminalPort | None, ticket: str, worktree_path: Path | None) -> bool:
    """Zamyka kartę zadania po udanym scaleniu; błąd ⇒ ostrzeżenie i `False`, odbiór trwa dalej."""
    if terminal is None:
        return False
    try:
        closed = bool(terminal.close_task_terminal(ticket, worktree_path))
    except Exception as e:
        logger.warning("Zamknięcie karty terminala zadania %s nie powiodło się: %s", ticket, e)
        return False
    if not closed:
        logger.warning("Karta terminala zadania %s nie została zamknięta.", ticket)
    return closed


def _release_worktree_trust(worktree_path: Path) -> None:
    """Usuwa wpis zaufania `claude` i plik sesji `agy` worktree zadania (AGP-039, AGP-071); błąd nie przerywa odbioru."""
    try:
        release_task_dir(worktree_path)
    except Exception as e:
        logger.warning("Nie udało się usunąć wpisu zaufania dla %s: %s", worktree_path, e)


def cleanup_task_worktree(repo_path: Path | str, ticket: str, terminal: TerminalPort | None = None) -> dict[str, Any]:
    """`POST …/cleanup-worktree`: zamyka kartę zadania (tylko gdy gałąź jest scalona), usuwa worktree i zaufanie."""
    repo = Path(repo_path).resolve()
    wt_path = resolve_task_worktree(repo, ticket, repair=False) or (repo.parent / ".worktrees" / f"{repo.name}-{ticket}")
    branch = find_task_branch(repo, ticket)
    merged = branch is None or is_ancestor(repo, branch, detect_base_branch(repo))
    terminal_closed = _close_terminal(terminal, ticket, wt_path) if merged else False
    result = cleanup_worktree(repo, ticket)
    _release_worktree_trust(wt_path)
    invalidate_scan_cache(repo)
    invalidate_scan_cache(wt_path)
    return {**result, "terminal_closed": terminal_closed}


def signoff_task(
    repo_path: Path,
    ticket: str,
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
    second_brain_dir: Path | None = None,
    date_str: str | None = None,
    terminal: TerminalPort | None = None,
) -> dict[str, Any]:
    """W 100% deterministyczny branch-aware proces odbioru i zamknięcia zadania wg decyzji D-05 oraz AGP-013 i AGP-015.

    AGP-039: karta zadania (`terminal`) jest zamykana dopiero po udanym `merge --ff-only`, przed `git worktree remove`;
    wpis zaufania `claude` usuwany na końcu. Błąd scalenia ⇒ karta i zaufanie zostają.
    """
    t_signoff0 = time.perf_counter()
    rebase_ms = merge_ms = term_ms = wt_rm_ms = sb_ms = 0.0
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Katalog repozytorium nie istnieje: {repo}")

    # Sprawdzenie czy repo_path to dedykowany worktree czy główne repozytorium
    main_repo = repo
    if (repo / ".git").is_file():
        try:
            res_gcd = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res_gcd.returncode == 0 and res_gcd.stdout:
                gcd = Path(res_gcd.stdout.strip())
                if not gcd.is_absolute():
                    gcd = (repo / gcd).resolve()
                if gcd.name == ".git":
                    main_repo = gcd.parent
        except Exception:
            pass

    # AGP-036: jedno źródło lokalizacji worktree (wpis gita lub katalog konwencji) z naprawą metadanych
    # zapisanych w innym środowisku (Windows `C:/...` vs Docker `/workspace/...`).
    task_worktree_path = resolve_task_worktree(main_repo, ticket)
    if task_worktree_path is None and (repo / ".git").is_file() and repo != main_repo:
        if not ensure_worktree_usable(main_repo, repo):
            raise WorktreePathMismatchError(f"Worktree '{repo}' ma metadane gita z innego środowiska i nie dało się ich naprawić.")
        task_worktree_path = repo

    if task_worktree_path is not None:
        # --- ŚCIEŻKA DEDYKOWANEGO DRZEWA ROBOCZEGO (GIT WORKTREE) ---
        if not is_tree_clean(main_repo):
            raise SignoffError(
                f"Główne drzewo robocze repozytorium '{main_repo.name}' posiada niezatwierdzone zmiany (uncommitted changes). "
                "Uporządkuj lub zabezpiecz zmiany w głównym repozytorium (git stash / commit) przed scaleniem zadania.",
                reason="dirty_main_tree",
            )

        task_branch = find_task_branch(main_repo, ticket)
        if not task_branch:
            res_wt_br = subprocess.run(
                ["git", "-C", str(task_worktree_path), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                check=False,
            )
            task_branch = (res_wt_br.stdout or "").strip()

        tasks_dir = task_worktree_path / "docs" / "tasks"
        task_file = tasks_dir / f"{ticket}.md"
        if not task_file.is_file():
            candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
            if candidates:
                task_file = candidates[0]
            else:
                raise FileNotFoundError(f"Nie znaleziono pliku zadania dla ticketu {ticket} w worktree {tasks_dir}")

        task_data = parse_task_file(task_file, repo_path=main_repo)
        base_branch = detect_base_branch(main_repo)

        is_already_closed = task_data.get("status") == "CLOSED"
        recovery_mode = False

        if is_already_closed:
            already_merged = is_ancestor(main_repo, task_branch, base_branch) if task_branch else False
            if already_merged:
                # Jeśli gałąź jest już przodkiem bazy (is_ancestor is True), zadanie jest w pełni scalone
                # i następuje jedynie bezpieczne doprzątnięcie zablokowanego katalogu worktree
                cleanup_pending = False
                cleanup_msg = ""
                t_step = time.perf_counter()
                terminal_closed = _close_terminal(terminal, ticket, task_worktree_path)
                term_ms = (time.perf_counter() - t_step) * 1000.0
                logger.debug("Odbiór krok [zamknięcie karty] %s: %.1f ms", ticket, term_ms)

                t_step = time.perf_counter()
                res_wt_rm = subprocess.run(["git", "-C", str(main_repo), "worktree", "remove", str(task_worktree_path)], capture_output=True, text=True, check=False)
                if res_wt_rm.returncode != 0 and "not a working tree" not in (res_wt_rm.stderr or "").lower():
                    res_wt_rm = subprocess.run(["git", "-C", str(main_repo), "worktree", "remove", "--force", str(task_worktree_path)], capture_output=True, text=True, check=False)

                safe_prune_worktrees(main_repo)

                if task_worktree_path.exists():
                    try:
                        shutil.rmtree(task_worktree_path, ignore_errors=True)
                    except Exception as e_rm:
                        logger.warning("Nie udało się usunąć resztek katalogu worktree %s: %s", task_worktree_path, e_rm)

                if task_worktree_path.exists():
                    cleanup_pending = True
                    cleanup_msg = (
                        f"Zadanie zostało pomyślnie scalone do '{base_branch}', lecz katalog worktree "
                        f"'{task_worktree_path.name}' jest zablokowany przez otwarty terminal lub proces w systemie Windows. "
                        "Zamknij okno terminala agenta i dokończ sprzątanie w AgentPulse."
                    )
                    logger.warning(cleanup_msg)
                else:
                    if task_branch:
                        res_del = subprocess.run(["git", "-C", str(main_repo), "branch", "-d", task_branch], capture_output=True, check=False)
                        if res_del.returncode != 0:
                            subprocess.run(["git", "-C", str(main_repo), "branch", "-D", task_branch], capture_output=True)
                wt_rm_ms = (time.perf_counter() - t_step) * 1000.0
                logger.debug("Odbiór krok [worktree remove] %s: %.1f ms", ticket, wt_rm_ms)

                res_head = subprocess.run(["git", "-C", str(main_repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
                commit_sha = (res_head.stdout or "").strip()[:7]
                _release_worktree_trust(task_worktree_path)
                invalidate_scan_cache(main_repo)
                invalidate_scan_cache(task_worktree_path)
                total_s = time.perf_counter() - t_signoff0
                if total_s > 1.0:
                    logger.info(
                        "Odbiór zadania [%s/%s] trwał %.2f s (zamkniecie_karty=%.0f ms, worktree_remove=%.0f ms)",
                        main_repo.name, ticket, total_s, term_ms, wt_rm_ms,
                    )

                return {
                    "status": "ok",
                    "ticket": ticket,
                    "repo": main_repo.name,
                    "commit_sha": commit_sha,
                    "branch": base_branch,
                    "merged_branch": task_branch,
                    "worktree_removed": str(task_worktree_path) if not cleanup_pending else None,
                    "worktree_cleanup_pending": cleanup_pending,
                    "cleanup_message": cleanup_msg,
                    "terminal_closed": terminal_closed,
                    "backlog_updated": True,
                    "second_brain_updated": False,
                    "second_brain_committed": False,
                    "message": cleanup_msg or f"Zadanie {ticket} zostało pomyślnie odebrane i zamknięte (worktree posprzątane, gałąź scalona).",
                }
            else:
                # RECOVERY MODE: zadanie w worktree posiada już wypełnioną sekcję odbioru,
                # lecz jego gałąź nie została jeszcze scalona do bazy!
                logger.info("Zadanie %s w worktree ma status CLOSED, ale nie jest scalone — uruchomienie Recovery Mode.", ticket)
                recovery_mode = True

        if not recovery_mode:
            # 1. Synchronizacja gałęzi zadania z bazą (rebase) w worktree przed odbiorem (AGP-017)
            t_step = time.perf_counter()
            if task_branch and task_branch != base_branch:
                rebase_onto_base(
                    repo_path=task_worktree_path,
                    base_branch=base_branch,
                    task_branch=task_branch,
                    ticket=ticket,
                )
            rebase_ms = (time.perf_counter() - t_step) * 1000.0
            logger.debug("Odbiór krok [rebase] %s: %.1f ms", ticket, rebase_ms)

            # 2. Zapis sekcji ## Odbiór w pliku zadania
            write_task_signoff(
                task_file,
                zmieniono=zmieniono,
                zmierzono=zmierzono,
                nie_uruchomiono=nie_uruchomiono,
                co_by_to_obaliło=co_by_to_obaliło,
            )

            # 3. Aktualizacja docs/plans/backlog.md
            backlog_path = task_worktree_path / "docs" / "plans" / "backlog.md"
            backlog_updated = update_backlog(backlog_path, ticket, date_str=date_str)

            # 4. Commit wewnątrz worktree
            rel_task_path = task_file.relative_to(task_worktree_path).as_posix()
            extra_paths: list[str] = []
            if backlog_path.is_file():
                extra_paths.append(backlog_path.relative_to(task_worktree_path).as_posix())

            commit_sha = commit_task_signoff(
                task_worktree_path,
                ticket,
                task_rel_path=rel_task_path,
                extra_paths=extra_paths,
            )
        else:
            # Tryb Recovery Mode: pomijamy ponowny zapis odbioru do pliku i commit,
            # wykonujemy automatyczną synchronizację bazy (rebase_onto_base)
            t_step = time.perf_counter()
            if task_branch and task_branch != base_branch:
                rebase_onto_base(
                    repo_path=task_worktree_path,
                    base_branch=base_branch,
                    task_branch=task_branch,
                    ticket=ticket,
                )
            rebase_ms = (time.perf_counter() - t_step) * 1000.0
            logger.debug("Odbiór krok [rebase] %s: %.1f ms", ticket, rebase_ms)

            res_sha = subprocess.run(["git", "-C", str(task_worktree_path), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
            commit_sha = (res_sha.stdout or "").strip()[:7]
            backlog_updated = True

        # 5. Bezpieczne scalenie do gałęzi bazowej w głównym repozytorium
        t_step = time.perf_counter()
        if not is_tree_clean(main_repo):
            raise SignoffError(f"Główne drzewo robocze repozytorium '{main_repo.name}' posiada niezatwierdzone zmiany (uncommitted changes).", reason="dirty_main_tree")

        res_curr_main = subprocess.run(["git", "-C", str(main_repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
        curr_main = (res_curr_main.stdout or "").strip()
        if curr_main != base_branch:
            res_co_main = subprocess.run(["git", "-C", str(main_repo), "checkout", base_branch], capture_output=True, text=True, check=False)
            if res_co_main.returncode != 0:
                err_co = (res_co_main.stderr or res_co_main.stdout or "").strip()
                raise SignoffError(f"Błąd przełączania na gałąź bazową '{base_branch}' w {main_repo.name}: {err_co}", reason="branch_checkout_failed")

        res_merge = subprocess.run(["git", "-C", str(main_repo), "merge", "--ff-only", task_branch], capture_output=True, text=True, check=False)
        if res_merge.returncode != 0:
            err_mg = (res_merge.stderr or res_merge.stdout or "").strip()
            raise SignoffError(f"Błąd 'git merge --ff-only {task_branch}': {err_mg}", reason="merge_failed")
        merge_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [merge] %s: %.1f ms", ticket, merge_ms)

        # 6. Zamknięcie karty zadania (kończy proces agenta, zwalnia katalog) — dopiero po udanym scaleniu (AGP-039)
        t_step = time.perf_counter()
        terminal_closed = _close_terminal(terminal, ticket, task_worktree_path)
        term_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [zamknięcie karty] %s: %.1f ms", ticket, term_ms)

        # 7. Usunięcie drzewa roboczego worktree po udanym scaleniu do main
        t_step = time.perf_counter()
        cleanup_pending = False
        cleanup_msg = ""
        res_wt_rm = subprocess.run(["git", "-C", str(main_repo), "worktree", "remove", str(task_worktree_path)], capture_output=True, text=True, check=False)
        if res_wt_rm.returncode != 0 and "not a working tree" not in (res_wt_rm.stderr or "").lower():
            res_wt_rm = subprocess.run(["git", "-C", str(main_repo), "worktree", "remove", "--force", str(task_worktree_path)], capture_output=True, text=True, check=False)

        safe_prune_worktrees(main_repo)

        if task_worktree_path.exists():
            try:
                shutil.rmtree(task_worktree_path, ignore_errors=True)
            except Exception as e_rm:
                logger.warning("Nie udało się usunąć resztek katalogu worktree %s: %s", task_worktree_path, e_rm)

        if task_worktree_path.exists():
            cleanup_pending = True
            cleanup_msg = (
                f"Zadanie zostało pomyślnie scalone do '{base_branch}', lecz katalog worktree "
                f"'{task_worktree_path.name}' jest zablokowany przez otwarty terminal lub proces w systemie Windows. "
                "Zamknij okno terminala agenta i dokończ sprzątanie w AgentPulse."
            )
            logger.warning(cleanup_msg)
        else:
            res_del = subprocess.run(["git", "-C", str(main_repo), "branch", "-d", task_branch], capture_output=True, check=False)
            if res_del.returncode != 0:
                subprocess.run(["git", "-C", str(main_repo), "branch", "-D", task_branch], capture_output=True)
        wt_rm_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [worktree remove] %s: %.1f ms", ticket, wt_rm_ms)

        # 8. Aktualizacja Second Brain
        t_step = time.perf_counter()
        sb_base = resolve_second_brain_dir(second_brain_dir)
        sb_project_readme = sb_base / "01_Projects" / main_repo.name / "README.md"
        sb_updated = update_second_brain(sb_project_readme, ticket, commit_sha, date_str=date_str)
        sb_committed = False
        if sb_updated and sb_project_readme.is_file():
            try:
                rel_readme = sb_project_readme.relative_to(sb_base).as_posix()
                sb_committed = commit_second_brain_sync(
                    second_brain_dir=sb_base,
                    readme_rel_path=rel_readme,
                    ticket=ticket,
                    repo_name=main_repo.name,
                )
            except Exception as e:
                logger.warning("Nie udało się scommitować zmian w Second Brain: %s", e)
        try:
            mark_linked_ideas_completed(main_repo.name, ticket, repo_path=main_repo, second_brain_dir=sb_base)
        except Exception as e_sb_ideas:
            logger.warning("Błąd aktualizacji powiązanych pomysłów w Second Brain dla %s: %s", ticket, e_sb_ideas)
        sb_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [Second Brain] %s: %.1f ms", ticket, sb_ms)
        _release_worktree_trust(task_worktree_path)
        invalidate_scan_cache(main_repo)
        invalidate_scan_cache(task_worktree_path)
        total_s = time.perf_counter() - t_signoff0
        if total_s > 1.0:
            logger.info(
                "Odbiór zadania [%s/%s] trwał %.2f s (rebase=%.0f ms, merge=%.0f ms, karta=%.0f ms, wt_rm=%.0f ms, sb=%.0f ms)",
                main_repo.name, ticket, total_s, rebase_ms, merge_ms, term_ms, wt_rm_ms, sb_ms,
            )

        return {
            "status": "ok",
            "ticket": ticket,
            "repo": main_repo.name,
            "commit_sha": commit_sha,
            "branch": base_branch,
            "merged_branch": task_branch,
            "worktree_removed": str(task_worktree_path) if not cleanup_pending else None,
            "worktree_cleanup_pending": cleanup_pending,
            "cleanup_message": cleanup_msg,
            "terminal_closed": terminal_closed,
            "backlog_updated": backlog_updated,
            "second_brain_updated": sb_updated,
            "second_brain_committed": sb_committed,
            "message": cleanup_msg or f"Zadanie {ticket} zostało pomyślnie odebrane i zamknięte (worktree posprzątane, gałąź scalona).",
        }

    # --- ŚCIEŻKA GŁÓWNEGO DRZEWA ROBOCZEGO ---
    task_branch = find_task_branch(repo, ticket)
    res_curr = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
    current_branch = (res_curr.stdout or "").strip() if res_curr.returncode == 0 else ""

    if task_branch and current_branch != task_branch:
        elsewhere = branch_checked_out_elsewhere(repo, task_branch)
        if elsewhere:
            # AGP-036: gałąź jest wybrana w innym worktree, którego nie udało się zlokalizować w tym środowisku —
            # `git checkout` w głównym drzewie zawsze by się nie udał („already checked out”).
            raise WorktreePathMismatchError(
                f"Gałąź '{task_branch}' jest wybrana w worktree '{elsewhere}', którego nie ma w tym środowisku "
                f"(np. worktree założony na Windows, odbiór w kontenerze). Przenieś worktree do "
                f"'{repo.parent.as_posix()}/.worktrees/{repo.name}-{ticket}' albo uruchom: git -C {repo.as_posix()} worktree repair <katalog worktree>."
            )
        if not is_tree_clean(repo):
            raise SignoffError(
                f"Bieżąca aktywna gałąź to '{current_branch}' i zawiera niezacommitowane zmiany. "
                f"Wyczyść drzewo robocze przed odbiorem zadania {ticket} na gałęzi '{task_branch}'.",
                reason="dirty_main_tree",
            )
        res_co = subprocess.run(["git", "-C", str(repo), "checkout", task_branch], capture_output=True, text=True, check=False)
        if res_co.returncode != 0:
            err = (res_co.stderr or res_co.stdout or "").strip()
            raise SignoffError(f"Błąd przełączania na gałąź zadania '{task_branch}': {err}", reason="branch_checkout_failed")
        current_branch = task_branch

    base_branch = detect_base_branch(repo)
    t_step = time.perf_counter()
    if task_branch and task_branch != base_branch:
        rebase_onto_base(
            repo_path=repo,
            base_branch=base_branch,
            task_branch=task_branch,
            ticket=ticket,
        )
    rebase_ms = (time.perf_counter() - t_step) * 1000.0
    logger.debug("Odbiór krok [rebase] %s: %.1f ms", ticket, rebase_ms)

    tasks_dir = repo / "docs" / "tasks"
    task_file = tasks_dir / f"{ticket}.md"
    if not task_file.is_file():
        candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
        if candidates:
            task_file = candidates[0]
        else:
            raise FileNotFoundError(f"Nie znaleziono pliku zadania dla ticketu {ticket} w {tasks_dir}")

    task_data = parse_task_file(task_file, repo_path=repo)
    base_branch = detect_base_branch(repo)
    is_already_closed = task_data.get("status") == "CLOSED"
    recovery_mode = False

    if is_already_closed:
        if task_branch and task_branch != base_branch and not is_ancestor(repo, task_branch, base_branch):
            logger.info("Zadanie %s na gałęzi %s ma status CLOSED, ale nie jest scalone — Recovery Mode.", ticket, task_branch)
            recovery_mode = True
        else:
            raise SignoffError(f"Zadanie {ticket} jest już zamknięte (status: CLOSED).", reason="already_closed")

    if not recovery_mode:
        write_task_signoff(
            task_file,
            zmieniono=zmieniono,
            zmierzono=zmierzono,
            nie_uruchomiono=nie_uruchomiono,
            co_by_to_obaliło=co_by_to_obaliło,
        )

        backlog_path = repo / "docs" / "plans" / "backlog.md"
        backlog_updated = update_backlog(backlog_path, ticket, date_str=date_str)

        rel_task_path = task_file.relative_to(repo).as_posix()
        extra_paths: list[str] = []
        if backlog_path.is_file():
            extra_paths.append(backlog_path.relative_to(repo).as_posix())

        commit_sha = commit_task_signoff(
            repo,
            ticket,
            task_rel_path=rel_task_path,
            extra_paths=extra_paths,
        )
    else:
        res_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
        commit_sha = (res_sha.stdout or "").strip()[:7]
        backlog_updated = True

    t_step = time.perf_counter()
    merge_info = merge_to_main_if_needed(repo, branch_to_merge=task_branch or current_branch)
    merge_ms = (time.perf_counter() - t_step) * 1000.0
    logger.debug("Odbiór krok [merge] %s: %.1f ms", ticket, merge_ms)

    t_step = time.perf_counter()
    terminal_closed = _close_terminal(terminal, ticket, None)
    term_ms = (time.perf_counter() - t_step) * 1000.0
    logger.debug("Odbiór krok [zamknięcie karty] %s: %.1f ms", ticket, term_ms)
    logger.debug("Odbiór krok [worktree remove] %s: 0.0 ms (brak worktree)", ticket)

    t_step = time.perf_counter()
    sb_base = resolve_second_brain_dir(second_brain_dir)
    sb_project_readme = sb_base / "01_Projects" / repo.name / "README.md"
    sb_updated = update_second_brain(sb_project_readme, ticket, commit_sha, date_str=date_str)
    sb_committed = False
    if sb_updated and sb_project_readme.is_file():
        try:
            rel_readme = sb_project_readme.relative_to(sb_base).as_posix()
            sb_committed = commit_second_brain_sync(
                second_brain_dir=sb_base,
                readme_rel_path=rel_readme,
                ticket=ticket,
                repo_name=repo.name,
            )
        except Exception as e:
            logger.warning("Nie udało się scommitować zmian w Second Brain: %s", e)
    try:
        mark_linked_ideas_completed(repo.name, ticket, repo_path=repo, second_brain_dir=sb_base)
    except Exception as e_sb_ideas:
        logger.warning("Błąd aktualizacji powiązanych pomysłów w Second Brain dla %s: %s", ticket, e_sb_ideas)
    sb_ms = (time.perf_counter() - t_step) * 1000.0
    logger.debug("Odbiór krok [Second Brain] %s: %.1f ms", ticket, sb_ms)
    invalidate_scan_cache(repo)
    total_s = time.perf_counter() - t_signoff0
    if total_s > 1.0:
        logger.info(
            "Odbiór zadania [%s/%s] trwał %.2f s (rebase=%.0f ms, merge=%.0f ms, karta=%.0f ms, sb=%.0f ms)",
            repo.name, ticket, total_s, rebase_ms, merge_ms, term_ms, sb_ms,
        )

    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "commit_sha": commit_sha,
        "branch": merge_info["current_branch"],
        "merged_branch": merge_info.get("merged_branch"),
        "terminal_closed": terminal_closed,
        "backlog_updated": backlog_updated,
        "second_brain_updated": sb_updated,
        "second_brain_committed": sb_committed,
        "message": f"Zadanie {ticket} zostało pomyślnie odebrane i zamknięte.",
    }
