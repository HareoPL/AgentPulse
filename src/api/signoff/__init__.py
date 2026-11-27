"""Podpakiet warstwy API dla potoku odbioru technicznego zadań (AGP-173).

Moduły podpakietu tworzą graf acykliczny (`steps` ← `worktree_flow`, `main_tree_flow` ← `pipeline`)
i nie importują fasad (`src.git_ops`, `src.task_manager`, `src.server`), `src.api.server.*` ani `src.terminal_bridge`.
"""
