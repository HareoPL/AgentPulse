"""Bramka hooka `PreToolUse` karty Zarządcy na `agy` (`scripts/ap-gate`; AGP-226, D-26).

Czyta ze stdin zdarzenie hooka `agy` (JSON z `toolCall.name` i `toolCall.args.CommandLine`), argumenty
`--level Z1|Z2` i `--ws <ścieżka>`, a na stdout wypisuje dokładnie jeden obiekt JSON z decyzją
`src.domain.supervisor_agy.gate_decision` i kończy kodem 0. Każdy błąd (niepoprawny JSON, brak argumentu)
daje `deny` z kodem 0: pusty wynik hooka `agy` traktuje jako brak decyzji i pyta o zgodę (pomiar S8b).
Moduł nie korzysta z sieci, plików ani Herdr.
"""
from __future__ import annotations

import json
import logging
import sys
from collections.abc import Sequence
from typing import IO

from src.domain.supervisor_agy import gate_decision
from src.domain.supervisor_inbox import LEVEL_Z1, LEVEL_Z2

logger = logging.getLogger("agentpulse.ap_gate")

ERROR_REASON = "Bramka Zarządcy odrzuciła polecenie z powodu błędu odczytu zdarzenia."


class GateArgumentError(ValueError):
    """Brak albo niepoprawna postać argumentów `--level` / `--ws`."""


def parse_gate_args(argv: Sequence[str]) -> tuple[str, str]:
    """Zwraca `(level, ws)`; poziom spoza `Z1`/`Z2` ⇒ `Z1`, brak `--ws` ⇒ `GateArgumentError`."""
    values: dict[str, str] = {}
    items = list(argv)
    for index in range(0, len(items), 2):
        flag = items[index]
        if flag not in ("--level", "--ws") or index + 1 >= len(items):
            raise GateArgumentError(f"Nieoczekiwany argument bramki: {flag!r}.")
        values[flag] = items[index + 1]
    ws = values.get("--ws", "")
    if not ws:
        raise GateArgumentError("Brak argumentu --ws.")
    level = values.get("--level", LEVEL_Z1)
    return (level if level in (LEVEL_Z1, LEVEL_Z2) else LEVEL_Z1), ws


def decide(argv: Sequence[str], stdin_text: str) -> dict[str, str]:
    """Decyzja bramki dla argumentów i treści stdin; każdy wyjątek ⇒ `deny`."""
    try:
        level, ws = parse_gate_args(argv)
        payload = json.loads(stdin_text)
        if not isinstance(payload, dict):
            raise ValueError("Zdarzenie hooka nie jest obiektem JSON.")
        return gate_decision(payload, ws, level)
    except Exception as exc:
        logger.warning("Bramka Zarządcy: odmowa po błędzie (%s).", exc)
        return {"decision": "deny", "reason": ERROR_REASON}


def main(argv: Sequence[str] | None = None, stdin: IO[str] | None = None) -> int:
    """Wypisuje jedną linię JSON z decyzją i zawsze kończy kodem 0."""
    try:
        text = (stdin or sys.stdin).read()
    except Exception as exc:
        logger.warning("Bramka Zarządcy: nie odczytano stdin (%s).", exc)
        text = ""
    decision = decide(sys.argv[1:] if argv is None else argv, text)
    sys.stdout.write(json.dumps(decision, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
