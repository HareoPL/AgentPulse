# ⚡ AgentPulse (AGP)

> **Pulpit Kontrolny, Orkiestrator Zadań i Izolowane Środowisko Wykonawcze dla Orkiestry Agentów AI oraz Zespołów Inżynierskich.**

AgentPulse to lekkie, deterministyczne narzędzie nadzorujące stan projektów, płotów zadań oraz autonomicznych agentów AI (Google Antigravity `agy`, Claude Code `claude`). Zaprojektowane zgodnie z rygorem **Standardu 1.8.5** oraz architekturą **Zero External Dependencies** (Decyzja D-01).

---

## 📋 Spis treści
- [Główne Funkcje](#-główne-funkcje)
- [Architektura i Zależności (D-01)](#-architektura-i-zależności-d-01)
- [Stany Cyklu Życia Zadań](#-stany-cyklu-życia-zadań)
- [Demon Nadzorujący DAG (TaskDaemon)](#-demon-nadzorujący-dag-taskdaemon)
- [Konfiguracja (agentpulse.json)](#-konfiguracja-agentpulsejson)
- [REST API i WebSocket](#-rest-api-i-websocket)
- [Konteneryzacja Docker Appliance (Linux)](#-konteneryzacja-docker-appliance-linux)
- [Wbudowany Web Terminal (xterm.js + PTY)](#-wbudowany-web-terminal-xtermjs--pty)
- [Uruchomienie Lokalne na Hoście](#-uruchomienie-lokalne-na-hoście)
- [Testy i Weryfikacja Jakości](#-testy-i-weryfikacja-jakości)

---

## 🚀 Główne Funkcje

1. **Wielo-repozytoryjny Monitor w Czasie Rzeczywistym:**
   - Ciągłe skanowanie stanu drzew roboczych Git, branchy zadaniowych i izolowanych katalogów `.worktrees/`.
   - Zapis metryk do bazy SQLite w wymuszonym trybie WAL (`PRAGMA journal_mode=WAL;`), co zapobiega blokadom współbieżnego odczytu i zapisu (Decyzja D-02).
2. **Płoty Zadań (Task Fences):**
   - Ścisła kontrola uprawnień agentów poprzez pliki `docs/tasks/AGP-NNN.md` (sekcja `## Dozwolone ścieżki`).
   - Ochrona przed niekontrolowanymi modyfikacjami plików spoza zakresu ticketu wymuszana przez bramkę gita `commit-msg`.
3. **Autonomiczny Dyspozytor DAG (`TaskDaemon`):**
   - Samodzielne badanie zależności zadań (`depends_on`), blokad (`is_blocked`), cykli w grafie oraz kolizji ścieżek (`path_conflicts_with`).
   - Automatyczne uruchamianie gotowych zadań w tle (tryb sekwencyjny lub współbieżny `worktree`).
4. **Pancerny Launcher Agentów i Planera Second Brain:**
   - Uruchamianie agentów CLI z wstrzykiwaniem ról (`architect-planner`, `fw-core-developer`, `python-backend-developer`, `devops-docker-engineer`, etc.).
   - Quick Capture: skrzynka pomysłów z zapisem do `work/<PROJEKT>/inbox/` i kopiowaniem promptów planowania.
5. **Deterministyczny Odbiór Techniczny (Sign-off) bez udziału AI:**
   - Weryfikacja 4 pytań seniora (`zmieniono`, `zmierzono`, `nie_uruchomiono`, `co_by_to_obaliło`) i automatyczny commit z podpisem człowieka.
   - Automatyczny rebase gałęzi zadaniowej, bezstratne scalanie semantyczne `CHANGELOG.md` i `backlog.md` oraz bezpieczny kod 409 w razie konfliktu w kodzie produkcyjnym.
6. **Wbudowany Web Terminal Agenta Zarządcy (xterm.js + PTY):**
   - Pełnoekranowy terminal dostępny pod adresem `/terminal` bezpośrednio w przeglądarce, połączony dwukierunkowym mostkiem WebSocket z pseudo-terminalem Linuksa.

---

## 🛠 Architektura i Zależności (D-01)

AgentPulse został zbudowany w oparciu o nadrzędną zasadę **Zero Zewnętrznych Zależności**:
- **Backend (`src/`):** Czysty Python 3.10+ korzystający wyłącznie z biblioteki standardowej (`http.server`, `socket`, `sqlite3`, `subprocess`, `pty`, `termios`, `fcntl`, `json`, `threading`). Brak frameworków typu Flask, FastAPI, Django czy aiohttp.
- **Frontend (`web/`):** Czysty HTML5, nowoczesny CSS3 (zmienne CSS, Flexbox/Grid, responsywność) oraz Vanilla JavaScript bez bundlerów (Webpack/Vite), bez Node.js i bez zależności npm na etapie uruchomienia.
- **Offline-First:** Statyczne zasoby terminala (`xterm.js`, `xterm-addon-fit.js`, `xterm.css`) są osadzone bezpośrednio w repozytorium w katalogu `web/vendor/xterm/`. Aplikacja działa w 100% bez dostępu do sieci zewnętrznej.
- **Zależności deweloperskie (wyłącznie do uruchamiania testów):**
  - `pytest` (harness testowy)
  - `jsonschema` (walidacja kontraktu maszynowego `pulse-api.json`)

---

## 🔄 Stany Cyklu Życia Zadań

Cykl życia zadania w AgentPulse jest ściśle deterministyczny i odzwierciedla realny postęp prac:

```
[Backlog] ──> NEED_FENCE ──> FENCED ──> IN_PROGRESS ──> READY_FOR_REVIEW ──> CLOSED
```

| Status | Znaczenie w systemie | Gdzie widoczny / Warunek wejścia |
|---|---|---|
| `NEED_FENCE` | Zadanie zdefiniowane w `docs/plans/backlog.md`, lecz brak pliku płotu `docs/tasks/AGP-NNN.md`. | Wymaga przygotowania płotu przez Planera lub człowieka. |
| `FENCED` | Plik płotu `docs/tasks/AGP-NNN.md` istnieje, zdefiniowano dozwolone ścieżki i rolę agenta, zadanie nie jest jeszcze realizowane. | Gotowe do uruchomienia przez człowieka lub Demona DAG. |
| `IN_PROGRESS` | Zadanie zostało uruchomione; istnieje aktywne drzewo robocze w `.worktrees/` lub lokalny branch `feat/AGP-NNN-...`, lecz agent nie wykonał jeszcze commita implementacyjnego (`has_implementation_commits = False`). | Formularz odbioru w GUI jest zablokowany (agent w trakcie pracy). |
| `READY_FOR_REVIEW` | W historii gałęzi pojawiły się commity implementacyjne ze stopką `Refs: AGP-NNN`. Agent ukończył pracę, kod oczekuje na weryfikację i testy. | Formularz odbioru w GUI jest aktywny. Człowiek weryfikuje diff i zatwierdza odbiór. |
| `CLOSED` | Zadanie odebrane przez człowieka. Gałąź została zrebase'owana i zmerge'owana do `main`, worktree usunięte, wpis w `backlog.md` zaktualizowany na `ZAMKNIĘTY`. | Zadanie zarchiwizowane, brak blokad kolizji ścieżek. |

---

## 🤖 Demon Nadzorujący DAG (TaskDaemon)

Demon (`src/daemon.py`) odpowiada za autonomiczną koordynację prac agentów w tle, zgodnie z konfiguracją w `daemon_control.json`:

### Parametry sterujące (`daemon_control.json`):
- `mode`:
  - `"manual"` – dyspozytor jest wstrzymany; agentów uruchamia człowiek ręcznie z interfejsu.
  - `"auto"` – demon samodzielnie uruchamia agentów dla wolnych, odblokowanych zadań z grafu DAG.
- `global_pause`: `true` / `false` – natychmiastowy globalny wyłącznik bezpieczeństwa wstrzymujący dyspozycję.
- `poll_interval_sec`: częstotliwość badania stanu repozytoriów w sekundach (domyślnie `5`).
- `repositories`: konfiguracja per repozytorium:
  - `execution_mode`:
    - `"sequential"` – maksymalnie 1 agent naraz (`max_concurrent_agents: 1`), wymagane czyste drzewo robocze.
    - `"worktree"` – równoległe uruchamianie agentów w niezależnych worktree (`.worktrees/`) do zadanego limitu `max_concurrent_agents`, z automatyczną weryfikacją braku kolizji ścieżek (`path_conflicts_with`).

Sterowanie demonem odbywa się na żywo z poziomu zakładki **⚡ Demon** w panelu ustawień GUI lub przez API `POST /api/daemon/control`.

---

## ⚙️ Konfiguracja (agentpulse.json)

Główny plik konfiguracyjny aplikacji w katalogu głównym projektu:

```json
{
  "repositories": ["."],
  "discover_directories": ["/workspace"],
  "scan_interval_seconds": 60,
  "default_ai_tool": "agy",
  "default_model": "gemini-3.8-flash-high",
  "agent_mode": "accept-edits",
  "effort": "high",
  "interactive": true,
  "sandbox": false,
  "skip_permissions": false,
  "host": "127.0.0.1",
  "port": 8765
}
```

- `repositories`: lista jawnych ścieżek do monitorowanych repozytoriów Git.
- `discover_directories`: katalogi nadrzędne przeszukiwane automatycznie w poszukiwaniu projektów z folderem `.git`. Brak klucza ⇒ katalog z `AGENTPULSE_WORKSPACE_ROOT`, a katalog główny systemu plików jest pomijany.
- `default_ai_tool`: preferowane narzędzie CLI (`agy` – Google Antigravity, `claude` – Claude Code).
- `default_model`: domyślny model AI przekazywany flagą `--model`.
- `effort`: poziom myślenia modelu (`low`, `medium`, `high`, `xhigh`, `max`).

---

## 🌐 REST API i WebSocket

Granice komunikacyjne są zdefiniowane i zwalidowane maszynowym kontraktem JSON Schema ([`contracts/pulse-api.json`](contracts/pulse-api.json)).

### Główne Endpointy REST:
| Metoda | Ścieżka | Opis |
|---|---|---|
| `GET` | `/api/pulse` | Zwraca pełny stan monitorowanych repozytoriów, metryki, zadania, nawyki seniora i odstępstwa. |
| `GET` | `/api/tasks/{repo}/{ticket}` | Pobiera szczegóły płotu zadania, dozwolone ścieżki i sekcję odbioru. |
| `POST` | `/api/tasks/{repo}/{ticket}/signoff` | Deterministyczny odbiór zadania (zapis pytań odbioru, rebase, merge, cleanup). |
| `POST` | `/api/tasks/{repo}/{ticket}/cleanup-worktree` | Bezpieczne usunięcie odizolowanego drzewa roboczego `.worktrees/`. |
| `POST` | `/api/tasks/{repo}/launch-planner` | Uruchomienie Planera Second Brain w interaktywnej sesji CLI. |
| `POST` | `/api/tasks/{repo}/{ticket}/launch-agent` | Izolacja zadania w worktree i start okna agenta wykonawczego. |
| `GET` / `POST` | `/api/ideas/{repo}` | Odczyt i szybki zapis notatek / szkiców do skrzynki pomysłów Quick Capture. |
| `DELETE` | `/api/ideas/{repo}/{idea_id}` | Usunięcie pomysłu ze skrzynki. |
| `GET` | `/api/daemon/status` | Raport bieżącego stanu demona, trybu i statystyk współbieżności. |
| `POST` | `/api/daemon/control` | Aktualizacja parametrów `daemon_control.json` (auto/manual, pauza, limity). |
| `GET` | `/api/config` | Pobranie globalnej konfiguracji `agentpulse.json`. |
| `POST` | `/api/config` | Zapis zaktualizowanej konfiguracji `agentpulse.json`. |
| `GET` | `/api/models/available` | Dynamiczne wykrywanie dostępnych modeli dla danego narzędzia CLI (`agy models`). |
| `GET` | `/api/terminal/status` | Odczyt dostępności pseudo-terminala PTY, platformy OS i aktywnych sesji. |

### Mostek WebSocket:
| Protokół | Ścieżka | Opis |
|---|---|---|
| `WS` | `/ws/terminal` | Dwukierunkowy mostek WebSocket PTY (RFC 6455) łączący przeglądarkę z interaktywną powłoką Linuksa w kontenerze. |

---

## 🐳 Konteneryzacja Docker Appliance (Linux)

Docker Appliance przenosi całe środowisko AgentPulse oraz agentów do odizolowanego kontenera Linuksowego, chroniąc system operacyjny gospodarza (Windows) przed przypadkową modyfikacją plików systemowych.

### 1. Uruchomienie Appliance w tle:
```bash
docker compose -f docker/docker-compose.yml up --build -d
```
Kontener:
- Buduje obraz na bazie `python:3.12-slim-bookworm` (multi-stage build).
- Montuje katalog roboczy gospodarza: `${WORKSPACE_ROOT:-C:/.Code/0_AI_Workspace}:/workspace`.
- Montuje konfigurację Gita: `~/.gitconfig:/root/.gitconfig:ro`.
- Nie wystawia portu aplikacji na hoście (serwer dostępny w sieci compose na `8765` za reverse proxy `agentpulse-proxy` na portach `80` i `443` z HTTPS i wewnętrznym CA; przed pierwszym `up` wymagane są `.apcfg/proxy/proxy.env` i `public_origin` w `.apcfg/agentpulse.json` — zobacz [„Dostęp z LAN przez HTTPS”](docker/README.md#dostęp-z-lan-przez-https-d-19-agp-105)).

### 2. Sprawdzenie stanu i logów:
```bash
# Stan kontenera
docker compose -f docker/docker-compose.yml ps

# Podgląd logów na żywo
docker compose -f docker/docker-compose.yml logs -f
```

### 3. Zatrzymanie Appliance:
```bash
docker compose -f docker/docker-compose.yml down
```

---

## 💻 Wbudowany Web Terminal (xterm.js + PTY) & Herder Multi-Agent Grid (Tmux)

Pod adresem `https://<adres publiczny>/terminal` (przez reverse proxy Caddy) dostępny jest pełnoekranowy terminal zintegrowany z Agentem Zarządcą (Herder TUI) oraz wielookienną siatką kafelków **Herder Multi-Agent Grid** opartą o `tmux`:

- **Interaktywny Pulpit Herdera (Supervisor TUI):** Po wejściu pod `/terminal` użytkownik natychmiast widzi pulpit Agenta Zarządcy z podglądem na żywo:
  - Aktualny stan Demona DAG (`AUTO` / `MANUAL`, pauza, interwał próbkowania).
  - Aktywni Workerzy pracujący w drzewach roboczych git worktree (`IN_PROGRESS`).
  - Kolejka zadań oczekujących na odbiór techniczny człowieka (`READY_FOR_REVIEW`).
  - Kolejne odblokowane zadania w grafie DAG (`FENCED`).
- **Wielookienna Siatka Kafelków Herdera (Tmux Grid):**
  - **Pełna obsługa myszy (`mouse on`):** Bezpośrednie klikanie w kafelki w xterm.js w celu aktywacji, płynna zmiana rozmiaru paneli przeciąganiem ramki, zaznaczanie i kopiowanie tekstu.
  - **Ergonomiczna nawigacja bez prefiksu (`Alt + Strzałki`):** Płynne przeskakiwanie między kafelkiem Nadzorcy a pracującymi Workerami za pomocą skrótów `Alt+Left`, `Alt+Right`, `Alt+Up`, `Alt+Down`.
  - **Szybkie powiększanie kafelka (`Alt + Z`):** Przełączanie aktywnego panelu w tryb pełnoekranowy i z powrotem.
  - **Pasek narzędziowy siatki w Web Terminalu:** Przyciski szybkiego przełączania układów: `[🪟 Siatka 2x2]`, `[═ Układ Poziomy]`, `[║ Układ Pionowy]`, `[🔍 Powiększ Kafelek (Alt+Z)]`.
  - **Automatyczny cykl życia kafelków (Lifecycle Sync):** Uruchomienie workera w worktree automatycznie otwiera nowy kafelek w sesji `herder-grid` z tytułem ticketa i wyrównuje siatkę (`tiled`). Odebranie i zamknięcie zadania automatycznie zamyka kafelek workera.
- **Sterowanie i nawigacja w Herder TUI:**
  - `[1]` / `Enter`: Odświeżenie stanu demona i zadań.
  - `[2]`: Przełączenie trybu Demona DAG (`Auto` ↔ `Manual`) w locie przez REST API.
  - `[3]`: Wstrzymanie / Wznowienie pracy Demona DAG (`global_pause`).
  - `[4]` / `bash`: Natychmiastowe uruchomienie podpowłoki Bash (`/bin/bash`). Wpisanie `exit` w konsoli natychmiast przywraca pulpit Agenta Zarządcy!
  - `[5]` / `grid` (lub `g`): Wymuszenie natychmiastowego wyrównania siatki kafelków tmux (`tmux select-layout tiled`).
  - Bezpośrednie polecenia: Wpis spoza powyższych skrótów w wierszu `Herder>` (np. `git status`, `ls -la`) niczego nie uruchamia — pulpit pokazuje podpowiedź `Nieznane polecenie: '…'. Polecenia powłoki: [4/bash].` i po naciśnięciu Enter powraca do Herdera. Polecenia powłoki (także potoki i przekierowania) wpisuje się w podpowłoce z opcji `[4]` / `bash` (AGP-246).
  - Polecenie w kontenerze: Wewnątrz kontenera dostępny jest również globalny skrót `herder` (`/usr/local/bin/herder`).
- **Obsługa skrótów i schowka:** Wklejanie ze schowka przyciskiem **[📋 Wklej]** lub standardowym skrótem klawiaturowym.
- **Dynamiczna geometria (Resize):** Zmiana rozmiaru okna przeglądarki wysyła komunikat WebSocket `{"type": "resize", "cols": N, "rows": M}`, który natychmiast przestawia rozmiar okna PTY w Linuksie przez `fcntl.ioctl(fd, termios.TIOCSWINSZ, ...)`.
- **Wskaźnik statusu:** Dolny pasek informuje o stanie połączenia (🟢 Połączono / 🔴 Rozłączono / 🟡 Łączenie) oraz umożliwia natychmiastowy restart sesji przyciskiem **[🔄 Restart Sesji]**.

---

## 🖥 Uruchomienie Lokalne na Hoście

Jeśli nie chcesz korzystać z Dockera, możesz uruchomić AgentPulse bezpośrednio w systemie gospodarza:

```bash
# Uruchomienie z domyślnym portem 8765 i skanowaniem bieżącego katalogu
python src/server.py

# Uruchomienie z jawną ścieżką do repozytoriów i innym portem
python src/server.py --port 8765 --repos C:/.Code/0_AI_Workspace/AgentPulse --discover C:/.Code/0_AI_Workspace
```
Otwórz w przeglądarce: [http://localhost:8765](http://localhost:8765)

---

## 🧪 Testy i Weryfikacja Jakości

Projekt podlega nienaruszalnym zasadom Standardu 1.8.5. Wszystkie testy działają w trybie `offline-first` bez konieczności połączenia z internetem:

```bash
# Uruchomienie pełnego zestawu testów jednostkowych i integracyjnych
python -m pytest tests/ -q

# Uruchomienie testów parzystości kontraktu maszynowego
python -m pytest tests/contract/test_pulse_contract.py -v

# Uruchomienie testów mostka terminala PTY i WebSocket
python -m pytest tests/test_terminal_pty.py -v
```
