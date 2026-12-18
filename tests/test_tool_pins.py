"""Testy AGP-106: konwencja pinów narzędzi w `docker/*.Dockerfile` (wersja + suma, bez `curl … | sh`).

Wyrocznia: specyfikacja płotu `docs/tasks/AGP-106.md` (punkt 4 „Zachowania po zmianie”) i konwencja pinów
z backlogu (decyzja Właściciela 2026-11-15): `ARG <ID>_VERSION` z dokładnie jedną sumą `<ID>_SHA256` /
`<ID>_SHA512` / `<ID>_INTEGRITY`, `<ID>_URL` tylko obok `<ID>_VERSION`, obraz bazowy `ARG PYTHON_BASE_IMAGE`
z digestem przed `FROM`. Pliki generyczne standardu (`MANIFEST.generic`) dostarcza `update-standard.sh` — poza testem.
Bez Dockera: statyczny odczyt instrukcji Dockerfile (komentarze pominięte, linie kontynuacji `\\` złączone).
"""
from __future__ import annotations

import base64
import binascii
import re
import shlex
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKER_DIR = REPO_ROOT / "docker"
MANIFEST_GENERIC = REPO_ROOT / "MANIFEST.generic"
APPLIANCE_DOCKERFILE = DOCKER_DIR / "appliance.Dockerfile"
BASE_IMAGE_ARG = "PYTHON_BASE_IMAGE"
VERSION_SUFFIX = "_VERSION"
URL_SUFFIX = "_URL"
SUM_KINDS = ("SHA256", "SHA512", "INTEGRITY")
SHA512_DIGEST_BYTES = 64
HEX_SUM = {"SHA256": re.compile(r"[0-9a-f]{64}"), "SHA512": re.compile(r"[0-9a-f]{128}")}
INTEGRITY_PREFIX = "sha512-"
PIPE_TO_SHELL = re.compile(r"\|\s*(sh|bash)\b")
HTTPS_URL = re.compile(r"https://[^\s\"']+")
PIN_REFERENCE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
FROM_BASE_IMAGE = re.compile(r"\$\{PYTHON_BASE_IMAGE\}(?:\s+AS\s+\S+)?", re.IGNORECASE)
BASE_IMAGE_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def generic_paths() -> set[str]:
    """Ścieżki z `MANIFEST.generic` (linie bez pustych i komentarzy — jak `update-standard.sh:46`)."""
    lines = MANIFEST_GENERIC.read_text(encoding="utf-8").splitlines()
    return {line.strip() for line in lines if line.strip() and not line.strip().startswith("#")}


def pinned_dockerfiles() -> list[Path]:
    generic = generic_paths()
    return [p for p in sorted(DOCKER_DIR.glob("*.Dockerfile")) if p.relative_to(REPO_ROOT).as_posix() not in generic]


def parse_instructions(text: str) -> list[tuple[str, str]]:
    """Instrukcje Dockerfile jako (SŁOWO, argumenty); komentarze pominięte, kontynuacje `\\` złączone."""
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
    if pending:
        keyword, _, rest = " ".join(pending).partition(" ")
        instructions.append((keyword.upper(), rest.strip()))
    return instructions


def parse_args(instructions: list[tuple[str, str]]) -> dict[str, str]:
    args: dict[str, str] = {}
    for keyword, rest in instructions:
        if keyword == "ARG":
            name, _, value = rest.partition("=")
            args[name.strip()] = value.strip().strip("\"'")
    return args


def parse_env(instructions: list[tuple[str, str]]) -> dict[str, str]:
    env: dict[str, str] = {}
    for keyword, rest in instructions:
        if keyword == "ENV":
            for token in shlex.split(rest):
                name, _, value = token.partition("=")
                env[name] = value
    return env


def sum_finding(name: str, kind: str, value: str) -> str | None:
    if kind in HEX_SUM:
        return None if HEX_SUM[kind].fullmatch(value) else f"{name}: oczekiwano {kind} w hex, jest {value!r}"
    if not value.startswith(INTEGRITY_PREFIX):
        return f"{name}: integrity bez prefiksu {INTEGRITY_PREFIX}"
    try:
        digest = base64.b64decode(value[len(INTEGRITY_PREFIX):], validate=True)
    except binascii.Error:
        return f"{name}: integrity nie jest poprawnym base64"
    return None if len(digest) == SHA512_DIGEST_BYTES else f"{name}: integrity nie ma {SHA512_DIGEST_BYTES} bajtów"


def version_sum_findings(args: dict[str, str]) -> list[str]:
    findings: list[str] = []
    for name, value in args.items():
        if not name.endswith(VERSION_SUFFIX):
            continue
        pin_id = name[: -len(VERSION_SUFFIX)]
        if not value:
            findings.append(f"{name}: brak wartości domyślnej")
        sums = [kind for kind in SUM_KINDS if f"{pin_id}_{kind}" in args]
        if len(sums) != 1:
            findings.append(f"{name}: oczekiwano dokładnie jednej sumy {pin_id}_{{{'|'.join(SUM_KINDS)}}}, jest {sums}")
            continue
        problem = sum_finding(f"{pin_id}_{sums[0]}", sums[0], args[f"{pin_id}_{sums[0]}"])
        if problem:
            findings.append(problem)
    return findings


def url_arg_findings(args: dict[str, str]) -> list[str]:
    findings: list[str] = []
    for name, value in args.items():
        if not name.endswith(URL_SUFFIX):
            continue
        version = args.get(name[: -len(URL_SUFFIX)] + VERSION_SUFFIX)
        if not version:
            findings.append(f"{name}: brak {name[: -len(URL_SUFFIX)]}{VERSION_SUFFIX} obok adresu")
        elif version not in value:
            findings.append(f"{name}: adres nie zawiera wersji {version}")
    return findings


def run_findings(instructions: list[tuple[str, str]], args: dict[str, str]) -> list[str]:
    pin_names = {n for n in args if n.endswith(VERSION_SUFFIX) or n.endswith(URL_SUFFIX)}
    findings: list[str] = []
    for keyword, rest in instructions:
        if PIPE_TO_SHELL.search(rest):
            findings.append(f"{keyword}: potok do powłoki: {rest[:80]}")
        if keyword != "RUN":
            continue
        for url in HTTPS_URL.findall(rest):
            if not pin_names.intersection(PIN_REFERENCE.findall(url)):
                findings.append(f"RUN: adres bez ${{<ID>_VERSION}} / ${{<ID>_URL}}: {url}")
    return findings


def base_image_findings(instructions: list[tuple[str, str]], args: dict[str, str]) -> list[str]:
    findings = [f"FROM {rest}: oczekiwano ${{{BASE_IMAGE_ARG}}}" for keyword, rest in instructions
                if keyword == "FROM" and not FROM_BASE_IMAGE.fullmatch(rest)]
    keywords = [keyword for keyword, _ in instructions]
    first_from = keywords.index("FROM") if "FROM" in keywords else len(keywords)
    if not any(k == "ARG" and r.startswith(f"{BASE_IMAGE_ARG}=") for k, r in instructions[:first_from]):
        findings.append(f"ARG {BASE_IMAGE_ARG} nie stoi przed pierwszym FROM")
    if not BASE_IMAGE_DIGEST.search(args.get(BASE_IMAGE_ARG, "")):
        findings.append(f"ARG {BASE_IMAGE_ARG}: brak digestu @sha256:")
    return findings


def dockerfile_findings(text: str) -> list[str]:
    instructions = parse_instructions(text)
    args = parse_args(instructions)
    return (version_sum_findings(args) + url_arg_findings(args) + run_findings(instructions, args)
            + base_image_findings(instructions, args))


def test_pinned_dockerfiles_skip_generic_standard_files():
    names = {p.name for p in pinned_dockerfiles()}
    assert {"appliance.Dockerfile", "test.Dockerfile"} <= names
    assert "selftest.Dockerfile" not in names
    assert "docker/selftest.Dockerfile" in generic_paths()


@pytest.mark.parametrize("dockerfile", pinned_dockerfiles(), ids=lambda p: p.name)
def test_dockerfile_follows_pin_convention(dockerfile: Path):
    assert dockerfile_findings(dockerfile.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("command, is_pipe_to_shell", [
    ("echo x | sha256sum -c -", False),
    ("echo x | sha512sum -c -", False),
    ("make || true", False),
    ("curl -fsSL u | sh", True),
    ("curl -fsSL u |bash", True),
])
def test_pipe_to_shell_pattern(command: str, is_pipe_to_shell: bool):
    assert bool(PIPE_TO_SHELL.search(command)) is is_pipe_to_shell


BASE = "ARG PYTHON_BASE_IMAGE=python:3.12-slim-bookworm@sha256:" + "0" * 64 + "\nFROM ${PYTHON_BASE_IMAGE}\n"


@pytest.mark.parametrize("snippet, expected", [
    ("ARG X_VERSION=1\nRUN true\n", "dokładnie jednej sumy"),
    ("ARG X_VERSION=1\nARG X_SHA256=" + "a" * 64 + "\nARG X_SHA512=" + "b" * 128 + "\n", "dokładnie jednej sumy"),
    ("ARG X_VERSION=1\nARG X_SHA256=abc\n", "w hex"),
    ("ARG X_VERSION=\nARG X_SHA256=" + "a" * 64 + "\n", "brak wartości domyślnej"),
    ("ARG CC_VERSION=1\nARG CC_LINUX_X64_INTEGRITY=sha512-" + "A" * 86 + "==\n", "CC_VERSION"),
    ("ARG X_VERSION=1\nARG X_INTEGRITY=sha512-QUJD\n", "64 bajtów"),
    ("ARG X_URL=https://e.invalid/2.0/x\nARG X_VERSION=1.0\nARG X_SHA256=" + "a" * 64 + "\n", "nie zawiera wersji"),
    ("ARG Y_URL=https://e.invalid/x\n", "brak Y_VERSION"),
    ("RUN set -eu; \\\n    curl -fsSL -o /tmp/x https://example.invalid/x \\\n    && true\n", "adres bez"),
    ("RUN curl -fsSL https://example.invalid/x.sh | sh\n", "potok do powłoki"),
    ("FROM python:3.12-slim-bookworm\n", "oczekiwano ${PYTHON_BASE_IMAGE}"),
])
def test_findings_on_synthetic_dockerfiles(snippet: str, expected: str):
    findings = dockerfile_findings(BASE + snippet)
    assert any(expected in finding for finding in findings), findings


def test_findings_ignore_comments_and_require_base_image_arg_first():
    assert dockerfile_findings(BASE + "# RUN curl https://x.invalid/i.sh | sh\n") == []
    reordered = "FROM ${PYTHON_BASE_IMAGE}\nARG PYTHON_BASE_IMAGE=python@sha256:" + "0" * 64 + "\n"
    assert dockerfile_findings(reordered) == ["ARG PYTHON_BASE_IMAGE nie stoi przed pierwszym FROM"]


def test_claude_code_native_package_version_matches_main_package():
    args = parse_args(parse_instructions(APPLIANCE_DOCKERFILE.read_text(encoding="utf-8")))
    assert args["CLAUDE_CODE_VERSION"]
    assert args["CLAUDE_CODE_LINUX_X64_VERSION"] == args["CLAUDE_CODE_VERSION"]


def test_appliance_env_disables_agent_self_update():
    env = parse_env(parse_instructions(APPLIANCE_DOCKERFILE.read_text(encoding="utf-8")))
    assert env.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "true"
    assert env.get("DISABLE_AUTOUPDATER") == "1"


def test_standard_hooks_and_selftest_dockerfile():
    assert (REPO_ROOT / "scripts" / "hooks" / "STANDARD_VERSION").read_text(encoding="utf-8") == "v1.11.0\n"
    gates_lines = (REPO_ROOT / "scripts" / "hooks" / "gates.conf").read_text(encoding="utf-8").splitlines()
    for name, directive in (
        ("PROD_PATHS", "SET@@PROD_PATHS@@^(src/|web/)"),
        ("FENCE_LOCK", "SET@@FENCE_LOCK@@1"),
        ("REGISTRY_GUARD", "SET@@REGISTRY_GUARD@@block"),
        ("SECURITY_GATE", "SET@@SECURITY_GATE@@block"),
        ("SECURITY_PROFILES", "SET@@SECURITY_PROFILES@@web"),
    ):
        indices = [i for i, line in enumerate(gates_lines) if line.startswith(f"SET@@{name}@@")]
        assert len(indices) == 1 and gates_lines[indices[0]] == directive
        assert indices[0] > 0 and gates_lines[indices[0] - 1] == f"# bramka: {name}"
    assert [line for line in gates_lines if line.startswith("REGISTRY@@")] == [
        r"REGISTRY@@backlog@@^docs/plans/backlog\.md$@@^\| [`*]*[A-Z][A-Z0-9]*-[0-9]+[`*]* \|",
        r"REGISTRY@@decyzje@@^docs/decisions\.md$@@^\| D-[0-9]+ \|",
    ]
    assert dockerfile_findings((DOCKER_DIR / "selftest.Dockerfile").read_text(encoding="utf-8")) == []
    backlog_text = (REPO_ROOT / "docs" / "plans" / "backlog.md").read_text(encoding="utf-8")
    backlog_header = backlog_text.split("\n|", 1)[0]
    assert "na początku czwartej kolumny „Kryterium zamknięcia”" in backlog_header
