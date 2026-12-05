"""Testy zaleceń strażnika długiej pracy bez fałszywego restartu kontenera (AGP-206, Wyrocznia a)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.domain.runtime_guard import (
    estimate_concurrency_usage,
    evaluate_runtime_health,
    GIB,
    MIB,
    RESTART_CONTAINER_CMD,
    RuntimeGuardConfig,
    RuntimeHealthInput,
)
from src.ports.runtime_metrics import CgroupSnapshot, DiskSnapshot

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"
RUNTIME_GUARD_JS = ROOT / "web" / "runtime_guard.js"
NODE = shutil.which("node")

EXPECTED_REC_IDS = [
    "cleanup_orphans",
    "reload_server",
    "restart_container",
    "adjust_concurrency",
    "cleanup_disk",
]


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _runtime_health_schema(schema: dict[str, Any]) -> dict[str, Any]:
    return {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": "#/$defs/runtime_health"}


def _health(**opts: Any) -> dict[str, Any]:
    limit_gib = float(opts.get("limit_gib", 12.0))
    mem_mb = float(opts["mem_mb"]) if "mem_mb" in opts else limit_gib * 1024.0 * float(opts.get("mem_pct", 30.0)) / 100.0
    cg = CgroupSnapshot(
        available=True, version=2,
        memory_working_bytes=int(mem_mb * MIB), memory_cache_bytes=100 * MIB,
        memory_limit_bytes=int(limit_gib * GIB),
        pids_current=int(opts.get("pids_current", 80)), pids_limit=int(opts.get("pids_limit", 4096)),
    )
    disk = DiskSnapshot(
        tmp_bytes=int(float(opts.get("tmp_mb", 10.0)) * MIB),
        db_bytes=int(float(opts.get("db_mb", 1.0)) * MIB),
        apcfg_total_bytes=int(float(opts.get("apcfg_mb", 100.0)) * MIB),
        apcfg_measured_at="2026-11-30T10:30:00Z",
    )
    orphan_cnt = int(opts.get("orphan_count", 0))
    orphan_rss = int(float(opts.get("orphan_rss_mb", 50.0)) * MIB)
    n_tasks = int(opts.get("n_tasks", 2))
    control = {
        "products": {"ekosystem": {"enabled": True, "max_concurrent_agents": n_tasks}},
        "repositories": {"AgentPulse": {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": None}},
    }
    est = estimate_concurrency_usage(control, [{"id": "ekosystem", "repos": [{"name": "AgentPulse"}]}], ["AgentPulse"], cg)
    groups = {
        "groups": {
            "tasks": {"count": 0, "rss_bytes": 0, "tickets": []},
            "system": {"count": 10, "rss_bytes": 60 * MIB, "server_rss_bytes": 60 * MIB},
            "orphaned": {"count": orphan_cnt, "rss_bytes": orphan_rss, "tickets": ["AGP-9"] if orphan_cnt else []},
            "unassigned": {"count": 0, "rss_bytes": 0},
        },
        "zombies_count": int(opts.get("zombies", 0)),
    }
    return evaluate_runtime_health(RuntimeHealthInput(
        measured_at="2026-11-30T10:32:08Z", cgroup=cg, disk=disk,
        process_groups=groups, concurrency_estimate=est, config=RuntimeGuardConfig(),
        active_workers_count=int(opts.get("active_workers", 0)),
    ))


@pytest.mark.parametrize(("n_tasks", "expected_level"), [(7, "warning"), (8, "critical")], ids=["7", "8"])
def test_a1_concurrency_warning_and_critical_without_restart(
    schema: dict[str, Any], n_tasks: int, expected_level: str,
) -> None:
    h = _health(n_tasks=n_tasks)
    jsonschema.validate(instance=h, schema=_runtime_health_schema(schema))
    assert h["level"] == expected_level
    assert [r["id"] for r in h["recommendations"]] == ["adjust_concurrency"]
    rec = h["recommendations"][0]
    assert rec["executable_in_gui"] is False and rec["available"] is True
    assert rec["command"] is None and rec["endpoint"] is None and rec["blocked_reason"] is None
    assert "AGENTPULSE_MEM_LIMIT" in rec["reason"] and str(n_tasks) in rec["reason"] and "6" in rec["reason"]


@pytest.mark.parametrize(
    ("disk_kw", "expected_level", "expected_area"),
    [
        ({"tmp_mb": 600.0}, "warning", "/tmp"),
        ({"tmp_mb": 1600.0}, "critical", "/tmp"),
        ({"apcfg_mb": 2200.0}, "warning", ".apcfg"),
        ({"apcfg_mb": 4200.0}, "critical", ".apcfg"),
        ({"db_mb": 60.0}, "warning", "DB"),
        ({"db_mb": 220.0}, "critical", "DB"),
    ],
    ids=["tmp-warn", "tmp-crit", "apcfg-warn", "apcfg-crit", "db-warn", "db-crit"],
)
def test_a2_disk_thresholds_emit_cleanup_disk_without_restart(
    schema: dict[str, Any], disk_kw: dict[str, float], expected_level: str, expected_area: str,
) -> None:
    h = _health(**disk_kw)
    jsonschema.validate(instance=h, schema=_runtime_health_schema(schema))
    assert h["level"] == expected_level
    assert [r["id"] for r in h["recommendations"]] == ["cleanup_disk"]
    rec = h["recommendations"][0]
    assert rec["command"] is None and rec["endpoint"] is None and rec["executable_in_gui"] is False
    assert f"{expected_area} (" in rec["reason"]
    for other in {"/tmp", ".apcfg", "DB"} - {expected_area}:
        assert f"{other} (" not in rec["reason"]


def test_a3_incident_2026_11_30_scenario_no_false_restart(schema: dict[str, Any]) -> None:
    h = _health(
        mem_mb=324.3, limit_gib=12.0, pids_current=41, pids_limit=4096,
        zombies=0, tmp_mb=693.9, apcfg_mb=797.3, db_mb=0.3, n_tasks=8,
    )
    jsonschema.validate(instance=h, schema=_runtime_health_schema(schema))
    assert h["level"] == "critical"
    assert h["memory"]["level"] == "ok" and h["pids"]["level"] == "ok"
    assert h["disk"]["tmp"]["level"] == "warning" and h["concurrency_estimate"]["status"] == "critical"
    assert [r["id"] for r in h["recommendations"]] == ["adjust_concurrency", "cleanup_disk"]
    assert "--force-recreate" in h["recommendations"][1]["reason"]


def test_a4_restart_container_preserved_for_pids_zombies_and_suppressed_when_orphans_suffice(
    schema: dict[str, Any],
) -> None:
    pids_h = _health(pids_current=3950, pids_limit=4096)
    jsonschema.validate(instance=pids_h, schema=_runtime_health_schema(schema))
    assert [r["id"] for r in pids_h["recommendations"]] == ["restart_container"]
    assert pids_h["recommendations"][0]["command"] == RESTART_CONTAINER_CMD
    assert "PID" in pids_h["recommendations"][0]["reason"]

    zombie_h = _health(zombies=2)
    jsonschema.validate(instance=zombie_h, schema=_runtime_health_schema(schema))
    assert [r["id"] for r in zombie_h["recommendations"]] == ["restart_container"]

    orphans_h = _health(mem_pct=96.0, orphan_count=3, orphan_rss_mb=2500.0)
    jsonschema.validate(instance=orphans_h, schema=_runtime_health_schema(schema))
    rec_ids = [r["id"] for r in orphans_h["recommendations"]]
    assert "cleanup_orphans" in rec_ids and "restart_container" not in rec_ids


def test_a5_contract_1_41_0_and_schema_enum_parity(schema: dict[str, Any]) -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert contract["version"] == "1.44.0"
    jsonschema.validate(instance=contract, schema=schema)
    enum_vals = schema["$defs"]["runtime_health"]["properties"]["recommendations"]["items"]["properties"]["id"]["enum"]
    assert enum_vals == EXPECTED_REC_IDS
    rh_field = next(f for f in contract["fields"] if f["id"] == "runtime_health")
    for rec_id in EXPECTED_REC_IDS:
        assert rec_id in rh_field["description"]
    assert "AGP-206" in rh_field["description"]

    invalid = {
        **_health(),
        "recommendations": [{
            "id": "unknown_rec", "title": "X", "reason": "Y",
            "executable_in_gui": False, "available": True,
            "blocked_reason": None, "command": None, "endpoint": None,
        }],
    }
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=invalid, schema=_runtime_health_schema(schema))


def _render_banner_html_in_node(health: dict[str, Any]) -> str:
    assert NODE is not None, "Wymagany interpreter node w kontenerze"
    script = (
        "const elems = {};\n"
        "const mk = () => ({ className: '', innerHTML: '', textContent: '', "
        "classList: { add(){}, remove(){} }, setAttribute(){}, addEventListener(){} });\n"
        "globalThis.document = { getElementById: (id) => (elems[id] ||= mk()) };\n"
        f"const RG = require({json.dumps(str(RUNTIME_GUARD_JS))});\n"
        f"RG.renderHealth({json.dumps(health)});\n"
        "console.log(JSON.stringify(elems['runtime-health-banner'].innerHTML));\n"
    )
    proc = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=False, cwd=ROOT)
    assert proc.returncode == 0, proc.stderr
    return str(json.loads(proc.stdout.strip().splitlines()[-1]))


def test_a6_node_runtime_guard_js_renders_commandless_and_command_recommendations() -> None:
    no_cmd_health = _health(n_tasks=8, tmp_mb=700.0)
    no_cmd_health["recommendations"][0]["reason"] = 'Limit <img src=x onerror="alert(1)"> przekroczony'
    html_no_cmd = _render_banner_html_in_node(no_cmd_health)
    assert "guard-rec-cmd" not in html_no_cmd
    assert "data-guard-copy" not in html_no_cmd
    assert "Kopiuj polecenie" not in html_no_cmd
    assert "<img" not in html_no_cmd and "&lt;img" in html_no_cmd
    assert "Dostosuj limity współbieżności lub pamięć kontenera" in html_no_cmd
    assert "Zwolnij miejsce na dysku" in html_no_cmd

    cmd_health = _health(pids_current=3950, pids_limit=4096)
    html_cmd = _render_banner_html_in_node(cmd_health)
    assert "guard-rec-cmd" in html_cmd
    assert f'data-guard-copy="{RESTART_CONTAINER_CMD}"' in html_cmd
    assert "Kopiuj polecenie" in html_cmd
