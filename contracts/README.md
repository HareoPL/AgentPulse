# contracts/ — artefakty maszynowe czytane przez testy i bramki

Pliki w tym katalogu opisują kontrakt kodu produkcyjnego na granicach między komponentami i **zawsze jadą
z produktem**, bo czytają je testy parzystości, bramki pre-commit i generatory dokumentacji. To odróżnia je
od `docs/`, gdzie leży materiał dla człowieka, który nie bramkuje commita.

Zasada rozstrzygająca: czyta go bramka, test albo build → `contracts/`; czyta go wyłącznie człowiek → `docs/`.

## Kontrakty

| Plik | Co opisuje | Kto czyta (test parzystości) |
|---|---|---|
| `example-fields.json` (**PRZYKŁAD** — usuń po zbudowaniu własnych) | pola dzielone przez producenta C (`example/producer.h`) i konsumenta Python (`example/consumer.py`): id, jednostka na łączu, skala, rozmiar, atrybut; jedno zarejestrowane odstępstwo | `tests/contract/test_example_fields_parity.py` — regex po nagłówku C + import modułu Python; każde odstępstwo musi odpowiadać realnemu rozjazdowi |
| `pulse-api.json` | granica REST API `GET /api/pulse`: metryki skanera Git, stan płotów zadań, stopki commitów i integralność kontraktów; producent `src/server.py`, konsument `web/app.js` | `tests/contract/test_pulse_contract.py` — weryfikacja schematu JSON Schema i parzystości pól producenta i konsumenta |

Każdy kontrakt ma schemat (`<nazwa>.schema.json`), pola `version` i `updated` oraz sekcję `deviations`
(wpis = znany rozjazd z ticketem `AGP-NNN`). Zmiana niekompatybilna podnosi wersję główną.

## Reguła parzystości

Zmiana kodu produkcyjnego dotykająca granicy (nowe pole, zmiana jednostki lub skali, nowa komenda, nowy klucz
konfiguracji) **bez zmiany kontraktu** daje czerwony test. Test czyta kod każdej strony, nie kopię wartości.
Szkic kontraktu można wygenerować z kodu (`tests/contract/gen_<nazwa>_contract.py --write`), ale po przyjęciu
kontrakt jest źródłem prawdy, a rozjazd jest wadą kodu albo jawnym odstępstwem.
