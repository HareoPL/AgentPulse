# `docker/` — AgentPulse Docker Appliance i harnessy testowe

| Plik | Cel |
|---|---|
| `appliance.Dockerfile`, `docker-compose.yml` | obraz i uruchomienie aplikacji (GUI `http://127.0.0.1:8765/`) |
| `entrypoint.sh` | bootstrap `.apcfg/` przy starcie — tylko brakujące pliki z `defaults/apcfg/` |
| `defaults/apcfg/` | wartości domyślne stanu w obrazie (konfiguracja Herdr, szablon sekretów, `mcp/`) |
| `selftest.Dockerfile`, `test.Dockerfile`, `run-tests.sh`, `run-tests.ps1` | testy `pr-safe` bez sieci |
| `.tmux.conf` | konfiguracja tmux (w kontenerze `/etc/tmux.conf`) |
| `env.example` | wzór `docker/.env` (`WORKSPACE_ROOT`, `APPLIANCE_PROFILES`) |
| `profiles/` | opcjonalne profile instalowane przy budowie obrazu (D-25, np. `gui-test.sh`) |

## Zasada: `.apcfg/` jedynym katalogiem stanu (D-10, AGP-038)

Kontener jest **jednorazowy**: `docker compose down`, przebudowa obrazu albo usunięcie kontenera niczego nie gubią.
Cały stan aplikacji i agentów leży w `<WORKSPACE_ROOT>/.apcfg/`:

| Ścieżka | Zawartość |
|---|---|
| `.apcfg/agentpulse.json`, `ai_runtime.json`, `daemon_control.json`, `quick_actions.json`, `agentpulse.db` | stan AgentPulse |
| `.apcfg/home/` | `HOME` użytkownika `agent` (uid/gid 1000): `.claude.json`, `.claude/`, `.gemini/`, `.config/herdr/`, `.gitconfig` |
| `.apcfg/secrets.env` | klucze API (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`) — opcjonalny `env_file` |
| `.apcfg/instance_token` | sekret instancji do logowania w GUI i API (D-19, AGP-104) — patrz „Logowanie sekretem instancji” |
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
- Poza `.apcfg` w pliku `docker/.env` (poza gitem, tworzonym z wzoru `docker/env.example`: `cp docker/env.example docker/.env`)
  leżą wyłącznie dwie wartości: `WORKSPACE_ROOT` (brak zmiennej ⇒ `docker compose config` kończy się błędem
  `Ustaw WORKSPACE_ROOT w docker/.env`) oraz opcjonalna `APPLIANCE_PROFILES` — używana wyłącznie przy budowie
  obrazu (D-25).

## Logowanie sekretem instancji (D-19, AGP-104)

Każde żądanie do `/api/` i `/ws/terminal` wymaga zalogowania; strony `web/` (w tym `login.html`) są publiczne.

- **Gdzie jest sekret:** serwer przy pierwszym starcie tworzy `/workspace/.apcfg/instance_token` (na hoście
  `<WORKSPACE_ROOT>/.apcfg/instance_token`) z prawami `0600`; kolejne starty czytają ten sam plik bez zmiany.
  Wartość sekretu nie trafia do logów ani do odpowiedzi API — log `agentpulse.security` podaje tylko ścieżkę pliku.
- **Pierwsze logowanie:** otwórz `http://localhost:8765/` — przeglądarka przechodzi na `/login.html`; wklej zawartość
  pliku sekretu (np. `cat <WORKSPACE_ROOT>/.apcfg/instance_token`). Serwer ustawia cookie sesji `ap_session`
  (`HttpOnly; Secure; SameSite=Strict`). Sesje żyją w pamięci procesu: restart kontenera = ponowne logowanie.
- **Klienci bez przeglądarki** (np. `curl`, pulpit Zarządcy `herder_tui`) wysyłają nagłówek
  `Authorization: Bearer <sekret>`; `herder_tui` czyta sekret z `.apcfg/instance_token` przestrzeni roboczej sam.
- **Rotacja sekretu:** usuń `<WORKSPACE_ROOT>/.apcfg/instance_token` i zrestartuj kontener
  (`docker compose -f docker/docker-compose.yml restart`); powstaje nowy sekret, a wszystkie sesje wygasają.
- **Dostęp tylko z tej maszyny do odbioru AGP-105:** serwer przyjmuje wyłącznie nagłówek `Host` równy
  `localhost:8765`, `127.0.0.1:8765` albo `[::1]:8765` (i `Origin` `http://localhost:8765` / `http://127.0.0.1:8765`).
  Wejście z innego urządzenia w LAN po adresie IP dostaje 403 `forbidden_host`; dostęp z LAN wraca po HTTPS
  (reverse proxy AGP-105). Dodatkowe hosty i origin dopisuje ręcznie Właściciel w `.apcfg/agentpulse.json`
  (`public_origin`, `trusted_hosts`) — API ich nie zapisuje, zmiana wymaga restartu.

## Jednorazowa migracja praw plików (uid 0 → `agent`)

Dawny kontener działał jako root, więc pliki, które zapisał w workspace, mają w metadanych Linuksa właściciela
`root:root` (Docker Desktop na Windows: bind mount drvfs/9p z opcją `metadata`). Użytkownik `agent` nie może ich
zmieniać (objaw: pętla restartu z komunikatem „katalog /workspace/.apcfg nie jest zapisywalny dla uid 1000”).

Dlatego obraz startuje jako root, a `entrypoint.sh`:
1. jeśli nie ma znacznika `.apcfg/.ownership_migrated` — wykonuje `find /workspace -xdev -uid 0 -exec chown -h 1000:1000 {} +`
   (tylko workspace, bez innych montowań; dowiązania symboliczne zmieniane same, nigdy ich cel), loguje liczbę plików
   i zapisuje znacznik;
2. przechodzi na `agent` przez `setpriv --reuid 1000 --regid 1000 --init-groups` (bez `--reset-env` — `HOME`,
   `HERDR_SOCKET_PATH` i reszta ENV zostają) i dopiero wtedy wykonuje bootstrap `.apcfg` i polecenie kontenera.

Zmieniane są **wyłącznie metadane Linuksa** widoczne w kontenerze — pliki i uprawnienia po stronie Windows zostają
bez zmian. Kontener uruchomiony od razu jako uid 1000 (`--user 1000:1000`) pomija migrację.
Ponowna migracja (np. po ręcznej pracy jako root w kontenerze): usuń `.apcfg/.ownership_migrated` i zrestartuj kontener.
Polecenia w kontenerze uruchamiaj jako `agent`: `docker compose -f docker/docker-compose.yml exec -u agent agentpulse bash`
(domyślny `exec` działa jako root i tworzyłby pliki `root:root`).

## Przekazanie AgentPulse innej osobie

1. Sklonuj repozytorium AgentPulse do katalogu workspace (obok innych repozytoriów).
2. `cp docker/env.example docker/.env` i wpisz `WORKSPACE_ROOT` (katalog workspace na hoście).
   Linux: pliki workspace należące do root kontener przejmuje sam (migracja powyżej); pliki innego użytkownika
   hosta niż uid 1000 wymagają jednorazowo `chown -R 1000:1000 <WORKSPACE_ROOT>`.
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

## Przełączanie między wersjami obrazu

Każda wersja (gałąź, commit, rebase) buduje obraz pod tą samą nazwą `agentpulse-appliance:latest`. Bez `--build`
compose bierze ostatnio zbudowany obraz — także ze starszej wersji kodu (np. jeszcze z `USER agent` albo z montowaniem
profilu hosta). Dlatego przy przełączaniu wersji zawsze:

```sh
docker compose -f docker/docker-compose.yml up -d --build
```

## Profile obrazu (D-25)

Domyślny obraz `appliance` jest minimalny (`APPLIANCE_PROFILES` puste). Opcjonalne zestawy narzędzi dołącza się
wyłącznie na etapie budowy obrazu argumentem `APPLIANCE_PROFILES` (lista nazw rozdzielona spacją; aktywne profile
zapisywane są w `ENV AGENTPULSE_PROFILES` i etykiecie `org.agentpulse.profiles`, nieznana nazwa przerywa budowę).
Każdy profil to skrypt `docker/profiles/<nazwa>.sh` wykonywany w osobnym kroku `RUN` na końcu etapu `runtime`.

- **Jak włączyć:** dopisz `APPLIANCE_PROFILES=gui-test` w `docker/.env` (poza gitem) i przebuduj kontener
  `docker compose -f docker/docker-compose.yml up -d --build`. Puste pole = obraz podstawowy bez przyrostu.
- **Profil `gui-test`:** instaluje `libatomic1`, Playwright `1.65.2` (`greenlet==3.5.6`) i Chromium Headless Shell
  (`--only-shell`) do `PLAYWRIGHT_BROWSERS_PATH=/ms-playwright` dla bezsieciowych testów GUI w `tests/browser/`.
  Obraz testowy `docker/test.Dockerfile` zawiera `gui-test` zawsze.
- **Rozmiar:** profil `gui-test` zwiększa obraz o ok. 860 MB (wg pomiaru Planisty: `/usr` + `/var` 575 MB oraz
  przeglądarki 287 MB); obraz podstawowy bez profilu nie rośnie.

## Wersje narzędzi (AGP-106)

Każda budowa obrazu instaluje te same, sprawdzone sumą wersje narzędzi (ryzyko R3). Konwencja pinów w
`docker/*.Dockerfile` (decyzja Właściciela 2026-11-15; poza plikami generycznymi standardu z `MANIFEST.generic`, np.
`selftest.Dockerfile`), sprawdzana przez `tests/test_tool_pins.py`:

- `ARG <ID>_VERSION` z wartością domyślną i **dokładnie jedna** suma o pełnej nazwie `<ID>_SHA256` (64 znaki hex),
  `<ID>_SHA512` (128 hex) albo `<ID>_INTEGRITY` (`sha512-` + base64, jak `dist.integrity` w npm);
- `<ID>_URL` tylko wtedy, gdy adresu nie da się wyliczyć z wersji (wartość zawiera wersję);
- każdy adres `https://` w `RUN` zawiera `${<ID>_VERSION}` albo `${<ID>_URL}`; plik jest pobierany, sprawdzany
  `sha256sum -c` / `sha512sum -c` i dopiero instalowany — bez `curl … | sh` i bez `|| true`;
- obraz bazowy jako `ARG PYTHON_BASE_IMAGE=<obraz>@sha256:<digest>` przed pierwszym `FROM`, każdy `FROM ${PYTHON_BASE_IMAGE}`;
- `ARG` stoi tuż przed krokiem `RUN`, który go używa — zmiana wersji unieważnia tylko kolejne warstwy.

| `<ID>` | Wersja | Skąd wersja i suma |
|---|---|---|
| `HERDR` | 0.9.5 | manifest `https://herdr.dev/latest.json` (pole wydań), plik `herdr-linux-x86_64` z wydania GitHub `herdrdev/herdr` |
| `HC` | 0.1.18 | `https://releases.herdr.dev/core/<wersja>/manifest.json`, archiwum `herdr-core-linux-x86_64.tar.gz` |
| `CLAUDE_CODE`, `CLAUDE_CODE_LINUX_X64` | 2.1.319 | `npm view @anthropic-ai/claude-code@<wersja> dist.integrity` i to samo dla `@anthropic-ai/claude-code-linux-x64` (obie wersje równe) |
| `AGY` | 1.5.9 | manifest `agy` `.../manifests/linux_amd64.json` — podaje **tylko najnowszą** wersję; adres pliku zawiera numer kompilacji, stąd `AGY_URL` |

- **Tylko `linux-x86_64`:** piny dotyczą jednej architektury; inna (`uname -m` ≠ `x86_64`) przerywa budowę komunikatem.
- **Samoaktualizacja wyłączona w obrazie:** Claude Code `DISABLE_AUTOUPDATER=1`, `agy` `AGY_CLI_DISABLE_AUTO_UPDATE=true`
  (wartość `1` nie działa). Pliki w `/usr/local/bin` należą do `root`, więc `agy update` jako `agent` odmawia zapisu.
- **Podbicie wersji:** zmiana `ARG <ID>_VERSION` i sumy (oraz `<ID>_URL`, jeśli jest) w jednym commicie z ticketem;
  na próbę bez commita — `docker build --build-arg <ID>_VERSION=… --build-arg <ID>_SHA256=… …`.

## Testy

- `python -m pytest tests/test_tool_pins.py -q` — konwencja pinów w `docker/*.Dockerfile`, bez Dockera.
- `python -m pytest tests/test_appliance_config.py tests/test_migrate_host_profile.py -q` — konfiguracja appliance
  (parsowanie plików, `entrypoint.sh` przez `bash` na katalogu tymczasowym) i migracja, bez Dockera.
- `sh docker/run-tests.sh` — komplet `pr-safe` w kontenerze `--network none`.
