"""Podpakiet warstwy API dla orkiestracji skanera repozytoriów, płotów i zapisów odbioru (AGP-174).

Graf importów wewnątrz podpakietu jest acykliczny (`commit_map`, `verifier`, `fence_writes` bez zależności
wewnętrznych; `tasks` → `commit_map`, `verifier`; `fence_file` → `tasks`, `commit_map`, `verifier`;
`repository` → `tasks`). Moduły nie importują fasad (`src.scanner`, `src.fence_parser`, `src.server`)
ani `src.api.server.*`.
"""
