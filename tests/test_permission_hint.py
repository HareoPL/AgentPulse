"""Testy niezmiennika podpowiedzi naprawy praw w kontenerze (AGP-130).

Wyrocznia: pomiar Planisty na żywym kontenerze z `cap_drop: ALL` (AGP-107) —
`docker exec -u 0` ma `CapEff: 0` i kończy `chown` błędem „Operation not permitted”,
a `docker exec --privileged -u 0` działa. Żaden plik `src/**/*.py` ani kontrakt
`contracts/pulse-api.json` nie może podawać starego polecenia bez `--privileged`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
LEGACY_HINT = "docker exec -u 0 agentpulse-appliance"
PRIVILEGED_HINT = "docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent"
UNPRIVILEGED_EXEC_RE = re.compile(
    r"docker\s+exec\s+(?![^\"'\n]*--privileged)[^\"'\n]*agentpulse-appliance",
)
EXPECTED_HINT_FILES: tuple[str, ...] = (
    "src/adapters/git/worktrees.py",
    "src/adapters/git/worktree_registry.py",
    "src/api/server/task_routes.py",
    "src/api/server/launch_routes.py",
    "src/domain/signoff/messages.py",
    "contracts/pulse-api.json",
)


def _target_files() -> list[Path]:
    return [*sorted((ROOT / "src").rglob("*.py")), CONTRACT_PATH]


def test_no_unprivileged_docker_exec_hint_in_src_or_contract() -> None:
    """Brak `docker exec -u 0 agentpulse-appliance` bez `--privileged` w `src/**/*.py` i `contracts/pulse-api.json`."""
    files = _target_files()
    assert files, "Oczekiwano co najmniej jednego pliku źródłowego i kontraktu"
    offenders: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        if LEGACY_HINT in text or UNPRIVILEGED_EXEC_RE.search(text):
            offenders.append(path.relative_to(ROOT).as_posix())
    assert offenders == [], f"Znaleziono nieuprzywilejowaną podpowiedź docker exec w: {offenders}"


@pytest.mark.parametrize("rel_path", EXPECTED_HINT_FILES)
def test_privileged_permission_hint_present_in_expected_files(rel_path: str) -> None:
    """Podpowiedź `docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent` występuje we wszystkich miejscach."""
    text = (ROOT / rel_path).read_text(encoding="utf-8")
    assert PRIVILEGED_HINT in text, f"Brak podpowiedzi '{PRIVILEGED_HINT}' w {rel_path}"


def test_contract_signoff_403_uses_privileged_hint() -> None:
    """Opis i przykład błędu 403 odbioru w `contracts/pulse-api.json` używają `--privileged`."""
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    signoff = next(
        ep for ep in contract["additional_endpoints"]
        if ep["path"] == "/api/tasks/{repo_id}/{ticket}/signoff" and ep["method"] == "POST"
    )
    err_403 = signoff["response"]["error_responses"]["403"]
    assert PRIVILEGED_HINT in err_403["description"]
    assert PRIVILEGED_HINT in err_403["example"]["message"]
    assert LEGACY_HINT not in err_403["description"]
    assert LEGACY_HINT not in err_403["example"]["message"]
