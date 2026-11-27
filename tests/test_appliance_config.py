"""Testy AGP-038: `.apcfg` jedynym katalogiem stanu Docker Appliance, kontener jednorazowy, użytkownik `agent`.

Wyrocznia: specyfikacja płotu `docs/tasks/AGP-038.md` (decyzja D-10). Bez Dockera — parsowanie plików
`docker/docker-compose.yml` i `docker/appliance.Dockerfile` oraz uruchomienie `docker/entrypoint.sh` przez
`bash` na katalogu tymczasowym (zamiast `/workspace/.apcfg` i `/app/defaults/apcfg`).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO_ROOT / "docker" / "docker-compose.yml"
DOCKERFILE = REPO_ROOT / "docker" / "appliance.Dockerfile"
ENTRYPOINT = REPO_ROOT / "docker" / "entrypoint.sh"
DEFAULTS_DIR = REPO_ROOT / "docker" / "defaults" / "apcfg"
ENV_EXAMPLE = REPO_ROOT / "docker" / "env.example"
HOOK_ENTRYPOINTS = ("scripts/hooks/commit-msg", "scripts/hooks/pre-commit", "scripts/hooks/pre-push")
APCFG_HOME = "/workspace/.apcfg/home"
YAML_KEY_PREFIX = re.compile(r"^[A-Za-z_][\w.-]*:(?: |$)")
FORBIDDEN_IN_VOLUMES = ("USERPROFILE", "C:/Users", ".claude.json", ".gemini", ".config", ".gitconfig", "/root")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="brak bash — entrypoint.sh testowany tylko z bash (AGP-038)")


def _yaml_list(text: str, key: str) -> list[str]:
    """Elementy listy `key:` w docker-compose.yml (jedna usługa; bez zależności od PyYAML)."""
    items: list[str] = []
    key_indent: int | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if key_indent is None:
            if stripped == f"{key}:":
                key_indent = indent
            continue
        if indent <= key_indent:
            break
        if stripped.startswith("- "):
            items.append(stripped[2:].strip().strip('"'))
    return items


def _environment() -> dict[str, str]:
    entries = _yaml_list(COMPOSE_FILE.read_text(encoding="utf-8"), "environment")
    return dict(entry.split("=", 1) for entry in entries)


FAKE_AGENT_UID = "1000"
# Atrapy platformy dla entrypoint.sh: `id -u` zwraca FAKE_UID (faza root bez prawdziwego roota), `chown`
# tylko zapisuje argumenty, `setpriv` zapisuje argumenty i uruchamia polecenie po `--` jako „agent” (FAKE_UID=1000).
FAKE_BIN_SCRIPTS = {
    "id": '#!/bin/sh\nif [ "$1" = "-u" ]; then echo "${FAKE_UID}"; exit 0; fi\nexec /usr/bin/env -i PATH=/usr/bin:/bin id "$@"\n',
    "chown": '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "${FAKE_LOG_DIR}/chown.log"\n',
    "setpriv": (
        '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "${FAKE_LOG_DIR}/setpriv.log"\n'
        'while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done\nshift\n'
        'FAKE_UID=' + FAKE_AGENT_UID + '; export FAKE_UID\nexec "$@"\n'
    ),
}


def _fake_bin(workspace: Path) -> Path:
    fake_dir = workspace / "_fakebin"
    if not fake_dir.is_dir():
        fake_dir.mkdir(parents=True)
        for name, body in FAKE_BIN_SCRIPTS.items():
            script = fake_dir / name
            script.write_text(body, encoding="utf-8")
            script.chmod(0o755)
    return fake_dir


def _fake_log(workspace: Path, name: str) -> list[str]:
    log = _fake_bin(workspace) / f"{name}.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _run_entrypoint(
    apcfg: Path, home: Path, *extra_env: tuple[str, str], uid: str = FAKE_AGENT_UID, args: tuple[str, ...] = ()
) -> subprocess.CompletedProcess[str]:
    workspace = apcfg.parent
    fake_dir = _fake_bin(workspace)
    env = {
        "PATH": f"{fake_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "HOME": str(home),
        "AGENTPULSE_WORKSPACE_ROOT": str(workspace),
        "APCFG_DIR": str(apcfg),
        "APCFG_DEFAULTS_DIR": str(DEFAULTS_DIR),
        "APCFG_SKIP_HERDR_INTEGRATIONS": "1",
        "APCFG_OWNERSHIP_FROM_UID": str(os.getuid()) if hasattr(os, "getuid") else "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "FAKE_UID": uid,
        "FAKE_LOG_DIR": str(fake_dir),
    }
    env.update(dict(extra_env))
    return subprocess.run(
        [BASH, str(ENTRYPOINT), *args], env=env, capture_output=True, text=True, check=False, timeout=30
    )


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(root.rglob("*")) if p.is_file()
    }


def test_a_compose_mounts_only_workspace_rw_and_no_host_profile() -> None:
    volumes = _yaml_list(COMPOSE_FILE.read_text(encoding="utf-8"), "volumes")
    assert volumes, "brak listy volumes w docker-compose.yml"
    for volume in volumes:
        for forbidden in FORBIDDEN_IN_VOLUMES:
            assert forbidden not in volume, f"montowanie profilu hosta: {volume}"
    rw_targets = [v.split(":")[-1] if not v.endswith(":ro") else None for v in volumes]
    rw_targets = [t for t in rw_targets if t is not None]
    assert rw_targets == ["/workspace"], f"jedyne montowanie rw ma być /workspace, jest: {rw_targets}"
    workspace_volume = next(v for v in volumes if v.endswith(":/workspace"))
    assert workspace_volume.startswith("${WORKSPACE_ROOT:?"), "brak WORKSPACE_ROOT ma dawać błąd compose config"
    assert "C:/" not in COMPOSE_FILE.read_text(encoding="utf-8"), "domyślna ścieżka Windows w compose"


def test_a_compose_has_no_named_volumes_and_optional_secrets_env_file() -> None:
    text = COMPOSE_FILE.read_text(encoding="utf-8")
    vol_blocks = re.findall(r"^volumes:\s*\n((?:[ \t]+[^\n]*\n|\n|#[^\n]*\n)*)", text + "\n", re.MULTILINE)
    assert len(vol_blocks) <= 1, "zduplikowana sekcja volumes: w docker-compose.yml"
    if vol_blocks:
        vol_lines = [ln for ln in vol_blocks[0].splitlines() if ln.strip() and not ln.strip().startswith("#")]
        assert re.findall(r"^  ([^\s#:]+):", "\n".join(vol_lines), re.MULTILINE) == ["lab-certs"], vol_lines
        assert re.search(r"^\s+type:\s*tmpfs\s*$", vol_blocks[0], re.MULTILINE), "wolumen lab-certs musi mieć type: tmpfs"
        assert re.search(r"^\s+device:\s*tmpfs\s*$", vol_blocks[0], re.MULTILINE), "wolumen lab-certs musi mieć device: tmpfs"
    assert "/.apcfg/secrets.env" in text
    assert re.search(r"required:\s*false", text), "brak secrets.env nie może blokować startu"
    env = _environment()
    for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY"):
        assert key not in env, f"{key} w environment przykrywa secrets.env"


def test_b_compose_home_cache_and_herdr_socket() -> None:
    env = _environment()
    assert env["HOME"] == APCFG_HOME
    assert env["XDG_CACHE_HOME"].startswith("/tmp/")
    assert env["npm_config_cache"].startswith("/tmp/")
    assert env["HERDR_SOCKET_PATH"].startswith((APCFG_HOME + "/", "/tmp/", "/run/"))


def test_c_dockerfile_starts_as_root_with_entrypoint_and_agent_user() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    users = re.findall(r"^USER (\S+)$", text, re.MULTILINE)
    assert users[-1:] in ([], ["root"]), f"obraz ma startować jako root (migracja praw w entrypoint), jest: {users}"
    assert re.search(r"useradd[^\n]*--uid 1000", text) and re.search(r"groupadd[^\n]*--gid 1000", text)
    assert "command -v setpriv" in text, "setpriv (util-linux) sprawdzany w czasie budowy"
    assert re.search(r"^ENTRYPOINT \[\"/app/docker/entrypoint\.sh\"\]$", text, re.MULTILINE)
    assert "COPY docker/entrypoint.sh /app/docker/entrypoint.sh" in text
    assert "COPY docker/defaults/apcfg/ /app/defaults/apcfg/" in text
    assert "/root/.config/herdr" not in text, "konfiguracja Herdr w obrazie byłaby przykryta / nieużywana"
    assert f"HOME={APCFG_HOME}" in text


def test_c_entrypoint_drops_to_uid_1000_without_reset_env() -> None:
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert re.search(r"^AGENT_UID=1000$", text, re.MULTILINE) and re.search(r"^AGENT_GID=1000$", text, re.MULTILINE)
    drop = re.search(r"^\s*exec setpriv (.*)$", text, re.MULTILINE)
    assert drop, "brak exec setpriv w entrypoint.sh"
    assert '--reuid "${AGENT_UID}"' in drop.group(1) and '--regid "${AGENT_GID}"' in drop.group(1)
    assert "--init-groups" in drop.group(1)
    assert "--reset-env" not in drop.group(1), "--reset-env gubi HOME, HERDR_SOCKET_PATH i resztę ENV"


@needs_bash
def test_c_root_start_runs_final_command_through_setpriv_as_agent(tmp_path: Path) -> None:
    apcfg = tmp_path / ".apcfg"
    probe = tmp_path / "probe.txt"
    final_command = f'echo "$FAKE_UID $HOME" > "{probe.as_posix()}"'
    result = _run_entrypoint(apcfg, apcfg / "home", uid="0", args=("/bin/sh", "-c", final_command))
    assert result.returncode == 0, result.stderr
    setpriv_calls = _fake_log(tmp_path, "setpriv")
    assert len(setpriv_calls) == 1, setpriv_calls
    # Ścieżki bash i entrypoint.sh zależą od systemu (Git Bash: `/usr/bin/bash`, `C:\…`) — porównanie po `/`.
    options, separator, command = setpriv_calls[0].replace("\\", "/").partition(" -- ")
    assert separator and options == "--reuid 1000 --regid 1000 --init-groups"
    assert "docker/entrypoint.sh /bin/sh -c " in command and command.endswith(final_command)
    uid, home = probe.read_text(encoding="utf-8").split()
    assert uid == FAKE_AGENT_UID
    assert home.replace("\\", "/").endswith("/.apcfg/home"), "HOME zachowany po setpriv (bez --reset-env)"
    assert (apcfg / "secrets.env").is_file(), "bootstrap po zejściu na agenta"


@needs_bash
def test_c_start_as_uid_1000_skips_ownership_migration(tmp_path: Path) -> None:
    apcfg = tmp_path / ".apcfg"
    assert _run_entrypoint(apcfg, apcfg / "home").returncode == 0
    assert _fake_log(tmp_path, "chown") == [] and _fake_log(tmp_path, "setpriv") == []
    assert not (apcfg / ".ownership_migrated").exists()


@needs_bash
@pytest.mark.skipif(sys.platform != "linux", reason="find -uid wymaga uid Linuksa; Git Bash na Windows ich nie widzi (AGP-038)")
def test_ownership_migration_runs_only_without_marker(tmp_path: Path) -> None:
    apcfg = tmp_path / ".apcfg"
    repo_file = tmp_path / "Repo" / ".git" / "config"
    repo_file.parent.mkdir(parents=True)
    repo_file.write_text("[core]\n", encoding="utf-8")

    first = _run_entrypoint(apcfg, apcfg / "home", uid="0")
    assert first.returncode == 0, first.stderr
    chowned = _fake_log(tmp_path, "chown")
    assert any(line.startswith("-h 1000:1000 ") and str(repo_file) in line for line in chowned), chowned
    assert f"{apcfg / '.ownership_migrated'}" in " ".join(chowned), "znacznik należy do agenta"
    assert (apcfg / ".ownership_migrated").is_file()
    assert "migracja właściciela zakończona" in first.stderr

    second = _run_entrypoint(apcfg, apcfg / "home", uid="0")
    assert second.returncode == 0, second.stderr
    assert _fake_log(tmp_path, "chown") == chowned, "migracja powtórzona mimo znacznika"
    assert len(_fake_log(tmp_path, "setpriv")) == 2, "zejście na agenta przy każdym starcie jako root"


@needs_bash
@pytest.mark.skipif(sys.platform != "linux", reason="find -uid wymaga uid Linuksa; Git Bash na Windows ich nie widzi (AGP-038)")
def test_entrypoint_heals_worktrees_ownership(tmp_path: Path) -> None:
    """(f) Skrypt startowy kontenera koryguje pliki z UID 0 w katalogu .worktrees (AGP-086)."""
    apcfg = tmp_path / ".apcfg"
    worktrees = tmp_path / ".worktrees" / "AgentPulse-AGP-086"
    worktrees.mkdir(parents=True)
    initial_file = worktrees / "initial.txt"
    initial_file.write_text("initial", encoding="utf-8")

    # Pierwszy start z ogólną migracją praw (tworzy znacznik .ownership_migrated)
    first = _run_entrypoint(apcfg, apcfg / "home", uid="0")
    assert first.returncode == 0, first.stderr
    assert (apcfg / ".ownership_migrated").is_file()

    # Symulacja incydentalnego utworzenia nowego pliku przez roota w .worktrees
    new_root_file = worktrees / "index.lock"
    new_root_file.write_text("lock", encoding="utf-8")

    # Drugi start (znacznik .ownership_migrated istnieje, migracja ogólna pomijana, ale leczenie .worktrees działa)
    second = _run_entrypoint(apcfg, apcfg / "home", uid="0")
    assert second.returncode == 0, second.stderr
    chowned = _fake_log(tmp_path, "chown")
    assert any(str(new_root_file) in line for line in chowned), "nowy plik w .worktrees nie został skorygowany przez heal_worktrees_ownership"
    assert "korekta uprawnień .worktrees" in second.stderr


@needs_bash
def test_d_entrypoint_creates_missing_and_never_overwrites(tmp_path: Path) -> None:
    apcfg = tmp_path / ".apcfg"
    home = apcfg / "home"
    owner_config = apcfg / "home" / ".config" / "herdr" / "config.toml"
    owner_config.parent.mkdir(parents=True)
    owner_config.write_text("onboarding = true\n# ustawienia Właściciela\n", encoding="utf-8")
    owner_db = apcfg / "agentpulse.db"
    owner_db.write_bytes(b"SQLite format 3\x00")
    os.utime(owner_config, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
    before_owner = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (owner_config, owner_db)}

    first = _run_entrypoint(apcfg, home)
    assert first.returncode == 0, first.stderr
    assert (apcfg / "secrets.env").is_file(), "brak szablonu secrets.env"
    assert (apcfg / "mcp").is_dir()
    for path, state in before_owner.items():
        assert (path.read_bytes(), path.stat().st_mtime_ns) == state, f"nadpisano istniejący plik {path}"

    after_first = _snapshot(apcfg)
    second = _run_entrypoint(apcfg, home)
    assert second.returncode == 0, second.stderr
    assert _snapshot(apcfg) == after_first, "drugi start zmienił pliki w .apcfg"


@needs_bash
def test_d_entrypoint_fresh_apcfg_gets_all_defaults(tmp_path: Path) -> None:
    apcfg = tmp_path / ".apcfg"
    result = _run_entrypoint(apcfg, apcfg / "home")
    assert result.returncode == 0, result.stderr
    herdr_config = apcfg / "home" / ".config" / "herdr" / "config.toml"
    assert herdr_config.read_bytes() == (DEFAULTS_DIR / "home" / ".config" / "herdr" / "config.toml").read_bytes()
    assert (apcfg / "secrets.env").read_bytes() == (DEFAULTS_DIR / "secrets-env.template").read_bytes()
    assert not (apcfg / "secrets-env.template").exists()


@needs_bash
@pytest.mark.skipif(shutil.which("git") is None or shutil.which("python3") is None, reason="brak git/python3 (AGP-038)")
def test_d_entrypoint_git_identity_from_agentpulse_json_is_idempotent(tmp_path: Path) -> None:
    apcfg = tmp_path / ".apcfg"
    home = apcfg / "home"
    apcfg.mkdir()
    (apcfg / "agentpulse.json").write_text(
        '{"git_user_name": "Fikcyjny Autor", "git_user_email": "autor@example.invalid"}', encoding="utf-8"
    )
    assert _run_entrypoint(apcfg, home).returncode == 0
    gitconfig = home / ".gitconfig"
    text = gitconfig.read_text(encoding="utf-8")
    assert "Fikcyjny Autor" in text and "autor@example.invalid" in text
    state = (gitconfig.read_bytes(), gitconfig.stat().st_mtime_ns)
    assert _run_entrypoint(apcfg, home).returncode == 0
    assert (gitconfig.read_bytes(), gitconfig.stat().st_mtime_ns) == state, "drugi start przepisał .gitconfig"


def test_env_example_template_has_empty_workspace_root() -> None:
    lines = [ln for ln in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
    assert lines == [
        "WORKSPACE_ROOT=", "APPLIANCE_PROFILES=", "AGENTPULSE_MEM_LIMIT=", "AGENTPULSE_PIDS_LIMIT=",
        "LAB_MEM_LIMIT=", "LAB_CPUS=", "LAB_PIDS_LIMIT=", "LAB_DISK_LIMIT=",
    ], "wzór docker/.env bez wartości domyślnej (brak WORKSPACE_ROOT = błąd compose; zmienne limitów opcjonalne)"
    assert "docker/.env" in ENV_EXAMPLE.read_text(encoding="utf-8")


def _git_index_modes() -> dict[str, str] | None:
    git = shutil.which("git")
    if git is None:
        return None
    result = subprocess.run(
        [git, "-C", str(REPO_ROOT), "ls-files", "-s", "scripts/hooks"],
        capture_output=True, text=True, check=False, timeout=30,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return {line.split("\t", 1)[1]: line.split()[0] for line in result.stdout.splitlines()}


def test_g_hooks_are_executable_in_git_index() -> None:
    modes = _git_index_modes()
    if modes is None:
        pytest.skip("brak gita lub repozytorium (eksport indeksu) — tryb hooków nieweryfikowalny (AGP-038)")
    expected = [p for p in modes if p in HOOK_ENTRYPOINTS or re.fullmatch(r"scripts/hooks/[a-z-]+\.sh", p)]
    assert set(HOOK_ENTRYPOINTS) <= set(expected)
    not_executable = sorted(p for p in expected if modes[p] != "100755")
    assert not not_executable, f"hooki bez trybu 100755 (git na Linuksie je pominie): {not_executable}"


def _unquoted_values_with_colon_space(text: str) -> list[str]:
    """Linie compose, których wartość bez cudzysłowu zawiera „: ” po pierwszym kluczu (błąd skanera YAML)."""
    offending: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if value.startswith("- "):
            value = value[2:].lstrip()
        key = YAML_KEY_PREFIX.match(value)
        if key:
            value = value[key.end():].lstrip()
        if value[:1] in ("'", '"'):
            continue
        if ": " in value:
            offending.append(f"l. {number}: {line.strip()}")
    return offending


def test_compose_unquoted_values_have_no_colon_space() -> None:
    """Regresja a40fd3a: `${WORKSPACE_ROOT:?… (wzór: …)}` bez cudzysłowu — go-yaml „mapping values are not allowed”."""
    offending = _unquoted_values_with_colon_space(COMPOSE_FILE.read_text(encoding="utf-8"))
    assert not offending, f"„: ” w wartości YAML bez cudzysłowu: {offending}"


def test_agp135_dockerfile_uses_serve_sh_cmd_and_copies_support_files() -> None:
    """AGP-135 (Wyrocznia e): `CMD` przez `serve.sh`, `COPY` obu plików, `ENTRYPOINT` bez zmian."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r'^ENTRYPOINT \["/app/docker/entrypoint\.sh"\]$', text, re.MULTILINE)
    assert (
        'CMD ["/app/docker/serve.sh", "python", "/app/src/server.py", "--host", "0.0.0.0", "--port", "8765", "--web", "/app/web", "--discover", "/workspace"]'
        in text
    )
    assert "COPY docker/serve.sh /app/docker/serve.sh" in text
    assert "COPY docker/serve_support.py /app/docker/serve_support.py" in text
    assert re.search(r"chmod 0755[^\n]*/app/docker/serve\.sh[^\n]*/app/docker/serve_support\.py", text)


def test_agp135_serve_sh_is_executable_in_git_index() -> None:
    """AGP-135 (Wyrocznia e): `docker/serve.sh` ma tryb `100755` w indeksie gita."""
    serve_sh = REPO_ROOT / "docker" / "serve.sh"
    assert serve_sh.is_file()
    assert bool(serve_sh.stat().st_mode & 0o111), "docker/serve.sh musi mieć bit wykonywalności na dysku"

    git = shutil.which("git")
    if git is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("brak gita lub repozytorium (eksport indeksu) — tryb serve.sh w indeksie nieweryfikowalny (AGP-135)")
    result = subprocess.run(
        [git, "-C", str(REPO_ROOT), "ls-files", "-s", "docker/serve.sh"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise AssertionError("docker/serve.sh musi być w indeksie gita z trybem 100755")
    mode = result.stdout.splitlines()[0].split()[0]
    assert mode == "100755", f"docker/serve.sh musi mieć tryb 100755 w indeksie gita, jest: {mode}"
