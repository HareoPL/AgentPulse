"""Testy AGP-225: domena, zaufanie QA tylko-do-odczytu, uruchomienie recenzenta claude/agy i konfiguracja API.

Wyrocznia: pomiar `agy` 1.5.9 (P1–P7), kontrakt `contracts/pulse-api.json` (`1.45.0`) + schemat `config_object`.
"""
from __future__ import annotations

import json
from pathlib import Path

from src import agent_trust, agy_trust
from src.domain.qa_reviewer import (
    DEFAULT_QA_REVIEWER_TOOL,
    QA_REVIEWER_MODEL_MAX_LEN,
    QAConfig,
    SUPPORTED_QA_REVIEWER_TOOLS,
    normalize_qa_reviewer_model,
    normalize_qa_reviewer_tool,
    strip_profile_frontmatter,
    validate_qa_reviewer_config,
)
from src.qa_handoff import SUPPORTED_REVIEWER_TOOL
from tests.test_agent_trust import TICKET as TRUST_TICKET, _trust_agy, env  # noqa: F401


def test_a_domain_qaconfig_normalization_and_validation() -> None:
    assert SUPPORTED_REVIEWER_TOOL == DEFAULT_QA_REVIEWER_TOOL == "claude"
    assert SUPPORTED_QA_REVIEWER_TOOLS == ("claude", "agy")
    default_cfg = QAConfig.from_mapping(None)
    assert default_cfg.tool == "claude" and default_cfg.model == "" and default_cfg.max_attempts == 3
    custom = QAConfig.from_mapping({"qa_reviewer_tool": " AGY ", "qa_reviewer_model": " gemini-4-neon-high "})
    assert custom.tool == "agy" and custom.model == "gemini-4-neon-high"
    assert normalize_qa_reviewer_tool(None) == normalize_qa_reviewer_tool("   ") == "claude"
    assert normalize_qa_reviewer_tool(" AgY ") == "agy" and normalize_qa_reviewer_model(None) == ""
    assert normalize_qa_reviewer_model("  sonnet  ") == "sonnet"

    assert validate_qa_reviewer_config({}) is None
    assert validate_qa_reviewer_config({"qa_reviewer_tool": "claude", "qa_reviewer_model": ""}) is None
    assert validate_qa_reviewer_config({"qa_reviewer_tool": " AGY ", "qa_reviewer_model": "gemini-4-neon-high"}) is None
    assert validate_qa_reviewer_config({"qa_reviewer_model": "a" * QA_REVIEWER_MODEL_MAX_LEN}) is None
    for bad_tool in ("", "   ", None, 123, "codex"):
        assert validate_qa_reviewer_config({"qa_reviewer_tool": bad_tool}) is not None
    for bad_model in (123, None, "a" * (QA_REVIEWER_MODEL_MAX_LEN + 1), "foo bar", "a;b", 'a"b', "a\nb"):
        assert validate_qa_reviewer_config({"qa_reviewer_model": bad_model}) is not None


def test_a_strip_profile_frontmatter() -> None:
    raw = "---\nname: contract-fence-reviewer\ntools: Read, Grep\n---\n\nPierwsza.\n---\nDruga.\n"
    assert strip_profile_frontmatter(raw) == "Pierwsza.\n---\nDruga."
    assert strip_profile_frontmatter("Bez nagłówka.\n") == "Bez nagłówka."
    assert strip_profile_frontmatter("---\r\nname: x\r\n---\r\nTreść\r\n") == "Treść"


def test_b_qa_session_isolated_readonly_deny_and_cleanup(env: dict[str, Path]) -> None:  # noqa: F811
    before = _trust_agy(env, [env["repo"].as_posix()])
    worker_res = agent_trust.trust_task_dir("agy", env["wt"], env["repo"], TRUST_TICKET)
    qa_res = agent_trust.trust_qa_dir("agy", env["wt"], env["repo"], TRUST_TICKET)

    assert worker_res.settings_file == env["sessions"] / f"Repo-{TRUST_TICKET}.json"
    assert qa_res.trusted and qa_res.settings_file == env["sessions"] / f"Repo-{TRUST_TICKET}-qa.json"
    assert json.loads(worker_res.settings_file.read_text(encoding="utf-8")) == {"trustedWorkspaces": [env["wt"].as_posix()]}
    assert json.loads(qa_res.settings_file.read_text(encoding="utf-8")) == {
        "trustedWorkspaces": [env["wt"].as_posix()],
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "permissions": {"deny": ["write_file(*)", "command(*)", "read_url(*)", "execute_url(*)", "mcp(*)"]},
    }
    assert env["agy"].read_bytes() == before
    assert agy_trust.remove_session_settings(env["wt"]) is True
    assert not worker_res.settings_file.exists() and not qa_res.settings_file.exists()

    only_qa = agent_trust.trust_qa_dir("agy", env["wt"], env["repo"], TRUST_TICKET)
    assert only_qa.settings_file is not None and agy_trust.remove_session_settings(env["wt"]) is True
    assert not only_qa.settings_file.exists()
    assert agent_trust.trust_qa_dir("agy", None, env["repo"], TRUST_TICKET).settings_file is None
    _trust_agy(env, [])
    untrusted = agent_trust.trust_qa_dir("agy", env["wt"], env["repo"], TRUST_TICKET)
    assert not untrusted.trusted and untrusted.settings_file is None and untrusted.warning
