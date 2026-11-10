"""Weryfikacja parzystości kontraktów maszynowych producent ↔ konsument (AGP-068, D-11).

Porównuje skrót SHA-256 pliku właściciela (producenta) z każdą kopią u konsumenta:
- CLEAN: oba pliki istnieją i mają identyczny SHA-256;
- DRIFT: oba pliki istnieją, lecz ich zawartość się różni;
- MISSING: brak pliku producenta, brak pliku konsumenta lub brak katalogu repozytorium.
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class ParityStatus(str, Enum):
    """Stan parzystości kontraktu na styku repozytoriów."""

    CLEAN = "CLEAN"
    DRIFT = "DRIFT"
    MISSING = "MISSING"


def compute_file_sha256(file_path: Path | None) -> str | None:
    """Oblicza sumę kontrolną SHA-256 pliku lub zwraca None, gdy plik nie istnieje lub jest nieczytelny."""
    if file_path is None:
        return None
    try:
        if not file_path.is_file():
            return None
        hasher = hashlib.sha256()
        with file_path.open("rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        return hasher.hexdigest()
    except (OSError, PermissionError) as exc:
        logger.warning("Błąd odczytu pliku kontraktu %s: %s", file_path, exc)
        return None


def evaluate_consumer_parity(
    owner_file: Path | None,
    consumer_file: Path | None,
) -> tuple[ParityStatus, str | None, str | None]:
    """Wyznacza stan parzystości dla pojedynczego konsumenta oraz sumy SHA-256."""
    owner_sha = compute_file_sha256(owner_file)
    consumer_sha = compute_file_sha256(consumer_file)

    if owner_sha is None or consumer_sha is None:
        return ParityStatus.MISSING, owner_sha, consumer_sha
    if owner_sha == consumer_sha:
        return ParityStatus.CLEAN, owner_sha, consumer_sha
    return ParityStatus.DRIFT, owner_sha, consumer_sha


def aggregate_contract_status(consumer_statuses: list[ParityStatus], has_owner: bool) -> ParityStatus:
    """Agreguje stany konsumentów do nadrzędnego statusu kontraktu."""
    if not has_owner:
        return ParityStatus.MISSING
    if not consumer_statuses:
        return ParityStatus.CLEAN
    if any(s == ParityStatus.MISSING for s in consumer_statuses):
        return ParityStatus.MISSING
    if any(s == ParityStatus.DRIFT for s in consumer_statuses):
        return ParityStatus.DRIFT
    return ParityStatus.CLEAN


def check_contract_parity(
    contract: Mapping[str, Any],
    repo_paths: Mapping[str, Path],
) -> dict[str, Any]:
    """Weryfikuje parzystość pojedynczej deklaracji kontraktu z manifestu produktu."""
    name = str(contract.get("name", ""))
    owner_name = str(contract.get("owner", ""))
    owner_rel_path = str(contract.get("path", ""))

    owner_repo_dir = repo_paths.get(owner_name)
    owner_file = (owner_repo_dir / owner_rel_path) if owner_repo_dir is not None else None
    owner_sha_probe = compute_file_sha256(owner_file)
    has_owner_file = owner_sha_probe is not None

    checked_consumers: list[dict[str, Any]] = []
    consumer_statuses: list[ParityStatus] = []

    for raw_consumer in contract.get("consumers", []):
        cons_repo_name = str(raw_consumer.get("repo", ""))
        cons_rel_path = str(raw_consumer.get("path", ""))

        cons_repo_dir = repo_paths.get(cons_repo_name)
        cons_file = (cons_repo_dir / cons_rel_path) if cons_repo_dir is not None else None

        c_status, owner_sha, cons_sha = evaluate_consumer_parity(owner_file, cons_file)
        consumer_statuses.append(c_status)

        checked_consumers.append(
            {
                "repo": cons_repo_name,
                "path": cons_rel_path,
                "status": c_status.value,
                "owner_sha256": owner_sha,
                "consumer_sha256": cons_sha,
            }
        )

    overall_status = aggregate_contract_status(consumer_statuses, has_owner_file)

    return {
        "name": name,
        "owner": owner_name,
        "path": owner_rel_path,
        "status": overall_status.value,
        "consumers": checked_consumers,
    }


def check_product_contracts(
    contracts: list[Mapping[str, Any]],
    repo_paths: Mapping[str, Path],
) -> list[dict[str, Any]]:
    """Weryfikuje parzystość wszystkich kontraktów manifestu produktu."""
    results: list[dict[str, Any]] = []
    for c in contracts:
        results.append(check_contract_parity(c, repo_paths))
    return results
