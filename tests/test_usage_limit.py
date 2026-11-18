"""Testy czystej logiki limitu konta narzędzia recenzenta QA (src/domain/usage_limit.py, AGP-137).

Wyrocznia: kształt rekordu limitu z transkryptów `claude` 2.1.319 (pomiar Planisty 2026-11-18, „Stan obecny” 2 płotu),
tekst ekranu z incydentów AGP-100 / AGP-130 („You've hit your 5-hour limit · resets 4:20pm (UTC)”), czas resetu
liczony niezależnie przez `calendar.timegm`; reguły decyzji z punktu 1 „Zachowania po zmianie”.
"""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from src.domain.usage_limit import (
    ACTION_FAIL, ACTION_GRACE, ACTION_RESUME, ACTION_WAIT, LIMIT_RESUME_GRACE_S, UsageLimit, build_resume_order,
    decide_limit_step, format_utc, limit_from_records, limit_from_screen,
)
from src.prompts import NONCE_VERDICT_LINE_RE, REVIEW_END_MARKER, VERDICT_LINE_RE

RESET = datetime(2026, 11, 18, 16, 20, tzinfo=timezone.utc)
RESET_EPOCH = calendar.timegm((2026, 11, 18, 16, 20, 0))
SCREEN_LIMIT = "You've hit your 5-hour limit · resets 4:20pm (UTC)"
CONTINUE_TEXT = (
    "Your claude.ai usage limit has reset. Continue the task you were working on when the limit was reached; "
    "do not repeat work that is already complete."
)
COOLDOWN = 300.0


def limit_record(*, quota: bool = True, params: bool = True, resets: Any = RESET_EPOCH) -> dict[str, Any]:
    """Wiersz JSONL limitu w kształcie z pomiaru Planisty (wartości fikcyjne)."""
    info = {"status": "rejected", "resetsAt": resets, "rateLimitType": "five_hour"}
    rec: dict[str, Any] = {
        "type": "assistant", "isApiErrorMessage": True, "error": "rate_limit", "apiError": "usage_limit_reached",
        "apiErrorStatus": 429, "message": {"model": "<synthetic>", "content": [{"type": "text", "text": SCREEN_LIMIT}]},
    }
    if quota:
        rec["quotaLimits"] = dict(info)
    if params:
        rec["apiErrorParams"] = {"rate_limit_info": dict(info)}
    return rec


def user_record(text: str = "zlecenie") -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": text}}


# ---------------------------------------------------------------- transkrypt

@pytest.mark.parametrize(("quota", "params"), [(True, True), (True, False), (False, True)])
def test_records_limit_reads_resets_at_from_both_sources(quota: bool, params: bool) -> None:
    limit = limit_from_records([user_record(), limit_record(quota=quota, params=params), {"type": "system"}])
    assert limit == UsageLimit(RESET, "five_hour")


def test_records_auto_continuation_after_limit_is_no_limit() -> None:
    assert limit_from_records([user_record(), limit_record(), user_record(CONTINUE_TEXT)]) is None


def test_records_limit_not_last_turn_is_no_limit() -> None:
    answer = {"type": "assistant", "message": {"content": [{"type": "text", "text": "WERDYKT-3fa91c07: PASS"}]}}
    assert limit_from_records([limit_record(), answer]) is None
    assert limit_from_records([]) is None


def test_records_without_resets_at_is_limit_without_time() -> None:
    limit = limit_from_records([limit_record(resets=None)])
    assert limit is not None and limit.reset_at is None


def test_records_past_reset_is_still_a_limit() -> None:
    old = calendar.timegm((2020, 1, 1, 0, 0, 0))
    limit = limit_from_records([limit_record(resets=old)])
    assert limit is not None and limit.reset_at == datetime(2020, 1, 1, tzinfo=timezone.utc)


# ---------------------------------------------------------------- ekran

def screen(*lines: str, marker: bool = True) -> str:
    head = f"> zlecenie recenzji\n{REVIEW_END_MARKER}\n" if marker else ""
    return head + "\n".join(lines) + "\n"


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 11, 18, 16, 21, tzinfo=timezone.utc), RESET),
        (datetime(2026, 11, 18, 5, 0, tzinfo=timezone.utc), RESET),
        (datetime(2026, 11, 19, 1, 0, tzinfo=timezone.utc), RESET),
        # Decyzja Właściciela 2026-11-18 (sprzeczność przykładu płotu): przy 04:00 najbliższe wystąpienie to wczoraj 16:20.
        (datetime(2026, 11, 19, 4, 0, tzinfo=timezone.utc), RESET),
    ],
)
def test_screen_clock_is_nearest_occurrence(now: datetime, expected: datetime) -> None:
    limit = limit_from_screen(screen("● Analiza", SCREEN_LIMIT), now)
    assert limit is not None and limit.reset_at == expected and limit.kind == "5-hour"


def test_screen_curly_apostrophe_and_full_hour() -> None:
    now = datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc)
    limit = limit_from_screen(screen("You’ve hit your weekly limit · resets 11am (UTC)"), now)
    assert limit is not None and limit.reset_at == datetime(2026, 11, 18, 11, 0, tzinfo=timezone.utc)


def test_screen_limit_before_marker_is_ignored() -> None:
    text = f"{SCREEN_LIMIT}\n{REVIEW_END_MARKER}\n● Odpowiedź bez limitu\n"
    assert limit_from_screen(text, RESET) is None


def test_screen_reset_notice_after_limit_is_no_limit() -> None:
    assert limit_from_screen(screen(SCREEN_LIMIT, CONTINUE_TEXT), RESET) is None


def test_screen_without_marker_reads_whole_text() -> None:
    limit = limit_from_screen(screen(SCREEN_LIMIT, marker=False), RESET)
    assert limit is not None and limit.reset_at == RESET


@pytest.mark.parametrize("line", [
    "You've hit your 5-hour limit · resets 4:20pm (Europe/Warsaw)",
    "You've hit your 5-hour limit · resets 16:20 (UTC)",
])
def test_screen_other_zone_or_format_is_limit_without_time(line: str) -> None:
    limit = limit_from_screen(screen(line), RESET)
    assert limit is not None and limit.reset_at is None


def test_screen_without_limit_line_is_none() -> None:
    assert limit_from_screen(screen("● WERDYKT-3fa91c07: PASS"), RESET) is None
    assert limit_from_screen("", RESET) is None


# ---------------------------------------------------------------- decyzja

NOW = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)


def test_decision_wait_new_limit_resets_resends() -> None:
    decision = decide_limit_step({"limit_resends": 1}, UsageLimit(RESET, "five_hour"), NOW, COOLDOWN)
    assert decision.action == ACTION_WAIT and decision.is_new_limit
    assert decision.fields == {
        "state": "limit_wait", "next_retry_at": format_utc(RESET), "limit_until": format_utc(RESET),
        "last_error": "usage_limit: claude five_hour — wznowienie po 16:20 UTC", "limit_resends": 0,
    }


def test_decision_wait_same_limit_keeps_resends() -> None:
    rec = {"limit_until": format_utc(RESET), "limit_resends": 1}
    decision = decide_limit_step(rec, UsageLimit(RESET, "five_hour"), NOW, COOLDOWN)
    assert decision.action == ACTION_WAIT and not decision.is_new_limit and "limit_resends" not in decision.fields


def test_decision_grace_after_reset_while_transcript_still_limited() -> None:
    now = RESET + timedelta(seconds=60)
    decision = decide_limit_step({"limit_until": format_utc(RESET), "limit_resends": 0}, UsageLimit(RESET, "five_hour"), now, COOLDOWN)
    assert decision.action == ACTION_GRACE
    assert decision.fields["state"] == "limit_wait" and decision.fields["next_retry_at"] == format_utc(now + timedelta(seconds=30))
    assert "16:20" in decision.fields["last_error"] and "five_hour" in decision.fields["last_error"]


def test_decision_grace_when_no_limit_and_waiting() -> None:
    now = RESET + timedelta(seconds=10)
    decision = decide_limit_step({"limit_until": format_utc(RESET)}, None, now, COOLDOWN)
    assert decision.action == ACTION_GRACE and decision.fields["last_error"].startswith("usage_limit: claude —")


def test_decision_resume_after_grace_then_fail_after_resend() -> None:
    now = RESET + timedelta(seconds=LIMIT_RESUME_GRACE_S + 1)
    rec = {"limit_until": format_utc(RESET), "limit_resends": 0}
    assert decide_limit_step(rec, None, now, COOLDOWN).action == ACTION_RESUME
    assert decide_limit_step({**rec, "limit_resends": 1}, None, now, COOLDOWN).action == ACTION_FAIL
    assert decide_limit_step({**rec, "limit_resends": 1}, UsageLimit(RESET), now, COOLDOWN).action == ACTION_FAIL


def test_decision_no_limit_without_waiting_is_fail() -> None:
    assert decide_limit_step({}, None, NOW, COOLDOWN).action == ACTION_FAIL
    assert decide_limit_step(None, None, NOW, COOLDOWN).action == ACTION_FAIL


def test_decision_limit_without_time() -> None:
    fresh = decide_limit_step({}, UsageLimit(None), NOW, COOLDOWN)
    assert fresh.action == ACTION_WAIT and fresh.fields["limit_until"] == format_utc(NOW + timedelta(seconds=COOLDOWN))
    until = NOW + timedelta(seconds=100)
    same = decide_limit_step({"limit_until": format_utc(until)}, UsageLimit(None), NOW, COOLDOWN)
    assert same.action == ACTION_WAIT and same.fields["limit_until"] == format_utc(until) and not same.is_new_limit
    past = decide_limit_step({"limit_until": format_utc(NOW - timedelta(seconds=5))}, UsageLimit(None), NOW, COOLDOWN)
    assert past.action == ACTION_GRACE


def test_decision_past_limit_with_empty_until_enters_grace_not_fail() -> None:
    now = RESET + timedelta(seconds=20)
    decision = decide_limit_step({}, UsageLimit(RESET, "five_hour"), now, COOLDOWN)
    assert decision.action == ACTION_GRACE
    assert decision.fields["limit_until"] == format_utc(RESET) and decision.fields["limit_resends"] == 0


def test_decision_past_limit_long_ago_with_empty_until_resumes() -> None:
    now = RESET + timedelta(hours=2)
    decision = decide_limit_step({}, UsageLimit(RESET), now, COOLDOWN)
    assert decision.action == ACTION_RESUME and decision.fields["limit_until"] == format_utc(RESET)


# ---------------------------------------------------------------- zlecenie wznowienia

def test_resume_order_has_no_verdict_line_and_no_end_marker() -> None:
    order = build_resume_order("AGP-201", ".agentpulse/prompts/AGP-201-qa.md", "3fa91c07")
    assert "`.agentpulse/prompts/AGP-201-qa.md`" in order and "3fa91c07" in order and "Limit konta się odnowił" in order
    assert REVIEW_END_MARKER not in order
    assert not VERDICT_LINE_RE.search(order) and not NONCE_VERDICT_LINE_RE.search(order)
    assert "WERDYKT-3fa91c07:" not in order
