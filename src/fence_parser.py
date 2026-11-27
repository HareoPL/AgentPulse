"""Fasada parsowania, walidacji i zapisów plików płotów zadań (docs/tasks/*.md) (AGP-174).

Zgodna ze Standardem Architektury Second Brain (`Python_Architecture_Standards.md`, `kb_layer_packages.md`):
- Re-eksportuje czyste funkcje domeny z `src/domain/fences/` oraz orkiestrację I/O z `src/api/scan/`
- Zachowuje pełną zgodność wsteczną wszystkich importów i sygnatury `compute_task_status`
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from src.api.scan.fence_file import (  # noqa: F401
    _fallback_status,
    _is_closed_in_backlog,
    _resolve_fence_committed,
    parse_task_file,
)
from src.api.scan.fence_writes import (  # noqa: F401
    ensure_backlog_in_task_fence,
    update_backlog,
    write_task_signoff,
)
from src.api.scan.verifier import resolve_verifier_kind  # noqa: F401
from src.domain.fences.paths import extract_allowed_paths  # noqa: F401
from src.domain.fences.receipt import (  # noqa: F401
    _FIELD_PATTERNS,
    _RECEIPT_HEADER_RE,
    _SECTION_HEADER_RE,
    TaskReceipt,
    _extract_receipt,
    extract_receipt,
    find_receipt_bounds,
    format_odbiór_section,
)
from src.domain.fences.roles import (  # noqa: F401
    _ARROW_RE,
    _PATH_ROLE_RULES,
    _ROLE_IMPL_RE,
    _ROLE_LINE_RE,
    _ROLE_TOKEN_RE,
    _ROLE_VERIFY_RE,
    _WRITER_TOOLS,
    TaskRoles,
    _frontmatter_tools,
    _role_from_paths,
    _role_token,
    extract_task_role,
    parse_task_roles,
)
from src.domain.fences.status import (  # noqa: F401
    _REVIEWER_RE,
    _STAGE_READY_RE,
    _VERDICT_RE,
    ACTIVE_STATUSES,
    EVENT_FAIL,
    EVENT_PASS,
    EVENT_READY,
    StatusSignals,
    extract_verification_events,
    summarize_verification,
    task_status,
)

logger = logging.getLogger("agentpulse.fence_parser")


def compute_task_status(
    *,
    is_closed: bool,
    has_fence: bool,
    has_verifier: bool,
    commit_flags: Mapping[str, Any] | None,
    is_in_branch_or_worktree: bool,
    fence_committed: bool = True,
) -> str:
    """Jedyna funkcja wyliczająca status zadania (D-09: z recenzentem stan wyznaczają stopki commitów)."""
    return task_status(
        StatusSignals(
            is_closed=is_closed,
            has_fence=has_fence,
            has_verifier=has_verifier,
            commit_flags=commit_flags,
            is_in_branch_or_worktree=is_in_branch_or_worktree,
            fence_committed=fence_committed,
        )
    )
