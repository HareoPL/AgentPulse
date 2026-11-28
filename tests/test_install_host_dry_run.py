"""Tryby `--dry-run` i `--install` `docker/install-host.sh` (AGP-098: podział `tests/test_install_host.py`).

Atrapy, pomocniki i stałe zostają w `tests/test_install_host.py`.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.test_install_host import (
    _assert_lines_in_order,
    _gpg_colons,
    APPLIANCE_DOCKERFILE,
    DOCKER_FPR_BAD,
    DOCKER_FPR_GOOD,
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
def test_b_dry_run_full_order_and_no_docker_called(tmp_path: Path) -> None:
    bundle, routes = prepare_synthetic_bundle(tmp_path)
    env_pins = parse_kv_file(HOST_ENV_FILE)
    df_pins = parse_dockerfile_args(APPLIANCE_DOCKERFILE)
    res, calls, docker_log, _ = run_host_script(
        tmp_path,
        ["--dry-run", "--with", "planner", "--with", "lab", "--yes"],
        HostSpec(packages={}, groups="jan sudo", curl_routes=routes),
        script_path=bundle / "install-host.sh",
        extra_env={
            "INSTALL_HOST_APT_SOURCES_DIR": "/etc/apt/sources.list.d",
            "INSTALL_HOST_APT_KEYRINGS_DIR": "/etc/apt/keyrings",
        },
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert not calls.exists()
    assert not docker_log.exists(), "atrapa docker nie powinna być wołana dla systemu bez Dockera"

    dry_lines = [line for line in res.stdout.splitlines() if line.startswith("DRY-RUN:")]
    _assert_lines_in_order(dry_lines, [
        r"apt-get update$",
        r"apt-get install -y .*git",
        rf"npm install -g --offline \./claude-code-{re.escape(df_pins['CLAUDE_CODE_VERSION'])}\.tgz \./claude-code-linux-x64-{re.escape(df_pins['CLAUDE_CODE_LINUX_X64_VERSION'])}\.tgz",
        r"install -o root -g root -m 0755 .+/antigravity /usr/local/bin/agy$",
        r"install -m 0644 .+/docker\.asc /etc/apt/keyrings/docker\.asc$",
        r"install -m 0644 .+/docker\.sources /etc/apt/sources\.list\.d/docker\.sources$",
        r"apt-get update$",
        rf"apt-get install -y --no-install-recommends docker-ce={re.escape(env_pins['DOCKER_CE_VERSION'])} docker-ce-cli=.+containerd\.io=.+docker-buildx-plugin=.+docker-compose-plugin=",
        r"apt-mark hold docker-ce docker-ce-cli containerd\.io docker-buildx-plugin docker-compose-plugin$",
        r"systemctl enable --now docker$",
        r"usermod -aG docker jan$",
        r"apt-get install -y \./sysbox-ce_0\.7\.2\.linux_amd64\.deb$",
        r"apt-mark hold sysbox-ce$",
    ])


@needs_bash_dpkg
def test_b_idempotency_dry_run_and_install_all_ok(tmp_path: Path) -> None:
    bundle, routes = prepare_synthetic_bundle(tmp_path)
    env_pins = parse_kv_file(HOST_ENV_FILE)
    df_pins = parse_dockerfile_args(APPLIANCE_DOCKERFILE)
    ok_spec = HostSpec(
        packages=full_pinned_packages(env_pins),
        claude_ver=f"{df_pins['CLAUDE_CODE_VERSION']} (Claude Code)",
        agy_ver=df_pins["AGY_VERSION"],
        curl_routes=routes,
    )
    for extra in (["--dry-run"], []):
        res, calls, _, _ = run_host_script(
            tmp_path, [*extra, "--with", "planner", "--with", "lab"], ok_spec, script_path=bundle / "install-host.sh"
        )
        assert res.returncode == 0, res.stdout + res.stderr
        assert not any(line.startswith("DRY-RUN:") for line in res.stdout.splitlines())
        assert not calls.exists()


@needs_bash_dpkg
def test_b_dry_run_rejects_bad_gpg_agy_claude_sysbox(tmp_path: Path) -> None:
    bundle, routes = prepare_synthetic_bundle(tmp_path)
    bad_file = tmp_path / "tampered.bin"
    bad_file.write_bytes(b"tampered-payload")

    res_gpg, calls_gpg, _, _ = run_host_script(
        tmp_path, ["--dry-run", "--yes"],
        HostSpec(packages={}, gpg_out=_gpg_colons(DOCKER_FPR_BAD, sub_fpr=DOCKER_FPR_GOOD), curl_routes=routes),
        script_path=bundle / "install-host.sh",
    )
    assert res_gpg.returncode == 2
    assert "/etc/apt/keyrings" not in res_gpg.stdout and not calls_gpg.exists()

    res_agy, calls_agy, _, _ = run_host_script(
        tmp_path, ["--dry-run", "--with", "planner"],
        HostSpec(packages={}, curl_routes=dict(routes, **{"antigravity-public": bad_file})),
        script_path=bundle / "install-host.sh",
    )
    assert res_agy.returncode == 2
    assert "/usr/local/bin/agy" not in res_agy.stdout and not calls_agy.exists()

    res_cl, calls_cl, _, _ = run_host_script(
        tmp_path, ["--dry-run", "--with", "planner"],
        HostSpec(packages={}, curl_routes=dict(routes, **{"claude-code-": bad_file})),
        script_path=bundle / "install-host.sh",
    )
    assert res_cl.returncode == 2
    assert "npm install" not in res_cl.stdout and not calls_cl.exists()

    res_sb, calls_sb, _, _ = run_host_script(
        tmp_path, ["--dry-run", "--with", "lab"],
        HostSpec(packages={}, curl_routes=dict(routes, **{"_amd64.deb": bad_file})),
        script_path=bundle / "install-host.sh",
    )
    assert res_sb.returncode == 2
    assert "sysbox-ce_" not in res_sb.stdout and not calls_sb.exists()


@needs_bash_dpkg
def test_b_dry_run_skips_newer_docker_ce_and_guards_conflicts(tmp_path: Path) -> None:
    bundle, routes = prepare_synthetic_bundle(tmp_path)
    env_pins = parse_kv_file(HOST_ENV_FILE)
    newer_pkgs = {
        "git": env_pins["GIT_MIN_VERSION"], "curl": env_pins["CURL_MIN_VERSION"],
        "ca-certificates": env_pins["CA_CERTIFICATES_MIN_VERSION"], "gnupg": env_pins["GNUPG_MIN_VERSION"],
        "docker-ce": "5:29.11.0-1~ubuntu.24.04~noble",
    }
    res_new, calls_new, _, _ = run_host_script(
        tmp_path, ["--dry-run"], HostSpec(packages=newer_pkgs, curl_routes=routes),
        script_path=bundle / "install-host.sh",
    )
    assert res_new.returncode == 0, res_new.stdout + res_new.stderr
    install_lines = [l for l in res_new.stdout.splitlines() if "--no-install-recommends" in l]
    assert len(install_lines) == 1
    assert "docker-ce=" not in install_lines[0] and "docker-ce-cli=" in install_lines[0]
    assert not calls_new.exists()

    res_col, calls_col, _, _ = run_host_script(
        tmp_path, ["--dry-run"], HostSpec(packages={"docker.io": "29.1.3-0ubuntu3~24.04.2"}, curl_routes=routes),
        script_path=bundle / "install-host.sh",
    )
    assert res_col.returncode == 1 and not calls_col.exists()


@needs_bash_dpkg
def test_b_dry_run_docker_sources_conflicts(tmp_path: Path) -> None:
    bundle, routes = prepare_synthetic_bundle(tmp_path)
    src_dir = tmp_path / "run_env" / "sources.list.d"
    key_dir = tmp_path / "run_env" / "keyrings"
    src_dir.mkdir(parents=True, exist_ok=True)
    key_dir.mkdir(parents=True, exist_ok=True)

    # 1. docker.list z tym samym Signed-By => komunikat o podwójnym źródle, kod 1
    (src_dir / "docker.list").write_text(
        f"deb [signed-by={key_dir / 'docker.asc'}] https://download.docker.com/linux/ubuntu noble stable\n",
        encoding="utf-8",
    )
    res_dup, calls_dup, _, _ = run_host_script(
        tmp_path, ["--dry-run"], HostSpec(packages={}, curl_routes=routes), script_path=bundle / "install-host.sh"
    )
    assert res_dup.returncode == 1
    assert "podwójne źródło" in res_dup.stderr
    assert not calls_dup.exists()

    # 2. docker.list z innym Signed-By => kod 1
    (src_dir / "docker.list").write_text(
        "deb [signed-by=/usr/share/keyrings/other.gpg] https://download.docker.com/linux/ubuntu noble stable\n",
        encoding="utf-8",
    )
    res_l2, calls_l2, _, _ = run_host_script(
        tmp_path, ["--dry-run"], HostSpec(packages={}, curl_routes=routes), script_path=bundle / "install-host.sh"
    )
    assert res_l2.returncode == 1
    assert "innym Signed-By" in res_l2.stderr
    assert not calls_l2.exists()
    (src_dir / "docker.list").unlink()

    # 3. docker.sources z innym Signed-By => kod 1
    (src_dir / "docker.sources").write_text("Types: deb\nSigned-By: /etc/apt/keyrings/other.gpg\n", encoding="utf-8")
    res_other, calls_other, _, _ = run_host_script(
        tmp_path, ["--dry-run"], HostSpec(packages={}, curl_routes=routes), script_path=bundle / "install-host.sh"
    )
    assert res_other.returncode == 1
    assert "innym Signed-By" in res_other.stderr
    assert not calls_other.exists()


@needs_bash_dpkg
def test_b_dry_run_lab_containers_and_arm64(tmp_path: Path) -> None:
    bundle, routes = prepare_synthetic_bundle(tmp_path)
    pkgs_no_sb = full_pinned_packages(parse_kv_file(HOST_ENV_FILE))
    pkgs_no_sb.pop("sysbox-ce")

    res_run, calls_run, _, _ = run_host_script(
        tmp_path, ["--dry-run", "--with", "lab"],
        HostSpec(packages=pkgs_no_sb, docker_ps="deadbeef1234\n", curl_routes=routes),
        script_path=bundle / "install-host.sh",
    )
    assert res_run.returncode == 1
    assert "działające kontenery" in res_run.stderr
    assert not calls_run.exists()

    res_noacc, calls_noacc, _, _ = run_host_script(
        tmp_path, ["--dry-run", "--with", "lab"],
        HostSpec(packages=pkgs_no_sb, docker_ps_fail=True, curl_routes=routes),
        script_path=bundle / "install-host.sh",
    )
    assert res_noacc.returncode == 0
    assert "DRY-RUN: docker ps -q" in res_noacc.stdout
    assert not calls_noacc.exists()

    res_arm, calls_arm, _, _ = run_host_script(
        tmp_path, ["--dry-run", "--with", "lab"],
        HostSpec(arch="arm64", packages=pkgs_no_sb, curl_routes=routes),
        script_path=bundle / "install-host.sh",
    )
    assert res_arm.returncode == 0
    assert "./sysbox-ce_0.7.2.linux_arm64.deb" in res_arm.stdout
    assert not calls_arm.exists()


@needs_bash_dpkg
def test_b_install_mode_routes_all_mutations_through_sudo(tmp_path: Path) -> None:
    bundle, routes = prepare_synthetic_bundle(tmp_path)
    res, calls, _, _ = run_host_script(
        tmp_path,
        ["--with", "planner", "--with", "lab", "--yes"],
        HostSpec(packages={}, groups="jan sudo", curl_routes=routes),
        script_path=bundle / "install-host.sh",
    )
    # Atrapy nie modyfikują stanu pakietów, więc końcowa ponowna ocena zwraca 1, ale wszystkie kroki poszły przez sudo
    assert res.returncode == 1
    assert calls.exists()
    lines = calls.read_text(encoding="utf-8").splitlines()
    assert all(line.startswith("sudo ") for line in lines), lines
    assert any(line == "sudo -v" for line in lines)
    assert any("env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends" in line for line in lines)
    assert any("usermod -aG docker jan" in line for line in lines)
    assert any(line == "sudo docker ps -q" for line in lines)
    assert "wyloguj się i zaloguj ponownie, potem --check" in res.stdout
    assert "wg listy migracji SB-030 w secound-brain/info/MIGRACJA_LINUX.md" in res.stdout
