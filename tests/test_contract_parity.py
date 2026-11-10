"""Testy modułu contract_parity (AGP-068, Wyrocznia: CLEAN, DRIFT, MISSING)."""
from __future__ import annotations

from pathlib import Path

from src.contract_parity import (
    ParityStatus,
    check_contract_parity,
    check_product_contracts,
    compute_file_sha256,
)


def test_compute_file_sha256(tmp_path: Path) -> None:
    test_file = tmp_path / "test.json"
    test_file.write_text('{"hello": "world"}', encoding="utf-8")
    sha = compute_file_sha256(test_file)
    assert sha is not None
    assert len(sha) == 64

    missing_sha = compute_file_sha256(tmp_path / "missing.json")
    assert missing_sha is None


def test_contract_parity_clean(tmp_path: Path) -> None:
    owner_repo = tmp_path / "AgentPulse"
    consumer_repo = tmp_path / "mcp_srv"
    owner_repo.mkdir()
    consumer_repo.mkdir()

    contract_content = '{"api": "v1", "endpoints": []}'
    owner_file = owner_repo / "contracts" / "pulse-api.json"
    owner_file.parent.mkdir(parents=True)
    owner_file.write_text(contract_content, encoding="utf-8")

    consumer_file = consumer_repo / "contracts" / "vendor" / "pulse-api.json"
    consumer_file.parent.mkdir(parents=True)
    consumer_file.write_text(contract_content, encoding="utf-8")

    contract_def = {
        "name": "pulse-api",
        "owner": "AgentPulse",
        "path": "contracts/pulse-api.json",
        "consumers": [
            {"repo": "mcp_srv", "path": "contracts/vendor/pulse-api.json"}
        ],
    }
    repo_paths = {"AgentPulse": owner_repo, "mcp_srv": consumer_repo}

    result = check_contract_parity(contract_def, repo_paths)
    assert result["status"] == ParityStatus.CLEAN.value
    assert len(result["consumers"]) == 1
    assert result["consumers"][0]["status"] == ParityStatus.CLEAN.value
    assert result["consumers"][0]["owner_sha256"] == result["consumers"][0]["consumer_sha256"]


def test_contract_parity_drift(tmp_path: Path) -> None:
    owner_repo = tmp_path / "AgentPulse"
    consumer_repo = tmp_path / "mcp_srv"
    owner_repo.mkdir()
    consumer_repo.mkdir()

    owner_file = owner_repo / "contracts" / "pulse-api.json"
    owner_file.parent.mkdir(parents=True)
    owner_file.write_text('{"version": "1.1.0"}', encoding="utf-8")

    consumer_file = consumer_repo / "contracts" / "vendor" / "pulse-api.json"
    consumer_file.parent.mkdir(parents=True)
    consumer_file.write_text('{"version": "1.0.0"}', encoding="utf-8")

    contract_def = {
        "name": "pulse-api",
        "owner": "AgentPulse",
        "path": "contracts/pulse-api.json",
        "consumers": [
            {"repo": "mcp_srv", "path": "contracts/vendor/pulse-api.json"}
        ],
    }
    repo_paths = {"AgentPulse": owner_repo, "mcp_srv": consumer_repo}

    result = check_contract_parity(contract_def, repo_paths)
    assert result["status"] == ParityStatus.DRIFT.value
    assert result["consumers"][0]["status"] == ParityStatus.DRIFT.value
    assert result["consumers"][0]["owner_sha256"] != result["consumers"][0]["consumer_sha256"]


def test_contract_parity_missing(tmp_path: Path) -> None:
    owner_repo = tmp_path / "AgentPulse"
    consumer_repo = tmp_path / "mcp_srv"
    owner_repo.mkdir()
    consumer_repo.mkdir()

    owner_file = owner_repo / "contracts" / "pulse-api.json"
    owner_file.parent.mkdir(parents=True)
    owner_file.write_text('{"version": "1.0.0"}', encoding="utf-8")

    # Consumer file is MISSING
    contract_def = {
        "name": "pulse-api",
        "owner": "AgentPulse",
        "path": "contracts/pulse-api.json",
        "consumers": [
            {"repo": "mcp_srv", "path": "contracts/vendor/pulse-api.json"}
        ],
    }
    repo_paths = {"AgentPulse": owner_repo, "mcp_srv": consumer_repo}

    result = check_contract_parity(contract_def, repo_paths)
    assert result["status"] == ParityStatus.MISSING.value
    assert result["consumers"][0]["status"] == ParityStatus.MISSING.value
    assert result["consumers"][0]["owner_sha256"] is not None
    assert result["consumers"][0]["consumer_sha256"] is None

    # Owner file missing
    owner_file.unlink()
    result_owner_missing = check_contract_parity(contract_def, repo_paths)
    assert result_owner_missing["status"] == ParityStatus.MISSING.value
    assert result_owner_missing["consumers"][0]["status"] == ParityStatus.MISSING.value


def test_check_product_contracts_multiple(tmp_path: Path) -> None:
    owner_repo = tmp_path / "AgentPulse"
    c1_repo = tmp_path / "cons1"
    c2_repo = tmp_path / "cons2"
    for r in (owner_repo, c1_repo, c2_repo):
        r.mkdir()

    f_owner = owner_repo / "contract.json"
    f_owner.write_text("data", encoding="utf-8")

    f_c1 = c1_repo / "contract.json"
    f_c1.write_text("data", encoding="utf-8")

    f_c2 = c2_repo / "contract.json"
    f_c2.write_text("drifted", encoding="utf-8")

    contracts = [
        {
            "name": "test-contract",
            "owner": "AgentPulse",
            "path": "contract.json",
            "consumers": [
                {"repo": "cons1", "path": "contract.json"},
                {"repo": "cons2", "path": "contract.json"},
            ],
        }
    ]
    repo_paths = {"AgentPulse": owner_repo, "cons1": c1_repo, "cons2": c2_repo}

    res = check_product_contracts(contracts, repo_paths)
    assert len(res) == 1
    assert res[0]["status"] == ParityStatus.DRIFT.value
    assert res[0]["consumers"][0]["status"] == ParityStatus.CLEAN.value
    assert res[0]["consumers"][1]["status"] == ParityStatus.DRIFT.value
