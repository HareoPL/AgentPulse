"""Test parzystości kontraktu example-fields z KODEM obu stron (PRZYKŁAD do skopiowania; usuń po zbudowaniu własnych).

Zasady, które ten plik pokazuje:
1. Wyrocznią jest kontrakt (contracts/example-fields.json), a nie kopia wartości w teście.
2. Test czyta kod każdej strony granicy: nagłówek C producenta (regex) i moduł konsumenta (import).
3. Znany rozjazd nie jest cichym wyjątkiem: musi mieć wpis w `deviations` z ticketem; test sprawdza,
   że każdy wpis w `deviations` odpowiada realnemu rozjazdowi (wpis „na zapas” też jest czerwony).
4. Pole w kodzie bez wpisu w kontrakcie = czerwono (dlatego nowy identyfikator wymaga zmiany kontraktu).
Uruchomienie: python -m pytest tests/contract -q  (opcjonalnie jsonschema do walidacji schematu).
"""
import importlib.util
import json
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts" / "example-fields.json"
SCHEMA = ROOT / "contracts" / "example-fields.schema.json"
PRODUCER = ROOT / "contracts" / "example" / "producer.h"
CONSUMER = ROOT / "contracts" / "example" / "consumer.py"


@pytest.fixture(scope="module")
def contract():
    data = json.loads(CONTRACT.read_text(encoding="utf-8"))
    try:
        import jsonschema  # opcjonalne — kontener testowy ma przypiętą wersję
    except ImportError:
        pass
    else:
        jsonschema.validate(data, json.loads(SCHEMA.read_text(encoding="utf-8")))
    return data


@pytest.fixture(scope="module")
def producer_fields():
    """FIELD_<NAZWA>_ID / FIELD_<NAZWA>_SIZE z nagłówka C → {nazwa_malymi: (id, size)}."""
    text = PRODUCER.read_text(encoding="utf-8")
    ids = {m.group(1).lower(): int(m.group(2)) for m in re.finditer(r"#define\s+FIELD_([A-Z0-9_]+)_ID\s+(\d+)", text)}
    sizes = {m.group(1).lower(): int(m.group(2)) for m in re.finditer(r"#define\s+FIELD_([A-Z0-9_]+)_SIZE\s+(\d+)", text)}
    assert set(ids) == set(sizes), "każde pole producenta ma ID i SIZE"
    return {name: (ids[name], sizes[name]) for name in ids}


@pytest.fixture(scope="module")
def consumer_decoders():
    spec = importlib.util.spec_from_file_location("example_consumer", CONSUMER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DECODERS


def _deviations(contract, side):
    return {d["id"]: d for d in contract["deviations"] if d["side"] == side}


def test_producer_matches_contract(contract, producer_fields):
    by_name = {f["name"]: f for f in contract["fields"]}
    assert set(producer_fields) == set(by_name), "zbiór pól producenta = zbiór pól kontraktu (nowe pole → najpierw kontrakt)"
    for name, (fid, size) in producer_fields.items():
        assert fid == by_name[name]["id"], f"{name}: id producenta {fid} ≠ kontrakt {by_name[name]['id']}"
        assert size == by_name[name]["size"], f"{name}: rozmiar producenta {size} ≠ kontrakt {by_name[name]['size']}"


def test_consumer_matches_contract_or_has_deviation(contract, consumer_decoders):
    by_id = {f["id"]: f for f in contract["fields"]}
    deviations = _deviations(contract, "consumer")
    assert set(consumer_decoders) == set(by_id), "zbiór pól konsumenta = zbiór pól kontraktu"
    for fid, (attribute, scale) in consumer_decoders.items():
        expected = by_id[fid]
        assert attribute == expected["consumer_attribute"], f"{fid}: atrybut {attribute} ≠ {expected['consumer_attribute']}"
        if scale == expected["scale"]:
            assert fid not in deviations, f"{fid}: odstępstwo zarejestrowane, a rozjazdu już nie ma — usuń wpis i zamknij {deviations.get(fid, {}).get('ticket')}"
        else:
            assert fid in deviations, f"{fid}: skala konsumenta {scale} ≠ kontrakt {expected['scale']} i brak wpisu w deviations z ticketem"


def test_deviations_reference_existing_fields_and_tickets(contract):
    ids = {f["id"] for f in contract["fields"]}
    for d in contract["deviations"]:
        assert d["id"] in ids, f"odstępstwo dla nieistniejącego pola {d['id']}"
        assert re.match(r"^([A-Z][A-Z0-9]+|\{\{KLUCZ\}\})-\d+$", d["ticket"]), f"ticket {d['ticket']} poza formatem KLUCZ-NNN"
