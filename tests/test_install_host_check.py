"""Tryby `--check` i stany pakietów `docker/install-host.sh` (AGP-098: podział `tests/test_install_host.py`).

Atrapy, pomocniki i stałe zostają w `tests/test_install_host.py`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_install_host import (
    _row_status,
    APPLIANCE_DOCKERFILE,
    full_pinned_packages,
    HOST_ENV_FILE,
    HostSpec,
    needs_bash_dpkg,
    parse_dockerfile_args,
    parse_kv_file,
    run_host_script,
)


@needs_bash_dpkg
def test_a_check_all_ok_and_version_statuses(tmp_path: Path) -> None:
    env_pins = parse_kv_file(HOST_ENV_FILE)
    df_pins = parse_dockerfile_args(APPLIANCE_DOCKERFILE)
    pkgs = full_pinned_packages(env_pins)
    pkgs["git"] = "1:2.43.0-1ubuntu7.9"  # wyższy niż minimalny => OK
    spec = HostSpec(
        packages=pkgs,
        claude_ver=f"{df_pins['CLAUDE_CODE_VERSION']} (Claude Code)",
        agy_ver=df_pins["AGY_VERSION"],
    )
    res, calls, _, _ = run_host_script(tmp_path, ["--check", "--with", "planner", "--with", "lab"], spec)
    assert res.returncode == 0, res.stdout + res.stderr
    assert not calls.exists()
    for comp in ("git", "docker-ce", "claude", "agy", "sysbox-ce", "docker-conflicts", "grupa-docker", "docker-tryb"):
        assert _row_status(res.stdout, comp) == "OK"


@needs_bash_dpkg
@pytest.mark.parametrize(
    "mutator, component, expected_status, expected_rc",
    [
        (lambda p: p.pop("docker-ce"), "docker-ce", "BRAK", 1),
        (lambda p: p.__setitem__("docker-ce", "5:29.9.0-1~ubuntu.24.04~noble"), "docker-ce", "STARSZA", 1),
        (lambda p: p.__setitem__("docker-ce", "5:29.11.0-1~ubuntu.24.04~noble"), "docker-ce", "NOWSZA", 0),
        (lambda p: p.__setitem__("docker.io", "29.1.3-0ubuntu3~24.04.2"), "docker-conflicts", "KOLIZJA", 1),
        (lambda p: p.__setitem__("docker-desktop", "4.30.0"), "docker-conflicts", "KOLIZJA", 1),
    ],
)
def test_a_check_package_status_transitions(
    tmp_path: Path, mutator, component: str, expected_status: str, expected_rc: int
) -> None:
    env_pins = parse_kv_file(HOST_ENV_FILE)
    df_pins = parse_dockerfile_args(APPLIANCE_DOCKERFILE)
    pkgs = full_pinned_packages(env_pins)
    mutator(pkgs)
    spec = HostSpec(
        packages=pkgs,
        claude_ver=f"{df_pins['CLAUDE_CODE_VERSION']} (Claude Code)",
        agy_ver=df_pins["AGY_VERSION"],
    )
    res, calls, _, _ = run_host_script(tmp_path, ["--check", "--with", "planner", "--with", "lab"], spec)
    assert res.returncode == expected_rc, res.stdout + res.stderr
    assert _row_status(res.stdout, component) == expected_status
    assert not calls.exists()


@needs_bash_dpkg
def test_a_check_group_rootless_and_unverified_daemon(tmp_path: Path) -> None:
    base_pkgs = full_pinned_packages(parse_kv_file(HOST_ENV_FILE))

    res_grp, calls_grp, _, _ = run_host_script(tmp_path, ["--check"], HostSpec(packages=base_pkgs, groups="jan sudo"))
    assert res_grp.returncode == 1
    assert _row_status(res_grp.stdout, "grupa-docker") == "GRUPA"
    assert _row_status(res_grp.stdout, "docker-tryb") == "NIESPRAWDZONO"
    assert not calls_grp.exists()

    res_rl, calls_rl, _, _ = run_host_script(
        tmp_path, ["--check"], HostSpec(packages=base_pkgs, docker_info="[name=rootless name=seccomp]")
    )
    assert res_rl.returncode == 1
    assert _row_status(res_rl.stdout, "docker-tryb") == "ROOTLESS"
    assert not calls_rl.exists()

    res_off, calls_off, _, _ = run_host_script(
        tmp_path, ["--check"], HostSpec(packages=base_pkgs, docker_info_fail=True)
    )
    assert res_off.returncode == 0
    assert _row_status(res_off.stdout, "docker-tryb") == "NIESPRAWDZONO"
    assert not calls_off.exists()


@needs_bash_dpkg
def test_a_held_docker_and_sysbox_packages_are_ok_and_idempotent(tmp_path: Path) -> None:
    """Po apt-mark hold dpkg zwraca 'hold ok installed' — --check=OK (kod 0), instalacja idempotentna (pomiar e)."""
    env_pins = parse_kv_file(HOST_ENV_FILE)
    df_pins = parse_dockerfile_args(APPLIANCE_DOCKERFILE)
    pkgs = full_pinned_packages(env_pins)
    held = ("docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin", "docker-compose-plugin", "sysbox-ce")
    spec = HostSpec(
        packages=pkgs,
        pkg_statuses={name: "hold ok installed" for name in held},
        claude_ver=f"{df_pins['CLAUDE_CODE_VERSION']} (Claude Code)",
        agy_ver=df_pins["AGY_VERSION"],
    )
    res_chk, calls_chk, _, _ = run_host_script(tmp_path, ["--check", "--with", "planner", "--with", "lab"], spec)
    assert res_chk.returncode == 0, res_chk.stdout + res_chk.stderr
    assert not calls_chk.exists()
    for name in held:
        assert _row_status(res_chk.stdout, name) == "OK"

    for extra in (["--dry-run"], []):
        res_inst, calls_inst, _, _ = run_host_script(tmp_path, [*extra, "--with", "planner", "--with", "lab"], spec)
        assert res_inst.returncode == 0, res_inst.stdout + res_inst.stderr
        assert not any(line.startswith("DRY-RUN:") for line in res_inst.stdout.splitlines())
        assert not calls_inst.exists()


@needs_bash_dpkg
def test_a_deinstalled_config_files_package_is_brak(tmp_path: Path) -> None:
    """Stan 'deinstall ok config-files' (pakiet usunięty bez purge) jest traktowany jako brak pakietu."""
    env_pins = parse_kv_file(HOST_ENV_FILE)
    df_pins = parse_dockerfile_args(APPLIANCE_DOCKERFILE)
    pkgs = full_pinned_packages(env_pins)
    pkgs["docker.io"] = "29.1.3-0ubuntu3~24.04.2"
    spec = HostSpec(
        packages=pkgs,
        pkg_statuses={"docker-ce": "deinstall ok config-files", "docker.io": "deinstall ok config-files"},
        claude_ver=f"{df_pins['CLAUDE_CODE_VERSION']} (Claude Code)",
        agy_ver=df_pins["AGY_VERSION"],
    )
    res, calls, _, _ = run_host_script(tmp_path, ["--check", "--with", "planner", "--with", "lab"], spec)
    assert res.returncode == 1, res.stdout + res.stderr
    assert _row_status(res.stdout, "docker-ce") == "BRAK"
    assert _row_status(res.stdout, "docker-conflicts") == "OK"
    assert not calls.exists()
