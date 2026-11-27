"""Fasada skanera repozytoriów Git, płotów zadań, stopek commitów i kontraktów maszynowych (AGP-174).

Re-eksportuje funkcje z pakietów warstw (`src/domain/scan/`, `src/adapters/scan/`, `src/api/scan/`)
oraz symbole z `src/fence_parser.py` z pełną zgodnością wsteczną dla wszystkich importerów.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

# Zapewnienie dostępności głównego katalogu repozytorium w sys.path przy bezpośrednim wywołaniu
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.adapters.scan.files import (  # noqa: E402, F401
    discover_repositories,
    scan_contracts,
)
from src.adapters.scan.git_reads import (  # noqa: E402, F401
    DEFAULT_HISTORY_MAX_COMMITS,
    has_ticket_commits,
    scan_committed_tickets,
    scan_git_status,
    scan_task_branches,
    scan_trailers,
    scan_worktrees,
)
from src.api.scan.commit_map import (  # noqa: E402, F401
    has_implementation_commits,
    scan_commit_ticket_map,
    scan_implementation_tickets,
)
from src.api.scan.repository import (  # noqa: E402, F401
    scan_and_save,
    scan_multiple_repositories,
    scan_repository,
)
from src.api.scan.tasks import (  # noqa: E402, F401
    _clear_scan_warnings,
    _disappeared_backlog_tickets,
    _known_backlog_tickets,
    _last_logged_warnings,
    _scan_tasks_uncached,
    _scan_warnings,
    peek_scan_warnings,
    scan_tasks,
)
from src.domain.scan.backlog import parse_backlog_tasks  # noqa: E402, F401
from src.domain.scan.graph import detect_task_cycles  # noqa: E402, F401
from src.domain.scan.paths import (  # noqa: E402, F401
    extract_task_dependencies,
    is_fence_or_backlog_path,
    is_metadata_path,
    normalize_fence_path,
    paths_overlap,
)
from src.fence_parser import (  # noqa: E402, F401  extract_task_role re-eksportowany dla zgodności importów (AGP-028)
    ACTIVE_STATUSES,
    compute_task_status,
    extract_allowed_paths,
    extract_receipt,
    extract_task_role,
    extract_verification_events,
    parse_task_roles,
    resolve_verifier_kind,
    summarize_verification,
)

logger = logging.getLogger("agentpulse.scanner")
