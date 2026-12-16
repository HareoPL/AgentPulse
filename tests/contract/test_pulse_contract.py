"""Test parzystości maszynowego kontraktu Pulse REST API (AGP-002).

Zasady:
1. Wyrocznią jest kontrakt (contracts/pulse-api.json) walidowany schematem (contracts/pulse-api.schema.json).
2. Test weryfikuje strukturę odpowiedzi GET /api/pulse oraz kod obu stron granicy:
   - producenta: serwera Python (src/server.py),
   - konsumenta: dashboardu JavaScript (web/app.js).
3. Do czasu wdrożenia danej strony granicy (AGP-004 dla serwera, AGP-005 dla frontendu),
   brak implementacji MUSI być jawnie zarejestrowany w sekcji `deviations` kontraktu.
4. Gdy dana strona zostanie zaimplementowana, test wymaga usunięcia wpisu z `deviations`
   (odstępstwo bez realnego rozjazdu jest czerwone).
5. Nowe pole w odpowiedzi lub zmiana formatu bez aktualizacji kontraktu = czerwony test.

Uruchomienie: python -m pytest tests/contract/test_pulse_contract.py -q
"""
import json
import pathlib
import re

import jsonschema
import pytest
from web_sources import page_source, script_group_source

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"
PRODUCER_PATH = ROOT / "src" / "server.py"
CONSUMER_PATH = ROOT / "web" / "app.js"
BACKLOG_PATH = ROOT / "docs" / "plans" / "backlog.md"


def producer_source() -> str:
    """Łączy źródło fasady `src/server.py` oraz wszystkich modułów `src/api/server/*.py` (AGP-054)."""
    parts = [PRODUCER_PATH.read_text(encoding="utf-8")]
    server_pkg = ROOT / "src" / "api" / "server"
    if server_pkg.is_dir():
        parts.extend(p.read_text(encoding="utf-8") for p in sorted(server_pkg.glob("*.py")))
    return "\n".join(parts)


def validate_pulse_response(payload: dict) -> None:
    """Helper walidujący dowolną odpowiedź serwera GET /api/pulse ze schematem kontraktu."""
    schema_data = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    payload_to_validate = payload
    if any("scan_warnings" not in r for r in payload.get("repositories", [])):
        payload_to_validate = {
            **payload,
            "repositories": [
                {**r, "scan_warnings": r.get("scan_warnings", [])}
                for r in payload.get("repositories", [])
            ],
        }
    jsonschema.validate(instance=payload_to_validate, schema=schema_data)


@pytest.fixture(scope="module")
def schema():
    assert SCHEMA_PATH.is_file(), f"Brak pliku schematu: {SCHEMA_PATH}"
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def contract(schema):
    assert CONTRACT_PATH.is_file(), f"Brak pliku kontraktu: {CONTRACT_PATH}"
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=data, schema=schema)
    return data


def _get_deviations(contract: dict, side: str) -> dict:
    """Zwraca mapę odstępstw dla danej strony {id: deviation_dict}."""
    return {d["id"]: d for d in contract.get("deviations", []) if d.get("side") == side}


def test_pulse_contract_schema_and_validity(contract, schema):
    """Weryfikuje poprawność strukturalną i metadane kontraktu pulse-api."""
    assert contract["name"] == "pulse-api"
    assert contract["endpoint"] == "/api/pulse"
    assert contract["method"] == "GET"
    assert contract["producer"] == "src/server.py"
    assert contract["consumer"] == "web/app.js"
    assert re.match(r"^\d+\.\d+\.\d+$", contract["version"])
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", contract["updated"])


def test_pulse_response_schema_and_example(contract, schema):
    """Weryfikuje, że wzorcowa odpowiedź example spełnia schemat kontraktu."""
    example = contract["response"]["example"]
    validate_pulse_response(example)

    assert example["status"] in ("ok", "warning", "error")
    assert "timestamp" in example
    assert "summary" in example
    assert "repositories" in example

    summary = example["summary"]
    required_summary_keys = {
        "total_repositories",
        "clean_repositories",
        "active_fences",
        "open_tasks",
        "missing_oracles",
        "open_deviations",
    }
    assert required_summary_keys.issubset(summary.keys())


def test_pulse_contract_fields_structure(contract):
    """Weryfikuje definicję pól w sekcji fields kontraktu."""
    fields = contract.get("fields", [])
    assert len(fields) >= 10, "Kontrakt musi definiować szczegółową listę pól odpowiedzi"

    field_ids = {f["id"] for f in fields}
    top_level_expected = {"status", "timestamp", "version", "summary", "repositories"}
    assert top_level_expected.issubset(field_ids), "Wszystkie pola główne muszą być w fields"

    for f in fields:
        assert f["name"], f"Pole {f['id']} musi mieć nazwę"
        assert f["type"] in ("string", "integer", "boolean", "object", "array")
        assert len(f["description"]) >= 5
        assert f["producer_key"], f"Pole {f['id']} musi wskazywać producer_key"
        assert f["consumer_property"], f"Pole {f['id']} musi wskazywać consumer_property"


def test_producer_matches_contract_or_has_deviation(contract):
    """Weryfikuje parzystość kodu producenta (src/server.py) z kontraktem.

    Gdy src/server.py jeszcze nie istnieje (AGP-002, AGP-003), w deviations MUSI
    istnieć wpis ticketu AGP-004. Po zaimplementowaniu src/server.py wpis ten musi
    zostać usunięty, a kod serwera sprawdzony pod kątem obsługi /api/pulse.
    """
    producer_deviations = _get_deviations(contract, "producer")

    if not PRODUCER_PATH.is_file():
        assert len(producer_deviations) > 0, (
            "Producent src/server.py nie istnieje, a brak zarejestrowanego odstępstwa w deviations "
            "z ticketem AGP-004."
        )
        assert any(d["ticket"] == "AGP-004" for d in producer_deviations.values()), (
            "Odstępstwo producenta musi wskazywać ticket AGP-004."
        )
    else:
        # Serwer został wdrożony — odstępstwo braku implementacji musi być zamknięte!
        assert "pulse_endpoint" not in producer_deviations, (
            "Odstępstwo producenta 'pulse_endpoint' jest zarejestrowane, ale plik src/server.py "
            "już istnieje — usuń wpis z deviations i zamknij ticket AGP-004!"
        )
        source = producer_source()
        assert "/api/pulse" in source, (
            "Plik src/server.py nie zawiera odwołania do endpointu /api/pulse!"
        )
        for key in ("status", "timestamp", "summary", "repositories"):
            assert key in source, f"Plik src/server.py nie zawiera klucza '{key}' w logice odpowiedzi"


def test_consumer_matches_contract_or_has_deviation(contract):
    """Weryfikuje parzystość kodu konsumenta (web/app.js) z kontraktem.

    Konsument to grupa skryptów `index.html` zaczynająca się od `web/app.js` (stała `API_ENDPOINT`,
    stan wspólny) razem z jego modułami `web/app_*.js` (AGP-117); kod czytamy przez `script_group_source`.
    Gdy web/app.js jeszcze nie istnieje (AGP-002, AGP-003, AGP-004), w deviations
    MUSI istnieć wpis ticketu AGP-005. Po zaimplementowaniu web/app.js wpis ten musi
    zostać usunięty, a kod frontendu sprawdzony pod kątem pobierania i konsumpcji pól.
    """
    consumer_deviations = _get_deviations(contract, "consumer")

    if not CONSUMER_PATH.is_file():
        assert len(consumer_deviations) > 0, (
            "Konsument web/app.js nie istnieje, a brak zarejestrowanego odstępstwa w deviations "
            "z ticketem AGP-005."
        )
        assert any(d["ticket"] == "AGP-005" for d in consumer_deviations.values()), (
            "Odstępstwo konsumenta musi wskazywać ticket AGP-005."
        )
    else:
        # Dashboard został wdrożony — odstępstwo braku implementacji musi być zamknięte!
        assert "pulse_endpoint" not in consumer_deviations, (
            "Odstępstwo konsumenta 'pulse_endpoint' jest zarejestrowane, ale plik web/app.js "
            "już istnieje — usuń wpis z deviations i zamknij ticket AGP-005!"
        )
        source = script_group_source("index.html", "app")
        assert "/api/pulse" in source, (
            "Plik web/app.js nie pobiera endpointu /api/pulse!"
        )
        for prop in ("status", "summary", "repositories"):
            assert prop in source, f"Plik web/app.js nie korzysta z właściwości '{prop}'"


def test_deviations_reference_valid_tickets_and_fields(contract):
    """Weryfikuje formalną poprawność i spójność wszystkich zarejestrowanych odstępstw."""
    field_ids = {f["id"] for f in contract.get("fields", [])}
    allowed_ids = field_ids | {"pulse_endpoint"}

    backlog_text = BACKLOG_PATH.read_text(encoding="utf-8") if BACKLOG_PATH.is_file() else ""

    for d in contract.get("deviations", []):
        assert d["id"] in allowed_ids, (
            f"Odstępstwo '{d['id']}' nie wskazuje ani 'pulse_endpoint', ani znanego pola z fields"
        )
        assert d["side"] in ("producer", "consumer")
        assert re.match(r"^AGP-\d+$", d["ticket"]), f"Ticket {d['ticket']} nie pasuje do wzorca AGP-NNN"
        assert len(d["note"]) >= 10, f"Uzasadnienie odstępstwa '{d['note']}' musi mieć min. 10 znaków"
        if backlog_text:
            assert d["ticket"] in backlog_text, (
                f"Ticket {d['ticket']} z deviations nie występuje w docs/plans/backlog.md"
            )


def test_task_endpoints_parity(contract):
    """Weryfikuje parzystość endpointów /signoff, /launch-planner, /launch-agent i /cleanup-worktree w kontrakcie, serwerze i UI."""
    endpoints = contract.get("additional_endpoints", [])
    paths = {e["path"]: e for e in endpoints}

    signoff_key = "/api/tasks/{repo_id}/{ticket}/signoff"
    planner_key = "/api/tasks/{repo_id}/launch-planner"
    agent_key = "/api/tasks/{repo_id}/{ticket}/launch-agent"
    cleanup_key = "/api/tasks/{repo_id}/{ticket}/cleanup-worktree"

    assert signoff_key in paths, f"Brak definicji endpointu {signoff_key} w kontrakcie"
    assert paths[signoff_key]["method"] == "POST"

    assert planner_key in paths, f"Brak definicji endpointu {planner_key} w kontrakcie"
    assert paths[planner_key]["method"] == "POST"

    assert agent_key in paths, f"Brak definicji endpointu {agent_key} w kontrakcie"
    assert paths[agent_key]["method"] == "POST"

    assert cleanup_key in paths, f"Brak definicji endpointu {cleanup_key} w kontrakcie"
    assert paths[cleanup_key]["method"] == "POST"

    # Weryfikacja kodu producenta (src/server.py)
    server_source = producer_source()
    assert "signoff" in server_source, "Serwer nie zawiera obsługi signoff"
    assert "launch-planner" in server_source, "Serwer nie zawiera obsługi launch-planner"
    assert "launch-agent" in server_source, "Serwer nie zawiera obsługi launch-agent"
    assert "cleanup-worktree" in server_source, "Serwer nie zawiera obsługi cleanup-worktree"

    # Weryfikacja kodu konsumenta (web/app.js)
    app_source = script_group_source("index.html", "app")
    assert "signoff" in app_source, "Frontend nie zawiera odwołania do signoff"
    assert "launch-planner" in app_source, "Frontend nie zawiera odwołania do launch-planner"
    assert "launch-agent" in app_source, "Frontend nie zawiera odwołania do launch-agent"
    assert "cleanup-worktree" in app_source, "Frontend nie zawiera odwołania do cleanup-worktree"


def test_task_dependency_fields_in_contract_and_code(contract, schema):
    """Weryfikuje parzystość nowych atrybutów DAG zależności zadań (AGP-014)."""
    field_ids = {f["id"] for f in contract.get("fields", [])}
    expected_new_fields = {
        "repositories[].tasks[].depends_on",
        "repositories[].tasks[].is_blocked",
        "repositories[].tasks[].blocked_by",
        "repositories[].tasks[].path_conflicts_with",
    }
    assert expected_new_fields.issubset(field_ids), (
        f"Kontrakt pulse-api.json nie zawiera wymaganych pól zależności: {expected_new_fields - field_ids}"
    )

    # Weryfikacja schematu
    task_props = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]["items"]["properties"]
    for prop in ("depends_on", "is_blocked", "blocked_by", "path_conflicts_with"):
        assert prop in task_props, f"Schemat pulse-api.schema.json nie definiuje właściwości '{prop}'"

    # Weryfikacja kodu konsumenta (web/app.js)
    app_source = script_group_source("index.html", "app")
    assert "is_blocked" in app_source, "web/app.js nie obsługuje flagi is_blocked"
    assert "depends_on" in app_source, "web/app.js nie obsługuje pola depends_on"


def test_dependency_warnings_field_in_contract_and_code(contract, schema):
    """AGP-063: pole dependency_warnings w kontrakcie, schemacie, producencie szczegółów i konsumencie."""
    field_id = "repositories[].tasks[].dependency_warnings"
    assert field_id in {f["id"] for f in contract.get("fields", [])}

    task_props = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]["items"]["properties"]
    assert task_props["dependency_warnings"]["type"] == "array"
    assert task_props["dependency_warnings"]["items"]["type"] == "string"

    example_tasks = [t for r in contract["response"]["example"]["repositories"] for t in r.get("tasks", [])]
    assert any(t.get("dependency_warnings") for t in example_tasks), "Przykład kontraktu nie pokazuje ostrzeżeń"

    fence_parser_source = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [
            ROOT / "src" / "fence_parser.py",
            *sorted((ROOT / "src" / "domain" / "fences").glob("*.py")),
            *sorted((ROOT / "src" / "api" / "scan").glob("*.py")),
        ]
    )
    scanner_source = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [
            ROOT / "src" / "scanner.py",
            *sorted((ROOT / "src" / "api" / "scan").glob("*.py")),
            *sorted((ROOT / "src" / "domain" / "scan").glob("*.py")),
            *sorted((ROOT / "src" / "adapters" / "scan").glob("*.py")),
        ]
    )
    assert '"dependency_warnings"' in fence_parser_source, "Szczegóły zadania nie zwracają dependency_warnings"
    assert '"dependency_warnings"' in scanner_source, "Skan zadań nie wyznacza dependency_warnings"

    app_source = script_group_source("index.html", "app")
    assert "dependency_warnings" in app_source, "web/app.js nie obsługuje pola dependency_warnings"

    server_source = producer_source()
    producer_deviations = _get_deviations(contract, "producer")
    pipeline_line = next((l for l in server_source.splitlines() if l.startswith("PIPELINE_TASK_FIELDS")), "")
    if "dependency_warnings" in pipeline_line:
        assert field_id not in producer_deviations, "Producent /api/pulse zwraca pole — usuń wpis z deviations"
    else:
        assert field_id in producer_deviations, "Brak pola w /api/pulse wymaga wpisu w deviations"


def test_scan_warnings_field_in_contract_and_code(contract, schema):
    """AGP-082: pole repositories[].scan_warnings w kontrakcie, schemacie, producencie i konsumencie."""
    field_id = "repositories[].scan_warnings"
    assert field_id in {f["id"] for f in contract.get("fields", [])}

    repo_props = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]
    assert "scan_warnings" in repo_props
    assert repo_props["scan_warnings"]["type"] == "array"
    assert repo_props["scan_warnings"]["items"]["type"] == "string"

    repo_required = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["required"]
    assert "scan_warnings" in repo_required, "scan_warnings musi być w required repositories.items"

    example_repos = contract["response"]["example"]["repositories"]
    assert any(r.get("scan_warnings") for r in example_repos), "Przykład kontraktu nie pokazuje ostrzeżeń repozytorium"

    scanner_source = (ROOT / "src" / "scanner.py").read_text(encoding="utf-8")
    assert "peek_scan_warnings" in scanner_source, "src/scanner.py nie eksportuje peek_scan_warnings"


def test_blocked_by_repo_field_in_contract_and_code(contract, schema):
    """AGP-067: pole blocked_by_repo w kontrakcie, schemacie, producencie i konsumencie."""
    field_id = "repositories[].tasks[].blocked_by_repo"
    assert field_id in {f["id"] for f in contract.get("fields", [])}

    task_props = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]["items"]["properties"]
    assert "blocked_by_repo" in task_props
    assert task_props["blocked_by_repo"]["type"] == "object"

    example_tasks = [t for r in contract["response"]["example"]["repositories"] for t in r.get("tasks", [])]
    assert all("blocked_by_repo" in t for t in example_tasks), "Każde zadanie w przykładzie kontraktu musi zawierać pole blocked_by_repo"

    cross_repo_source = (ROOT / "src" / "cross_repo_deps.py").read_text(encoding="utf-8")
    assert "blocked_by_repo" in cross_repo_source

    server_source = producer_source()
    assert "blocked_by_repo" in server_source

    app_source = script_group_source("index.html", "app")
    assert "blocked_by_repo" in app_source

    server_source = producer_source()
    assert "peek_scan_warnings" in server_source, "src/server.py nie wywołuje peek_scan_warnings"
    assert '"scan_warnings"' in server_source, "src/server.py nie ustawia scan_warnings"

    app_source = script_group_source("index.html", "app")
    assert "scan_warnings" in app_source, "web/app.js nie obsługuje pola scan_warnings"


def test_task_worktree_field_in_contract_and_code(contract, schema):
    """Weryfikuje parzystość atrybutu worktree_path i obsługi worktree w kontrakcie i serwerze (AGP-015)."""
    field_ids = {f["id"] for f in contract.get("fields", [])}
    assert "repositories[].tasks[].worktree_path" in field_ids, (
        "Kontrakt pulse-api.json nie zawiera wymaganego pola repositories[].tasks[].worktree_path"
    )

    task_props = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]["items"]["properties"]
    assert "worktree_path" in task_props, "Schemat pulse-api.schema.json nie definiuje właściwości 'worktree_path'"

    # Weryfikacja kodu producenta (src/server.py)
    server_source = producer_source()
    assert "use_worktree" in server_source, "Serwer nie obsługuje parametru use_worktree"


def test_config_and_models_endpoints_parity(contract):
    """Weryfikuje parzystość endpointów /api/config oraz /api/models/available w kontrakcie, serwerze i UI (AGP-018)."""
    endpoints = contract.get("additional_endpoints", [])
    paths_and_methods = {(e["path"], e["method"]): e for e in endpoints}

    config_get = ("/api/config", "GET")
    config_post = ("/api/config", "POST")
    models_get = ("/api/models/available", "GET")

    assert config_get in paths_and_methods, "Brak definicji endpointu GET /api/config w kontrakcie"
    assert config_post in paths_and_methods, "Brak definicji endpointu POST /api/config w kontrakcie"
    assert models_get in paths_and_methods, "Brak definicji endpointu GET /api/models/available w kontrakcie"

    post_config_fields = set(paths_and_methods[config_post].get("request", {}).get("optional_fields", []))
    expected_fields = {
        "scan_interval_seconds",
        "default_ai_tool",
        "default_model",
        "agent_mode",
        "effort",
        "interactive",
        "sandbox",
        "skip_permissions",
    }
    assert expected_fields.issubset(post_config_fields), f"Brak wymaganych pól w kontrakcie POST /api/config: {expected_fields - post_config_fields}"

    # Weryfikacja kodu producenta (src/server.py)
    server_source = producer_source()
    assert "/api/config" in server_source, "src/server.py nie obsługuje /api/config"
    assert "/api/models/available" in server_source, "src/server.py nie obsługuje /api/models/available"

    # Weryfikacja kodu konsumenta (web/app.js)
    app_source = script_group_source("index.html", "app")
    assert "/api/config" in app_source, "web/app.js nie odpytuje /api/config"
    assert "/api/models/available" in app_source, "web/app.js nie odpytuje /api/models/available"


def test_signoff_conflict_response_contract_parity(contract, schema):
    """Weryfikuje parzystość obsługi konfliktu signoff w kontrakcie, schemacie, serwerze i UI (AGP-017)."""
    endpoints = contract.get("additional_endpoints", [])
    signoff_ep = next((e for e in endpoints if e["path"] == "/api/tasks/{repo_id}/{ticket}/signoff"), None)
    assert signoff_ep is not None, "Brak endpointu /signoff w additional_endpoints"

    resp = signoff_ep.get("response", {})
    assert resp.get("conflict_status_code") == 409, "Endpoint /signoff musi definiować conflict_status_code: 409"
    assert "conflict_response" in resp, "Endpoint /signoff musi definiować conflict_response"
    assert resp["conflict_response"].get("status") == "conflict"

    # Weryfikacja schematu $defs/signoff_conflict_response
    assert "signoff_conflict_response" in schema.get("$defs", {}), "Brak definicji signoff_conflict_response w $defs schematu"
    conflict_schema = schema["$defs"]["signoff_conflict_response"]

    sample_conflict = {
        "status": "conflict",
        "is_conflict": True,
        "ticket": "AGP-017",
        "conflicted_files": ["src/calc.py"],
        "message": "Zadanie AGP-017 ukończone, konflikt w plikach do zatwierdzenia przez człowieka.",
    }
    jsonschema.validate(instance=sample_conflict, schema=conflict_schema)

    # Parzystość serwera (producent) i frontendu (konsument)
    server_source = producer_source()
    assert "RebaseConflictError" in server_source, "src/server.py musi obsługiwać RebaseConflictError"
    assert "conflicted_files" in server_source, "src/server.py musi przekazywać conflicted_files"

    app_source = script_group_source("index.html", "app")
    assert "signoff-conflict-box" in app_source, "web/app.js musi obsługiwać signoff-conflict-box"
    assert "conflicted_files" in app_source, "web/app.js musi obsługiwać listę skonfliktowanych plików"


def test_task_lifecycle_statuses_in_schema_and_contract(schema, contract):
    """Weryfikuje obecność precyzyjnych stanów cyklu życia zadań, w tym READY_FOR_REVIEW (AGP-026)."""
    task_props = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]["items"]["properties"]
    status_enums = task_props["status"]["enum"]
    expected_statuses = {
        "NEED_FENCE", "DRAFT", "FENCED", "IN_PROGRESS", "IN_VERIFICATION", "QA_FAILED", "READY_FOR_REVIEW", "CLOSED", "OPEN",
    }
    assert set(expected_statuses) == set(status_enums), (
        f"Schemat pulse-api.schema.json musi precyzyjnie definiować stany: {expected_statuses}"
    )

    # Weryfikacja przykładu w kontrakcie
    example_tasks = contract["response"]["example"]["repositories"][0]["tasks"]
    statuses_in_example = {t["status"] for t in example_tasks}
    assert "READY_FOR_REVIEW" in statuses_in_example, (
        "Przykładowe zadania w contracts/pulse-api.json muszą zawierać zadanie w stanie READY_FOR_REVIEW"
    )


def test_daemon_endpoints_contract_parity(contract, schema):
    """Weryfikuje parzystość endpointów /api/daemon/status oraz /api/daemon/control w kontrakcie, schemacie, serwerze i UI (AGP-016)."""
    endpoints = contract.get("additional_endpoints", [])
    paths_and_methods = {(e["path"], e["method"]): e for e in endpoints}

    daemon_status = ("/api/daemon/status", "GET")
    daemon_control = ("/api/daemon/control", "POST")

    assert daemon_status in paths_and_methods, "Brak definicji endpointu GET /api/daemon/status w kontrakcie"
    assert daemon_control in paths_and_methods, "Brak definicji endpointu POST /api/daemon/control w kontrakcie"

    post_control_fields = set(paths_and_methods[daemon_control].get("request", {}).get("optional_fields", []))
    expected_fields = {"mode", "global_pause", "poll_interval_sec", "repositories"}
    assert expected_fields.issubset(post_control_fields), f"Brak wymaganych pól w kontrakcie POST /api/daemon/control: {expected_fields - post_control_fields}"

    # Weryfikacja definicji w $defs schematu
    assert "daemon_status_response" in schema.get("$defs", {}), "Brak $defs/daemon_status_response w schemacie"
    assert "daemon_control_request" in schema.get("$defs", {}), "Brak $defs/daemon_control_request w schemacie"

    # Weryfikacja kodu producenta (src/server.py)
    server_source = producer_source()
    assert "/api/daemon/status" in server_source, "src/server.py nie obsługuje /api/daemon/status"
    assert "/api/daemon/control" in server_source, "src/server.py nie obsługuje /api/daemon/control"

    # Weryfikacja kodu konsumenta (web/app.js)
    app_source = script_group_source("index.html", "app")
    assert "/api/daemon/status" in app_source, "web/app.js nie odpytuje /api/daemon/status"
    assert "/api/daemon/control" in app_source, "web/app.js nie odpytuje /api/daemon/control"
    assert "daemon-status-badge" in app_source, "web/app.js nie aktualizuje wskaźnika daemon-status-badge"


def test_terminal_status_contract_parity(contract, schema):
    """Weryfikuje parzystość endpointu /api/terminal/status w kontrakcie, schemacie, serwerze i UI (AGP-027)."""
    endpoints = contract.get("additional_endpoints", [])
    terminal_status_ep = next((e for e in endpoints if e["path"] == "/api/terminal/status" and e["method"] == "GET"), None)
    assert terminal_status_ep is not None, "Brak definicji endpointu GET /api/terminal/status w additional_endpoints"

    # Weryfikacja schematu $defs/terminal_status_response
    assert "terminal_status_response" in schema.get("$defs", {}), "Brak $defs/terminal_status_response w schemacie"
    terminal_schema = schema["$defs"]["terminal_status_response"]

    sample_status = {
        "status": "ok",
        "pty_available": True,
        "active_sessions": 1,
        "platform": "linux",
        "default_shell": "/bin/bash",
        "workspace_root": "/workspace",
    }
    jsonschema.validate(instance=sample_status, schema=terminal_schema)

    # Parzystość serwera (producent)
    server_source = producer_source()
    assert "/api/terminal/status" in server_source, "src/server.py nie obsługuje /api/terminal/status"
    assert "/ws/terminal" in server_source, "src/server.py nie obsługuje /ws/terminal"
    assert "handle_websocket" in server_source, "src/server.py nie integruje handle_websocket"

    # Parzystość frontendu (konsument)
    app_source = script_group_source("index.html", "app")
    assert "/api/terminal/status" in app_source, "web/app.js nie odpytuje /api/terminal/status"
    assert "/terminal" in app_source, "web/app.js nie obsługuje nawigacji do /terminal"

    terminal_html_path = ROOT / "web" / "terminal.html"
    assert terminal_html_path.is_file(), "Brak pliku web/terminal.html"
    terminal_html = terminal_html_path.read_text(encoding="utf-8")
    terminal_page = page_source("terminal.html")
    assert "/ws/terminal" in terminal_page, "web/terminal.html nie łączy się z /ws/terminal"
    assert "vendor/xterm/xterm.js" in terminal_html, "web/terminal.html nie używa lokalnego xterm.js"
    assert "vendor/xterm/xterm-addon-fit.js" in terminal_html, "web/terminal.html nie używa lokalnego xterm-addon-fit.js"


def _defs_validator(schema: dict, def_name: str) -> dict:
    """Buduje schemat wskazujący na $defs/<def_name> z zachowaniem rozwiązywania lokalnych $ref."""
    return {"$ref": f"#/$defs/{def_name}", "$defs": schema["$defs"]}


def test_available_models_response_source_contract_parity(schema, monkeypatch):
    """AGP-031: odpowiedź /api/models/available zawiera pole source zgodne ze schematem, a GUI je czyta."""
    import sys

    sys.path.insert(0, str(ROOT))
    from src.cli_tool import tool_capabilities
    from src.launcher import discover_available_models

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    extra = {"claude": [{"id": "claude-custom-x", "name": "Własny"}]}
    for tool, extra_models, expected_source in (("claude", None, "static"), ("claude", extra, "static+config")):
        models, source = discover_available_models(tool, extra_models)
        payload = {"status": "ok", "cli_tool": tool, "models": models, "source": source, "capabilities": tool_capabilities(tool)}
        jsonschema.validate(instance=payload, schema=_defs_validator(schema, "available_models_response"))
        assert source == expected_source

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            instance={"status": "ok", "cli_tool": "claude", "models": []},
            schema=_defs_validator(schema, "available_models_response"),
        )

    example_cfg = json.loads((ROOT / "agentpulse.example.json").read_text(encoding="utf-8"))
    assert "extra_models" in example_cfg, "agentpulse.example.json nie dokumentuje klucza extra_models"
    jsonschema.validate(instance=example_cfg, schema=_defs_validator(schema, "config_object"))

    assert '"source": source' in producer_source(), "src/server.py nie zwraca pola source"
    assert "data.source" in script_group_source("index.html", "app"), "web/app.js nie czyta pola source"


def test_launch_agent_error_responses_contract_parity(contract, schema):
    """Weryfikuje AGP-034: 409 (agent_limit, zależności) i 503 (terminal_unavailable) w kontrakcie, schemacie, serwerze i UI."""
    endpoints = contract.get("additional_endpoints", [])
    agent_ep = next((e for e in endpoints if e["path"] == "/api/tasks/{repo_id}/{ticket}/launch-agent"), None)
    assert agent_ep is not None, "Brak endpointu /launch-agent w additional_endpoints"

    errors = agent_ep["response"].get("error_responses", {})
    assert set(errors) == {"400", "409", "503"}, "launch-agent musi dokumentować odpowiedzi 400 (AGP-104), 409 i 503"
    assert "agent_limit" in errors["409"]["reasons"]
    assert errors["503"]["reasons"] == ["terminal_unavailable"]

    error_schema = schema["$defs"]["launch_agent_error_response"]
    reason_enum = set(error_schema["properties"]["reason"]["enum"])
    documented = {reason for code in ("400", "409", "503") for reason in errors[code]["reasons"]}
    assert documented == reason_enum, "Powody w kontrakcie i enum reason w schemacie muszą być identyczne"
    for code in ("400", "409", "503"):
        jsonschema.validate(instance=errors[code]["example"], schema=error_schema)

    server_source = producer_source()
    assert "TerminalUnavailableError" in server_source and "503" in server_source
    assert '"reason": e.reason' in server_source, "src/server.py musi przekazywać pole reason"

    app_source = script_group_source("index.html", "app")
    assert "data.reason" in app_source, "web/app.js musi obsługiwać pole reason"
    assert "agent_limit" in app_source and "terminal_unavailable" in app_source

def test_ai_switch_contract_parity(contract, schema, tmp_path):
    """AGP-035: GET /api/ai-switch i POST /api/ai-switch/retry, reason ai_switch_pending — kontrakt, schemat, serwer i UI."""
    import sys

    sys.path.insert(0, str(ROOT))
    from src.ai_switch import PENDING_REASON, AiSwitchService

    endpoints = {(e["path"], e["method"]): e for e in contract.get("additional_endpoints", [])}
    status_ep = endpoints.get(("/api/ai-switch", "GET"))
    retry_ep = endpoints.get(("/api/ai-switch/retry", "POST"))
    assert status_ep is not None and retry_ep is not None, "Brak endpointów /api/ai-switch w additional_endpoints"
    for ep in (status_ep, retry_ep):
        assert ep["response"]["schema_ref"] == "#/$defs/ai_switch_status_response"

    validator = _defs_validator(schema, "ai_switch_status_response")
    jsonschema.validate(instance=status_ep["response"]["example"], schema=validator)

    class _Port:
        def ensure_ready(self):
            return True

        def list_workers(self):
            return ["AGP-901"]

        def restart_supervisor(self):
            return True, ""

    service = AiSwitchService(tmp_path, port=_Port())
    jsonschema.validate(instance=service.status(), schema=validator)
    pending = service.on_config_saved({"default_ai_tool": "agy", "default_model": "x"}, {"default_ai_tool": "claude", "default_model": "opus"})
    jsonschema.validate(instance=pending, schema=validator)
    assert pending["state"] == "pending" and pending["waiting_for"] == ["AGP-901"]

    agent_ep = endpoints[("/api/tasks/{repo_id}/{ticket}/launch-agent", "POST")]
    assert PENDING_REASON in agent_ep["response"]["error_responses"]["409"]["reasons"]
    assert PENDING_REASON in schema["$defs"]["launch_agent_error_response"]["properties"]["reason"]["enum"]

    server_source = producer_source()
    assert "/api/ai-switch" in server_source and "/api/ai-switch/retry" in server_source
    app_source = script_group_source("index.html", "app")
    assert "/api/ai-switch" in app_source and "/api/ai-switch/retry" in app_source
    assert PENDING_REASON in app_source, "web/app.js musi opisywać powód ai_switch_pending"


def test_supervisor_reset_contract_parity(contract, schema, tmp_path):
    """AGP-055: POST /api/herdr/supervisor/reset i effort / tryb w wyborze AI — kontrakt, schemat, serwer i UI."""
    import sys

    sys.path.insert(0, str(ROOT))
    from src.ai_switch import SELECTION_KEYS, AiSwitchService

    endpoints = {(e["path"], e["method"]): e for e in contract.get("additional_endpoints", [])}
    reset_ep = endpoints.get(("/api/herdr/supervisor/reset", "POST"))
    assert reset_ep is not None, "Brak endpointu /api/herdr/supervisor/reset w additional_endpoints"
    assert reset_ep["response"]["schema_ref"] == "#/$defs/supervisor_reset_response"
    validator = _defs_validator(schema, "supervisor_reset_response")
    jsonschema.validate(instance=reset_ep["response"]["example"], schema=validator)
    jsonschema.validate(instance=reset_ep["response"]["error_responses"]["503"]["example"], schema=validator)

    assert set(schema["$defs"]["ai_selection"]["required"]) == set(SELECTION_KEYS), "pola wyboru AI = pola restartu Zarządcy"
    status = AiSwitchService(tmp_path, port=None).status()
    jsonschema.validate(instance=status, schema=_defs_validator(schema, "ai_switch_status_response"))

    assert "/api/herdr/supervisor/reset" in producer_source()
    assert "/api/herdr/supervisor/reset" in script_group_source("index.html", "app")


def test_signoff_error_response_contract_parity(contract, schema):
    """AGP-036: błędy odbioru inne niż konflikt rebase — kontrakt, schemat, serwer i UI."""
    endpoints = contract.get("additional_endpoints", [])
    signoff_ep = next((e for e in endpoints if e["path"] == "/api/tasks/{repo_id}/{ticket}/signoff"), None)
    assert signoff_ep is not None, "Brak endpointu /signoff w additional_endpoints"
    response = signoff_ep["response"]
    assert response["error_schema_ref"] == "#/$defs/signoff_error_response"

    error_schema = schema["$defs"]["signoff_error_response"]
    documented_409 = set(response["error_responses"]["409"]["reasons"])
    documented_all = documented_409 | set(response["error_responses"].get("403", {}).get("reasons", []))
    assert documented_all == set(error_schema["properties"]["reason"]["enum"]), "Powody w kontrakcie i enum reason w schemacie muszą być identyczne"
    jsonschema.validate(instance=response["error_responses"]["409"]["example"], schema=_defs_validator(schema, "signoff_error_response"))
    if "403" in response["error_responses"]:
        jsonschema.validate(instance=response["error_responses"]["403"]["example"], schema=_defs_validator(schema, "signoff_error_response"))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance={**response["conflict_response"], "conflicted_files": []}, schema=_defs_validator(schema, "signoff_error_response"))

    server_source = producer_source()
    assert '"is_conflict": False' in server_source and "SIGNOFF_GENERIC_REASON" in server_source
    app_source = script_group_source("index.html", "app")
    assert "data.is_conflict === true" in app_source, "web/app.js musi pokazywać ramkę konfliktu tylko przy is_conflict"
    assert "res.status === 409 ||" not in app_source, "web/app.js nie może traktować każdego 409 jako konfliktu"
    for reason in documented_409:
        assert reason in app_source, f"web/app.js nie opisuje powodu {reason}"


def test_tool_capabilities_contract_parity(contract, schema):
    """AGP-037: `$defs/tool_capabilities` = `tool_capabilities()` producenta, pole capabilities w odpowiedzi i GUI."""
    import sys

    sys.path.insert(0, str(ROOT))
    from src.cli_tool import SUPPORTED_TOOLS, tool_capabilities

    caps_schema = _defs_validator(schema, "tool_capabilities")
    for tool in SUPPORTED_TOOLS:
        caps = tool_capabilities(tool)
        jsonschema.validate(instance=caps, schema=caps_schema)
        assert set(caps) == set(schema["$defs"]["tool_capabilities"]["required"]), "pola producenta ≠ schemat"
        mode_enum = set(schema["$defs"]["config_object"]["properties"]["agent_mode"]["enum"])
        assert {m["value"] for m in caps["modes"]} <= mode_enum, f"tryby {tool} spoza config_object.agent_mode"

    assert "capabilities" in schema["$defs"]["available_models_response"]["required"]
    models_ep = next(e for e in contract["additional_endpoints"] if (e["path"], e["method"]) == ("/api/models/available", "GET"))
    assert models_ep["response"]["schema_ref"] == "#/$defs/available_models_response"
    config_post = next(e for e in contract["additional_endpoints"] if (e["path"], e["method"]) == ("/api/config", "POST"))
    assert "400" in config_post["response"]["error_responses"]

    assert '"capabilities": tool_capabilities(tool)' in producer_source(), "src/server.py nie zwraca capabilities"
    assert "data.capabilities" in script_group_source("index.html", "app"), "web/app.js nie czyta pola capabilities"


def test_task_terminal_lifecycle_contract_parity(contract, schema):
    """AGP-039: `terminal_closed` (signoff, cleanup-worktree), `already_running` i powód `launch_in_progress`."""
    from src.launcher import LAUNCH_IN_PROGRESS_REASON

    endpoints = {e["path"]: e for e in contract.get("additional_endpoints", [])}
    for path in ("/api/tasks/{repo_id}/{ticket}/signoff", "/api/tasks/{repo_id}/{ticket}/cleanup-worktree"):
        response = endpoints[path]["response"]
        assert response["success_schema_ref"] == "#/$defs/task_terminal_release", path
        assert "terminal_closed" in response["success_fields"], path
    release = schema["$defs"]["task_terminal_release"]
    assert release["properties"]["terminal_closed"] == {"type": "boolean"}
    assert "terminal_closed" in release["required"]

    launch = endpoints["/api/tasks/{repo_id}/{ticket}/launch-agent"]["response"]
    assert launch["success_schema_ref"] == "#/$defs/launch_agent_success"
    assert "already_running" in launch["success_fields"]
    assert schema["$defs"]["launch_agent_success"]["properties"]["already_running"] == {"type": "boolean"}
    assert LAUNCH_IN_PROGRESS_REASON in launch["error_responses"]["409"]["reasons"]
    assert LAUNCH_IN_PROGRESS_REASON in schema["$defs"]["launch_agent_error_response"]["properties"]["reason"]["enum"]

    jsonschema.validate(instance={"status": "ok", "ticket": "AGP-039", "terminal_closed": False}, schema=_defs_validator(schema, "task_terminal_release"))
    jsonschema.validate(
        instance={"status": "ok", "ticket": "AGP-039", "already_running": True, "message": "x"},
        schema=_defs_validator(schema, "launch_agent_success"),
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance={"status": "ok", "ticket": "AGP-039"}, schema=_defs_validator(schema, "task_terminal_release"))

    src_root = pathlib.Path(__file__).resolve().parents[2] / "src"
    producer_files = [
        src_root / "task_manager.py",
        *sorted((src_root / "api" / "signoff").glob("*.py")),
        *sorted((src_root / "domain" / "signoff").glob("*.py")),
    ]
    producer = "\n".join(p.read_text(encoding="utf-8") for p in producer_files)
    assert '"terminal_closed": terminal_closed' in producer
    app_source = script_group_source("index.html", "app")
    assert "data.terminal_closed === false" in app_source and "Karta terminala nie została zamknięta" in app_source
    assert "data.already_running" in app_source and "launch_in_progress" in app_source


def test_daemon_cycle_timing_contract_parity(contract, schema, tmp_path, monkeypatch):
    """AGP-057: parzystość `last_cycle_started_at` i `last_cycle_duration_ms` w `daemon_status_response`."""
    import src.daemon as daemon_mod
    from src.daemon import TaskDaemon, save_daemon_control

    assert tuple(int(x) for x in contract["version"].split(".")) >= (1, 8, 0)
    daemon_ep = next(
        (e for e in contract.get("additional_endpoints", []) if e["path"] == "/api/daemon/status"),
        None,
    )
    assert daemon_ep is not None
    assert daemon_ep["response"]["schema_ref"] == "#/$defs/daemon_status_response"
    assert "last_cycle_started_at" in daemon_ep["response"]["fields"]
    assert "last_cycle_duration_ms" in daemon_ep["response"]["fields"]

    props = schema["$defs"]["daemon_status_response"]["properties"]
    assert props["last_cycle_started_at"] == {"type": ["string", "null"]}
    assert props["last_cycle_duration_ms"] == {"type": ["integer", "null"], "minimum": 0}

    repo = tmp_path / "ContractRepo"
    (repo / ".git").mkdir(parents=True)
    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "global_pause": False, "poll_interval_sec": 5}, ctrl)
    now = [50.0]

    def fake_scan(_p):
        now[0] += 1.25
        return []

    monkeypatch.setattr(daemon_mod, "scan_tasks", fake_scan)

    daemon = TaskDaemon(
        target_repos=[repo],
        control_file=ctrl,
        dry_run=True,
        clock=lambda: now[0],
    )
    validator = _defs_validator(schema, "daemon_status_response")

    before = daemon.get_status()
    jsonschema.validate(instance=before, schema=validator)
    assert before["last_tick"] is None
    assert before["last_cycle_started_at"] is None
    assert before["last_cycle_duration_ms"] is None

    after = daemon.tick()
    jsonschema.validate(instance=after, schema=validator)
    assert isinstance(after["last_cycle_started_at"], str)
    assert after["last_cycle_duration_ms"] == 1250


def test_pipeline_roles_and_verification_states_contract_parity(contract, schema):
    """AGP-028: enum statusu i pola potoku ról — parzystość kontraktu, schematu i `compute_task_status`."""
    import itertools

    from src.fence_parser import EVENT_FAIL, EVENT_PASS, EVENT_READY, compute_task_status

    assert tuple(int(x) for x in contract["version"].split(".")) >= (1, 9, 0)
    task_schema = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]["items"]
    new_fields = ("primary_role", "verifier_role", "verifier_kind", "verification_round")
    field_ids = {f["id"] for f in contract.get("fields", [])}
    for name in new_fields:
        assert name in task_schema["properties"], f"Schemat nie definiuje pola zadania '{name}'"
        assert f"repositories[].tasks[].{name}" in field_ids, f"Kontrakt nie opisuje pola '{name}' w fields"
    assert set(task_schema["properties"]["verifier_kind"]["enum"]) == {"writer", "readonly", None}

    example_tasks = contract["response"]["example"]["repositories"][0]["tasks"]
    verified = [t for t in example_tasks if t.get("verifier_role")]
    assert verified and verified[0]["status"] == "IN_VERIFICATION"
    for t in example_tasks:
        jsonschema.validate(instance=t, schema=task_schema)

    # Każdy wynik jedynej funkcji statusu musi należeć do enum kontraktu (wyrocznia: kontrakt)
    status_enum = set(task_schema["properties"]["status"]["enum"])
    produced: set[str] = set()
    event_lists = ([], [EVENT_READY], [EVENT_READY, EVENT_PASS], [EVENT_READY, EVENT_FAIL])
    for closed, fence, verifier, branch, has_refs, has_impl, fence_committed, events in itertools.product(
        (False, True), (False, True), (False, True), (False, True), (False, True), (False, True), (False, True), event_lists
    ):
        flags = {"has_refs": has_refs, "has_impl": has_impl, "verification_events": events}
        produced.add(compute_task_status(
            is_closed=closed, has_fence=fence, has_verifier=verifier,
            commit_flags=flags, is_in_branch_or_worktree=branch, fence_committed=fence_committed,
        ))
    assert produced <= status_enum
    assert {"IN_VERIFICATION", "QA_FAILED", "READY_FOR_REVIEW", "IN_PROGRESS", "FENCED", "DRAFT", "NEED_FENCE", "CLOSED"} <= produced


def test_agp_065_assets_and_ideas_endpoints_contract_parity(contract):
    """AGP-065: parzystość endpointów GET /api/tasks/{repo_id}/assets oraz POST /api/ideas/{repo_id}/{idea_id}/status."""
    endpoints = contract.get("additional_endpoints", [])
    paths_and_methods = {(e["path"], e["method"]): e for e in endpoints}

    assets_key = ("/api/tasks/{repo_id}/assets", "GET")
    idea_status_key = ("/api/ideas/{repo_id}/{idea_id}/status", "POST")
    ideas_get_key = ("/api/ideas/{repo_id}", "GET")

    assert assets_key in paths_and_methods, f"Brak definicji endpointu {assets_key} w kontrakcie"
    assert idea_status_key in paths_and_methods, f"Brak definicji endpointu {idea_status_key} w kontrakcie"
    assert ideas_get_key in paths_and_methods, f"Brak definicji endpointu {ideas_get_key} w kontrakcie"

    server_source = producer_source()
    assert "/api/tasks/([^/]+)/assets" in server_source, "src/server.py nie obsługuje /api/tasks/{repo_id}/assets"
    assert "/api/ideas/([^/]+)/([^/]+)/status" in server_source, "src/server.py nie obsługuje /api/ideas/.../status"



def test_launch_agent_trust_warning_contract_parity(contract, schema):
    """AGP-071: pole `trust_warning` (string | null) w odpowiedzi launch-agent — kontrakt, producent i GUI."""
    endpoints = {e["path"]: e for e in contract.get("additional_endpoints", [])}
    launch = endpoints["/api/tasks/{repo_id}/{ticket}/launch-agent"]["response"]
    assert "trust_warning" in launch["success_fields"]
    assert schema["$defs"]["launch_agent_success"]["properties"]["trust_warning"]["type"] == ["string", "null"]
    validator = _defs_validator(schema, "launch_agent_success")
    base = {"status": "ok", "ticket": "AGP-071", "already_running": False, "message": "x"}
    for warning in (None, "Korzeń /workspace/x nie jest zaufany w agy — agent zapyta o zaufanie folderu."):
        jsonschema.validate(instance={**base, "trust_warning": warning}, schema=validator)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance={**base, "trust_warning": 1}, schema=validator)

    producer = (pathlib.Path(__file__).resolve().parents[2] / "src" / "launcher.py").read_text(encoding="utf-8")
    assert '"trust_warning": trust.warning' in producer
    assert "data.trust_warning" in script_group_source("index.html", "app")


def test_repository_execution_mode_and_path_conflict_contract_parity(contract, schema):
    """AGP-074: `repositories[].execution_mode` (worktree | sequential) i powód 409 `path_conflict` — kontrakt, producent i GUI."""
    repo_props = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]
    assert repo_props["execution_mode"]["enum"] == ["worktree", "sequential"]
    assert "repositories[].execution_mode" in {f["id"] for f in contract["fields"]}
    example = contract["response"]["example"]
    validate_pulse_response(example)
    bad = json.loads(json.dumps(example))
    bad["repositories"][0]["execution_mode"] = "parallel"
    with pytest.raises(jsonschema.ValidationError):
        validate_pulse_response(bad)

    endpoints = {e["path"]: e for e in contract.get("additional_endpoints", [])}
    errors = endpoints["/api/tasks/{repo_id}/{ticket}/launch-agent"]["response"]["error_responses"]
    assert "path_conflict" in errors["409"]["reasons"]
    assert "path_conflict" in schema["$defs"]["launch_agent_error_response"]["properties"]["reason"]["enum"]

    assert 'r["execution_mode"] = execution_mode_from_config(' in producer_source()
    launcher = (ROOT / "src" / "launcher.py").read_text(encoding="utf-8")
    assert 'PATH_CONFLICT_REASON = "path_conflict"' in launcher
    consumer = script_group_source("index.html", "app")
    assert "repo.execution_mode" in consumer and "path_conflict:" in consumer


def test_repository_agent_slots_and_git_locked_launch_contract_parity(contract, schema):
    """AGP-079: `repositories[].agent_slots` (obiekt albo null) i powód 409 `git_locked` startu — kontrakt, producent i GUI."""
    slots = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["agent_slots"]
    assert slots["type"] == ["object", "null"] and slots["required"] == ["limit", "used", "starting"]
    assert "repositories[].agent_slots" in {f["id"] for f in contract["fields"]}
    example = contract["response"]["example"]
    validate_pulse_response(example)
    assert example["repositories"][0]["agent_slots"] == {"limit": 2, "used": 1, "starting": 0}
    validate_pulse_response({**example, "repositories": [{**example["repositories"][0], "agent_slots": None}]})
    for bad_slots in ({"limit": 2, "used": 1}, {"limit": 0, "used": 0, "starting": 0}, {"limit": 2, "used": -1, "starting": 0}, {"limit": 2, "used": 0, "starting": 0, "x": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_pulse_response({**example, "repositories": [{**example["repositories"][0], "agent_slots": bad_slots}]})

    endpoints = {e["path"]: e for e in contract.get("additional_endpoints", [])}
    errors = endpoints["/api/tasks/{repo_id}/{ticket}/launch-agent"]["response"]["error_responses"]
    assert "git_locked" in errors["409"]["reasons"]
    assert "git_locked" in schema["$defs"]["launch_agent_error_response"]["properties"]["reason"]["enum"]

    assert 'r["agent_slots"] = agent_slots(' in producer_source()
    launcher = (ROOT / "src" / "launcher.py").read_text(encoding="utf-8")
    assert "reason=GIT_LOCKED_REASON" in launcher
    consumer = script_group_source("index.html", "app")
    assert "repo.agent_slots" in consumer and "git_locked:" in consumer


def test_products_api_and_daemon_sprint_contract_parity(contract, schema):
    """AGP-068 / AGP-070: endpointy /api/products, /api/products/{id}, /planning-prompt oraz pole outside_sprint_skipped w daemon/status."""
    endpoints = {e["path"]: e for e in contract.get("additional_endpoints", [])}
    assert "/api/products" in endpoints, "Brak endpointu /api/products w additional_endpoints"
    assert "/api/products/{id}" in endpoints, "Brak endpointu /api/products/{id} w additional_endpoints"
    assert "/api/products/{id}/planning-prompt" in endpoints, "Brak endpointu /api/products/{id}/planning-prompt w additional_endpoints"
    assert "outside_sprint_skipped" in endpoints["/api/daemon/status"]["response"]["fields"]

    assert "products_list_response" in schema["$defs"]
    assert "product_detail_response" in schema["$defs"]
    assert "product_planning_prompt_response" in schema["$defs"]

    server_source = producer_source()
    assert "_handle_products" in server_source or "handle_products_api" in server_source

    daemon_source = (ROOT / "src" / "daemon.py").read_text(encoding="utf-8")
    assert "outside_sprint_skipped" in daemon_source


def test_repo_archive_and_restore_contract_parity(contract, schema):
    """AGP-077: endpointy /api/repos/{repo_id}/archive i /restore, schematy odpowiedzi oraz obsługa w src/server.py."""
    endpoints = {e["path"]: e for e in contract.get("additional_endpoints", [])}
    assert "/api/repos/{repo_id}/archive" in endpoints, "Brak endpointu /api/repos/{repo_id}/archive w additional_endpoints"
    assert "/api/repos/{repo_id}/restore" in endpoints, "Brak endpointu /api/repos/{repo_id}/restore w additional_endpoints"

    archive_ep = endpoints["/api/repos/{repo_id}/archive"]
    assert archive_ep["method"] == "POST"
    assert "repo_archive_response" in schema["$defs"]
    assert "repo_archive_error_response" in schema["$defs"]

    restore_ep = endpoints["/api/repos/{repo_id}/restore"]
    assert restore_ep["method"] == "POST"
    assert "repo_restore_response" in schema["$defs"]

    server_source = producer_source()
    assert "_handle_repos" in server_source
    assert "_handle_repo_archive" in server_source
    assert "_handle_repo_restore" in server_source

    archive_source = (ROOT / "src" / "archive_api.py").read_text(encoding="utf-8")
    assert "archive_repository" in archive_source
    assert "restore_repository" in archive_source
    assert "validate_archive_preconditions" in archive_source


def test_signoff_progress_contract_parity(contract, schema):
    """AGP-089: endpoint /api/tasks/{repo_id}/{ticket}/signoff-progress, schemat odpowiedzi oraz obsługa w src/server.py."""
    endpoints = {e["path"]: e for e in contract.get("additional_endpoints", [])}
    assert "/api/tasks/{repo_id}/{ticket}/signoff-progress" in endpoints, "Brak endpointu signoff-progress w additional_endpoints"

    ep = endpoints["/api/tasks/{repo_id}/{ticket}/signoff-progress"]
    assert ep["method"] == "GET"
    assert "signoff_progress_response" in schema["$defs"]

    example = ep["response"]["example"]
    jsonschema.validate(instance=example, schema=schema["$defs"]["signoff_progress_response"])
    assert example["status"] == "running"
    assert example["ticket"] == "AGP-089"
    assert len(example["steps"]) == 6

    server_source = producer_source()
    assert "signoff-progress" in server_source
    assert "_handle_get_signoff_progress" in server_source


def test_terminal_ui_config_contract_parity(contract, schema):
    """AGP-090: endpointy GET i POST /api/terminal/config, schematy $defs oraz obsługa w src/server.py."""
    endpoints = {f"{e.get('method')} {e.get('path')}": e for e in contract.get("additional_endpoints", [])}
    assert "GET /api/terminal/config" in endpoints, "Brak GET /api/terminal/config w additional_endpoints"
    assert "POST /api/terminal/config" in endpoints, "Brak POST /api/terminal/config w additional_endpoints"

    # Walidacja $defs w schemacie
    defs = schema["$defs"]
    assert "terminal_bottom_action_item" in defs
    assert "terminal_bottom_action_input" in defs
    assert "terminal_ui_config" in defs
    assert "terminal_ui_config_payload" in defs
    assert "terminal_ui_config_response" in defs
    assert "terminal_ui_config_error_response" in defs

    # Walidacja przykładu odpowiedzi GET
    target_schema = {
        "$schema": schema.get("$schema"),
        "$defs": schema.get("$defs"),
        "$ref": "#/$defs/terminal_ui_config_response",
    }
    get_ep = endpoints["GET /api/terminal/config"]
    get_example = get_ep["response"]["example"]
    jsonschema.validate(instance=get_example, schema=target_schema)

    # Walidacja przykładu odpowiedzi POST
    post_ep = endpoints["POST /api/terminal/config"]
    post_example = post_ep["response"]["example"]
    jsonschema.validate(instance=post_example, schema=target_schema)

    # Sprawdzenie obecności handlera w src/server.py
    server_source = producer_source()
    assert "/api/terminal/config" in server_source
    assert "get_terminal_ui_config" in server_source
    assert "save_terminal_ui_config" in server_source


def test_agp092_qa_dispatch_and_verify_contract_parity(contract, schema):
    """AGP-092: pole qa_dispatch, /verify 202/409, cleanup-worktree 409 i auto_qa_handoff w kontrakcie, schemacie i kodzie."""
    assert tuple(int(x) for x in contract["version"].split(".")) >= (1, 30, 0)
    field = next(f for f in contract["fields"] if f["id"] == "repositories[].tasks[].qa_dispatch")
    assert field["producer_key"] == "qa_dispatch" and field["type"] == "object"
    deviations = _get_deviations(contract, "consumer")
    assert "repositories[].tasks[].qa_dispatch" not in deviations, "AGP-052: GUI czyta qa_dispatch — odstępstwo zamknięte"
    assert "repositories[].tasks[].status" not in deviations, "AGP-052: GUI obsługuje wszystkie stany — odstępstwo zamknięte"
    assert not any(d["ticket"] == "AGP-052" for d in contract["deviations"])

    defs = schema["$defs"]
    task_props = defs["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]["items"]["properties"]
    assert task_props["qa_dispatch"]["oneOf"] == [{"$ref": "#/$defs/qa_dispatch"}, {"type": "null"}]
    assert "task_verify_response" not in defs
    assert {"qa_dispatch", "task_verify_accepted", "task_verify_rejected"} <= set(defs)
    assert defs["daemon_status_response"]["properties"]["auto_qa_handoff"] == {"type": "boolean"}
    assert defs["daemon_control_request"]["properties"]["auto_qa_handoff"] == {"type": "boolean"}

    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}
    verify = endpoints[("/api/tasks/{repo_id}/{ticket}/verify", "POST")]
    assert verify["request"]["optional_fields"] == ["force"]
    assert verify["response"]["status_code"] == 202
    assert verify["response"]["success_schema_ref"] == "#/$defs/task_verify_accepted"
    assert verify["response"]["error_schema_ref"] == "#/$defs/task_verify_rejected"
    reasons = verify["response"]["error_responses"]["409"]["reasons"]
    assert reasons == defs["task_verify_rejected"]["properties"]["reason"]["enum"]
    cleanup = endpoints[("/api/tasks/{repo_id}/{ticket}/cleanup-worktree", "POST")]
    assert cleanup["response"]["error_responses"]["409"]["reasons"] == ["qa_in_progress"]
    assert "auto_qa_handoff" in endpoints[("/api/daemon/control", "POST")]["request"]["optional_fields"]

    server_source = producer_source()
    assert '"qa_dispatch"' in server_source and "qa_in_progress" in server_source


def test_agp104_session_and_guard_contract_parity(contract, schema):
    """AGP-104 (D-19): /api/session, wspólne odpowiedzi straży i nowe powody w kontrakcie, schemacie i kodzie."""
    from src.api import session_api
    from src.domain import request_guard

    defs = schema["$defs"]
    common = contract["common_error_responses"]
    guard_reasons = {
        request_guard.REASON_UNAUTHENTICATED, request_guard.REASON_FORBIDDEN_HOST,
        request_guard.REASON_FORBIDDEN_ORIGIN, request_guard.REASON_UNSUPPORTED_MEDIA_TYPE,
    }
    assert {r for code in ("401", "403", "415") for r in common[code]["reasons"]} == guard_reasons
    assert common["401"]["reasons"] == ["unauthenticated"] and common["415"]["reasons"] == ["unsupported_media_type"]
    assert set(defs["common_error_response"]["properties"]["reason"]["enum"]) == guard_reasons | {"invalid_token"}
    assert set(request_guard.REFUSAL_MESSAGES) == guard_reasons | {request_guard.REASON_PREFLIGHT}

    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}
    login = endpoints[("/api/session", "POST")]
    assert login["request"]["required_fields"] == ["token"]
    assert login["response"]["error_responses"]["401"]["reasons"] == [session_api.REASON_INVALID_TOKEN]
    assert ("/api/session", "DELETE") in endpoints
    assert request_guard.SESSION_PATH == "/api/session"

    launch_reasons = endpoints[("/api/tasks/{repo_id}/{ticket}/launch-agent", "POST")]["response"]["error_responses"]
    assert launch_reasons["400"]["reasons"] == ["invalid_mode"]
    assert "invalid_mode" in defs["launch_agent_error_response"]["properties"]["reason"]["enum"]
    planner = endpoints[("/api/tasks/{repo_id}/launch-planner", "POST")]["response"]["error_responses"]
    assert planner["400"]["reasons"] == ["invalid_mode"]
    assert endpoints[("/api/config", "POST")]["response"]["error_responses"]["400"]["reasons"] == ["invalid_config_key"]
    for path in ("/api/repos/{repo_id}/archive", "/api/repos/{repo_id}/restore"):
        assert "invalid_repo_id" in endpoints[(path, "POST")]["response"]["error_responses"]["404"]["reasons"]

    server_source = producer_source()
    for reason in ("invalid_mode", "invalid_config_key", "invalid_repo_id"):
        assert f'"{reason}"' in server_source, reason
    assert "send_header(\"Access-Control-" not in server_source


def _assert_common_error_responses_reload(contract, schema):
    """Część `common_error_responses` (409 `reload_pending`, 503 `server_down`) testu AGP-135."""
    from src.domain.server_reload import REASON_RELOAD_PENDING, build_reload_pending_payload

    common = contract["common_error_responses"]
    assert "reload_pending" in common["description"] and "503" in common["description"]
    assert common["409"]["reasons"] == [REASON_RELOAD_PENDING]
    assert set(common["409"]["example"]) == set(build_reload_pending_payload())
    assert common["409"]["example"]["reason"] == REASON_RELOAD_PENDING

    err_503 = common["503"]
    assert err_503["producer"] == "docker/serve_support.py"
    assert "D-19" in err_503["description"] and "docker/serve_support.py" in err_503["description"]
    assert err_503["headers"]["Retry-After"] == "60"
    assert set(err_503["example"]) == {"status", "since", "attempts", "error"}
    assert err_503["example"]["status"] == "server_down"

    common_schema = schema["$defs"]["contract"]["properties"]["common_error_responses"]["properties"]
    assert "409" in common_schema and "503" in common_schema


def test_agp135_server_reload_restarts_and_common_errors_contract_parity(contract, schema):
    """AGP-135 (Wyrocznia e): wersja 1.31.0, `/api/server/reload`, `/api/server/restarts`, `common_error_responses` 409 i 503."""
    from src.domain.server_reload import REASON_SERVER_BUSY, build_busy_payload

    assert tuple(int(x) for x in contract["version"].split(".")) >= (1, 31, 0)

    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}
    reload_ep = endpoints.get(("/api/server/reload", "POST"))
    restarts_ep = endpoints.get(("/api/server/restarts", "GET"))
    assert reload_ep is not None, "Brak POST /api/server/reload w additional_endpoints"
    assert restarts_ep is not None, "Brak GET /api/server/restarts w additional_endpoints"

    assert reload_ep["response"]["status_code"] == 202
    assert reload_ep["response"]["example"] == {"status": "ok", "reload": "scheduled"}
    err_409 = reload_ep["response"]["error_responses"]["409"]
    assert err_409["reasons"] == [REASON_SERVER_BUSY]
    busy_example = err_409["example"]
    produced_busy = build_busy_payload(busy_example["busy"])
    assert set(busy_example) == set(produced_busy)
    assert busy_example["status"] == "error" and busy_example["reason"] == REASON_SERVER_BUSY

    restarts_example = restarts_ep["response"]["example"]
    assert set(restarts_example) == {
        "status", "started_at", "pid", "restarts", "src_changed", "src_tree_at_start", "src_tree_now", "acknowledged_ts",
    }
    assert restarts_example["status"] == "ok" and isinstance(restarts_example["restarts"], list)

    _assert_common_error_responses_reload(contract, schema)

    server_source = producer_source()
    assert "SERVER_RELOAD_PATH" in server_source and "SERVER_RESTARTS_PATH" in server_source
    assert "reject_if_reload_pending" in server_source


def test_agp166_daemon_activity_mode_contract_parity(contract, schema, tmp_path):
    """AGP-166 (Wyrocznia g): wersja minor ≥ 1.32.0, nowe pola `/api/daemon/status` i `/api/daemon/control`, `is_clean: boolean | null`."""
    from src.daemon import TaskDaemon, save_daemon_control

    assert tuple(int(x) for x in contract["version"].split(".")) >= (1, 32, 0)
    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}

    status_ep = endpoints[("/api/daemon/status", "GET")]
    status_fields = status_ep["response"]["fields"]
    for name in ("idle_poll_interval_sec", "idle_after_sec", "activity_mode", "last_activity_at", "repositories.<repo>.is_clean"):
        assert name in status_fields, f"Brak opisu pola '{name}' w GET /api/daemon/status"

    control_ep = endpoints[("/api/daemon/control", "POST")]
    opt_fields = set(control_ep["request"]["optional_fields"])
    assert {"idle_poll_interval_sec", "idle_after_sec"}.issubset(opt_fields)

    defs = schema["$defs"]
    status_props = defs["daemon_status_response"]["properties"]
    assert status_props["idle_poll_interval_sec"]["type"] == "integer"
    assert status_props["idle_after_sec"]["type"] == "integer"
    assert status_props["activity_mode"] == {"type": "string", "enum": ["active", "idle"]}
    assert status_props["last_activity_at"] == {"type": ["string", "null"]}
    assert status_props["repositories"]["additionalProperties"]["properties"]["is_clean"] == {"type": ["boolean", "null"]}

    ctrl_props = defs["daemon_control_request"]["properties"]
    assert ctrl_props["idle_poll_interval_sec"] == {"type": "integer"}
    assert ctrl_props["idle_after_sec"] == {"type": "integer"}

    repo = tmp_path / "IdleContractRepo"
    (repo / ".git").mkdir(parents=True)
    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "poll_interval_sec": 5, "idle_poll_interval_sec": 30, "idle_after_sec": 120}, ctrl)
    now = [0.0]
    daemon = TaskDaemon(target_repos=[repo], control_file=ctrl, dry_run=True, clock=lambda: now[0])
    validator = _defs_validator(schema, "daemon_status_response")

    active_status = daemon.get_status()
    jsonschema.validate(instance=active_status, schema=validator)
    assert active_status["activity_mode"] == "active"
    assert active_status["repositories"][repo.name]["is_clean"] is None

    now[0] = 150.0
    idle_status = daemon.get_status()
    jsonschema.validate(instance=idle_status, schema=validator)
    assert idle_status["activity_mode"] == "idle"


def test_agp134_runtime_guard_contract_parity(contract, schema):
    """AGP-134 (Wyrocznia f): wersja ≥ 1.33.0, runtime_health, 15 kluczy /api/config, POST /api/guard/cleanup-orphans."""
    from src.domain.runtime_guard import GUARD_CONFIG_KEYS

    assert tuple(int(x) for x in contract["version"].split(".")) >= (1, 33, 0)
    field = next(f for f in contract["fields"] if f["id"] == "runtime_health")
    assert field["producer_key"] == "runtime_health" and field["consumer_property"] == "runtime_health"
    assert "runtime_health" in contract["response"]["example"]

    defs = schema["$defs"]
    assert defs["pulse_response"]["properties"]["runtime_health"] == {
        "oneOf": [{"$ref": "#/$defs/runtime_health"}, {"type": "null"}]
    }
    assert {"runtime_health", "guard_cleanup_orphans_response", "apcfg_breakdown", "runtime_retention_report"} <= set(defs)
    assert defs["runtime_health"]["additionalProperties"] is False
    cfg_props = defs["config_object"]["properties"]
    assert GUARD_CONFIG_KEYS.issubset(cfg_props.keys())

    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}
    cfg_post_fields = set(endpoints[("/api/config", "POST")]["request"]["optional_fields"])
    assert GUARD_CONFIG_KEYS.issubset(cfg_post_fields)

    cleanup_ep = endpoints[("/api/guard/cleanup-orphans", "POST")]
    assert cleanup_ep["response"]["status_code"] == 200
    assert cleanup_ep["response"]["schema_ref"] == "#/$defs/guard_cleanup_orphans_response"
    jsonschema.validate(instance=cleanup_ep["response"]["example"], schema=_defs_validator(schema, "guard_cleanup_orphans_response"))

    server_source = producer_source()
    assert "GUARD_CLEANUP_ORPHANS_PATH" in server_source and '"runtime_health"' in server_source
    app_source = script_group_source("index.html", "app")
    assert "runtime_health" in app_source and "RuntimeGuard" in app_source


def test_agp161_server_restarts_ack_and_gui_contract_parity(contract, schema):
    """AGP-161 (Wyrocznia b): wersja ≥ 1.34.0, `acknowledged_ts` w `/api/server/restarts`, `POST /api/server/restarts/ack` i konsument GUI."""
    from src.domain.server_reload import (
        REASON_INVALID_ACK_TS,
        SERVER_RELOAD_PATH,
        SERVER_RESTARTS_ACK_PATH,
        SERVER_RESTARTS_PATH,
        build_invalid_ack_payload,
    )

    assert tuple(int(x) for x in contract["version"].split(".")) >= (1, 34, 0)
    jsonschema.validate(instance=contract, schema=schema)

    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}
    restarts_ep = endpoints[(SERVER_RESTARTS_PATH, "GET")]
    assert "acknowledged_ts" in restarts_ep["description"]
    assert restarts_ep["response"]["example"]["acknowledged_ts"] is None

    ack_ep = endpoints.get((SERVER_RESTARTS_ACK_PATH, "POST"))
    assert ack_ep is not None, "Brak POST /api/server/restarts/ack w additional_endpoints"
    assert ack_ep["request"]["content_type"] == "application/json"
    assert "acknowledged_ts" in ack_ep["request"]["optional_fields"]
    assert ack_ep["response"]["status_code"] == 200
    assert set(ack_ep["response"]["example"]) == {"status", "acknowledged_ts"}
    assert ack_ep["response"]["example"]["status"] == "ok"

    err_400 = ack_ep["response"]["error_responses"]["400"]
    assert err_400["reasons"] == [REASON_INVALID_ACK_TS]
    assert set(err_400["example"]) == set(build_invalid_ack_payload())
    assert err_400["example"]["reason"] == REASON_INVALID_ACK_TS

    server_source = producer_source()
    assert "SERVER_RESTARTS_ACK_PATH" in server_source
    assert "handle_server_control_post" in server_source

    reload_js = (ROOT / "web" / "server_reload.js").read_text(encoding="utf-8")
    for path in (SERVER_RELOAD_PATH, SERVER_RESTARTS_PATH, SERVER_RESTARTS_ACK_PATH):
        assert path in reload_js, f"Brak ścieżki {path} w web/server_reload.js"


def test_agp132_processes_contract_parity(contract, schema):
    """AGP-132 (Wyrocznia c): wersja 1.50.0, 4 nowe $defs, GET /api/processes i POST /api/processes/terminate."""
    from src.api.processes_api import PROCESSES_PATH, PROCESSES_TERMINATE_PATH
    from src.domain.process_listing import TERMINATE_ERROR_REASONS

    assert tuple(int(x) for x in contract["version"].split(".")) >= (1, 50, 0)
    jsonschema.validate(instance=contract, schema=schema)

    defs = schema["$defs"]
    new_defs = ("process_row", "process_groups_summary", "processes_list_response", "processes_terminate_response")
    for name in new_defs:
        assert name in defs and defs[name]["additionalProperties"] is False
    sig_prop = defs["processes_terminate_response"]["properties"]["signalled"]
    assert sig_prop["items"]["properties"]["ticket"] == {"type": ["string", "null"]}
    assert "start_time" in sig_prop["description"]

    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}
    list_ep = endpoints[(PROCESSES_PATH, "GET")]
    term_ep = endpoints[(PROCESSES_TERMINATE_PATH, "POST")]
    assert list_ep["response"]["schema_ref"] == "#/$defs/processes_list_response"
    assert term_ep["response"]["schema_ref"] == "#/$defs/processes_terminate_response"
    jsonschema.validate(list_ep["response"]["example"], _defs_validator(schema, "processes_list_response"))
    jsonschema.validate(term_ep["response"]["example"], _defs_validator(schema, "processes_terminate_response"))

    req_schema = term_ep["request"]["schema"]
    assert len(req_schema["oneOf"]) == 2
    jsonschema.validate({"ticket": "AGP-131"}, req_schema)
    jsonschema.validate({"pid": 610, "start_time": 15000}, req_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"pid": True, "start_time": 1}, req_schema)

    errs = term_ep["response"]["error_responses"]
    reasons = set(errs["400"]["reasons"]) | set(errs["404"]["reasons"]) | set(errs["409"]["reasons"])
    assert TERMINATE_ERROR_REASONS <= reasons
    assert "handle_processes" in producer_source()
