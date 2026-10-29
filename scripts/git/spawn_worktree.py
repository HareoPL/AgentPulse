#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Tworzy izolowany katalog git worktree dla konkretnego zadania i agenta (Przypadek 9 z VIALE).
# Użycie: python3 scripts/git/spawn_worktree.py <typ> <KLUCZ-NNN> <krotki-opis>
import shutil
import subprocess
import sys
from pathlib import Path

if len(sys.argv) < 4:
    print("Użycie: python3 scripts/git/spawn_worktree.py <typ> <KLUCZ-NNN> <krotki-opis>", file=sys.stderr)
    sys.exit(2)

b_type, ticket, desc = sys.argv[1], sys.argv[2], sys.argv[3]
repo_root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip())
fence = repo_root / "docs" / "tasks" / f"{ticket}.md"

if not fence.is_file():
    print(f"✗ Brak pliku płotu zadania: {fence}", file=sys.stderr)
    print("  Najpierw utwórz i zatwierdź płot zadania (pisze człowiek / proponuje architect-planner).", file=sys.stderr)
    sys.exit(1)

branch = f"{b_type}/{ticket}-{desc}"
wt_dir = repo_root.parent / f"worktree-{ticket}"

subprocess.run(["git", "worktree", "add", "-b", branch, str(wt_dir), "main"], cwd=repo_root, check=True)
shutil.copy2(fence, wt_dir / "docs" / "tasks" / f"{ticket}.md")
print(f"✓ Utworzono izolowane środowisko dla zadania {ticket}:")
print(f"  Katalog: {wt_dir}")
print(f"  Gałąź:   {branch}")
print(f"  Płot:    docs/tasks/{ticket}.md")
