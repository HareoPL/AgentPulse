"""Testy warstwy portów, domeny i magazynu bramki scalenia (AGP-111, pkt 1, 2, 3, 5, 9(i)–(iii)).

Wyrocznia: specyfikacja `docs/tasks/AGP-111.md` (D-20, D1–D6, punkty 1–3, 5, 9(i)–(iii)).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from src.adapters.merge_gate_store import (
    RETENTION_S,
    ConfirmRecord,
    MergeGateStore,
    MergeGateStoreError,
    RunStartSpec,
    mode_config_path,
    read_repo_mode,
    write_repo_mode,
)
from src.domain.merge_gate import (
    MODE_BLOCK,
    MODE_OFF,
    MODE_WARN,
    REASON_NOT_CONFIRMABLE,
    REASON_REASON_REQUIRED,
    REASON_STALE,
    VERDICT_CONFIRMED,
    VERDICT_FAIL,
    VERDICT_MISSING,
    VERDICT_NEEDS_CONFIRMATION,
    VERDICT_NOT_APPLICABLE,
    VERDICT_OFF,
    VERDICT_PASS,
    VERDICT_QUEUED,
    VERDICT_RUNNING,
    VERDICT_STALE,
    WARNING_SKIPPED_PREFIX,
    CommitInfo,
    DefaultGateListSource,
    RunSnapshot,
    compute_fence_diff,
    compute_filtered_tree_hash,
    evaluate_gates_status,
    evaluate_main_drift,
    evaluate_refs,
    hash_session_id,
    hash_text,
    is_builtin_gate,
    is_drift_exempt_path,
    is_plan_only_path,
    is_run_stale,
    parse_pytest_summary,
    resolve_verdict,
    run_snapshot_from_row,
    strip_receipt_section,
    truncate_log_tail,
    validate_confirmation,
)
from src.ports.merge_gate import GateResult, GateSpec

SHA_A = "a" * 40
SHA_B = "b" * 40
MAIN_1 = "1" * 40


def _res(gate_id: str, status: str = "pass") -> GateResult:
    return GateResult(gate_id=gate_id, sha=SHA_A, status=status, exit_code=0 if status == "pass" else 1, duration_ms=10, summary=status)  # type: ignore[arg-type]


# --- (i) Werdykt i lista bramek ---

def test_i_default_gate_list_order_and_xdist() -> None:
    plain = DefaultGateListSource(has_xdist=False).gates_for(Path("/tmp/r"), "AGP-111")
    assert [g.id for g in plain] == ["refs", "main-drift", "range", "tests"]
    assert [is_builtin_gate(g) for g in plain] == [True, True, False, False]
    assert "-n" not in plain[3].command and plain[3].timeout_s == 2400

    xdist = DefaultGateListSource(has_xdist=True).gates_for(Path("/tmp/r"), "AGP-111")
    assert xdist[3].command[-2:] == ("-n", "2")


def test_i_evaluate_gates_status_all_combinations() -> None:
    assert evaluate_gates_status([], []) == "fail"
    opt_only = [GateSpec(id="lint", env="host", command=("true",), required=False)]
    assert evaluate_gates_status(opt_only, [_res("lint", "pass")]) == "fail"

    specs = [
        GateSpec(id="a", env="host", command=("@refs",), required=True),
        GateSpec(id="b", env="lab", command=("make",), required=True),
        GateSpec(id="c", env="host", command=("echo",), required=False),
    ]
    assert evaluate_gates_status(specs, [_res("a", "pass"), _res("b", "pass"), _res("c", "fail")]) == "pass"
    for bad in ("fail", "error", "unavailable"):
        assert evaluate_gates_status(specs, [_res("a", "pass"), _res("b", bad)]) == "fail"
    assert evaluate_gates_status(specs, [_res("a", "pass")]) == "fail"


def test_i_resolve_verdict_all_states() -> None:
    base = dict(mode=MODE_BLOCK, applicable=True, current_branch_sha=SHA_A, current_main_filtered_hash="mh1", current_fence_hash="fh1")
    assert resolve_verdict(mode=MODE_OFF, applicable=True, run=None) == VERDICT_OFF
    assert resolve_verdict(mode=MODE_BLOCK, applicable=False, run=None) == VERDICT_NOT_APPLICABLE
    assert resolve_verdict(run=None, **base) == VERDICT_MISSING
    assert resolve_verdict(run=RunSnapshot(status="queued", branch_sha=SHA_A), **base) == VERDICT_QUEUED
    assert resolve_verdict(run=RunSnapshot(status="running", branch_sha=SHA_A), **base) == VERDICT_RUNNING

    fresh_pass = RunSnapshot(status="pass", branch_sha=SHA_A, main_filtered_hash="mh1", fence_hash="fh1", tree_hash="th1")
    assert resolve_verdict(run=fresh_pass, **base) == VERDICT_PASS
    assert resolve_verdict(run=RunSnapshot(**{**fresh_pass.__dict__, "fence_diff": "@@ diff"}), **base) == VERDICT_NEEDS_CONFIRMATION
    assert resolve_verdict(run=RunSnapshot(**{**fresh_pass.__dict__, "status": "fail"}), **base) == VERDICT_FAIL
    assert resolve_verdict(run=RunSnapshot(**{**fresh_pass.__dict__, "status": "error"}), **base) == VERDICT_FAIL
    confirmed = RunSnapshot(**{**fresh_pass.__dict__, "status": "fail", "confirmed_at": 100.0, "confirmed_tree_hash": "th1"})
    assert resolve_verdict(run=confirmed, **base) == VERDICT_CONFIRMED
    wrong_tree = RunSnapshot(**{**confirmed.__dict__, "confirmed_tree_hash": "th_other"})
    assert resolve_verdict(run=wrong_tree, **base) == VERDICT_FAIL


# --- (ii) Ważność i ścieżki D3 ---

def test_ii_filtered_tree_hash_ignores_d3_plan_paths_only() -> None:
    base_entries = [("100644", "111", "src/app.py"), ("100644", "222", "tests/test_app.py")]
    with_plan = [
        *base_entries,
        ("100644", "333", "docs/plans/backlog.md"),
        ("100644", "444", "docs/tasks/AGP-999.md"),
        ("100644", "555", "docs/CHANGELOG.md"),
        ("100644", "666", "docs/decisions.md"),
    ]
    assert compute_filtered_tree_hash(base_entries) == compute_filtered_tree_hash(with_plan)
    with_src_change = [("100644", "999", "src/app.py"), ("100644", "222", "tests/test_app.py")]
    assert compute_filtered_tree_hash(base_entries) != compute_filtered_tree_hash(with_src_change)
    assert is_plan_only_path("./docs/plans/roadmap.md") is True
    assert is_plan_only_path("docs/guide.md") is False


def test_ii_stale_triggers_for_pass_and_fail_runs() -> None:
    for status in ("pass", "fail", "error"):
        run = RunSnapshot(status=status, branch_sha=SHA_A, main_filtered_hash="mh1", fence_hash="fh1", tree_hash="th1")
        assert is_run_stale(run, current_branch_sha=SHA_A, current_main_filtered_hash="mh1", current_fence_hash="fh1") is False
        assert resolve_verdict(mode=MODE_WARN, applicable=True, run=run, current_branch_sha=SHA_B, current_main_filtered_hash="mh1", current_fence_hash="fh1") == VERDICT_STALE
        assert resolve_verdict(mode=MODE_WARN, applicable=True, run=run, current_branch_sha=SHA_A, current_main_filtered_hash="mh2", current_fence_hash="fh1") == VERDICT_STALE
        assert resolve_verdict(mode=MODE_WARN, applicable=True, run=run, current_branch_sha=SHA_A, current_main_filtered_hash="mh1", current_fence_hash="fh2") == VERDICT_STALE


# --- (iii) @refs i @main-drift ---

def test_iii_evaluate_refs_rejects_foreign_or_missing_refs() -> None:
    ok_commit = CommitInfo(sha=SHA_A, subject="feat: x", body="feat: x\n\nRefs: AGP-111")
    foreign = CommitInfo(sha=SHA_B, subject="feat: y", body="feat: y\n\nRefs: AGP-999")
    missing = CommitInfo(sha=MAIN_1, subject="feat: z", body="feat: z")
    assert evaluate_refs([ok_commit], "AGP-111")[0] is True
    assert evaluate_refs([ok_commit, foreign], "AGP-111")[0] is False
    assert evaluate_refs([missing], "AGP-111")[0] is False


def test_iii_evaluate_main_drift_rules() -> None:
    assert is_drift_exempt_path("docs/plans/backlog.md") is True
    assert is_drift_exempt_path(".claude/agents/x.md") is True
    assert is_drift_exempt_path(".agents/skills/x.md") is True
    assert is_drift_exempt_path("tests/fixtures/a.json") is True
    assert is_drift_exempt_path("README.md") is True
    assert is_drift_exempt_path("src/server.py") is False

    code_no_signoff = CommitInfo(sha=SHA_A, subject="feat: x", body="feat: x\n\nRefs: AGP-200", files=("src/x.py",))
    signoff_200 = CommitInfo(
        sha=SHA_B, subject="docs(tasks): odbior",
        body="docs(tasks): odbior\n\nRefs: AGP-200\nWyrocznia: odbior wlasciciela",
        files=("docs/tasks/AGP-200.md",),
    )
    docs_only = CommitInfo(sha=MAIN_1, subject="docs: plan", body="docs: plan\n\nRefs: AGP-001", files=("docs/plans/backlog.md", "CLAUDE.md"))

    assert evaluate_main_drift([docs_only])[0] is True
    assert evaluate_main_drift([code_no_signoff])[0] is False
    assert evaluate_main_drift([code_no_signoff, signoff_200])[0] is True
    # Odbiór PRZED zmianą kodu nie zwalnia późniejszej zmiany bez odbioru
    assert evaluate_main_drift([signoff_200, code_no_signoff])[0] is False


def test_fence_diff_ignores_receipt_and_validates_confirm() -> None:
    fence_v1 = "# AGP-111\n\n## Cel\nA\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n"
    fence_v1_signed = "# AGP-111\n\n## Cel\nA\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono: cos\n"
    fence_v2 = "# AGP-111\n\n## Cel\nB\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n"
    assert strip_receipt_section(fence_v1) == strip_receipt_section(fence_v1_signed)
    assert compute_fence_diff(fence_v1, fence_v1_signed, "AGP-111") == ""
    diff = compute_fence_diff(fence_v1, fence_v2, "AGP-111")
    assert "-A" in diff and "+B" in diff

    run_fail = RunSnapshot(status="fail", branch_sha=SHA_A, tree_hash="th1")
    assert validate_confirmation(verdict=VERDICT_FAIL, run=run_fail, requested_head=SHA_B, current_head=SHA_A, reason="1234567890")[:2] == (409, REASON_STALE)  # type: ignore[index]
    assert validate_confirmation(verdict=VERDICT_FAIL, run=run_fail, requested_head=SHA_A, current_head=SHA_A, reason="  short  ")[:2] == (400, REASON_REASON_REQUIRED)  # type: ignore[index]
    assert validate_confirmation(verdict=VERDICT_FAIL, run=run_fail, requested_head=SHA_A, current_head=SHA_A, reason="poprawny powod obejscia") is None
    assert validate_confirmation(verdict=VERDICT_NEEDS_CONFIRMATION, run=RunSnapshot(status="pass", branch_sha=SHA_A, tree_hash="th1", fence_diff=diff), requested_head=SHA_A, current_head=SHA_A, reason="") is None
    assert validate_confirmation(verdict=VERDICT_FAIL, run=RunSnapshot(status="error", branch_sha=SHA_A, tree_hash=""), requested_head=SHA_A, current_head=SHA_A, reason="poprawny powod obejscia")[:2] == (409, REASON_NOT_CONFIRMABLE)  # type: ignore[index]
    assert validate_confirmation(verdict=VERDICT_PASS, run=RunSnapshot(status="pass", branch_sha=SHA_A, tree_hash="th1"), requested_head=SHA_A, current_head=SHA_A, reason="poprawny powod obejscia")[:2] == (409, REASON_NOT_CONFIRMABLE)  # type: ignore[index]


def test_pytest_summary_and_log_tail_helpers() -> None:
    lines = [f"FAILED tests/test_x.py::test_{i}" for i in range(12)]
    lines.append("10 passed, 12 failed, 1 skipped in 4.20s")
    summary = parse_pytest_summary("\n".join(lines), exit_code=1, profiles_missing=False)
    assert summary.startswith(WARNING_SKIPPED_PREFIX)
    assert "passed=10, failed=12, skipped=1" in summary
    assert "test_9" in summary and "test_10" not in summary

    clean = parse_pytest_summary("5 passed in 0.2s", exit_code=0, profiles_missing=True)
    assert clean.startswith(WARNING_SKIPPED_PREFIX)
    assert len(truncate_log_tail("ż" * 50000).encode("utf-8")) <= 64 * 1024
    assert len(hash_session_id("secret-cookie")) == 16 and hash_text("a") != hash_text("b")


# --- Magazyn SQLite i plik trybów ---

def test_store_crud_confirm_alias_anchor_interrupted_and_retention(tmp_path: Path) -> None:
    store = MergeGateStore(tmp_path / "agentpulse.db")
    t0 = 1_000_000.0
    store.create_or_replace_run(RunStartSpec(
        repo="AgentPulse", ticket="AGP-111", sha=SHA_A, status="running",
        main_sha=MAIN_1, main_filtered_hash="mh1", fence_hash="fh1", now=t0, work_dir="/tmp/g1", started_at=t0,
    ))
    store.save_gate_result("AgentPulse", "AGP-111", SHA_A, 0, _res("refs", "pass"))
    store.update_run("AgentPulse", "AGP-111", SHA_A, now=t0 + 5, status="fail", tree_hash="th1", summary="bad")
    store.confirm_run(
        "AgentPulse", "AGP-111", SHA_A,
        ConfirmRecord(tree_hash="th1", reason="powod obejscia dlugi", session_hash="abcd", now=t0 + 10),
    )

    loaded = store.get_run("AgentPulse", "AGP-111", SHA_A)
    assert loaded is not None and loaded["confirmed_reason"] == "powod obejscia dlugi"
    assert len(loaded["gates"]) == 1 and run_snapshot_from_row(loaded).tree_hash == "th1"

    assert store.alias_run_to_sha("AgentPulse", "AGP-111", SHA_A, SHA_B, now=t0 + 20) is True
    aliased = store.get_run("AgentPulse", "AGP-111", SHA_B)
    assert aliased is not None and aliased["confirmed_tree_hash"] == "th1" and len(aliased["gates"]) == 1

    store.set_main_anchor("AgentPulse", MAIN_1, now=t0)
    assert store.get_main_anchor("AgentPulse") == MAIN_1

    # Przerwany przebieg
    store.create_or_replace_run(RunStartSpec(
        repo="AgentPulse", ticket="AGP-112", sha=SHA_A, status="running",
        main_sha=MAIN_1, main_filtered_hash="mh1", fence_hash="fh1", now=t0 + 30, work_dir="/tmp/interrupted", started_at=t0 + 30,
    ))
    assert store.delete_interrupted_runs() == ["/tmp/interrupted"]
    assert store.get_run("AgentPulse", "AGP-112", SHA_A) is None

    # Retencja 30 dni
    assert store.purge(t0 + RETENTION_S + 100) == 2
    assert store.get_run("AgentPulse", "AGP-111", SHA_B) is None


def test_store_raises_on_corrupted_db(tmp_path: Path) -> None:
    bad_db = tmp_path / "broken.db"
    bad_db.write_bytes(b"not a sqlite database")
    store = MergeGateStore(bad_db)
    with pytest.raises(MergeGateStoreError):
        store.get_latest_run("AgentPulse", "AGP-111")


def test_mode_file_defaults_corrupt_and_atomic_recovery(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert read_repo_mode("AgentPulse", tmp_path) == MODE_OFF
    write_repo_mode("AgentPulse", MODE_WARN, tmp_path)
    assert read_repo_mode("AgentPulse", tmp_path) == MODE_WARN
    assert read_repo_mode("OtherRepo", tmp_path) == MODE_OFF

    cfg_path = mode_config_path(tmp_path)
    cfg_path.write_text("{corrupt json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert read_repo_mode("AgentPulse", tmp_path) == MODE_BLOCK
    assert any("nieczytelny" in r.message for r in caplog.records)

    cfg_path.write_text(json.dumps({"repositories": {"AgentPulse": "invalid"}}), encoding="utf-8")
    assert read_repo_mode("AgentPulse", tmp_path) == MODE_BLOCK

    cfg_path.write_text("{corrupt again", encoding="utf-8")
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        write_repo_mode("AgentPulse", MODE_OFF, tmp_path)
    assert read_repo_mode("AgentPulse", tmp_path) == MODE_OFF
    assert any("nieczytelny" in r.message for r in caplog.records)
