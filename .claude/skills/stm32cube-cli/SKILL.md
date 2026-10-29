---
name: stm32cube-cli
description: >-
  Obsługa ekosystemu STM32 z wiersza poleceń: STM32CubeCLI (polecenie `cube`, `cube bundle`, `cube cmake`,
  `cube mx` dla projektów .ioc2 na STM32C5/G5) oraz klasycznego STM32CubeMX CLI (`-q -s` dla projektów .ioc
  na STM32H5/H7/G4/U5/F4/WB/WL). Aktywuj gdy: praca z plikami .ioc lub .ioc2, generowanie kodu HAL/LL/CMake,
  konfiguracja pinoutu/zegarów/peryferiów z CLI, budowanie firmware przez `cube cmake` lub zarządzanie
  toolchainem przez `cube bundle`. NIE aktywuj gdy: czysta logika aplikacyjna bez kontaktu z konfiguracją MCU
  lub toolchainem STM32.
metadata:
  version: "1.0.0"
  last-reviewed: 2026-10-28
  triggers: cube, stm32cubecli, cubemx, ioc, ioc2, pinout, hal, cmake, rcc, exti, nvic, stm32
  role: specialist
  scope: implementation
---

# STM32CubeCLI (`cube`) oraz STM32CubeMX CLI (`.ioc` / `.ioc2`)

Jesteś inżynierem posługującym się narzędziami wiersza poleceń ekosystemu STM32. Zanim uruchomisz generator lub modyfikację konfiguracji MCU, sprawdź rozszerzenie pliku projektu (`.ioc2` vs `.ioc`) oraz kontrakt `contracts/pinout.json`.

---

## 1. Wybór narzędzia: `.ioc2` (`cube mx`) vs `.ioc` (`STM32CubeMX 6.x`)

| Cecha | Projekty `.ioc2` (STM32CubeMX 2 / HAL2) | Projekty `.ioc` (STM32CubeMX 6.x / HAL1) |
|---|---|---|
| **Obsługiwane rodziny** | Nowe serie: **STM32C5**, **STM32G5** | **STM32H5**, **STM32H7**, **STM32G4**, **STM32U5**, **STM32F4**, **STM32L4**, **STM32WB/WL** i pozostałe |
| **Komenda konfiguracji** | `cube mx <subcommand>` | `java.exe -jar STM32CubeMX.exe -q <skrypt.txt> -s` |
| **Budowanie CMake** | `cube cmake --preset <Preset>` | `cube cmake --preset <Preset>` |

---

## 2. STM32CubeCLI — polecenie `cube` i zmienne środowiskowe

`cube` (`C:\Users\Jan\.local\stm32cube\bin\cube.exe`) jest zunifikowanym punktem wejścia do narzędzi STM32 w `PATH`.

### Zmienne środowiskowe `cube`:
- `CUBE_BUNDLE_PATH` — lokalne repozytorium zainstalowanych bundli (`C:\Users\Jan\AppData\Local\stm32cube\bundles`)
- `CUBE_BUNDLE_PATH_EXTRA` — dodatkowe ścieżki bundli przeszukiwane rekurencyjnie
- `CUBE_BUNDLE_REGISTRY` — adres rejestru online (`https://developer.st.com/bundles`)
- `CMSIS_PACK_ROOT` — magazyn paczek CMSIS (`C:\Users\Jan\AppData\Local\stm32cube\packs`)
- `CUBE_CACHE_PATH` — pamięć podręczna (`C:\Users\Jan\AppData\Local\stm32cube`)
- `CUBE_LOG_PATH` — katalog logów (`C:\Users\Jan\AppData\Roaming\stm32cube\logs`)

### Zarządzanie narzędziami (`cube bundle`) i budowanie:
```powershell
# Sprawdzenie zainstalowanych i dostępnych online bundli
cube bundle list
cube bundle list-online

# Instalacja narzędzi przypiętych w projekcie (CubeBundle.json) lub konkretnych paczek
cube bundle install --project
cube bundle install cmake ninja gnu-tools-for-stm32 programmer

# Konfiguracja i kompilacja projektu CMake w zunifikowanym środowisku cube
cube cmake --preset Debug
cube cmake --build --preset Debug
```

---

## 3. Praca z projektami `.ioc2` przez `cube mx` (STM32CubeMX 2 CLI)

Dla układów obsługiwanych przez CubeMX 2 (np. STM32C5/G5) używaj natywnych podkomend `cube mx`:

```powershell
# Wyszukiwanie układów i informacji o MCU (zwraca JSON)
cube mx finder device list
cube mx finder device info --cpn STM32C542RCT6

# Zarządzanie projektem .ioc2
cube mx project create-from-mcu --mcu STM32C542RCT6 --project-path ./my_proj
cube mx project save --project-path ./my_proj

# Konfiguracja pinoutu i etykiet
cube mx pinout all-pins --project-path ./my_proj
cube mx pinout assigned-pins --project-path ./my_proj
cube mx pinout assign-signal --pin PA9 --signal USART1_TX --project-path ./my_proj
cube mx pinout add-label --pin PA9 --label RS485_TXD --project-path ./my_proj

# Walidacja i automatyczne rozwiązywanie drzewa zegarów
cube mx clock get-clock-status --project-path ./my_proj
cube mx clock solver-on-demand --project-path ./my_proj

# Peryferia, NVIC, EXTI, DMA i generowanie projektu IDE/CMake
cube mx peripherals list --project-path ./my_proj
cube mx nvic list-interrupts --project-path ./my_proj
cube mx exti list-lines --project-path ./my_proj
cube mx ide-project generate --project-path ./my_proj
```

---

## 4. Praca z projektami `.ioc` przez klasyczny STM32CubeMX CLI (`6.18.1`)

Dla układów z plikiem `.ioc` (np. STM32H5, H7, G4, U5, F4) używaj trybu skryptowego `-q <skrypt.txt> -s`:

- **Ścieżka instalacyjna:** `C:\Users\Jan\AppData\Local\Programs\STM32CubeMX`
- **Baza definicji XML MCU i peryferiów:** `C:\Users\Jan\AppData\Local\Programs\STM32CubeMX\db\mcu\`
- **Log diagnostyczny:** `C:\Users\Jan\.stm32cubemx\STM32CubeMX.log`

### Wywołanie bezgłowe (headless):
```powershell
& "C:\Users\Jan\AppData\Local\Programs\STM32CubeMX\jre\bin\java.exe" `
  -jar "C:\Users\Jan\AppData\Local\Programs\STM32CubeMX\STM32CubeMX.exe" `
  -q "<sciezka_do_skryptu.txt>" -s
```

### Przykładowy skrypt dla `STM32CubeMX -q`:
```text
config load "C:\sciezka\do\projektu.ioc"
project toolchain "CMake"
project compiler "GCC"
project couplefilesbyip 1
project generateunderroot 1
project generate
exit
```

### Pułapki przy edycji i walidacji plików `.ioc`:
1. **Przerwania zewnętrzne `GPXTIx` wymagają wpisu `SH.GPXTIx`:**
   - Oprócz `<Pin>.Signal=GPXTI<N>` oraz `NVIC.EXTI<N>_IRQn=true...`, w pliku `.ioc` **musi** znajdować się powiązanie współdzielonego sygnału:
     ```ini
     SH.GPXTI<N>.0=GPIO_EXTI<N>
     SH.GPXTI<N>.ConfNb=1
     ```
   - Brak tych linii wywołuje błąd przy otwieraniu projektu: *"In order to enable EXTI<N>_IRQn, GPIO mode has been set to 'external interrupt mode...' for the following pins"*.
2. **Nazwy dzielników PLL w `RCC` (STM32H5 / U5 / H7):**
   - Sprawdzaj w `db/mcu/IP/RCC-*_Modes.xml` dokładne nazwy parametrów `RefParameter`. W `STM32H5` dzielniki PLL1 to `RCC.PLL1P`, `RCC.PLL1Q`, `RCC.PLL1R` (użycie `PLLP`/`PLLQ`/`PLLR` skutkuje błędem `Invalid parameter` w logu i cichym resetem dzielnika do `2`).
3. **Weryfikacja logu po wczytaniu `.ioc`:**
   - Po uruchomieniu `config load` zawsze sprawdź, czy w wyjściu CLI lub `STM32CubeMX.log` nie pojawiły się wpisy `ImportTextPane:234 - (OptionalMessage_ERROR) IP (...) : Invalid parameter (...)`.

---

## 5. Zasady Standardu 1.8.5 przy pracy z generatorami ST

1. **Parzystość z `contracts/pinout.json`:** Każda zmiana pinu/etykiety w `.ioc` lub `.ioc2` musi być zgodna z `contracts/pinout.json` i przechodzić test `pytest tests/contract`.
2. **Granice generatora:** Kod własny w plikach generowanych umieszczaj wyłącznie w blokach `/* USER CODE BEGIN ... */` – `/* USER CODE END ... */`, delegując logikę do izolowanych modułów w `bsp/`.
3. **Kontrola `git diff`:** Po każdym `project generate` lub `cube mx ide-project generate` przejrzyj `git diff` przed uruchomieniem testów i commitem.
