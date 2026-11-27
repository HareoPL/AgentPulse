"""Podpakiet warstwy adapterów dla operacji Git i zarządzania worktree (AGP-173).

Moduły podpakietu tworzą graf acykliczny (`repo_state` ← `worktree_registry` ← `worktrees`, `repo_state` ← `integration`)
i nie importują fasad (`src.git_ops`, `src.task_manager`, `src.server`).
"""
