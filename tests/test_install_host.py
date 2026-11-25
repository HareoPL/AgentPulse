"""Testy skryptu przygotowania hosta Linux `docker/install-host.sh` (AGP-154).

Uruchamiają prawdziwy `bash` na `docker/install-host.sh` z katalogiem atrap na początku `PATH`
i `stdin=subprocess.DEVNULL` — bez Dockera, bez `sudo`, bez sieci. Atrapy zmieniające system
(`sudo`, `apt-get`, `apt-mark`, `systemctl`, `usermod`, `npm`, `install`) wyłącznie dopisują
wywołanie do `$INSTALL_HOST_CALLS` i nigdy nie wykonują przekazanych argumentów.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKER_DIR = REPO_ROOT / "docker"
INSTALL_SCRIPT = DOCKER_DIR / "install-host.sh"
INSTALL_LIB = DOCKER_DIR / "install-host-lib.sh"
HOST_ENV_FILE = DOCKER_DIR / "host-versions.env"
APPLIANCE_DOCKERFILE = DOCKER_DIR / "appliance.Dockerfile"

REAL_DPKG = shutil.which("dpkg") or "/usr/bin/dpkg"
HAS_BASH_AND_DPKG = shutil.which("bash") is not None and Path(REAL_DPKG).exists()
needs_bash_dpkg = pytest.mark.skipif(not HAS_BASH_AND_DPKG, reason="wymagane bash i dpkg (AGP-154)")

DOCKER_FPR_GOOD = "9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
DOCKER_FPR_BAD = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
SUB_FPR_SAMPLE = "D3306A011234567890ABCDEF1234567890ABCDEF"
MUTATING_TOOLS = ("sudo", "apt-get", "apt-mark", "systemctl", "usermod", "npm", "install")


def parse_kv_file(path: Path) -> dict[str, str]:
    """Odczytuje pary `KLUCZ=wartość` z pliku `.env` (pomija puste linie i `#`)."""
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        out[key.strip()] = val.strip()
    return out


def parse_dockerfile_args(path: Path) -> dict[str, str]:
    """Niezależny odczyt `ARG KLUCZ=wartość` z `docker/appliance.Dockerfile`."""
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*ARG\s+([A-Z][A-Z0-9_]*)=(.*)$", raw)
        if match:
            out[match.group(1)] = match.group(2).strip().strip("\"'")
    return out


def full_pinned_packages(env_pins: dict[str, str]) -> dict[str, str]:
    """Mapa wszystkich pakietów `dpkg` w dokładnie przypiętych wersjach."""
    return {
        "git": env_pins["GIT_MIN_VERSION"],
        "curl": env_pins["CURL_MIN_VERSION"],
        "ca-certificates": env_pins["CA_CERTIFICATES_MIN_VERSION"],
        "gnupg": env_pins["GNUPG_MIN_VERSION"],
        "docker-ce": env_pins["DOCKER_CE_VERSION"],
        "docker-ce-cli": env_pins["DOCKER_CE_CLI_VERSION"],
        "containerd.io": env_pins["CONTAINERD_VERSION"],
        "docker-buildx-plugin": env_pins["DOCKER_BUILDX_VERSION"],
        "docker-compose-plugin": env_pins["DOCKER_COMPOSE_VERSION"],
        "python3": env_pins["PYTHON3_MIN_VERSION"],
        "python3-pytest": env_pins["PYTHON3_PYTEST_MIN_VERSION"],
        "python3-jsonschema": env_pins["PYTHON3_JSONSCHEMA_MIN_VERSION"],
        "nodejs": env_pins["NODEJS_MIN_VERSION"],
        "npm": env_pins["NPM_MIN_VERSION"],
        "sysbox-ce": env_pins["SYSBOX_DEB_VERSION"],
    }


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _gpg_colons(pub_fpr: str, sub_fpr: str = SUB_FPR_SAMPLE) -> str:
    return (
        f"pub:-:4096:1:7EA0A9C3F273FCD8:1487786778:::u:::scESC::::::23::0:\n"
        f"fpr:::::::::{pub_fpr}:\n"
        f"uid:-::::1487786778::1234::Docker Release (CE deb) <docker@docker.com>::::::::::0:\n"
        f"sub:-:4096:1:F1F692238FBC166B:1487786778::::::e::::::23:\n"
        f"fpr:::::::::{sub_fpr}:\n"
    )


def _make_agy_tarball(dest: Path, content: bytes = b"#!/bin/sh\necho 1.5.9\n") -> None:
    with tarfile.open(dest, "w:gz") as tf:
        info = tarfile.TarInfo("antigravity")
        info.size = len(content)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(content))


def _sha512_integrity(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


@dataclass
class HostSpec:
    os_id: str = "ubuntu"
    version_id: str = "24.04"
    uid: str = "1000"
    gid: str = "1000"
    user: str = "jan"
    groups: str = "jan sudo docker"
    arch: str = "amd64"
    packages: dict[str, str] = field(default_factory=dict)
    pkg_statuses: dict[str, str] = field(default_factory=dict)
    claude_ver: str | None = None
    agy_ver: str | None = None
    docker_info: str = "[name=apparmor name=seccomp,profile=builtin name=cgroupns]"
    docker_info_fail: bool = False
    docker_ps: str = ""
    docker_ps_fail: bool = False
    gpg_out: str = field(default_factory=lambda: _gpg_colons(DOCKER_FPR_GOOD))
    curl_routes: dict[str, Path] = field(default_factory=dict)


def _install_system_query_stubs(bin_dir: Path) -> None:
    _write_exec(
        bin_dir / "id",
        '#!/usr/bin/env bash\n'
        'case "$1" in -u) echo "$FAKE_UID";; -g) echo "$FAKE_GID";;'
        ' -un) echo "$FAKE_USER";; -nG) echo "$FAKE_GROUPS";; *) exit 1;; esac\n',
    )
    _write_exec(
        bin_dir / "dpkg",
        f'#!/usr/bin/env bash\n'
        f'if [ "${{1:-}}" = "--print-architecture" ]; then echo "$FAKE_ARCH"; exit 0; fi\n'
        f'exec "{REAL_DPKG}" "$@"\n',
    )
    _write_exec(
        bin_dir / "dpkg-query",
        '#!/usr/bin/env bash\n'
        'fmt=""; pkg=""\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  case "$1" in -W) ;; -f) shift; fmt="$1" ;; *) pkg="$1" ;; esac; shift\n'
        'done\n'
        'row="$(awk -F"|" -v p="$pkg" \'$1==p {print $2 "|" $3; exit}\' "$FAKE_DPKG_MAP")"\n'
        '[ -n "$row" ] || exit 1\n'
        'if [ "$fmt" = \'${Status}\' ]; then printf "%s" "${row%%|*}"; else printf "%s" "${row#*|}"; fi\n',
    )
    _write_exec(
        bin_dir / "docker",
        '#!/usr/bin/env bash\n'
        'printf "docker %s\\n" "$*" >> "$FAKE_DOCKER_LOG"\n'
        'if [ "${1:-}" = "info" ]; then\n'
        '  [ "${FAKE_DOCKER_INFO_FAIL:-0}" = "1" ] && exit 1\n'
        '  printf "%s\\n" "$FAKE_DOCKER_INFO"; exit 0\n'
        'fi\n'
        'if [ "${1:-}" = "ps" ]; then\n'
        '  [ "${FAKE_DOCKER_PS_FAIL:-0}" = "1" ] && exit 1\n'
        '  printf "%s" "$FAKE_DOCKER_PS"; exit 0\n'
        'fi\nexit 0\n',
    )


def _install_tool_and_mutating_stubs(bin_dir: Path, spec: HostSpec) -> None:
    _write_exec(bin_dir / "gpg", '#!/usr/bin/env bash\ncat "$FAKE_GPG_OUT"\n')
    _write_exec(
        bin_dir / "curl",
        '#!/usr/bin/env bash\n'
        'out=""; url=""\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  case "$1" in -o) shift; out="$1";; --proto) shift;; -*) ;; *) url="$1";; esac; shift\n'
        'done\n'
        'printf "%s\\n" "$url" >> "$FAKE_CURL_LOG"\n'
        'src="$(awk -F= -v u="$url" \'index(u, $1) > 0 {print $2; exit}\' "$FAKE_CURL_MAP")"\n'
        '[ -n "$src" ] || exit 22\ncp "$src" "$out"\n',
    )
    for name in MUTATING_TOOLS:
        _write_exec(
            bin_dir / name,
            f'#!/usr/bin/env bash\nprintf "{name} %s\\n" "$*" >> "$INSTALL_HOST_CALLS"\nexit 0\n',
        )
    claude_body = f'#!/usr/bin/env bash\necho "{spec.claude_ver}"\n' if spec.claude_ver is not None else "#!/usr/bin/env bash\nexit 127\n"
    agy_body = f'#!/usr/bin/env bash\necho "{spec.agy_ver}"\n' if spec.agy_ver is not None else "#!/usr/bin/env bash\nexit 127\n"
    _write_exec(bin_dir / "claude", claude_body)
    _write_exec(bin_dir / "agy", agy_body)


def _prepare_run_env(work: Path, spec: HostSpec, extra_env: dict[str, str] | None) -> tuple[dict[str, str], Path, Path, Path]:
    bin_dir = work / "bin"
    if bin_dir.exists():
        shutil.rmtree(bin_dir)
    bin_dir.mkdir(parents=True)
    _install_system_query_stubs(bin_dir)
    _install_tool_and_mutating_stubs(bin_dir, spec)

    (work / "os-release").write_text(
        f'ID={spec.os_id}\nVERSION_ID="{spec.version_id}"\nVERSION_CODENAME=noble\n', encoding="utf-8"
    )
    (work / "dpkg.map").write_text(
        "".join(f"{k}|{spec.pkg_statuses.get(k, 'install ok installed')}|{v}\n" for k, v in spec.packages.items()),
        encoding="utf-8",
    )
    (work / "gpg.out").write_text(spec.gpg_out, encoding="utf-8")
    (work / "curl.map").write_text("".join(f"{k}={v}\n" for k, v in spec.curl_routes.items()), encoding="utf-8")

    calls_log, docker_log, curl_log = work / "calls.log", work / "docker.log", work / "curl.log"
    for p in (calls_log, docker_log, curl_log):
        if p.exists():
            p.unlink()
    apt_sources, apt_keyrings = work / "sources.list.d", work / "keyrings"
    apt_sources.mkdir(exist_ok=True)
    apt_keyrings.mkdir(exist_ok=True)

    env = os.environ.copy()
    env.update({
        "PATH": f"{bin_dir}:{env.get('PATH', '')}",
        "INSTALL_HOST_OS_RELEASE": str(work / "os-release"),
        "INSTALL_HOST_CALLS": str(calls_log),
        "INSTALL_HOST_APT_SOURCES_DIR": str(apt_sources),
        "INSTALL_HOST_APT_KEYRINGS_DIR": str(apt_keyrings),
        "FAKE_UID": spec.uid, "FAKE_GID": spec.gid, "FAKE_USER": spec.user, "FAKE_GROUPS": spec.groups,
        "FAKE_ARCH": spec.arch, "FAKE_DPKG_MAP": str(work / "dpkg.map"), "FAKE_GPG_OUT": str(work / "gpg.out"),
        "FAKE_CURL_MAP": str(work / "curl.map"), "FAKE_CURL_LOG": str(curl_log), "FAKE_DOCKER_LOG": str(docker_log),
        "FAKE_DOCKER_INFO": spec.docker_info, "FAKE_DOCKER_INFO_FAIL": "1" if spec.docker_info_fail else "0",
        "FAKE_DOCKER_PS": spec.docker_ps, "FAKE_DOCKER_PS_FAIL": "1" if spec.docker_ps_fail else "0",
    })
    if extra_env:
        env.update(extra_env)
    return env, calls_log, docker_log, curl_log


def run_host_script(
    tmp_path: Path,
    args: list[str],
    spec: HostSpec,
    script_path: Path = INSTALL_SCRIPT,
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path, Path, Path]:
    """Uruchamia `install-host.sh` w izolowanym środowisku atrap; zwraca wynik i ścieżki logów."""
    work = tmp_path / "run_env"
    work.mkdir(exist_ok=True)
    env, calls_log, docker_log, curl_log = _prepare_run_env(work, spec, extra_env)
    res = subprocess.run(
        ["bash", str(script_path), *args],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, check=False,
    )
    return res, calls_log, docker_log, curl_log


def copy_bundle(tmp_path: Path) -> Path:
    """Kopiuje cały zestaw skryptu (`install-host.sh`, `install-host-lib.sh`, `host-versions.env`, Dockerfile)."""
    bundle = tmp_path / "bundle"
    bundle.mkdir(exist_ok=True)
    for src in (INSTALL_SCRIPT, INSTALL_LIB, HOST_ENV_FILE, APPLIANCE_DOCKERFILE):
        if src.exists():
            shutil.copy2(src, bundle / src.name)
    return bundle


def prepare_synthetic_bundle(tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    """Kopiuje zestaw do `tmp_path` i podpina prawdziwe sumy dla wygenerowanych plików testowych."""
    bundle = copy_bundle(tmp_path)
    art = tmp_path / "artifacts"
    art.mkdir(exist_ok=True)

    c_main, c_nat = art / "claude-main.tgz", art / "claude-native.tgz"
    c_main.write_bytes(b"synthetic-claude-main-payload")
    c_nat.write_bytes(b"synthetic-claude-native-payload")
    agy_tgz = art / "agy.tar.gz"
    _make_agy_tarball(agy_tgz)
    gpg_key = art / "docker.asc"
    gpg_key.write_text("-----BEGIN PGP PUBLIC KEY BLOCK-----\nfake\n", encoding="utf-8")
    sb_amd, sb_arm = art / "sysbox-amd64.deb", art / "sysbox-arm64.deb"
    sb_amd.write_bytes(b"synthetic-sysbox-deb-amd64")
    sb_arm.write_bytes(b"synthetic-sysbox-deb-arm64")

    df_path = bundle / "appliance.Dockerfile"
    df_text = df_path.read_text(encoding="utf-8")
    for key, val in (
        ("CLAUDE_CODE_INTEGRITY", _sha512_integrity(c_main.read_bytes())),
        ("CLAUDE_CODE_LINUX_X64_INTEGRITY", _sha512_integrity(c_nat.read_bytes())),
        ("AGY_SHA512", hashlib.sha512(agy_tgz.read_bytes()).hexdigest()),
    ):
        df_text = re.sub(rf"ARG {key}=.*", f"ARG {key}={val}", df_text)
    df_path.write_text(df_text, encoding="utf-8")

    env_path = bundle / "host-versions.env"
    env_text = env_path.read_text(encoding="utf-8")
    env_text = re.sub(r"SYSBOX_SHA256_AMD64=.*", f"SYSBOX_SHA256_AMD64={hashlib.sha256(sb_amd.read_bytes()).hexdigest()}", env_text)
    env_text = re.sub(r"SYSBOX_SHA256_ARM64=.*", f"SYSBOX_SHA256_ARM64={hashlib.sha256(sb_arm.read_bytes()).hexdigest()}", env_text)
    env_path.write_text(env_text, encoding="utf-8")

    routes = {
        "claude-code-linux-x64-": c_nat,
        "claude-code-": c_main,
        "antigravity-public": agy_tgz,
        "download.docker.com/linux/ubuntu/gpg": gpg_key,
        "_amd64.deb": sb_amd,
        "_arm64.deb": sb_arm,
    }
    return bundle, routes


def _row_status(stdout: str, component: str) -> str:
    for line in stdout.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 4 and parts[0] == component:
            return parts[3]
    raise AssertionError(f"Brak wiersza dla {component!r} w:\n{stdout}")


def _assert_lines_in_order(lines: list[str], patterns: list[str]) -> None:
    pos = 0
    for pat in patterns:
        idx = next((i for i in range(pos, len(lines)) if re.search(pat, lines[i])), None)
        assert idx is not None, f"Brak wzorca {pat!r} po pozycji {pos} w:\n" + "\n".join(lines)
        pos = idx + 1


@needs_bash_dpkg
@pytest.mark.parametrize(
    "spec_kwargs, args",
    [
        ({"os_id": "debian"}, ["--check"]),
        ({"version_id": "22.04"}, ["--check"]),
        ({"uid": "0"}, ["--check"]),
        ({"uid": "1001"}, ["--check"]),
        ({"gid": "1001"}, ["--check"]),
        ({"arch": "arm64"}, ["--check", "--with", "planner"]),
        ({}, ["--nieznana-opcja"]),
        ({}, ["--with", "nieznany"]),
    ],
)
def test_a_prerequisites_and_cli_errors_return_2(tmp_path: Path, spec_kwargs: dict[str, str], args: list[str]) -> None:
    res, calls, _, _ = run_host_script(tmp_path, args, HostSpec(**spec_kwargs))
    assert res.returncode == 2, res.stderr
    assert not calls.exists()


@needs_bash_dpkg
@pytest.mark.parametrize(
    "pattern, replacement",
    [
        (r"DOCKER_CE_VERSION=.*", "DOCKER_CE_VERSION=5:29.10;rm -rf /"),
        (r"DOCKER_REPO_URL=.*", "DOCKER_REPO_URL=http://download.docker.com/linux/ubuntu"),
        (r"SYSBOX_URL_TEMPLATE=.*", "SYSBOX_URL_TEMPLATE=https://github.com/nestybox/sysbox/releases/{other}/{arch}.deb"),
        (r"SUPPORTED_UBUNTU=.*", "SUPPORTED_UBUNTU=24.04\nCLAUDE_CODE_VERSION=1.0.0"),
    ],
)
def test_a_invalid_pin_in_host_env_returns_2(tmp_path: Path, pattern: str, replacement: str) -> None:
    bundle = copy_bundle(tmp_path)
    env_file = bundle / "host-versions.env"
    env_file.write_text(re.sub(pattern, replacement, env_file.read_text(encoding="utf-8")), encoding="utf-8")
    res, calls, _, _ = run_host_script(tmp_path, ["--check"], HostSpec(), script_path=bundle / "install-host.sh")
    assert res.returncode == 2, res.stderr
    assert not calls.exists()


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
