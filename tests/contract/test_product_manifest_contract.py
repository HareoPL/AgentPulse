"""Test parzystości maszynowego kontraktu manifestu produktu D-11 (AGP-068).

Wyrocznia:
1. Kontrakt `contracts/product-manifest.json` jest zgodny ze schematem `contracts/product-manifest.schema.json`.
2. Przykład manifestu z kontraktu przechodzi schemat.
3. Manifest z polem `status` w pozycji Sprintu jest odrzucany (additionalProperties: false).
4. Producent: Planista w Second Brain, konsument: src/product_registry.py.
"""
from __future__ import annotations

import copy
import json
import pathlib

import jsonschema
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT_PATH = ROOT / "contracts" / "product-manifest.json"
SCHEMA_PATH = ROOT / "contracts" / "product-manifest.schema.json"


@pytest.fixture(scope="module")
def schema() -> dict:
    assert SCHEMA_PATH.is_file(), f"Brak pliku schematu: {SCHEMA_PATH}"
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def contract(schema: dict) -> dict:
    assert CONTRACT_PATH.is_file(), f"Brak pliku kontraktu: {CONTRACT_PATH}"
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=data, schema=schema)
    return data


def test_contract_metadata_and_structure(contract: dict) -> None:
    assert contract["name"] == "product-manifest"
    assert contract["producer"] == "Planista w Second Brain (01_Projects/<produkt>/product.json)"
    assert contract["consumer"] == "src/product_registry.py"
    assert contract["deviations"] == []
    assert len(contract["fields"]) >= 9


def test_example_manifest_validates_against_schema(contract: dict, schema: dict) -> None:
    example = contract["example"]
    jsonschema.validate(instance=example, schema=schema)


def test_manifest_rejects_status_field_in_sprint_items(contract: dict, schema: dict) -> None:
    bad_manifest = copy.deepcopy(contract["example"])
    bad_manifest["sprints"][0]["items"][0]["status"] = "CLOSED"

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_manifest, schema=schema)


def test_manifest_rejects_unknown_top_level_fields(contract: dict, schema: dict) -> None:
    bad_manifest = copy.deepcopy(contract["example"])
    bad_manifest["unknown_field"] = "unexpected"

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_manifest, schema=schema)
