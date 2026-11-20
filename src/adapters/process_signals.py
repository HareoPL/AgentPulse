"""Adapter wysyłania sygnałów SIGTERM / SIGKILL z weryfikacją tożsamości PID (AGP-131).

Warstwa `adapters`: importuje wyłącznie `src.ports` i bibliotekę standardową.
"""
from __future__ import annotations

import logging
import os
import signal
import threading
from typing import Callable, Sequence

from src.ports.processes import ProcessRecord, ProcessTable

logger = logging.getLogger("agentpulse.process_signals")

DEFAULT_GRACE_S = 10.0
KillFn = Callable[[int, int], None]
ScheduleFn = Callable[[float, Callable[[], None]], None]


def _default_schedule(delay: float, fn: Callable[[], None]) -> None:
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()


class ProcessSignals:
    """Implementacja `ProcessSignaller`: SIGTERM od razu, po `grace_s` SIGKILL przy tym samym `start_time`."""

    def __init__(
        self,
        table: ProcessTable,
        kill: KillFn | None = None,
        schedule: ScheduleFn | None = None,
    ) -> None:
        self._table = table
        self._injected_kill = kill is not None
        self._kill: KillFn = kill if kill is not None else os.kill
        self._schedule: ScheduleFn = schedule if schedule is not None else _default_schedule

    def _blocked_in_pytest(self) -> bool:
        return not self._injected_kill and "PYTEST_CURRENT_TEST" in os.environ

    def _send_sigterm(self, target: ProcessRecord) -> bool:
        ident = self._table.identity(target.pid)
        if ident is None or ident[0] != target.start_time:
            return False
        try:
            self._kill(target.pid, signal.SIGTERM)
            return True
        except (ProcessLookupError, PermissionError) as exc:
            logger.debug("SIGTERM pid=%d pominięty: %s", target.pid, exc)
            return False

    def _escalate_sigkill(self, targets: Sequence[ProcessRecord]) -> None:
        if self._blocked_in_pytest():
            return
        for target in targets:
            ident = self._table.identity(target.pid)
            if ident is None:
                continue
            cur_start, cur_state = ident
            if cur_start != target.start_time or cur_state == "Z":
                continue
            try:
                self._kill(target.pid, signal.SIGKILL)
                logger.warning(
                    "Sprzątanie procesów: SIGKILL pid=%d (%s) po upływie okresu łaski.",
                    target.pid,
                    target.program,
                )
            except (ProcessLookupError, PermissionError) as exc:
                logger.debug("SIGKILL pid=%d pominięty: %s", target.pid, exc)

    def terminate(self, targets: Sequence[ProcessRecord], grace_s: float = DEFAULT_GRACE_S) -> None:
        """Wysyła SIGTERM do celów o zgodnym `start_time` i nieblokująco planuje SIGKILL po `grace_s`."""
        if not targets:
            return
        if self._blocked_in_pytest():
            logger.warning(
                "Zablokowano wysyłanie sygnałów procesów w trakcie pytest (cele: %d).",
                len(targets),
            )
            return
        sent = [target for target in targets if self._send_sigterm(target)]
        if sent:
            self._schedule(grace_s, lambda: self._escalate_sigkill(sent))
