"""Testy AGP-105: konfiguracja reverse proxy Caddy z wewnętrznym CA i brak portu aplikacji na hoście.

Wyrocznia: D-19 (1) (`docs/decisions.md`), specyfikacja płotu `docs/tasks/AGP-105.md` oraz pomiar Caddy Planisty.
Bez PyYAML i bez Dockera — statyczne parsowanie `docker/docker-compose.yml`, `docker/Caddyfile`,
`docker/proxy.env.example` i `docker/README.md`.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO_ROOT / "docker" / "docker-compose.yml"
CADDYFILE = REPO_ROOT / "docker" / "Caddyfile"
PROXY_ENV_EXAMPLE = REPO_ROOT / "docker" / "proxy.env.example"
DOCKER_README = REPO_ROOT / "docker" / "README.md"

EXPECTED_PROXY_IMAGE = (
    "caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0"
)
PROXY_IMAGE_RE = re.compile(r"^caddy:\d+\.\d+\.\d+-alpine@sha256:[0-9a-f]{64}$")
PROXY_ENV_PATH_RE = re.compile(r"^\$\{WORKSPACE_ROOT:\?[^}]+\}/\.apcfg/proxy/proxy\.env$")
PROXY_VOLUME_RE = re.compile(r"^\$\{WORKSPACE_ROOT:\?[^}]+\}/\.apcfg/proxy:/srv/proxy$")
SERVICE_HEADER_RE = re.compile(r"^([A-Za-z_][\w.-]*):\s*$")
README_HTTPS_HEADING = "## Dostęp z LAN przez HTTPS (D-19, AGP-105)"
FORBIDDEN_CADDY_DIRECTIVES = ("header_up", "header_down", "basic_auth", "on_demand")


def _services_section_lines(text: str) -> list[str]:
    """Zwraca niepuste, niekomentowane linie sekcji `services:` w `docker-compose.yml`."""
    lines: list[str] = []
    in_services = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent == 0:
            if in_services:
                break
            in_services = stripped == "services:"
            continue
        if in_services:
            lines.append(raw)
    return lines


def _split_compose_services(text: str) -> list[tuple[str, list[str]]]:
    """Dzieli sekcję `services:` w `docker-compose.yml` na uporządkowaną listę `(nazwa, linie)`."""
    lines = _services_section_lines(text)
    if not lines:
        return []
    service_indent = len(lines[0]) - len(lines[0].lstrip())
    services: list[tuple[str, list[str]]] = []
    for raw in lines:
        indent = len(raw) - len(raw.lstrip())
        match = SERVICE_HEADER_RE.match(raw.strip()) if indent == service_indent else None
        if match:
            services.append((match.group(1), []))
        elif services:
            services[-1][1].append(raw)
    return services


def _parse_service_keys(lines: list[str]) -> dict[str, tuple[str, list[str]]]:
    """Parsuje klucze pierwszego poziomu pojedynczej usługi do `{klucz: (wartość_inline, linie_potomne)}`."""
    if not lines:
        return {}
    key_indent = min(len(line) - len(line.lstrip()) for line in lines)
    keys: dict[str, tuple[str, list[str]]] = {}
    current: str | None = None
    for raw in lines:
        indent = len(raw) - len(raw.lstrip())
        stripped = raw.strip()
        if indent == key_indent and ":" in stripped:
            key, _, inline = stripped.partition(":")
            current = key.strip()
            keys[current] = (inline.strip().strip("\"'"), [])
        elif current is not None:
            keys[current][1].append(stripped)
    return keys


def _list_items(child_lines: list[str]) -> list[str]:
    return [line[2:].strip().strip("\"'") for line in child_lines if line.startswith("- ")]


def _parse_env_file_entries(child_lines: list[str]) -> list[dict[str, str]]:
    """Parsuje wpisy `env_file:` (lista słowników `path` / `required`)."""
    entries: list[dict[str, str]] = []
    for line in child_lines:
        is_new = line.startswith("- ")
        item = line[2:].strip() if is_new else line
        if is_new or not entries:
            entries.append({})
        if ":" in item:
            key, _, value = item.partition(":")
            entries[-1][key.strip()] = value.strip().strip("\"'")
    return entries


def _extract_caddy_blocks(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Wydziela bloki najwyższego poziomu `{ ... }` z listy linii Caddyfile jako `(nagłówek, linie_ciała)`."""
    blocks: list[tuple[str, list[str]]] = []
    header = ""
    body: list[str] = []
    depth = 0
    for line in lines:
        delta = line.count("{") - line.count("}")
        if depth == 0:
            header = "" if line == "{" else line.rstrip("{").strip()
            body = []
        elif depth + delta == 0 and line == "}":
            blocks.append((header, body))
        else:
            body.append(line)
        depth += delta
    assert depth == 0, f"niezamknięty blok w Caddyfile (depth={depth})"
    return blocks


def _compose_services_map() -> tuple[list[str], dict[str, dict[str, tuple[str, list[str]]]]]:
    services = _split_compose_services(COMPOSE_FILE.read_text(encoding="utf-8"))
    order = [name for name, _ in services]
    parsed = {name: _parse_service_keys(lines) for name, lines in services}
    return order, parsed


def test_compose_first_service_is_agentpulse_without_ports_and_with_proxy_tmpfs() -> None:
    order, services = _compose_services_map()
    assert order == ["agentpulse", "proxy", "lab"], f"oczekiwano [agentpulse, proxy, lab], jest: {order}"
    app = services["agentpulse"]
    assert "ports" not in app, "usługa agentpulse nie może publikować żadnego portu na hoście"
    assert "tmpfs" in app, "usługa agentpulse musi ukrywać .apcfg/proxy przez tmpfs"
    tmpfs_entries = _list_items(app["tmpfs"][1])
    assert any(entry.startswith("/workspace/.apcfg/proxy") for entry in tmpfs_entries), tmpfs_entries


def test_compose_only_ports_are_80_and_443_on_proxy() -> None:
    order, services = _compose_services_map()
    all_ports: list[str] = []
    for name in order:
        if "ports" in services[name]:
            all_ports.extend(_list_items(services[name]["ports"][1]))
    assert all_ports == ["80:80", "443:443"], f"dozwolone publikacje portów to wyłącznie 80 i 443, jest: {all_ports}"
    assert all("8765" not in entry for entry in all_ports)


def test_compose_proxy_service_hardening_env_and_mounts() -> None:
    _, services = _compose_services_map()
    proxy = services["proxy"]
    image = proxy["image"][0]
    assert PROXY_IMAGE_RE.fullmatch(image), f"obraz proxy musi być przypięty wersją i digestem: {image}"
    assert image == EXPECTED_PROXY_IMAGE
    assert proxy["container_name"][0] == "agentpulse-proxy"
    assert proxy["restart"][0] == "unless-stopped"
    assert _list_items(proxy["depends_on"][1]) == ["agentpulse"]
    assert proxy["user"][0] == "1000:1000"
    assert _list_items(proxy["cap_drop"][1]) == ["ALL"]
    assert "no-new-privileges:true" in _list_items(proxy["security_opt"][1])
    assert _list_items(proxy["ports"][1]) == ["80:80", "443:443"]

    env_entries = _parse_env_file_entries(proxy["env_file"][1])
    assert len(env_entries) == 1, env_entries
    assert PROXY_ENV_PATH_RE.fullmatch(env_entries[0].get("path", "")), env_entries
    assert env_entries[0].get("required") == "true", env_entries

    env_map = dict(item.partition("=")[0::2] for item in _list_items(proxy["environment"][1]))
    assert env_map["XDG_DATA_HOME"].startswith("/srv/proxy/")
    assert env_map["XDG_CONFIG_HOME"].startswith("/srv/proxy/")

    volumes = _list_items(proxy["volumes"][1])
    assert len(volumes) == 2, volumes
    assert PROXY_VOLUME_RE.fullmatch(volumes[0]), volumes[0]
    assert volumes[1] == "./Caddyfile:/etc/caddy/Caddyfile:ro", volumes[1]


def _caddy_active_lines_and_blocks() -> tuple[list[str], list[tuple[str, list[str]]]]:
    text = CADDYFILE.read_text(encoding="utf-8")
    active = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    return active, _extract_caddy_blocks(active)


def test_caddyfile_global_options_match_contract() -> None:
    _, blocks = _caddy_active_lines_and_blocks()
    global_blocks = [body for hdr, body in blocks if hdr == ""]
    assert len(global_blocks) == 1
    global_body = global_blocks[0]
    assert "skip_install_trust" in global_body
    assert "default_sni {$AGENTPULSE_PUBLIC_HOST}" in global_body
    servers_blocks = [body for hdr, body in _extract_caddy_blocks(global_body) if hdr == "servers"]
    assert len(servers_blocks) == 1 and "protocols h1 h2" in servers_blocks[0]


def test_caddyfile_site_and_no_forbidden_directives() -> None:
    active, blocks = _caddy_active_lines_and_blocks()
    sites = [(hdr, body) for hdr, body in blocks if hdr != ""]
    assert len(sites) == 1, f"Caddyfile ma mieć dokładnie jedną witrynę, znaleziono: {[s[0] for s in sites]}"
    site_host, site_body = sites[0]
    assert site_host == "{$AGENTPULSE_PUBLIC_HOST}"
    assert "tls internal" in site_body
    assert "reverse_proxy agentpulse:8765" in site_body
    joined = "\n".join(active)
    forbidden = [d for d in FORBIDDEN_CADDY_DIRECTIVES if d in joined]
    assert not forbidden, f"zakazane dyrektywy w Caddyfile: {forbidden}"


def test_proxy_env_example_has_only_empty_public_host() -> None:
    lines = PROXY_ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    non_comments = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
    assert non_comments == ["AGENTPULSE_PUBLIC_HOST="]


def test_docker_readme_documents_https_lan_and_root_ca_path() -> None:
    text = DOCKER_README.read_text(encoding="utf-8")
    assert README_HTTPS_HEADING in text
    section = text.split(README_HTTPS_HEADING, 1)[1].split("\n## ", 1)[0]
    assert ".apcfg/proxy/data/caddy/pki/authorities/local/root.crt" in section
    assert "https://<adres" in section


MEM_LIMIT_RE = re.compile(r"^\$\{AGENTPULSE_MEM_LIMIT:-(\d+)([gGmM])\}$")
PIDS_LIMIT_RE = re.compile(r"^\$\{AGENTPULSE_PIDS_LIMIT:-(\d+)\}$")


def test_compose_agentpulse_service_hardening_and_limits() -> None:
    _, services = _compose_services_map()
    app = services["agentpulse"]
    assert app.get("user", ("", []))[0] == "1000:1000", "usługa agentpulse musi startować jako 1000:1000"
    assert app.get("init", ("", []))[0] == "true", "usługa agentpulse musi mieć init: true"
    assert "cap_drop" in app and _list_items(app["cap_drop"][1]) == ["ALL"], "wymagane cap_drop: [ALL]"
    assert "security_opt" in app and "no-new-privileges:true" in _list_items(app["security_opt"][1]), (
        "wymagane no-new-privileges:true w security_opt"
    )

    mem_raw = app.get("mem_limit", ("", []))[0]
    mem_match = MEM_LIMIT_RE.fullmatch(mem_raw)
    assert mem_match is not None, f"mem_limit musi używać ${{AGENTPULSE_MEM_LIMIT:-<wartość>}}, jest: {mem_raw!r}"
    mem_mib = int(mem_match.group(1)) * (1024 if mem_match.group(2).lower() == "g" else 1)
    assert mem_mib >= 8 * 1024, f"domyślny mem_limit musi wynosić co najmniej 8g, jest: {mem_raw}"

    pids_raw = app.get("pids_limit", ("", []))[0]
    pids_match = PIDS_LIMIT_RE.fullmatch(pids_raw)
    assert pids_match is not None, f"pids_limit musi używać ${{AGENTPULSE_PIDS_LIMIT:-<liczba>}}, jest: {pids_raw!r}"
    assert int(pids_match.group(1)) >= 2048, f"domyślny pids_limit musi wynosić co najmniej 2048, jest: {pids_raw}"


def _parse_logging_block(child_lines: list[str]) -> tuple[str, dict[str, str]]:
    """Parsuje blok `logging:` usługi compose do `(driver, options)` bez PyYAML (AGP-134)."""
    driver = ""
    options: dict[str, str] = {}
    in_options = False
    for line in child_lines:
        key, sep, raw_val = line.partition(":")
        if not sep:
            continue
        k = key.strip()
        v = raw_val.strip().strip("\"'")
        if k == "driver" and not in_options:
            driver = v
        elif k == "options":
            in_options = True
        elif in_options:
            options[k] = v
    return driver, options


def test_agp134_compose_logging_limits_on_both_services() -> None:
    """AGP-134 + AGP-124: wszystkie trzy usługi (`agentpulse`, `proxy`, `lab`) ograniczają logi json-file (20m × 5)."""
    order, services = _compose_services_map()
    assert order == ["agentpulse", "proxy", "lab"]
    for name in ("agentpulse", "proxy", "lab"):
        svc = services[name]
        assert "logging" in svc, f"usługa {name} musi definiować sekcję logging:"
        driver, options = _parse_logging_block(svc["logging"][1])
        assert driver == "json-file", f"usługa {name}: oczekiwano driver='json-file', jest {driver!r}"
        assert options.get("max-size") == "20m", f"usługa {name}: oczekiwano max-size='20m', jest {options!r}"
        assert options.get("max-file") == "5", f"usługa {name}: oczekiwano max-file='5', jest {options!r}"
