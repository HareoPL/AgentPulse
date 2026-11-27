"""Testy AGP-124: laboratorium sond `lab` (`docker:29-dind` w `sysbox-runc`, D-27) i usunięcie `safe.directory`.

Wyrocznia: pomiary Planisty DZ-01 i DZ-11, decyzja D-27 (`docs/decisions.md`) oraz płot `docs/tasks/AGP-124.md`.
Bez Dockera i bez PyYAML — statyczne parsowanie `docker/docker-compose.yml`, `docker/appliance.Dockerfile`,
`docker/env.example` oraz `docker/README.md`.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO_ROOT / "docker" / "docker-compose.yml"
DOCKERFILE = REPO_ROOT / "docker" / "appliance.Dockerfile"
ENV_EXAMPLE = REPO_ROOT / "docker" / "env.example"
DOCKER_README = REPO_ROOT / "docker" / "README.md"

EXPECTED_LAB_IMAGE = (
    "docker:29-dind@sha256:fbbc96e0af32cdc190aff92ba97a1281a115351a723afe21af78879cc55126b0"
)
LAB_IMAGE_RE = re.compile(r"^docker:29-dind@sha256:[0-9a-f]{64}$")
LAB_MEM_RE = re.compile(r"^\$\{LAB_MEM_LIMIT:-\d+[gGmM]\}$")
LAB_CPUS_RE = re.compile(r"^\$\{LAB_CPUS:-\d+(?:\.\d+)?\}$")
LAB_PIDS_RE = re.compile(r"^\$\{LAB_PIDS_LIMIT:-\d+\}$")
LAB_DISK_TMPFS_RE = re.compile(r"^/var/lib/docker:[^\s]*size=\$\{LAB_DISK_LIMIT:-\d+[gGmM]\}")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
README_LAB_HEADING = "## Laboratorium sond (D-27, AGP-124)"
OUTDATED_SAFE_DIR_PHRASE = "do czasu migracji na Linux (DZ-11)"


def _top_section(text: str, section: str) -> list[str]:
    """Niepuste, niekomentowane linie pod sekcją najwyższego poziomu `<section>:`."""
    lines: list[str] = []
    active = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if len(raw) == len(raw.lstrip()):
            if active:
                break
            active = stripped == f"{section}:"
            continue
        if active:
            lines.append(raw)
    return lines


def _split_blocks(lines: list[str]) -> dict[str, list[str]]:
    """Dzieli linie sekcji na `{nazwa: linie_ciała}` na podstawie minimalnego wcięcia."""
    if not lines:
        return {}
    base = min(len(ln) - len(ln.lstrip()) for ln in lines)
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    for raw in lines:
        indent = len(raw) - len(raw.lstrip())
        stripped = raw.strip()
        if indent == base and ":" in stripped:
            current = stripped.partition(":")[0].strip()
            blocks[current] = []
        elif current is not None:
            blocks[current].append(raw)
    return blocks


def _parse_kv(lines: list[str]) -> dict[str, tuple[str, list[str]]]:
    """Parsuje mapę pierwszego poziomu z linii bloku do `{klucz: (wartość_inline, linie_potomne)}`."""
    if not lines:
        return {}
    base = min(len(ln) - len(ln.lstrip()) for ln in lines)
    out: dict[str, tuple[str, list[str]]] = {}
    current: str | None = None
    for raw in lines:
        indent = len(raw) - len(raw.lstrip())
        stripped = raw.strip()
        if indent == base and ":" in stripped:
            key, _, val = stripped.partition(":")
            current = key.strip()
            out[current] = (val.strip().strip("\"'"), [])
        elif current is not None:
            out[current][1].append(raw)
    return out


def _list_items(lines: list[str]) -> list[str]:
    return [ln.strip()[2:].strip().strip("\"'") for ln in lines if ln.strip().startswith("- ")]


def _parse_dockerfile(text: str) -> list[tuple[str, str]]:
    """Instrukcje Dockerfile jako `(SŁOWO, argumenty)` z pominięciem komentarzy i złączeniem `\\`."""
    instructions: list[tuple[str, str]] = []
    pending: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            pending.append(stripped[:-1].strip())
            continue
        keyword, _, rest = " ".join(pending + [stripped]).partition(" ")
        instructions.append((keyword.upper(), rest.strip()))
        pending = []
    return instructions


def test_lab_service_isolation_runtime_limits_and_logging() -> None:
    text = COMPOSE_FILE.read_text(encoding="utf-8")
    services = _split_blocks(_top_section(text, "services"))
    assert "lab" in services, "brak usługi lab w docker/docker-compose.yml"
    lab_lines = services["lab"]
    lab = _parse_kv(lab_lines)
    lab_raw = "\n".join(lab_lines)

    assert LAB_IMAGE_RE.fullmatch(lab["image"][0]), f"obraz lab bez digestu sha256: {lab['image'][0]!r}"
    assert lab["image"][0] == EXPECTED_LAB_IMAGE
    assert lab.get("container_name", ("", []))[0] == "agentpulse-lab"
    assert lab.get("hostname", ("", []))[0] == "lab", "hostname: lab wymagany dla SAN certyfikatu TLS"
    assert lab.get("restart", ("", []))[0] == "unless-stopped"
    assert lab.get("runtime", ("", []))[0] == "sysbox-runc", "lab musi działać pod runtime: sysbox-runc"
    assert "privileged" not in lab and "privileged" not in lab_raw, "lab nie może mieć privileged"
    assert "ports" not in lab, "lab nie może publikować portów na hoście"
    for forbidden in ("/workspace", "/var/run/docker.sock", "${WORKSPACE_ROOT"):
        assert forbidden not in lab_raw, f"zakazane odwołanie {forbidden!r} w usłudze lab"

    assert "DOCKER_TLS_CERTDIR=/certs" in _list_items(lab["environment"][1])
    assert _list_items(lab["volumes"][1]) == ["lab-certs:/certs/client"]
    tmpfs_items = _list_items(lab["tmpfs"][1])
    assert any(LAB_DISK_TMPFS_RE.match(item) for item in tmpfs_items), tmpfs_items
    assert all(flag in tmpfs_items[0] for flag in ("rw", "exec", "dev", "suid")), tmpfs_items

    assert LAB_MEM_RE.fullmatch(lab["mem_limit"][0]), lab["mem_limit"][0]
    assert LAB_CPUS_RE.fullmatch(lab["cpus"][0]), lab["cpus"][0]
    assert LAB_PIDS_RE.fullmatch(lab["pids_limit"][0]), lab["pids_limit"][0]
    assert _list_items(lab["networks"][1]) == ["lab_net"], "lab może należeć wyłącznie do sieci lab_net"

    log_kv = _parse_kv(lab["logging"][1])
    log_opts = _parse_kv(log_kv["options"][1])
    assert log_kv["driver"][0] == "json-file"
    assert log_opts["max-size"][0] == "20m" and log_opts["max-file"][0] == "5"


def test_agentpulse_tls_integration_and_proxy_network_isolation() -> None:
    text = COMPOSE_FILE.read_text(encoding="utf-8")
    services = _split_blocks(_top_section(text, "services"))
    app = _parse_kv(services["agentpulse"])
    proxy = _parse_kv(services["proxy"])

    env_map = dict(item.split("=", 1) for item in _list_items(app["environment"][1]))
    assert env_map.get("DOCKER_HOST") == "tcp://lab:2376"
    assert env_map.get("DOCKER_TLS_VERIFY") == "1"
    assert env_map.get("DOCKER_CERT_PATH") == "/run/lab-certs"
    assert "lab-certs:/run/lab-certs:ro" in _list_items(app["volumes"][1])
    assert _list_items(app["networks"][1]) == ["default", "lab_net"]
    depends = _list_items(app["depends_on"][1]) if "depends_on" in app else []
    assert "lab" not in depends, "agentpulse nie może mieć depends_on: lab"
    assert "networks" not in proxy, "proxy pozostaje wyłącznie w domyślnej sieci default"


def test_compose_top_level_ephemeral_tmpfs_volume_and_lab_network() -> None:
    text = COMPOSE_FILE.read_text(encoding="utf-8")
    assert len(re.findall(r"^volumes:\s*$", text, re.MULTILINE)) == 1
    volumes = _split_blocks(_top_section(text, "volumes"))
    assert list(volumes) == ["lab-certs"], f"dozwolony wyłącznie ulotny lab-certs, jest: {list(volumes)}"
    certs = _parse_kv(volumes["lab-certs"])
    assert certs["driver"][0] == "local"
    opts = _parse_kv(certs["driver_opts"][1])
    assert opts["type"][0] == "tmpfs" and opts["device"][0] == "tmpfs"
    assert "size=16m" in opts["o"][0] and "mode=0755" in opts["o"][0]

    networks = _split_blocks(_top_section(text, "networks"))
    assert list(networks) == ["lab_net"]
    assert _parse_kv(networks["lab_net"])["driver"][0] == "bridge"


def test_appliance_dockerfile_docker_cli_pins_and_no_safe_directory() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "safe.directory" not in text.lower(), "safe.directory musi być usunięte z appliance.Dockerfile (R4, DZ-11)"
    assert "dockerd" not in text, "obraz appliance instaluje wyłącznie klienta docker, bez dockerd"

    instructions = _parse_dockerfile(text)
    args = {rest.partition("=")[0].strip(): rest.partition("=")[2].strip().strip("\"'")
            for kw, rest in instructions if kw == "ARG"}
    assert args.get("DOCKER_CLI_VERSION") == "29.10.1"
    assert SHA256_RE.fullmatch(args.get("DOCKER_CLI_SHA256", ""))
    assert args.get("DOCKER_COMPOSE_PLUGIN_VERSION") == "5.8.0"
    assert SHA256_RE.fullmatch(args.get("DOCKER_COMPOSE_PLUGIN_SHA256", ""))

    run_text = "\n".join(rest for kw, rest in instructions if kw == "RUN")
    assert "docker/docker" in run_text and "/usr/local/bin/docker" in run_text
    assert "install -d -m 0755 /usr/local/lib/docker/cli-plugins" in run_text
    assert "/usr/local/lib/docker/cli-plugins/docker-compose" in run_text

    env_keys = {tok.partition("=")[0] for kw, rest in instructions if kw == "ENV" for tok in shlex.split(rest)}
    for forbidden in ("DOCKER_HOST", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
        assert forbidden not in env_keys, f"{forbidden} należy do docker-compose.yml, nie ENV Dockerfile"


def test_env_example_and_readme_document_lab_and_remove_outdated_safe_directory() -> None:
    env_lines = [ln for ln in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    for key in ("LAB_MEM_LIMIT=", "LAB_CPUS=", "LAB_PIDS_LIMIT=", "LAB_DISK_LIMIT="):
        assert key in env_lines, f"brak {key} w docker/env.example"

    readme = DOCKER_README.read_text(encoding="utf-8")
    assert README_LAB_HEADING in readme, f"brak sekcji {README_LAB_HEADING!r} w docker/README.md"
    assert OUTDATED_SAFE_DIR_PHRASE not in readme, "nieaktualna fraza o safe.directory nadal w docker/README.md"
    section = readme.split(README_LAB_HEADING, 1)[1].split("\n## ", 1)[0]
    for token in ("sysbox-runc", "lab_net", "lab-certs", "--force-recreate lab", "docker build", "docker cp"):
        assert token in section, f"brak {token!r} w sekcji Laboratorium sond"
    assert "`DOCKER_CLI`" in readme and "`DOCKER_COMPOSE_PLUGIN`" in readme
    assert "tests/test_lab_config.py" in readme
