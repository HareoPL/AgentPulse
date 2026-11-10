"""Rejestr produktów i manifestów Second Brain (AGP-068, D-11).

Wczytuje manifesty `01_Projects/*/product.json` w Second Brain, waliduje je w standardzie
bez zewnętrznych zależności, rozwiązuje repozytoria przez `find_repo` (AGP-066) i generuje
ostrzeżenia o spójności układu repozytoriów, kluczy bramek i Sprintów.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.herdr_ops import get_workspace_root
from src.second_brain_sync import resolve_second_brain_dir
from src.workspace_repos import find_repo, workspace_warnings

logger = logging.getLogger(__name__)

_GATES_KEY_RE = re.compile(r"^SET@@KEY@@(.*)$", re.MULTILINE)
_TICKET_PREFIX_RE = re.compile(r"^([A-Z][A-Z0-9]+)-[0-9]+$")


@dataclass
class Product:
    """Reprezentacja produktu wywiedziona z manifestu `product.json`."""

    id: str
    title: str
    layout: str
    root: str | None
    valid: bool
    repos: list[dict[str, Any]] = field(default_factory=list)
    contracts: list[dict[str, Any]] = field(default_factory=list)
    epics: list[dict[str, Any]] = field(default_factory=list)
    sprints: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    manifest_path: Path | None = None

    def active_sprint(self) -> dict[str, Any] | None:
        """Zwraca jedyny aktywny Sprint lub None, gdy brak lub jest ich więcej."""
        active = [s for s in self.sprints if s.get("state") == "active"]
        return active[0] if len(active) == 1 else None


def extract_gates_conf_key(repo_path: Path) -> str | None:
    """Odczytuje wartość `SET@@KEY@@` z `scripts/hooks/gates.conf` repozytorium."""
    gates_file = repo_path / "scripts" / "hooks" / "gates.conf"
    if not gates_file.is_file():
        return None
    try:
        content = gates_file.read_text(encoding="utf-8")
        match = _GATES_KEY_RE.search(content)
        return match.group(1).strip() if match else None
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Nie odczytano gates.conf z %s: %s", gates_file, exc)
        return None


def _check_task_exists_in_repo(repo_path: Path, ticket: str) -> bool:
    """Sprawdza, czy ticket istnieje w repozytorium (plik płotu zadania lub backlog)."""
    task_file = repo_path / "docs" / "tasks" / f"{ticket}.md"
    if task_file.is_file():
        return True
    backlog_file = repo_path / "docs" / "plans" / "backlog.md"
    if backlog_file.is_file():
        try:
            return ticket in backlog_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            pass
    return False


def _validate_manifest_structure(data: Any) -> list[str]:
    """Podstawowa walidacja struktury manifestu w stdlib."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["Manifest musi być obiektem JSON."]
    required_fields = [
        "schema_version",
        "product",
        "title",
        "layout",
        "root",
        "repos",
        "contracts",
        "epics",
        "sprints",
    ]
    for rf in required_fields:
        if rf not in data:
            errors.append(f"Brak wymaganego pola w manifeście: '{rf}'.")
    if "layout" in data and data["layout"] not in ("flat", "nested"):
        errors.append(f"Nieznany layout w manifeście: '{data['layout']}' (oczekiwano 'flat' lub 'nested').")
    return errors


def parse_product_manifest(
    manifest_path: Path,
    product_id: str,
    workspace: Path,
) -> Product:
    """Wczytuje i waliduje pojedynczy manifest `product.json`."""
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except Exception as exc:
        msg = f"Niepoprawny JSON w manifeście {manifest_path}: {exc}"
        logger.warning(msg)
        return Product(
            id=product_id,
            title=product_id,
            layout="flat",
            root=None,
            valid=False,
            warnings=[msg],
            errors=[msg],
            manifest_path=manifest_path,
        )

    errors = _validate_manifest_structure(data)
    if errors:
        return Product(
            id=product_id,
            title=str(data.get("title", product_id)),
            layout=str(data.get("layout", "flat")),
            root=data.get("root"),
            valid=False,
            warnings=list(errors),
            errors=errors,
            manifest_path=manifest_path,
        )

    layout = str(data.get("layout", "flat"))
    root_val = data.get("root")
    title = str(data.get("title", product_id))
    manifest_repos: list[dict[str, Any]] = list(data.get("repos", []))
    contracts: list[dict[str, Any]] = list(data.get("contracts", []))
    epics: list[dict[str, Any]] = list(data.get("epics", []))
    sprints: list[dict[str, Any]] = list(data.get("sprints", []))

    warnings: list[str] = []
    active_sprints = [s for s in sprints if s.get("state") == "active"]
    if len(active_sprints) > 1:
        s_ids = ", ".join(s.get("id", "") for s in active_sprints)
        errors.append(f"Więcej niż jeden aktywny Sprint w manifeście: {s_ids}.")

    resolved_repos: list[dict[str, Any]] = []
    present_repo_paths: list[Path] = []
    repo_keys_seen: dict[str, list[str]] = {}
    repos_by_name: dict[str, Path] = {}
    repos_by_key: dict[str, tuple[str, Path]] = {}

    for r_entry in manifest_repos:
        name = str(r_entry.get("name", ""))
        key = str(r_entry.get("key", ""))
        domain = str(r_entry.get("domain", ""))
        repo_keys_seen.setdefault(key, []).append(name)

        expected_path = (
            (workspace / root_val / name).resolve()
            if (layout == "nested" and root_val)
            else (workspace / name).resolve()
        )
        actual_path = find_repo(name, workspace)
        present = actual_path is not None

        if actual_path is None:
            warnings.append(
                f"Repozytorium '{name}' z manifestu jest niemonitorowane lub nie istnieje w przestrzeni roboczej."
            )
        else:
            present_repo_paths.append(actual_path)
            repos_by_name[name] = actual_path
            repos_by_key[key] = (name, actual_path)
            if actual_path.resolve() != expected_path:
                warnings.append(
                    f"Repozytorium '{name}' leży w innej lokalizacji ({actual_path}) niż oczekiwana ({expected_path})."
                )
            gates_key = extract_gates_conf_key(actual_path)
            if gates_key is not None and gates_key != key:
                warnings.append(
                    f"Klucz repozytorium '{name}' w manifeście ({key}) niezgodny z SET@@KEY@@ w scripts/hooks/gates.conf ({gates_key})."
                )

        resolved_repos.append(
            {
                "name": name,
                "key": key,
                "domain": domain,
                "present": present,
                "path": actual_path,
            }
        )

    for k, r_names in sorted(repo_keys_seen.items()):
        if len(r_names) > 1:
            warnings.append(f"Zdublowany klucz repozytorium '{k}' w manifeście produktu: {', '.join(r_names)}.")

    if layout == "nested" and root_val:
        root_dir = (workspace / root_val).resolve()
        if root_dir.is_dir():
            declared_names = {r["name"] for r in manifest_repos}
            try:
                for child in sorted(root_dir.iterdir()):
                    if child.is_dir() and not child.name.startswith(".") and (child / ".git").exists():
                        if child.name not in declared_names:
                            warnings.append(
                                f"Repozytorium '{child.name}' leży w katalogu produktu, ale nie ma go w manifeście."
                            )
            except OSError as exc:
                logger.warning("Błąd odczytu podkatalogów %s: %s", root_dir, exc)

    ticket_sprints: dict[str, list[str]] = {}
    for s in sprints:
        s_id = str(s.get("id", ""))
        for it in s.get("items", []):
            ticket = str(it.get("ticket", ""))
            if ticket:
                ticket_sprints.setdefault(ticket, []).append(s_id)

    for ticket, s_ids in sorted(ticket_sprints.items()):
        if len(s_ids) > 1:
            warnings.append(f"Ticket '{ticket}' występuje w więcej niż jednym Sprincie: {', '.join(s_ids)}.")

    known_keys = set(repo_keys_seen.keys())
    for s in sprints:
        s_id = str(s.get("id", ""))
        for it in s.get("items", []):
            ticket = str(it.get("ticket", ""))
            m = _TICKET_PREFIX_RE.match(ticket)
            prefix = m.group(1) if m else ""
            if prefix not in known_keys:
                warnings.append(f"Ticket '{ticket}' ze Sprintu '{s_id}' nieznany w repozytoriach produktu.")
            elif prefix in repos_by_key:
                _, r_path = repos_by_key[prefix]
                if not _check_task_exists_in_repo(r_path, ticket):
                    warnings.append(f"Ticket '{ticket}' ze Sprintu '{s_id}' nieznany w repozytoriach produktu.")

    if present_repo_paths:
        warnings.extend(workspace_warnings(present_repo_paths))

    is_valid = len(errors) == 0
    all_warnings = errors + warnings if errors else warnings

    return Product(
        id=product_id,
        title=title,
        layout=layout,
        root=root_val,
        valid=is_valid,
        repos=resolved_repos,
        contracts=contracts,
        epics=epics,
        sprints=sprints,
        warnings=all_warnings,
        errors=errors,
        manifest_path=manifest_path,
    )


def _resolve_sb_dir(second_brain_dir: Path | str | None, ws: Path) -> Path | None:
    if second_brain_dir is not None:
        return resolve_second_brain_dir(second_brain_dir)
    if (ws / "secound-brain").is_dir():
        return (ws / "secound-brain").resolve()
    env_sb = os.environ.get("SECOND_BRAIN_DIR")
    if env_sb and env_sb != "/workspace/secound-brain":
        return resolve_second_brain_dir()
    if ws == Path("/workspace").resolve():
        return resolve_second_brain_dir()
    return None


def load_all_products(
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
) -> list[Product]:
    """Wczytuje wszystkie produkty z katalogu `01_Projects/*/product.json` w Second Brain."""
    ws = Path(workspace).resolve() if workspace else get_workspace_root()
    sb_dir = _resolve_sb_dir(second_brain_dir, ws)
    if sb_dir is None:
        return []

    projects_dir = sb_dir / "01_Projects"
    if not projects_dir.is_dir():
        return []

    products: list[Product] = []
    try:
        entries = sorted(projects_dir.iterdir())
    except OSError as exc:
        logger.warning("Nie udało się odczytać katalogu 01_Projects: %s", exc)
        return []

    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        manifest_file = entry / "product.json"
        if manifest_file.is_file():
            products.append(parse_product_manifest(manifest_file, entry.name, ws))

    return products


def get_product(
    product_id: str,
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
) -> Product | None:
    """Zwraca produkt o podanym identyfikatorze lub None, gdy manifest nie istnieje."""
    ws = Path(workspace).resolve() if workspace else get_workspace_root()
    sb_dir = _resolve_sb_dir(second_brain_dir, ws)
    if sb_dir is None:
        return None

    manifest_file = sb_dir / "01_Projects" / product_id / "product.json"
    if not manifest_file.is_file():
        return None
    return parse_product_manifest(manifest_file, product_id, ws)


def product_for_label(
    label: str | None,
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
) -> Product | None:
    """Zwraca Product o identyfikatorze `label` albo None."""
    if not label or "/" in label or "\\" in label or label.startswith("."):
        return None
    return get_product(label, second_brain_dir=second_brain_dir, workspace=workspace)


def product_for_repo(
    repo: Path | str,
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
) -> Product | None:
    """Zwraca Product, do którego należy repozytorium, albo None."""
    from src.git_ops import resolve_base_repo

    base = resolve_base_repo(repo)
    base_res = base.resolve()
    base_name = base.name
    for prod in load_all_products(second_brain_dir=second_brain_dir, workspace=workspace):
        for r in prod.repos:
            p = r.get("path")
            if p and Path(p).resolve() == base_res:
                return prod
            if r.get("name") == base_name:
                return prod
    return None
