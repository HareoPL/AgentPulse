# `docker/` — AgentPulse Docker Appliance i harnessy testowe

| Plik | Cel |
|---|---|
| `appliance.Dockerfile`, `docker-compose.yml` | obraz aplikacji (bez portu na hoście, z klientem `docker`/`docker compose`) oraz stos z reverse proxy Caddy (GUI pod `https://<adres publiczny>/`) i laboratorium sond `lab` (`sysbox-runc`, D-27) |
| `Caddyfile` | konfiguracja reverse proxy Caddy z wewnętrznym CA (`tls internal`, H1/H2, `default_sni`) |
| `proxy.env.example` | wzór `<WORKSPACE_ROOT>/.apcfg/proxy/proxy.env` (`AGENTPULSE_PUBLIC_HOST`) |
| `entrypoint.sh` | bootstrap `.apcfg/` przy starcie — tylko brakujące pliki z `defaults/apcfg/` |
| `serve.sh`, `serve_support.py` | pętla nadzorująca serwer w kontenerze (przeładowanie bez restartu kontenera, zapis `.apcfg/server_restarts.jsonl`, strona awaryjna 503) |
| `defaults/apcfg/` | wartości domyślne stanu w obrazie (konfiguracja Herdr, szablon sekretów, `mcp/`) |
| `selftest.Dockerfile`, `test.Dockerfile`, `run-tests.sh`, `run-tests.ps1` | testy `pr-safe` bez sieci |
| `.tmux.conf` | konfiguracja tmux (w kontenerze `/etc/tmux.conf`) |
| `env.example` | wzór `docker/.env` (`WORKSPACE_ROOT`, `APPLIANCE_PROFILES`, opcjonalne limity `AGENTPULSE_*` oraz `LAB_*`) |
| `profiles/` | opcjonalne profile instalowane przy budowie obrazu (D-25, np. `gui-test.sh`) |

## Zasada: `.apcfg/` jedynym katalogiem stanu (D-10, AGP-038)

Kontener jest **jednorazowy**: `docker compose down`, przebudowa obrazu albo usunięcie kontenera niczego nie gubią.
Cały stan aplikacji i agentów leży w `<WORKSPACE_ROOT>/.apcfg/`:

| Ścieżka | Zawartość |
|---|---|
| `.apcfg/agentpulse.json`, `ai_runtime.json`, `daemon_control.json`, `quick_actions.json`, `agentpulse.db`, `server_restarts.jsonl` | stan AgentPulse i dziennik restartów serwera (ostatnie 200 wierszy) |
| `.apcfg/home/` | `HOME` użytkownika `agent` (uid/gid 1000): `.claude.json`, `.claude/`, `.gemini/`, `.config/herdr/`, `.gitconfig` |
| `.apcfg/secrets.env` | klucze API (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`) — opcjonalny `env_file` |
| `.apcfg/instance_token` | sekret instancji do logowania w GUI i API (D-19, AGP-104) — patrz „Logowanie sekretem instancji” |
| `.apcfg/proxy/` | `proxy.env` (adres publiczny), `data/` (CA i certyfikaty), `config/` (Caddy); niewidoczny w kontenerze aplikacji (`tmpfs`, AGP-105) |
| `.apcfg/mcp/` | konfiguracje MCP per uruchomienie |

- Jedyne montowanie danych to `${WORKSPACE_ROOT}:/workspace` (+ kod aplikacji `ro`) dla `agentpulse` oraz `${WORKSPACE_ROOT}/.apcfg/proxy:/srv/proxy` (i `Caddyfile:ro`) dla `proxy` (w kontenerze aplikacji `.apcfg/proxy` przykrywa pusty `tmpfs`). Profil użytkownika hosta
  (`~/.claude.json`, `~/.claude`, `~/.gemini`, `~/.config`, `~/.gitconfig`) **nie** jest montowany; brak trwałych nazwanych wolumenów — jedyny wolumen top-level `lab-certs` (`type: tmpfs`, `device: tmpfs`, `16m`, montowany `:ro` w `agentpulse` jako `/run/lab-certs`) istnieje wyłącznie w RAM i znika przy `docker compose down` (D-27).
- Cache poza `.apcfg`: `XDG_CACHE_HOME=/tmp/cache`, `npm_config_cache=/tmp/npm`. Gniazdo Herdr:
  `HERDR_SOCKET_PATH=/workspace/.apcfg/home/.config/herdr/herdr.sock`.
- `entrypoint.sh` przy każdym starcie: tworzy brakujące pliki z `/app/defaults/apcfg/` (istniejący plik nigdy nie
  jest nadpisywany; szablon `secrets-env.template` ląduje jako `.apcfg/secrets.env`), jednorazowo (znacznik
  `.apcfg/home/.config/herdr/.agentpulse-integration-<nazwa>`) wykonuje `herdr integration install claude` /
  `antigravity-cli`, a `git config --global user.name/email` ustawia z kluczy `git_user_name` / `git_user_email`
  w `.apcfg/agentpulse.json`, jeśli są (zapis tylko przy różnicy).
- Poza `.apcfg` w pliku `docker/.env` (poza gitem, tworzonym z wzoru `docker/env.example`: `cp docker/env.example docker/.env`)
  leży wymagana zmienna `WORKSPACE_ROOT` (brak zmiennej ⇒ `docker compose config` kończy się błędem
  `Ustaw WORKSPACE_ROOT w docker/.env`) oraz opcjonalne zmienne: `APPLIANCE_PROFILES` do budowy obrazu (D-25),
  `AGENTPULSE_MEM_LIMIT` (domyślnie `12g`) i `AGENTPULSE_PIDS_LIMIT` (domyślnie `4096`) dla kontenera aplikacji (AGP-107)
  oraz `LAB_MEM_LIMIT` (`4g`), `LAB_CPUS` (`2`), `LAB_PIDS_LIMIT` (`1024`) i `LAB_DISK_LIMIT` (`2g`) dla laboratorium `lab` (AGP-124).

## Logowanie sekretem instancji (D-19, AGP-104)

Każde żądanie do `/api/` i `/ws/terminal` wymaga zalogowania; strony `web/` (w tym `login.html`) są publiczne.

- **Gdzie jest sekret:** serwer przy pierwszym starcie tworzy `/workspace/.apcfg/instance_token` (na hoście
  `<WORKSPACE_ROOT>/.apcfg/instance_token`) z prawami `0600`; kolejne starty czytają ten sam plik bez zmiany.
  Wartość sekretu nie trafia do logów ani do odpowiedzi API — log `agentpulse.security` podaje tylko ścieżkę pliku.
- **Pierwsze logowanie:** otwórz `https://<adres publiczny>/` (z hosta albo innego urządzenia w LAN) — przeglądarka
  przechodzi na `/login.html`; wklej zawartość pliku sekretu (np. `cat <WORKSPACE_ROOT>/.apcfg/instance_token`).
  Serwer ustawia cookie sesji `ap_session` (`HttpOnly; Secure; SameSite=Strict`). Sesje żyją w pamięci procesu:
  restart kontenera = ponowne logowanie.
- **Klienci bez przeglądarki** (np. pulpit Zarządcy `herder_tui`, sondy w kontenerze aplikacji) łączą się w kontenerze
  pod `http://localhost:8765` z nagłówkiem `Authorization: Bearer <sekret>`; `herder_tui` czyta sekret z
  `.apcfg/instance_token` przestrzeni roboczej sam. Z hosta `http://localhost:8765` nie działa (brak publikacji portu).
- **Rotacja sekretu:** usuń `<WORKSPACE_ROOT>/.apcfg/instance_token` i zrestartuj kontener aplikacji
  (`docker compose -f docker/docker-compose.yml restart agentpulse`); powstaje nowy sekret, a wszystkie sesje wygasają.
- **Dostęp z LAN wyłącznie przez HTTPS (D-19, AGP-105):** aplikacja nie ma portu na hoście i przyjmuje ruch
  z zewnątrz wyłącznie przez reverse proxy Caddy (`80` → `308` na `443`, `443` → HTTPS). Nadal działa straż
  nagłówków `Host` i `Origin`: dozwolony `Origin` to `public_origin` (`https://<adres>`) w `.apcfg/agentpulse.json`
  (API go nie zapisuje, zmiana wymaga restartu); żądanie z obcym `Host` dostaje od Caddy pustą odpowiedź albo od
  aplikacji 403 `forbidden_host`, a z obcym `Origin` — 403 `forbidden_origin`.

## Dostęp z LAN przez HTTPS (D-19, AGP-105)

Reverse proxy `agentpulse-proxy` (`caddy:2.11.9-alpine` przypięty digestem SHA-256) wystawia porty `80` (przekierowanie
308 na HTTPS) oraz `443` (HTTP/1.1 i HTTP/2, bez HTTP/3) i przekazuje ruch do `agentpulse:8765` wewnątrz sieci compose
z certyfikatem wystawianym przez wewnętrzne CA Caddy (`tls internal`).

- **Wybór adresu (jeden adres publiczny):** ten sam adres wpisujesz w `.apcfg/proxy/proxy.env`
  (`AGENTPULSE_PUBLIC_HOST=<adres>`) oraz jako `"public_origin": "https://<adres>"` w `.apcfg/agentpulse.json`.
  Zalecana jest nazwa (np. `agentpulse.lan`), jeśli router pozwala dopisać lokalny wpis DNS; w przeciwnym razie użyj
  adresu IP ze stałą rezerwacją DHCP (telefony nie mają pliku `hosts`, więc sama nazwa bez DNS w routerze nie
  zadziała). Origin jest jeden — drugi adres nawet z `trusted_hosts` przejdzie `Host`, ale dostanie `403 forbidden_origin`
  dla `POST`, `DELETE` i `/ws/terminal`.
- **Pierwsze uruchomienie:**
  1. Utwórz `<WORKSPACE_ROOT>/.apcfg/proxy/proxy.env` z wzoru `docker/proxy.env.example` i wpisz `AGENTPULSE_PUBLIC_HOST=<adres>`.
     Na **Linuksie** katalog `.apcfg/proxy/` musi należeć do `uid/gid 1000`:
     `install -d -m 0700 -o 1000 -g 1000 <WORKSPACE_ROOT>/.apcfg/proxy`
     (przy innym właścicielu proxy `1000:1000` nie zapisze `data/` i restartuje się w pętli, a migracja `entrypoint.sh`
     go nie naprawi, bo w kontenerze aplikacji ten katalog przykrywa `tmpfs`).
  2. Dopisz `"public_origin": "https://<adres>"` do `<WORKSPACE_ROOT>/.apcfg/agentpulse.json`.
  3. Uruchom stos: `docker compose -f docker/docker-compose.yml up -d`.
  Brak `.apcfg/proxy/proxy.env` zatrzymuje pełne `docker compose up` komunikatem z pełną ścieżką pliku (`required: true`)
  przed utworzeniem kontenerów; pusta wartość `AGENTPULSE_PUBLIC_HOST=` kończy Caddy kodem `1`. Samą aplikację (tylko do
  użytku wewnątrz kontenera) uruchamia `docker compose -f docker/docker-compose.yml up -d agentpulse`.
- **Certyfikat główny CA i odcisk SHA-256:** certyfikat główny leży na hoście w
  `<WORKSPACE_ROOT>/.apcfg/proxy/data/caddy/pki/authorities/local/root.crt`. Przed zaufaniem porównaj na urządzeniu
  odcisk SHA-256:
  ```sh
  openssl x509 -in <WORKSPACE_ROOT>/.apcfg/proxy/data/caddy/pki/authorities/local/root.crt -noout -fingerprint -sha256
  ```
- **Instalacja zaufania certyfikatu CA na urządzeniach:**
  - **Windows:** `certutil -user -addstore Root <WORKSPACE_ROOT>/.apcfg/proxy/data/caddy/pki/authorities/local/root.crt`
    (Edge i Chrome korzystają z magazynu Windows; Firefox wymaga włączenia `security.enterprise_roots.enabled` w
    `about:config` albo zaimportowania `root.crt` do własnego magazynu; `curl` Windows korzysta z magazynu systemu bez `--cacert`).
  - **Android:** Ustawienia → Zabezpieczenia (lub Prywatność i bezpieczeństwo) → Szyfrowanie i dane logowania →
    Zainstaluj certyfikat → Certyfikat CA → wskaż plik `root.crt`.
  - **iOS / iPadOS:** prześlij `root.crt` na urządzenie i zainstaluj profil w Ustawieniach, a następnie w Ustawieniach →
    Ogólne → To urządzenie → Ustawienia zaufania certyfikatów włącz pełne zaufanie dla certyfikatu głównego.
  - **Linux:** skopiuj `root.crt` jako `/usr/local/share/ca-certificates/agentpulse-caddy-root.crt` i wykonaj
    `sudo update-ca-certificates`.
- **Cykl życia, zmiana adresu, migracja i rotacja CA:**
  - Certyfikat główny Caddy jest ważny ~10 lat (`CA:TRUE, pathlen:1`), pośredni 7 dni, liścia 12 h — pośredni i liścia
    są odnawiane automatycznie przez działający kontener `proxy`.
  - **Zmiana adresu / migracja** (np. przeniesienie na Linux): wpisz nowy adres do `.apcfg/proxy/proxy.env` i
    `public_origin` w `.apcfg/agentpulse.json`, a potem zrestartuj stos. Przenosząc `.apcfg/proxy/data/` razem z resztą
    `.apcfg/`, zachowujesz ten sam urząd CA — urządzenia nadal mu ufają bez ponownej instalacji `root.crt`.
  - **Rotacja CA:** usuń zawartość `<WORKSPACE_ROOT>/.apcfg/proxy/data/` i wykonaj
    `docker compose -f docker/docker-compose.yml restart proxy`, a następnie zaufaj nowemu `root.crt` na urządzeniach.
- **Klucz CA ukryty przed agentami i granica ochrony:** certyfikat główny Caddy nie ma ograniczeń nazw, więc posiadacz
  `root.key` mógłby wystawiać zaufane na urządzeniach Właściciela certyfikaty dla dowolnej domeny. Dlatego kontener
  `agentpulse` montuje na `/workspace/.apcfg/proxy` pusty `tmpfs` (`mode=0700`) — agenci w kontenerze aplikacji nie
  widzą klucza ani `proxy.env`. Świadome ograniczenie do D-21 (S-13): `proxy` działa pod tym samym `uid/gid 1000` co
  użytkownik `agent`, więc jedyną barierą w kontenerze aplikacji jest `tmpfs`; agent ma też dostęp do plików repozytorium
  (w tym `docker/docker-compose.yml`) przed kolejnym `docker compose up` Właściciela. Log bezpieczeństwa
  `agentpulse.security` zapisuje adres IP kontenera `proxy` w sieci compose zamiast adresu urządzenia w LAN.

## Utwardzenie i limity (AGP-107)

Usługa `agentpulse` w `docker/docker-compose.yml` działa z tym samym zestawem izolacji co `proxy` oraz z limitem
zasobów i procesem `init`:

- `user: "1000:1000"` — pierwszy proces startuje od razu jako `agent` (bez fazy root); domyślny `docker compose exec agentpulse bash` działa jako `agent`;
- `init: true` — proces `docker-init` jako PID 1 zbiera osierocone procesy (zero zombie) i przekazuje `SIGTERM` do serwera (`docker stop` kończy kontener w ułamku sekundy z kodem 143 zamiast zabijać po ~10 s kodem 137);
- `cap_drop: [ALL]` i `security_opt: [no-new-privileges:true]` — brak uprawnień jądra (`CapEff: 0`) oraz blokada eskalacji uprawnień (`NoNewPrivs: 1`);
- `mem_limit: ${AGENTPULSE_MEM_LIMIT:-12g}` i `pids_limit: ${AGENTPULSE_PIDS_LIMIT:-4096}` — siatka bezpieczeństwa: błąd albo pętla w poleceniu agenta zatrzymuje wyłącznie kontener aplikacji, nie zabija reverse proxy `proxy` i nie zawiesza Dockera.

Zmiana limitów:
- **trwale przez `docker/.env`:** wpisz `AGENTPULSE_MEM_LIMIT` / `AGENTPULSE_PIDS_LIMIT` (puste = domyślne `12g` / `4096`)
  i odtwórz kontener aplikacji (bez przebudowy obrazu; kończy bieżące sesje Herdr):
  `docker compose -f docker/docker-compose.yml up -d agentpulse`
- **na żywo bez restartu** (obowiązuje do następnego `up`):
  `docker update --memory <M> --memory-swap <2×M> --pids-limit <N> agentpulse-appliance`

Naprawa praw pliku w działającym kontenerze wymaga `--privileged`, ponieważ `cap_drop: ALL` odbiera `CHOWN` także
poleceniu `docker exec -u 0`:
```sh
docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent <ścieżka>
```
Uwaga: podpowiedzi błędów w samej aplikacji do czasu ticketu `AGP-130` podają jeszcze polecenie bez `--privileged`,
które po `AGP-107` kończy się błędem `Operation not permitted`.

## Laboratorium sond (D-27, AGP-124)

Usługa `lab` (`container_name: agentpulse-lab`, przypięty digestem obraz `docker:29-dind`) pozwala uruchamiać
jednorazowe kontenery i próbne stosy `docker compose` wprost z kontenera `agentpulse-appliance` (np. z karty
Planisty albo wykonawcy `devops-docker-engineer`) bez dostępu do gniazda Dockera hosta, bez uprawnień `privileged`
i bez zapisywania stanu na dysku:

- **Izolacja `sysbox-runc`:** `lab` działa w `runtime: sysbox-runc` bez flagi `privileged`, bez publikacji `ports:`
  i bez żadnych montowań hosta, `/workspace` ani `/var/run/docker.sock`.
- **TLS i ulotny stan w RAM (D-10):** `hostname: lab` gwarantuje SAN dla nazwy `lab` w certyfikacie wygenerowanym
  przez `docker:29-dind` (`DOCKER_TLS_CERTDIR=/certs`). Certyfikaty trafiają do jedynego w stosie wolumenu top-level
  `lab-certs` (`driver: local`, `type: tmpfs`, `device: tmpfs`, `16m`), montowanego wyłącznie do odczytu
  (`lab-certs:/run/lab-certs:ro`) w `agentpulse`, gdzie zmienne `DOCKER_HOST=tcp://lab:2376`, `DOCKER_TLS_VERIFY=1`
  i `DOCKER_CERT_PATH=/run/lab-certs` łączą przypiętego klienta `docker` i wtyczkę `docker compose` z demonem `lab`.
  Katalog `/var/lib/docker` jest przykryty przez `tmpfs` z twardym limitem `LAB_DISK_LIMIT` (domyślnie `2g`, podzbiór
  pamięci RAM w `LAB_MEM_LIMIT` — domyślnie `4g`; pozostałe limity: `LAB_CPUS=2`, `LAB_PIDS_LIMIT=1024`, `logging:`
  `20m` × `5`).
- **Wydzielona sieć `lab_net` i brak `depends_on`:** `lab` jest podłączony wyłącznie do sieci `lab_net`, `proxy`
  wyłącznie do `default`, a `agentpulse` do obu sieci. Usługa `agentpulse` celowo nie ma `depends_on: lab`, więc
  odtworzenie laboratorium nie restartuje aplikacji ani kart workerów.
- **Przekazywanie plików zamiast `-v`:** z powodu izolacji nie działają bind-mounty `-v` ze ścieżkami z
  `agentpulse` / `/workspace` (demon `lab` nie widzi `/workspace`); pliki do sond przekazuje się przez `docker build`,
  `docker cp` albo `stdin`.
- **Weryfikacja i reset:** z kontenera `agentpulse` sprawdź połączenie poleceniami `docker version` oraz
  `docker ps -a` (pusta lista — kontenery hosta są niewidoczne). Pełny reset laboratorium (wyczyszczenie obrazów,
  kontenerów i certyfikatów w RAM bez restartu `agentpulse`):
  ```sh
  docker compose -f docker/docker-compose.yml up -d --force-recreate lab
  ```
- **Świadome granice ochrony:** usługa `lab` ma wyjście do sieci (egress na pobieranie obrazów bazowych) — pełny
  firewall egress jest planowany w S-18; do czasu piaskownicy agentów D-21 (S-13) zmienne `DOCKER_*` i katalog
  `/run/lab-certs` w `agentpulse` są współdzielone w ramach wspólnego `uid 1000` (Zarządca Z1 pozostaje odcięty białą
  listą `ap-read` z D-26).

## Jednorazowa migracja praw plików (uid 0 → `agent`)

`docker/docker-compose.yml` uruchamia usługę `agentpulse` od razu jako `agent` (`user: "1000:1000"`), więc przy
normalnym starcie przez compose **omija** fazę root w `entrypoint.sh` (nie wykonuje jednorazowej migracji właściciela
ani korekty praw `.worktrees`).

- **Natywny Linux (`uid/gid 1000`, pomiar `DZ-11`, AGP-124):** po migracji na natywny Linux usunięto z
  `docker/appliance.Dockerfile` wpis `git config --system --add safe.directory "*"` (zamyka resztę ryzyka `R4`) —
  repozytoria główne i drzewa `worktree` należące do `1000:1000` przechodzą `git status` i `git log` bez wyjątku
  `safe.directory`.
- **`exec` w compose:** `docker compose -f docker/docker-compose.yml exec agentpulse bash` działa domyślnie jako `agent`.
- **Faza root `entrypoint.sh` zostaje w obrazie dla `docker run` bez `--user`:**
  1. jeśli nie ma znacznika `.apcfg/.ownership_migrated` — wykonuje `find /workspace -xdev -uid 0 -exec chown -h 1000:1000 {} +`
     (tylko workspace, bez innych montowań; dowiązania symboliczne zmieniane same, nigdy ich cel), loguje liczbę plików
     i zapisuje znacznik;
  2. przechodzi na `agent` przez `setpriv --reuid 1000 --regid 1000 --init-groups` (bez `--reset-env` — `HOME`,
     `HERDR_SOCKET_PATH` i reszta ENV zostają) i dopiero wtedy wykonuje bootstrap `.apcfg` i polecenie kontenera.

Zmieniane są **wyłącznie metadane Linuksa** widoczne w kontenerze — pliki i uprawnienia po stronie Windows zostają
bez zmian. Ponowna migracja (np. po starej instalacji lub ręcznej pracy jako root): usuń `.apcfg/.ownership_migrated`
i uruchom jednorazowo fazę root przez `docker run` bez `--user`:
```sh
docker run --rm -v <WORKSPACE_ROOT>:/workspace agentpulse-appliance:latest true
```
Do naprawy praw wybranej ścieżki w działającym kontenerze użyj `docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent <ścieżka>`.

## Przekazanie AgentPulse innej osobie

1. Sklonuj repozytorium AgentPulse do katalogu workspace (obok innych repozytoriów).
2. `cp docker/env.example docker/.env` i wpisz `WORKSPACE_ROOT` (katalog workspace na hoście; opcjonalnie ustaw
   `AGENTPULSE_MEM_LIMIT` i `AGENTPULSE_PIDS_LIMIT` albo zostaw puste dla domyślnych `12g` i `4096`).
   **Linux:** cały `WORKSPACE_ROOT` (w tym pliki należące do `root` lub innego użytkownika hosta) musi należeć do
   `uid/gid 1000` **przed pierwszym `up`**, bo compose startuje aplikację od razu jako `agent` (np.
   `chown -R 1000:1000 <WORKSPACE_ROOT>`).
3. Przygotuj adres publiczny proxy i aplikacji (przed pierwszym `up`):
   - utwórz `<WORKSPACE_ROOT>/.apcfg/proxy/proxy.env` z wzoru `docker/proxy.env.example` i ustaw
     `AGENTPULSE_PUBLIC_HOST=<adres>` (na Linuksie katalog musi mieć właściciela `1000:1000`:
     `install -d -m 0700 -o 1000 -g 1000 <WORKSPACE_ROOT>/.apcfg/proxy`),
   - dopisz `"public_origin": "https://<adres>"` w `<WORKSPACE_ROOT>/.apcfg/agentpulse.json`.
4. `docker compose -f docker/docker-compose.yml up -d --build` — pierwszy start tworzy brakujące pliki `.apcfg/`
   z wartości domyślnych i generuje certyfikat CA w `.apcfg/proxy/data/`. Następnie zainstaluj `root.crt` na swoich
   urządzeniach (rozdział „Dostęp z LAN przez HTTPS”).
5. Imię i e-mail autora commitów: klucze `git_user_name` i `git_user_email` w `.apcfg/agentpulse.json`
   (pole w GUI Ustawień — osobny ticket), potem `docker compose -f docker/docker-compose.yml restart agentpulse`.
6. Opcjonalnie klucze API w `.apcfg/secrets.env`, potem `docker compose -f docker/docker-compose.yml up -d`.
7. Logowanie agentów — raz, w karcie Herdr kontenera (GUI `https://<adres publiczny>/` → terminal):
   - `claude` → `/login` i instrukcje na ekranie (token trafia do `.apcfg/home/.claude*`),
   - `agy` → logowanie wg komunikatu przy pierwszym uruchomieniu (stan w `.apcfg/home/.gemini/`).
   Po `docker compose down && docker compose up -d` logowanie zostaje.

**Nigdy nie przekazuj** (zawierają tokeny, sesje, klucze CA i dane osobowe): `.apcfg/home/`, `.apcfg/secrets.env`, `.apcfg/agentpulse.db`, `.apcfg/proxy/`.
Każda osoba loguje się własnym kontem i generuje własne CA.

## Przełączanie między wersjami obrazu

Każda wersja (gałąź, commit, rebase) buduje obraz pod tą samą nazwą `agentpulse-appliance:latest`. Bez `--build`
compose bierze ostatnio zbudowany obraz — także ze starszej wersji kodu (np. jeszcze z `USER agent` albo z montowaniem
profilu hosta). Dlatego przy przełączaniu wersji zawsze:

```sh
docker compose -f docker/docker-compose.yml up -d --build
```

## Restart serwera bez restartu kontenera (`serve.sh`)

Polecenie kontenera (`CMD` w `docker/appliance.Dockerfile`) uruchamia serwer przez pętlę `/app/docker/serve.sh`
(przy niezmienionym `ENTRYPOINT ["/app/docker/entrypoint.sh"]`), więc przeładowanie albo awaria procesu Pythona
**nie kończy kontenera** — `herdr server`, karty workerów, Planista i Zarządca pracują dalej.

- **Po odbiorze zmian w `src/`:** ponieważ `src/`, `web/` i `contracts/` są zamontowane bezpośrednio z repozytorium,
  wystarcza przeładowanie samego serwera zamiast restartu kontenera.
- **Zmiana w `docker/`** (np. `serve.sh`, `serve_support.py`, `entrypoint.sh`, `appliance.Dockerfile`) nadal wymaga
  przebudowy obrazu: `docker compose -f docker/docker-compose.yml up -d --build`.
- **Przeładowanie na żądanie przez REST (`POST /api/server/reload`, do AGP-161 bez przycisku w GUI):**
  ```sh
  docker compose -f docker/docker-compose.yml exec agentpulse \
    bash -c 'curl -sS -i -X POST -H "Authorization: Bearer $(cat /workspace/.apcfg/instance_token)" http://localhost:8765/api/server/reload'
  ```
  - brak trwającego odbioru, startu workera, próby QA ani skanu ⇒ `202 {"status": "ok", "reload": "scheduled"}`,
    serwer blokuje kolejne mutacje (`409 reload_pending`), wstrzymuje nowe zlecenia Demona/QA, domyka aktywne operacje
    (do `RELOAD_DRAIN_S = 30` s) i kończy się kodem `3`; `serve.sh` uruchamia nowy proces od razu.
  - trwa odbiór, start workera, próba QA albo skan ⇒ `409 server_busy` z listą `busy` (bez przerwania prac).
  - odczyt historii restartów i porównanie zatwierdzonego drzewa `HEAD:src`: `GET /api/server/restarts`.
- **Pętla, dziennik restartów i strona awaryjna 503:**
  - `serve.sh` mierzy czas przebiegu z dokładnością do milisekund (`EPOCHREALTIME`), przechwytuje `stderr` przez `tee`
    (czekając na jego zakończenie przed zapisem) i przekazuje `SIGTERM`/`SIGINT` do bieżącego potomka (serwera, przerwy
    albo strony awaryjnej), kończąc się kodem `0` (`docker stop` bez zabijania po 10 s).
  - każde zdarzenie (`reload`, `exit`, `failed_start`, `fallback`) jest dopisywane atomowo przez `docker/serve_support.py`
    (wyłącznie stdlib, bez importu `src/`) do `<WORKSPACE_ROOT>/.apcfg/server_restarts.jsonl` (retencja ostatnich 200
    wierszy). Pole `error` zawiera wyłącznie typ wyjątku i ścieżkę z numerem linii (np. `SyntaxError w src/server.py:123`),
    bez treści komunikatu wyjątku.
  - wyjście po przebiegu ≥ 10 s ⇒ restart po 1 s i zerowanie licznika; szybsze porażki zwiększają licznik i przerwę
    (`2 × licznik + 1` s); po 5 szybkich porażkach z rzędu pętla nie zamyka kontenera, lecz na porcie `8765` uruchamia
    stronę awaryjną **503** (`Retry-After: 60`, `Cache-Control: no-store`; HTML dla przeglądarki, JSON `server_down` dla
    `/api/*`; celowo bez straży D-19) na 60 s, po czym ją zatrzymuje i ponawia start serwera — po cofnięciu błędu na
    `main` serwer wraca sam.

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

## Przygotowanie hosta Linux (`install-host.sh`)

Skrypt `docker/install-host.sh` (biblioteka pomocnicza `docker/install-host-lib.sh`, piny wyłącznie hostowe w
`docker/host-versions.env`, piny `claude` i `agy` czytane z jednego źródła `docker/appliance.Dockerfile`) sprawdza
i instaluje przypięte wersje narzędzi na **Ubuntu 24.04 LTS (`noble`)** dla użytkownika z `uid=1000` i `gid=1000`
(`AGP-154`).

- **Kolejność z listy migracji (`secound-brain/info/MIGRACJA_LINUX.md`, SB-030):**
  1. instalacja czystego Ubuntu 24.04 LTS z pierwszym użytkownikiem `uid/gid 1000`,
  2. rozpakowanie lub sklonowanie repozytorium workspace,
  3. sprawdzenie stanu bez zmian w systemie: `docker/install-host.sh --check --with planner --with lab`,
  4. instalacja (opcjonalnie najpierw podgląd `--dry-run`): `docker/install-host.sh --with planner --with lab`,
  5. ponowne zalogowanie użytkownika (aby grupa `docker` była aktywna w bieżącej sesji),
  6. powtórne `docker/install-host.sh --check --with planner --with lab` (oczekiwany kod `0`),
  7. kroki ręczne spoza skryptu: logowanie `claude` / `agy`, tożsamość i poświadczenia gita, `docker compose up`, zapora i stały adres IP.
- **Profile (`--with <profil>`):**
  - **podstawowy** (zawsze): pakiety Ubuntu (`git`, `curl`, `ca-certificates`, `gnupg` — wersja co najmniej minimalna), pięć pakietów Docker Engine z repozytorium `download.docker.com` (`docker-ce`, `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin`, `docker-compose-plugin` — dokładne piny), wykrywanie pakietów kolidujących (`docker.io`, `docker-doc`, `docker-compose`, `docker-compose-v2`, `podman-docker`, `containerd`, `runc`, `docker-desktop`), grupa `docker` i weryfikacja trybu rootful;
  - **`planner`** (tylko `amd64`): `python3`, `python3-pytest`, `python3-jsonschema`, `nodejs`, `npm` (wersje minimalne z archiwum Ubuntu) oraz CLI `claude` i `agy` (dokładne wersje i sumy z `docker/appliance.Dockerfile`);
  - **`lab`**: `sysbox-ce` (`0.7.2`, wersja pakietu `dpkg` `0.7.2.linux`) z weryfikacją SHA-256 i odmową instalacji przy działających kontenerach (`sudo docker ps -q`; instalator pakietu restartuje Dockera, a oficjalna dokumentacja `nestybox/sysbox` zaleca wcześniejsze usunięcie istniejących kontenerów).
- **Kody wyjścia:** `0` = host gotowy (lub pomyślny `--dry-run`), `1` = brakujące/starsze składniki, kolizja pakietów, brak grupy `docker`, wykryty tryb `rootless`, odmowa użytkownika, konflikt źródeł APT (`docker.list` / inne `Signed-By`) lub błąd kroku, `2` = błąd opcji, niespełnione sprawdzenia wstępne (inny system/wersja/architektura, `root`, `uid/gid ≠ 1000`, nieudane `sudo -v`), niepoprawny format pinu lub niezgodna suma kontrolna / `integrity` / odcisk GPG.
- **Statusy tabeli `--check`:** `OK` (zgodna albo co najmniej minimalna dla pakietów Ubuntu), `NOWSZA` (wyższa od dokładnego pinu — zgłaszana, nie cofana, daje kod `0`), `NIESPRAWDZONO` (tryb demona przy braku `docker-ce`, braku grupy `docker` lub zatrzymanym demonie — daje kod `0`, nie liczy się jako błąd), `BRAK`, `STARSZA`, `GRUPA`, `KOLIZJA`, `ROOTLESS` (każdy daje kod `1`).
- **Wstrzymanie wersji (`apt-mark hold`) i podniesienie wersji:** po instalacji wszystkie pięć pakietów Dockera oraz `sysbox-ce` otrzymują `apt-mark hold`, aby `unattended-upgrades` nie zmieniało ich po cichu. Podniesienie wersji polega na zmianie pinu w repozytorium i ponownym uruchomieniu skryptu (`unhold` → instalacja → `hold`). Jeśli przebieg zostanie przerwany błędem między `unhold` a `hold`, ponowne uruchomienie skryptu dokończy instalację i ponownie nałoży `hold` na cały zestaw.
- **Pominięte rekomendacje `docker-ce`:** pakiety Dockera instalowane są z `--no-install-recommends`, aby wykluczyć `docker-ce-rootless-extras` oraz nieprzypięte dodatki. W efekcie pomijane są opcjonalne rekomendacje `pigz` i `xz-utils` (można je doinstalować osobno w razie potrzeby); `apparmor` jest obecny w Ubuntu 24.04 domyślnie.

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
| `DOCKER_CLI` | 29.10.1 | statyczne archiwum `https://download.docker.com/linux/static/stable/x86_64/docker-<wersja>.tgz` (wyłącznie binarka `docker/docker`), suma SHA-256 zweryfikowana w `AGP-124` |
| `DOCKER_COMPOSE_PLUGIN` | 5.8.0 | wydanie GitHub `docker/compose` (`docker-compose-linux-x86_64`), suma SHA-256 z oficjalnego `checksums.txt` |

- **Tylko `linux-x86_64`:** piny dotyczą jednej architektury; inna (`uname -m` ≠ `x86_64`) przerywa budowę komunikatem.
- **Samoaktualizacja wyłączona w obrazie:** Claude Code `DISABLE_AUTOUPDATER=1`, `agy` `AGY_CLI_DISABLE_AUTO_UPDATE=true`
  (wartość `1` nie działa). Pliki w `/usr/local/bin` należą do `root`, więc `agy update` jako `agent` odmawia zapisu.
- **Podbicie wersji:** zmiana `ARG <ID>_VERSION` i sumy (oraz `<ID>_URL`, jeśli jest) w jednym commicie z ticketem;
  na próbę bez commita — `docker build --build-arg <ID>_VERSION=… --build-arg <ID>_SHA256=… …`.

## Testy

- `python -m pytest tests/test_lab_config.py -q` — konfiguracja laboratorium sond `lab` (`sysbox-runc`, sieć `lab_net`, ulotny `lab-certs` `tmpfs`, piny klienta `docker` / `docker compose`, usunięcie `safe.directory` i dokumentacja D-27, bez Dockera).
- `python -m pytest tests/test_proxy_config.py -q` — konfiguracja reverse proxy Caddy, utwardzenie i limity `agentpulse`, `Caddyfile`, `proxy.env.example` i dokumentacja (bez Dockera).
- `python -m pytest tests/test_tool_pins.py -q` — konwencja pinów w `docker/*.Dockerfile`, bez Dockera.
- `python -m pytest tests/test_appliance_config.py -q` — konfiguracja appliance
  (parsowanie plików, `entrypoint.sh` przez `bash` na katalogu tymczasowym), bez Dockera.
- `sh docker/run-tests.sh` — komplet `pr-safe` w kontenerze `--network none`.
