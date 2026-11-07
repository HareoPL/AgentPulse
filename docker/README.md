# `docker/` — AgentPulse Docker Appliance i harnessy testowe

| Plik | Cel |
|---|---|
| `appliance.Dockerfile`, `docker-compose.yml` | obraz i uruchomienie aplikacji (GUI `http://127.0.0.1:8765/`) |
| `entrypoint.sh` | bootstrap `.apcfg/` przy starcie — tylko brakujące pliki z `defaults/apcfg/` |
| `defaults/apcfg/` | wartości domyślne stanu w obrazie (konfiguracja Herdr, szablon sekretów, `mcp/`) |
| `selftest.Dockerfile`, `test.Dockerfile`, `run-tests.sh`, `run-tests.ps1` | testy `pr-safe` bez sieci |
| `.tmux.conf` | konfiguracja tmux (w kontenerze `/etc/tmux.conf`) |

## Zasada: `.apcfg/` jedynym katalogiem stanu (D-10, AGP-038)

Kontener jest **jednorazowy**: `docker compose down`, przebudowa obrazu albo usunięcie kontenera niczego nie gubią.
Cały stan aplikacji i agentów leży w `<WORKSPACE_ROOT>/.apcfg/`:

| Ścieżka | Zawartość |
|---|---|
| `.apcfg/agentpulse.json`, `ai_runtime.json`, `daemon_control.json`, `quick_actions.json`, `agentpulse.db` | stan AgentPulse |
| `.apcfg/home/` | `HOME` użytkownika `agent` (uid/gid 1000): `.claude.json`, `.claude/`, `.gemini/`, `.config/herdr/`, `.gitconfig` |
| `.apcfg/secrets.env` | klucze API (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`) — opcjonalny `env_file` |
| `.apcfg/mcp/` | konfiguracje MCP per uruchomienie |

- Jedyne montowanie danych to `${WORKSPACE_ROOT}:/workspace` (+ kod aplikacji `ro`). Profil użytkownika hosta
  (`~/.claude.json`, `~/.claude`, `~/.gemini`, `~/.config`, `~/.gitconfig`) **nie** jest montowany; nie ma nazwanych wolumenów.
- Cache poza `.apcfg`: `XDG_CACHE_HOME=/tmp/cache`, `npm_config_cache=/tmp/npm`. Gniazdo Herdr:
  `HERDR_SOCKET_PATH=/workspace/.apcfg/home/.config/herdr/herdr.sock`.
- `entrypoint.sh` przy każdym starcie: tworzy brakujące pliki z `/app/defaults/apcfg/` (istniejący plik nigdy nie
  jest nadpisywany; szablon `secrets-env.template` ląduje jako `.apcfg/secrets.env`), jednorazowo (znacznik
  `.apcfg/home/.config/herdr/.agentpulse-integration-<nazwa>`) wykonuje `herdr integration install claude` /
  `antigravity-cli`, a `git config --global user.name/email` ustawia z kluczy `git_user_name` / `git_user_email`
  w `.apcfg/agentpulse.json`, jeśli są (zapis tylko przy różnicy).
- Jedyna wartość spoza `.apcfg` to `WORKSPACE_ROOT` w pliku `docker/.env` (poza gitem). Brak zmiennej ⇒
  `docker compose config` kończy się błędem `Ustaw WORKSPACE_ROOT w docker/.env`.

Wzór `docker/.env`:

```dotenv
# Katalog workspace na hoście (zawiera repozytoria i .apcfg/). Przykłady:
#   Windows (Docker Desktop): WORKSPACE_ROOT=C:/.Code/0_AI_Workspace
#   Linux:                    WORKSPACE_ROOT=/home/<użytkownik>/workspace
WORKSPACE_ROOT=
```

## Przekazanie AgentPulse innej osobie

1. Sklonuj repozytorium AgentPulse do katalogu workspace (obok innych repozytoriów).
2. Utwórz `docker/.env` wg wzoru powyżej (`WORKSPACE_ROOT` = katalog workspace).
   Linux: katalog workspace musi być zapisywalny dla uid 1000 (kontener działa jako `agent`), np. `chown -R 1000:1000`.
3. `docker compose -f docker/docker-compose.yml up -d --build` — pierwszy start tworzy `.apcfg/` z wartości domyślnych.
4. Imię i e-mail autora commitów: klucze `git_user_name` i `git_user_email` w `.apcfg/agentpulse.json`
   (pole w GUI Ustawień — osobny ticket), potem `docker compose -f docker/docker-compose.yml restart`.
5. Opcjonalnie klucze API w `.apcfg/secrets.env`, potem `docker compose -f docker/docker-compose.yml up -d`.
6. Logowanie agentów — raz, w karcie Herdr kontenera (GUI → terminal):
   - `claude` → `/login` i instrukcje na ekranie (token trafia do `.apcfg/home/.claude*`),
   - `agy` → logowanie wg komunikatu przy pierwszym uruchomieniu (stan w `.apcfg/home/.gemini/`).
   Po `docker compose down && docker compose up -d` logowanie zostaje.

**Nigdy nie przekazuj** (zawierają tokeny, sesje i dane osobowe): `.apcfg/home/`, `.apcfg/secrets.env`, `.apcfg/agentpulse.db`.
Każda osoba loguje się własnym kontem.

## Jednorazowa migracja z profilu hosta (dotychczasowa instalacja)

Wcześniej kontener montował profil Windows. Zaufane foldery `claude` (bez tokenów, sesji i historii) przenosi
skrypt uruchamiany **na hoście**; nic nie zmienia w profilu hosta:

```sh
python scripts/migrate_host_profile.py --workspace-root C:/.Code/0_AI_Workspace          # podgląd
python scripts/migrate_host_profile.py --workspace-root C:/.Code/0_AI_Workspace --apply  # zapis
```

Do `.apcfg/home/.claude.json` trafiają tylko wpisy `projects` repozytoriów workspace (`C:/…` → `/workspace/…`)
z polem `hasTrustDialogAccepted`. Logowanie `claude` / `agy` wykonaj potem raz w karcie Herdr (krok 6 powyżej).

## Testy

- `python -m pytest tests/test_appliance_config.py tests/test_migrate_host_profile.py -q` — konfiguracja appliance
  (parsowanie plików, `entrypoint.sh` przez `bash` na katalogu tymczasowym) i migracja, bez Dockera.
- `sh docker/run-tests.sh` — komplet `pr-safe` w kontenerze `--network none`.
