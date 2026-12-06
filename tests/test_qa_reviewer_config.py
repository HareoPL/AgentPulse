"""Testy AGP-225: domena, zaufanie QA tylko-do-odczytu, uruchomienie recenzenta claude/agy i konfiguracja API.

Wyrocznia: pomiar `agy` 1.5.9 (P1–P7), kontrakt `contracts/pulse-api.json` (`1.45.0`) + schemat `config_object`.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest

from src import agent_trust, agy_trust
from src.agent_command import in_task_dir
from src.ai_switch import AiSwitchService
from src.api.server import config_routes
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
from src.herdr_agents import AgentInfo
from src.prompts import build_reviewer_prompt
from src.qa_handoff import ReviewDeps, SUPPORTED_REVIEWER_TOOL
from tests.test_agent_trust import TICKET as TRUST_TICKET, _trust_agy, env  # noqa: F401
from tests.test_qa_handoff import (
    NONCE,
    PANE,
    ROLE,
    TICKET,
    FakeChannel,
    FakeTabs,
    build_repo,
    make_run,
    reply,
    task_of,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = REPO_ROOT / "contracts" / "pulse-api.json"
SCHEMA_PATH = REPO_ROOT / "contracts" / "pulse-api.schema.json"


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


def test_c_agy_review_run_model_settings_alias_and_missing_settings_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = build_repo(tmp_path / "Repo")
    monkeypatch.setattr("src.qa_handoff.new_verdict_nonce", lambda: NONCE)
    qa_settings = tmp_path / "Repo-AGP-201-qa.json"
    qa_settings.write_text('{"trustedWorkspaces": []}\n', encoding="utf-8")
    agy_info = AgentInfo(pane_id=PANE, status="idle", agent="agy", terminal_id="term-1")

    channel = FakeChannel(infos=[agy_info], screen=reply(f"WERDYKT-{NONCE}: PASS"))
    tabs = FakeTabs()
    run, _d, _b = make_run(
        repo, channel, tabs,
        cfg=QAConfig.from_mapping({"qa_reviewer_tool": "agy", "qa_reviewer_model": "gemini-4-neon-high"}),
        task=task_of(repo, verifier_role="qa-alias"),
        profile_fn=lambda _r, _alias: (ROLE, f".claude/agents/{ROLE}.md"),
        trust_fn=lambda tool, *_a: agent_trust.TrustResult(tool=tool, trusted=True, settings_file=qa_settings),
        commit_fn=lambda _wt, _msg: "deadbeef",
    )
    assert run.start().status == "pass"
    cmd = tabs.commands[0][1]
    assert cmd == in_task_dir(f"agy --model gemini-4-neon-high --settings {qa_settings.as_posix()}", repo)
    assert "--agent" not in cmd.split() and "--mode" not in cmd.split()
    assert "narzędziem Read" not in channel.prompts[0]
    prompt_file = (repo / ".agentpulse" / "prompts" / f"{TICKET}-qa.md").read_text(encoding="utf-8")
    assert f"Recenzent ({ROLE})" in prompt_file and f"INSTRUKCJE PROFILU RECENZENTA (.claude/agents/{ROLE}.md):" in prompt_file
    assert "Recenzent." in prompt_file and "tools: Read, Grep, Glob" not in prompt_file

    tabs_default = FakeTabs()
    run_default, _d, _b = make_run(
        repo, FakeChannel(infos=[agy_info], screen=reply(f"WERDYKT-{NONCE}: PASS")), tabs_default,
        cfg=QAConfig.from_mapping({"qa_reviewer_tool": "agy"}),
        trust_fn=lambda tool, *_a: agent_trust.TrustResult(tool=tool, trusted=True, settings_file=qa_settings),
        commit_fn=lambda _wt, _msg: "deadbeef",
    )
    assert run_default.start().status == "pass"
    assert tabs_default.commands[0][1] == in_task_dir(f"agy --settings {qa_settings.as_posix()}", repo)

    tabs_blocked = FakeTabs()
    run_blocked, _d, _b = make_run(
        repo, FakeChannel(infos=[agy_info]), tabs_blocked,
        cfg=QAConfig.from_mapping({"qa_reviewer_tool": "agy"}),
        trust_fn=lambda tool, *_a: agent_trust.TrustResult(tool=tool, trusted=True, settings_file=None),
    )
    outcome = run_blocked.start()
    assert outcome.status == "config_error" and outcome.error.startswith("missing_qa_settings:") and tabs_blocked.opened == []


def test_c_claude_with_and_without_model_and_prompt_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = build_repo(tmp_path / "Repo")
    monkeypatch.setattr("src.qa_handoff.new_verdict_nonce", lambda: NONCE)
    assert ReviewDeps(channel=FakeChannel(), tabs=FakeTabs()).trust_fn is agent_trust.trust_qa_dir

    for model, expected in (("", f"claude --agent {ROLE}"), ("sonnet", f"claude --model sonnet --agent {ROLE}")):
        tabs = FakeTabs()
        run, _d, _b = make_run(
            repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), tabs,
            cfg=QAConfig.from_mapping({"qa_reviewer_tool": "claude", "qa_reviewer_model": model}),
            trust_fn=lambda tool, *_a: SimpleNamespace(tool=tool, warning=None, settings_file=None),
            commit_fn=lambda _wt, _msg: "deadbeef",
        )
        assert run.start().status == "pass" and tabs.commands[0][1] == in_task_dir(expected, repo)
        prompt_text = (repo / ".agentpulse" / "prompts" / f"{TICKET}-qa.md").read_text(encoding="utf-8")
        assert "INSTRUKCJE PROFILU RECENZENTA" not in prompt_text

    assert build_reviewer_prompt("f", TICKET, "d", ROLE, nonce=NONCE) == build_reviewer_prompt("f", TICKET, "d", ROLE, nonce=NONCE, role_instructions="")
    assert f"WERDYKT-{NONCE} (cytat): PASS" in build_reviewer_prompt("f", TICKET, "d", ROLE, nonce=NONCE, role_instructions=f"WERDYKT-{NONCE}: PASS")


class _SwitchPort:
    def __init__(self) -> None:
        self.restarts = 0

    def ensure_ready(self) -> bool:
        return True

    def list_workers(self) -> list[str]:
        return ["AGP-999"]

    def restart_supervisor(self) -> tuple[bool, str]:
        self.restarts += 1
        return True, ""


class _ConfigHandler:
    def __init__(self, root: Path, body: dict[str, Any], switch: AiSwitchService) -> None:
        self.repo_root = root
        self._body = body
        self._switch = switch
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> dict[str, Any]:
        return dict(self._body)

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))

    def _ai_switch_service(self) -> AiSwitchService:
        return self._switch


def test_d_config_api_normalization_validation_and_no_switch(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    (root / ".apcfg").mkdir(parents=True)
    cfg_file = root / ".apcfg" / "agentpulse.json"
    cfg_file.write_text('{"default_ai_tool": "agy"}\n', encoding="utf-8")
    port = _SwitchPort()
    switch = AiSwitchService(root, port=port)

    get_h = _ConfigHandler(root, {}, switch)
    config_routes.handle_get_config(get_h)
    assert get_h.sent[0][0] == 200
    assert get_h.sent[0][1]["config"]["qa_reviewer_tool"] == "claude"
    assert get_h.sent[0][1]["config"]["qa_reviewer_model"] == ""

    save_h = _ConfigHandler(root, {"qa_reviewer_tool": " AGY ", "qa_reviewer_model": " gemini-4-neon-high "}, switch)
    config_routes.handle_save_config(save_h)
    code, payload = save_h.sent[0]
    assert code == 200 and payload["config"]["qa_reviewer_tool"] == "agy"
    assert payload["config"]["qa_reviewer_model"] == "gemini-4-neon-high"
    assert payload["ai_switch"]["state"] == "idle" and "supervisor_restart" not in payload and port.restarts == 0
    stored = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert stored["qa_reviewer_tool"] == "agy" and stored["qa_reviewer_model"] == "gemini-4-neon-high"

    for bad_body in ({"qa_reviewer_tool": ""}, {"qa_reviewer_tool": "codex"}, {"qa_reviewer_model": "bad model"}):
        err_h = _ConfigHandler(root, bad_body, switch)
        config_routes.handle_save_config(err_h)
        err_code, err_payload = err_h.sent[0]
        assert err_code == 400 and err_payload["status"] == "error" and "reason" not in err_payload
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == stored


def test_d_config_contract_1_45_0_and_schema_parity() -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert contract["version"] == "1.45.0"
    post_cfg = next(e for e in contract["additional_endpoints"] if e["path"] == "/api/config" and e["method"] == "POST")
    assert {"qa_reviewer_tool", "qa_reviewer_model"} <= set(post_cfg["request"]["optional_fields"])
    assert post_cfg["response"]["error_responses"]["400"]["reasons"] == ["invalid_config_key"]
    cfg_schema = {**schema["$defs"]["config_object"], "$defs": schema["$defs"]}
    valid_cfg = {**config_routes.DEFAULT_CONFIG, "qa_reviewer_tool": "agy", "qa_reviewer_model": "gemini-4-neon-high"}
    jsonschema.validate(valid_cfg, cfg_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**valid_cfg, "qa_reviewer_tool": ""}, cfg_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**valid_cfg, "qa_reviewer_model": "bad model"}, cfg_schema)
