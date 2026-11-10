"""Testy modułu product_registry (AGP-068, Wyrocznia: a–f)."""
from __future__ import annotations

import json
from pathlib import Path

from src.product_registry import (
    Product,
    extract_gates_conf_key,
    get_product,
    load_all_products,
    parse_product_manifest,
)
from src.workspace_repos import clear_cache

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "products"


def _init_git_repo(path: Path, gates_key: str | None = None) -> None:
    """Tworzy minimalne repozytorium Git dla testów."""
    path.mkdir(parents=True, exist_ok=True)
    git_dir = path / ".git"
    git_dir.mkdir(parents=True, exist_ok=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    if gates_key is not None:
        gates_conf = path / "scripts" / "hooks" / "gates.conf"
        gates_conf.parent.mkdir(parents=True, exist_ok=True)
        gates_conf.write_text(f"SET@@KEY@@{gates_key}\n", encoding="utf-8")


def test_extract_gates_conf_key(tmp_path: Path) -> None:
    repo = tmp_path / "repo_a"
    _init_git_repo(repo, gates_key="MYKEY")
    assert extract_gates_conf_key(repo) == "MYKEY"

    empty_repo = tmp_path / "repo_b"
    _init_git_repo(empty_repo)
    assert extract_gates_conf_key(empty_repo) is None


def test_product_registry_flat_layout(tmp_path: Path) -> None:
    """(a) Układ flat: repozytoria leżą bezpośrednio w workspace."""
    clear_cache()
    ws = tmp_path / "workspace"
    repo_a = ws / "repo_flat_a"
    repo_b = ws / "repo_flat_b"
    _init_git_repo(repo_a, gates_key="RFA")
    _init_git_repo(repo_b, gates_key="RFB")

    # Dodaj plik zadania RFA-001
    task_file = repo_a / "docs" / "tasks" / "RFA-001.md"
    task_file.parent.mkdir(parents=True)
    task_file.write_text("# RFA-001\n", encoding="utf-8")

    manifest_path = FIXTURES_DIR / "flat_product" / "product.json"
    product = parse_product_manifest(manifest_path, "flat_product", ws)

    assert product.valid is True
    assert product.layout == "flat"
    assert product.root is None
    assert len(product.repos) == 2
    assert all(r["present"] is True for r in product.repos)
    assert product.active_sprint() is not None
    assert product.active_sprint()["id"] == "SPRINT-1"
    assert len(product.errors) == 0


def test_product_registry_nested_layout(tmp_path: Path) -> None:
    """(b) Układ nested: repozytoria leżą w <workspace>/<root>/<name>."""
    clear_cache()
    ws = tmp_path / "workspace"
    srv = ws / "stacja" / "stacja_srv"
    ui = ws / "stacja" / "stacja_ui"
    _init_git_repo(srv, gates_key="SSRV")
    _init_git_repo(ui, gates_key="SUI")

    manifest_path = FIXTURES_DIR / "nested_product" / "product.json"
    product = parse_product_manifest(manifest_path, "nested_product", ws)

    assert product.valid is True
    assert product.layout == "nested"
    assert product.root == "stacja"
    assert len(product.repos) == 2
    assert all(r["present"] is True for r in product.repos)


def test_product_registry_unmanaged_repo_in_root_warning(tmp_path: Path) -> None:
    """(c) Repozytorium w katalogu root produktu nieopisane w manifeście → ostrzeżenie."""
    clear_cache()
    ws = tmp_path / "workspace"
    srv = ws / "stacja" / "stacja_srv"
    ui = ws / "stacja" / "stacja_ui"
    orphan = ws / "stacja" / "stacja_extra"
    _init_git_repo(srv, gates_key="SSRV")
    _init_git_repo(ui, gates_key="SUI")
    _init_git_repo(orphan, gates_key="SEXTRA")

    manifest_path = FIXTURES_DIR / "nested_product" / "product.json"
    product = parse_product_manifest(manifest_path, "nested_product", ws)

    assert any("stacja_extra" in w and "nie ma go w manifeście" in w for w in product.warnings)


def test_product_registry_gates_key_mismatch_and_duplicate(tmp_path: Path) -> None:
    """(d) Zdublowany klucz albo klucz różny od gates.conf → ostrzeżenie."""
    clear_cache()
    ws = tmp_path / "workspace"
    r_a = ws / "repo_a"
    r_b = ws / "repo_b"
    _init_git_repo(r_a, gates_key="ACTUAL_A")
    _init_git_repo(r_b, gates_key="ACTUAL_B")

    manifest_data = {
        "schema_version": "1.0.0",
        "product": "test_mismatch",
        "title": "Test Mismatch",
        "layout": "flat",
        "root": None,
        "repos": [
            {"name": "repo_a", "key": "DECLARED_WRONG", "domain": "SRV"},
            {"name": "repo_b", "key": "DECLARED_WRONG", "domain": "UI"},
        ],
        "contracts": [],
        "epics": [],
        "sprints": [],
    }
    manifest_file = tmp_path / "product.json"
    manifest_file.write_text(json.dumps(manifest_data), encoding="utf-8")

    product = parse_product_manifest(manifest_file, "test_mismatch", ws)

    # 1. Zdublowany klucz w manifeście
    assert any("Zdublowany klucz repozytorium 'DECLARED_WRONG'" in w for w in product.warnings)
    # 2. Rozjazd z gates.conf
    assert any("niezgodny z SET@@KEY@@" in w for w in product.warnings)


def test_product_registry_two_active_sprints_error(tmp_path: Path) -> None:
    """(e) Dwa Sprinty active → błąd (valid: false)."""
    clear_cache()
    ws = tmp_path / "workspace"
    manifest_path = FIXTURES_DIR / "two_active_sprints" / "product.json"
    product = parse_product_manifest(manifest_path, "two_active_sprints", ws)

    assert product.valid is False
    assert len(product.errors) >= 1
    assert any("Więcej niż jeden aktywny Sprint" in err for err in product.errors)
    assert product.active_sprint() is None


def test_product_registry_invalid_json_handling(tmp_path: Path) -> None:
    """(f) Niepoprawny JSON → valid: false, bez wyjątku."""
    clear_cache()
    ws = tmp_path / "workspace"
    manifest_path = FIXTURES_DIR / "invalid_json" / "product.json"

    # Wywołanie nie może rzucać wyjątkiem
    product = parse_product_manifest(manifest_path, "invalid_json", ws)

    assert product.valid is False
    assert len(product.errors) >= 1
    assert any("Niepoprawny JSON" in err for err in product.errors)


def test_load_all_products_from_second_brain(tmp_path: Path) -> None:
    """Wczytywanie wszystkich produktów z 01_Projects/*/product.json."""
    clear_cache()
    sb_dir = tmp_path / "secound-brain"
    proj_a = sb_dir / "01_Projects" / "prod_a"
    proj_b = sb_dir / "01_Projects" / "prod_b"
    proj_a.mkdir(parents=True)
    proj_b.mkdir(parents=True)

    (proj_a / "product.json").write_text(
        json.dumps({
            "schema_version": "1.0.0", "product": "prod_a", "title": "A",
            "layout": "flat", "root": None, "repos": [], "contracts": [], "epics": [], "sprints": []
        }),
        encoding="utf-8"
    )
    (proj_b / "product.json").write_text(
        json.dumps({
            "schema_version": "1.0.0", "product": "prod_b", "title": "B",
            "layout": "flat", "root": None, "repos": [], "contracts": [], "epics": [], "sprints": []
        }),
        encoding="utf-8"
    )

    ws = tmp_path / "workspace"
    products = load_all_products(second_brain_dir=sb_dir, workspace=ws)
    assert len(products) == 2
    assert {p.id for p in products} == {"prod_a", "prod_b"}

    p_a = get_product("prod_a", second_brain_dir=sb_dir, workspace=ws)
    assert p_a is not None
    assert p_a.title == "A"

    p_missing = get_product("nonexistent", second_brain_dir=sb_dir, workspace=ws)
    assert p_missing is None
