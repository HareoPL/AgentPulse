"""Pojedyncze źródło pinów i lista kroków ręcznych `docker/install-host.sh` (AGP-098: podział `tests/test_install_host.py`).

Atrapy, pomocniki i stałe zostają w `tests/test_install_host.py`.
"""
from __future__ import annotations

from pathlib import Path

from tests.test_install_host import (
    APPLIANCE_DOCKERFILE,
    DOCKER_DIR,
    full_pinned_packages,
    HOST_ENV_FILE,
    HostSpec,
    needs_bash_dpkg,
    parse_dockerfile_args,
    parse_kv_file,
    prepare_synthetic_bundle,
    run_host_script,
)


@needs_bash_dpkg
def test_c_single_source_of_pins_from_appliance_dockerfile(tmp_path: Path) -> None:
    env_pins = parse_kv_file(HOST_ENV_FILE)
    forbidden = [k for k in env_pins if k.startswith("CLAUDE_CODE_") or k.startswith("AGY_")]
    assert forbidden == [], f"host-versions.env nie może dublować pinów obrazu: {forbidden}"

    df_pins = parse_dockerfile_args(APPLIANCE_DOCKERFILE)
    bundle, routes = prepare_synthetic_bundle(tmp_path)
    res, calls, _, curl_log = run_host_script(
        tmp_path, ["--dry-run", "--with", "planner"], HostSpec(packages={}, curl_routes=routes),
        script_path=bundle / "install-host.sh",
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert not calls.exists()
    assert df_pins["AGY_URL"] in curl_log.read_text(encoding="utf-8")
    assert f"claude-code-{df_pins['CLAUDE_CODE_VERSION']}.tgz" in res.stdout
    assert f"claude-code-linux-x64-{df_pins['CLAUDE_CODE_LINUX_X64_VERSION']}.tgz" in res.stdout
    assert f"agy-{df_pins['AGY_VERSION']}/antigravity" in res.stdout

    # Oryginalny skrypt w repozytorium odrzuca sztuczny plik niezgodny z prawdziwym integrity z Dockerfile
    fake_payload = tmp_path / "wrong-real.tgz"
    fake_payload.write_bytes(b"not-matching-real-dockerfile-sum")
    real_routes = {"claude-code-": fake_payload, "claude-code-linux-x64-": fake_payload}
    res_real, calls_real, _, real_curl = run_host_script(
        tmp_path, ["--dry-run", "--with", "planner"], HostSpec(packages={}, curl_routes=real_routes),
    )
    assert res_real.returncode == 2
    assert f"claude-code-{df_pins['CLAUDE_CODE_VERSION']}.tgz" in real_curl.read_text(encoding="utf-8")
    assert not calls_real.exists()


@needs_bash_dpkg
def test_d_manual_steps_and_readme_include_migration_checklist_path(tmp_path: Path) -> None:
    """Kroki ręczne install-host.sh i docker/README.md podają pełną ścieżkę listy migracji SB-030 (AGP-164)."""
    env_pins = parse_kv_file(HOST_ENV_FILE)
    spec = HostSpec(packages=full_pinned_packages(env_pins))
    res, calls, _, _ = run_host_script(tmp_path, [], spec)
    assert res.returncode == 0, res.stdout + res.stderr
    assert not calls.exists()
    assert "wg listy migracji SB-030 w secound-brain/info/MIGRACJA_LINUX.md" in res.stdout

    readme_lines = (DOCKER_DIR / "README.md").read_text(encoding="utf-8").splitlines()
    assert "- **Kolejność z listy migracji (`secound-brain/info/MIGRACJA_LINUX.md`, SB-030):**" in readme_lines
