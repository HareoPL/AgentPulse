"""Test parzystości kontraktu skrzynki Zarządcy i poziomu `supervisor_level` (AGP-048, Wyrocznia c).

Wyrocznia: kontrakt `contracts/pulse-api.json` 1.41.0 walidowany schematem `contracts/pulse-api.schema.json`;
odpowiedzi prawdziwych handlerów (`GET /api/supervisor/inbox`, `GET /api/config` po zapisie `Z2`) walidowane
`jsonschema` wobec `$defs` schematu; ścieżka trasy czytana ze źródła `src/api/supervisor/routes.py`.
"""
from __future__ import annotations

import json
import pathlib
from typing import Any

import jsonschema
import pytest

from src.api.server import config_routes
from src.api.supervisor import routes
from src.domain.supervisor_escalation import (
    ESCALATION_ID_RE,
    ESCALATION_REASONS,
    FIX_REASONS,
    OPTION_CATALOG,
)
from src.domain.supervisor_review import MAX_REVIEW_FIELD_CHARS, REVIEW_FIELD_KEYS, REVIEW_ID_RE, REVIEW_REASONS
from src.question_buffer import QuestionBuffer
from src.question_store import STATE_PENDING_HUMAN, STATE_PENDING_SUPERVISOR

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"
ROUTES_PATH = ROOT / "src" / "api" / "supervisor" / "routes.py"


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def contract(schema: dict[str, Any]) -> dict[str, Any]:
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=data, schema=schema)
    return data


def _endpoints(contract: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}


def _def_schema(schema: dict[str, Any], name: str) -> dict[str, Any]:
    return {"$ref": f"#/$defs/{name}", "$defs": schema["$defs"]}


class _Handler:
    def __init__(self, root: pathlib.Path) -> None:
        self.repo_root = root
        self.db_path = None
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


def test_c_version_endpoint_and_def(contract: dict[str, Any], schema: dict[str, Any]) -> None:
    assert contract["version"] == "1.48.0"
    inbox_ep = _endpoints(contract)[("/api/supervisor/inbox", "GET")]
    assert inbox_ep["response"]["schema_ref"] == "#/$defs/supervisor_inbox_response"
    jsonschema.validate(inbox_ep["response"]["example"], _def_schema(schema, "supervisor_inbox_response"))
    variants = schema["$defs"]["supervisor_inbox_response"]["properties"]["events"]["items"]["oneOf"]
    assert [v["properties"]["kind"]["const"] for v in variants] == ["QUESTION", "READY_FOR_REVIEW", "QA_FAILED"]
    assert all(v["additionalProperties"] is False for v in variants)
    assert variants[1]["properties"]["id"]["pattern"] == REVIEW_ID_RE.pattern
    assert variants[2]["properties"]["id"]["pattern"] == ESCALATION_ID_RE.pattern
    assert routes.SUPERVISOR_INBOX_PATH == "/api/supervisor/inbox"
    assert '"/api/supervisor/inbox"' in ROUTES_PATH.read_text(encoding="utf-8")


def test_c_inbox_handler_response_matches_schema(
    schema: dict[str, Any], tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    buf = QuestionBuffer()
    buf.add_or_update("AGP-901", "AGP-901", "Pytanie w skrzynce?", initial_state=STATE_PENDING_SUPERVISOR)
    buf.add_or_update("AGP-902", "AGP-902", "Y" * 2600, initial_state=STATE_PENDING_SUPERVISOR)
    buf.add_or_update("AGP-903", "AGP-903", "Do Właściciela?", initial_state=STATE_PENDING_HUMAN)
    monkeypatch.setattr(routes, "get_question_buffer", lambda db_path=None: buf)
    handler = _Handler(tmp_path)

    assert routes.handle_supervisor(handler, "GET", "/api/supervisor/inbox") is True

    code, payload = handler.sent[0]
    assert code == 200
    jsonschema.validate(payload, _def_schema(schema, "supervisor_inbox_response"))
    assert payload["level"] == "Z1" and payload["count"] == 2


def test_c_supervisor_level_in_config_contract(contract: dict[str, Any], schema: dict[str, Any]) -> None:
    post = _endpoints(contract)[("/api/config", "POST")]
    assert "supervisor_level" in post["request"]["optional_fields"]
    assert "supervisor_restart" in post["response"]["fields"]
    assert set(post["request"]["optional_fields"]) == set(config_routes.CONFIG_WRITABLE_KEYS)
    level = schema["$defs"]["config_object"]["properties"]["supervisor_level"]
    assert level["enum"] == ["Z1", "Z2"]


def test_c_get_config_after_saving_z2_matches_schema(
    contract: dict[str, Any], schema: dict[str, Any], tmp_path: pathlib.Path,
) -> None:
    root = tmp_path / "ws"
    (root / ".apcfg").mkdir(parents=True)
    config_routes.save_config({"supervisor_level": "Z2"}, config_path=root / ".apcfg" / "agentpulse.json")
    handler = _Handler(root)

    config_routes.handle_get_config(handler)

    code, payload = handler.sent[0]
    assert code == 200 and payload["config"]["supervisor_level"] == "Z2"
    jsonschema.validate(payload["config"], _def_schema(schema, "config_object"))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**payload["config"], "supervisor_level": "Z3"}, _def_schema(schema, "config_object"))
    assert _endpoints(contract)[("/api/config", "GET")]["response"]["fields"]["config"] == "#/$defs/config_object"


def test_c_herdr_questions_description_names_new_fields(contract: dict[str, Any]) -> None:
    desc = _endpoints(contract)[("/api/herdr/questions", "GET")]["description"]
    assert "pending_supervisor" in desc and "total_pending_supervisor_count" in desc
    summary = QuestionBuffer().get_grouped_summary()
    assert "pending_supervisor" in summary and "total_pending_supervisor_count" in summary


def test_c_terminal_agents_agent_field_agp199(contract: dict[str, Any], schema: dict[str, Any]) -> None:
    """AGP-199: pole `agent` (`claude`, `agy` albo `null`) w pozycji listy `GET /api/terminal/agents`."""
    assert contract["version"] == "1.48.0"
    items = schema["$defs"]["terminal_agents_response"]["properties"]["agents"]["items"]
    assert items["properties"]["agent"] == {"type": ["string", "null"]}
    assert "agent" not in items["required"]
    desc = _endpoints(contract)[("/api/terminal/agents", "GET")]["description"]
    assert "pole agent" in desc and "AGP-199" in desc
    item_schema = {**items, "$defs": schema["$defs"]}
    base = {"id": "w1:t1", "name": "git·AgentPulse", "title": "Worker git·AgentPulse", "role": "worker",
            "status": "working", "active": False, "pane_count": 1}
    for agent in ("claude", None):
        jsonschema.validate({**base, "agent": agent}, item_schema)
    jsonschema.validate(base, item_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**base, "agent": 5}, item_schema)


def test_c_supervisor_reviews_endpoint_and_defs(contract: dict[str, Any], schema: dict[str, Any]) -> None:
    """AGP-180: `POST /api/supervisor/reviews`, `$defs.supervisor_review_request` i `supervisor_review_response`."""
    ep = _endpoints(contract)[("/api/supervisor/reviews", "POST")]
    assert ep["request"]["schema_ref"] == "#/$defs/supervisor_review_request"
    assert ep["response"]["schema_ref"] == ep["response"]["error_schema_ref"] == "#/$defs/supervisor_review_response"
    assert sorted(ep["response"]["error_responses"]) == ["400", "403", "404", "409"]
    errors = [r for e in ep["response"]["error_responses"].values() for r in e["reasons"]]
    assert sorted(errors) == sorted(REVIEW_REASONS)
    jsonschema.validate(ep["request"]["example"], _def_schema(schema, "supervisor_review_request"))
    jsonschema.validate(ep["response"]["example"], _def_schema(schema, "supervisor_review_response"))
    for err in ep["response"]["error_responses"].values():
        jsonschema.validate(err["example"], _def_schema(schema, "supervisor_review_response"))
    request = schema["$defs"]["supervisor_review_request"]
    fields = request["properties"]["fields"]
    assert tuple(fields["required"]) == REVIEW_FIELD_KEYS and fields["additionalProperties"] is False
    assert {p["maxLength"] for p in fields["properties"].values()} == {MAX_REVIEW_FIELD_CHARS}
    assert request["properties"]["event_id"]["pattern"] == REVIEW_ID_RE.pattern
    error_variant = schema["$defs"]["supervisor_review_response"]["oneOf"][1]
    assert tuple(error_variant["properties"]["reason"]["enum"]) == REVIEW_REASONS
    assert routes.SUPERVISOR_REVIEWS_PATH == "/api/supervisor/reviews"


def test_c_supervisor_escalations_endpoints_and_defs_agp222(contract: dict[str, Any], schema: dict[str, Any]) -> None:
    """AGP-222: `POST /diagnoses`, `GET /escalations`, `GET /escalations/{repo_id}/{ticket}`, `POST /escalations/{event_id}/fix`."""
    eps = _endpoints(contract)
    diag = eps[("/api/supervisor/diagnoses", "POST")]
    jsonschema.validate(diag["request"]["example"], _def_schema(schema, "supervisor_diagnosis_request"))
    jsonschema.validate(diag["response"]["example"], _def_schema(schema, "supervisor_diagnosis_response"))
    assert sorted(r for e in diag["response"]["error_responses"].values() for r in e["reasons"]) == sorted(ESCALATION_REASONS)
    for err in diag["response"]["error_responses"].values():
        jsonschema.validate(err["example"], _def_schema(schema, "supervisor_diagnosis_response"))
    esc = eps[("/api/supervisor/escalations", "GET")]
    jsonschema.validate(esc["response"]["example"], _def_schema(schema, "supervisor_escalations_response"))
    assert [(o["key"], o["text"]) for o in esc["response"]["example"]["options"]] == list(OPTION_CATALOG)
    facts = eps[("/api/supervisor/escalations/{repo_id}/{ticket}", "GET")]
    jsonschema.validate(facts["response"]["example"], _def_schema(schema, "supervisor_escalation_facts_response"))
    jsonschema.validate(facts["response"]["error_responses"]["404"]["example"], _def_schema(schema, "supervisor_escalation_facts_response"))
    fix = eps[("/api/supervisor/escalations/{event_id}/fix", "POST")]
    jsonschema.validate(fix["response"]["example"], _def_schema(schema, "supervisor_escalation_fix_response"))
    assert sorted(r for e in fix["response"]["error_responses"].values() for r in e["reasons"]) == sorted(FIX_REASONS)
    for err in fix["response"]["error_responses"].values():
        jsonschema.validate(err["example"], _def_schema(schema, "supervisor_escalation_fix_response"))
    assert routes.SUPERVISOR_DIAGNOSES_PATH == "/api/supervisor/diagnoses"
    assert routes.SUPERVISOR_ESCALATIONS_PATH == "/api/supervisor/escalations"
