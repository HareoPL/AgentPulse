"""Czysta logika domeny konfiguracji recenzenta QA (`claude` / `agy`, model i profil roli; AGP-225).

Moduł warstwy `domain/` bez I/O i bez importów `src.*`: stałe kluczy konfiguracji, niemutowalna
`QAConfig`, normalizacja i walidacja `qa_reviewer_tool` / `qa_reviewer_model` oraz usuwanie
frontmattera YAML z profili `.claude/agents/<rola>.md`.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("agentpulse.qa_reviewer")

QA_REVIEWER_TOOL_KEY = "qa_reviewer_tool"
QA_REVIEWER_MODEL_KEY = "qa_reviewer_model"
QA_REVIEWER_CONFIG_KEYS: frozenset[str] = frozenset({QA_REVIEWER_TOOL_KEY, QA_REVIEWER_MODEL_KEY})

DEFAULT_QA_REVIEWER_TOOL = "claude"
SUPPORTED_QA_REVIEWER_TOOLS: tuple[str, ...] = ("claude", "agy")

QA_REVIEWER_MODEL_MAX_LEN = 128
QA_REVIEWER_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{0,128}$")
DEFAULT_QA_DIFF_MAX_CHARS = 40_000

_FRONTMATTER_RE = re.compile(r"\A\ufeff?---[ \t]*\r?\n(?:.*?\r?\n)?---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def _positive_number(cfg: Mapping[str, Any], key: str, default: float, cast: type) -> Any:
    try:
        value = cast(cfg.get(key, default))
    except (TypeError, ValueError):
        logger.warning("Niepoprawna wartość %s=%r w agentpulse.json — przyjęto %s.", key, cfg.get(key), default)
        return cast(default)
    return value if value > 0 else cast(default)


def normalize_qa_reviewer_tool(value: Any) -> str:
    """Normalizuje nazwę narzędzia recenzenta QA; `None` lub pusty ciąg ⇒ `claude`."""
    if value is None:
        return DEFAULT_QA_REVIEWER_TOOL
    cleaned = str(value).strip().lower()
    return cleaned or DEFAULT_QA_REVIEWER_TOOL


def normalize_qa_reviewer_model(value: Any) -> str:
    """Normalizuje opcjonalny model recenzenta QA; `None` ⇒ pusty ciąg (model domyślny narzędzia)."""
    if value is None:
        return ""
    return str(value).strip()


@dataclass(frozen=True)
class QAConfig:
    """Parametry recenzji z opcjonalnych kluczy `qa_*` w `agentpulse.json` (AGP-092, AGP-225)."""

    tool: str = DEFAULT_QA_REVIEWER_TOOL
    model: str = ""
    max_attempts: int = 3
    retry_cooldown_s: float = 300.0
    start_timeout_s: float = 120.0
    review_timeout_s: float = 1800.0
    diff_max_chars: int = DEFAULT_QA_DIFF_MAX_CHARS

    @classmethod
    def from_mapping(cls, cfg: Mapping[str, Any] | None) -> QAConfig:
        cfg = cfg or {}
        return cls(
            tool=normalize_qa_reviewer_tool(cfg.get(QA_REVIEWER_TOOL_KEY)),
            model=normalize_qa_reviewer_model(cfg.get(QA_REVIEWER_MODEL_KEY)),
            max_attempts=_positive_number(cfg, "qa_max_attempts", 3, int),
            retry_cooldown_s=_positive_number(cfg, "qa_retry_cooldown_s", 300.0, float),
            start_timeout_s=_positive_number(cfg, "qa_start_timeout_s", 120.0, float),
            review_timeout_s=_positive_number(cfg, "qa_review_timeout_s", 1800.0, float),
            diff_max_chars=_positive_number(cfg, "qa_diff_max_chars", DEFAULT_QA_DIFF_MAX_CHARS, int),
        )


def _validate_qa_tool(raw_tool: Any) -> str | None:
    allowed = ", ".join(SUPPORTED_QA_REVIEWER_TOOLS)
    if not isinstance(raw_tool, str) or not raw_tool.strip():
        return f"Pole {QA_REVIEWER_TOOL_KEY} musi być niepustym napisem (dozwolone: {allowed})."
    if raw_tool.strip().lower() not in SUPPORTED_QA_REVIEWER_TOOLS:
        return f"Nieobsługiwane narzędzie recenzenta QA '{raw_tool.strip()}' (dozwolone: {allowed})."
    return None


def _validate_qa_model(raw_model: Any) -> str | None:
    if not isinstance(raw_model, str):
        return f"Pole {QA_REVIEWER_MODEL_KEY} musi być napisem."
    cleaned = raw_model.strip()
    if len(cleaned) > QA_REVIEWER_MODEL_MAX_LEN:
        return f"Pole {QA_REVIEWER_MODEL_KEY} przekracza limit {QA_REVIEWER_MODEL_MAX_LEN} znaków."
    if "\n" in cleaned or "\r" in cleaned or not QA_REVIEWER_MODEL_RE.fullmatch(cleaned):
        return (
            f"Pole {QA_REVIEWER_MODEL_KEY} zawiera niedozwolone znaki "
            "(dozwolone: litery, cyfry oraz . _ : / -; bez spacji i znaków powłoki)."
        )
    return None


def validate_qa_reviewer_config(body: Mapping[str, Any]) -> str | None:
    """Waliduje `qa_reviewer_tool` i `qa_reviewer_model` z ciała `POST /api/config`; `None` = poprawne."""
    if QA_REVIEWER_TOOL_KEY in body:
        err = _validate_qa_tool(body[QA_REVIEWER_TOOL_KEY])
        if err:
            return err
    if QA_REVIEWER_MODEL_KEY in body:
        return _validate_qa_model(body[QA_REVIEWER_MODEL_KEY])
    return None


def strip_profile_frontmatter(text: str) -> str:
    """Usuwa wiodący blok YAML frontmatter (`---` … `---`) z pliku `.claude/agents/<rola>.md`."""
    return _FRONTMATTER_RE.sub("", text, count=1).strip()
