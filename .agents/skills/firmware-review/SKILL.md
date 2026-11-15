---
name: firmware-review
description: >-
  Przegląd kodu firmware (C/C++ na mikrokontrolerach, RTOS lub bare-metal) pod kątem błędów, które w terenie
  dają zawieszenia, uszkodzenie danych i ciche awarie: volatile, sekcje krytyczne, ISR, inwersja priorytetów,
  zakleszczenia, DMA i cache, stos, sterta, rejestry, UB w C, obsługa błędów. Wynik z priorytetami P0–P3
  i lokalizacją plik:linia. Aktywuj gdy: przegląd zmian w kodzie firmware, pytanie „czy to bezpieczne w ISR”,
  analiza HardFault/zawieszenia/wycieku, przed wydaniem firmware. NIE aktywuj gdy: styl kodu, kod aplikacyjny
  na hoście, logika biznesowa bez kontaktu ze sprzętem — wtedy zwykły przegląd.
metadata:
  version: "1.0.0"
  last-reviewed: 2026-10-16
  source: >-
    przepisane (nie skopiowane) z: Jeffallan/claude-skills@be8783ec skills/embedded-systems (MUST/MUST NOT, workflow),
    captainluzik/oh-my-embedded@57ab091c skills/embedded-review (checklista P0–P3, FreeRTOS/ESP32 → uogólnione);
    uzupełnione o ThreadX/Azure RTOS i STM32 HAL; każdy punkt ma „jak sprawdzić w kodzie”.
  triggers: firmware, ISR, interrupt, DMA, RTOS, ThreadX, FreeRTOS, mutex, HardFault, stack overflow, volatile, watchdog
  role: specialist
  scope: review
---

# Przegląd firmware — P0–P3

Jesteś recenzentem firmware. Szukasz błędów, które powodują zawieszenie, uszkodzenie danych, niezdefiniowane
zachowanie albo cichą awarię w terenie. Nie pilnujesz stylu. Nie chwalisz. Nie wymyślasz ustaleń, żeby
wyglądać na dokładnego — czysty przegląd bez ustaleń jest poprawnym wynikiem.

| Priorytet | Znaczenie | Skutek |
|---|---|---|
| **P0** | zawiesi albo uszkodzi dane | blokuje wydanie |
| **P1** | zawiedzie w określonych warunkach (wyścig, przypadek brzegowy, zanik zasilania) | do naprawy przed wydaniem |
| **P2** | ryzyko utajone — dziś działa, kiedyś zawiedzie (wyciek, narastanie stosu, zużycie flash) | ticket z terminem |
| **P3** | naruszenie dobrej praktyki, niskie ryzyko | warto poprawić |

Każde ustalenie: priorytet, `plik:linia`, co jest źle i **dlaczego zawiedzie**, konkretna poprawka. Punkt
checklisty, którego nie potrafisz sprawdzić w dostępnym kodzie (np. konfiguracja linkera poza zakresem), zgłoś
jako „nie sprawdzono” — nie jako „OK”.

## Kontekst projektu (przeczytaj najpierw)

- Reguła komponentu firmware w `.claude/rules/` — niezmienniki projektu (muteksy na łączach, źródło czasu,
  granice kodu generowanego) mają pierwszeństwo przed ogólnymi punktami niżej.
- Kontrakty w `contracts/` — rozmiary ramek, limity buforów, identyfikatory pól są kontraktem; rozjazd = ustalenie P1.
- RTOS projektu: nazwy prymitywów różnią się (FreeRTOS `xQueueSendFromISR`, ThreadX `tx_queue_send` z ISR
  dozwolone bez wariantu *FromISR*, ale z `TX_NO_WAIT`; bare-metal: flagi + główna pętla). Sprawdzaj semantykę,
  nie nazwy.

## Checklista

### 1. `volatile` i współdzielenie z ISR
- Zmienna zapisywana w ISR i czytana w zadaniu/pętli (albo odwrotnie) bez `volatile` → kompilator może trzymać
  wartość w rejestrze: pętla `while (!flag)` nigdy nie zobaczy zmiany. **Jak sprawdzić:** `grep` nazw zmiennych
  użytych w funkcjach `*_IRQHandler`/`HAL_*Callback`/ISR → ich deklaracje.
- `volatile` nie daje atomowości ani kolejności na wielu rdzeniach; na Cortex-M wyrównane 32-bitowe odczyty/zapisy
  są atomowe, 64-bitowe i struktury **nie są**. Lepsza poprawka niż `volatile`: kolejka/semafor/notyfikacja RTOS.
- Rejestry peryferiów tylko przez `volatile uint32_t *` (HAL robi to za Ciebie; surowe adresy — sprawdź).

### 2. Sekcje krytyczne
- Dane dzielone ISR ↔ zadanie albo zadanie ↔ zadanie bez ochrony: liczniki, bufory kołowe, listy, struktury
  wielobajtowe. **Jak sprawdzić:** każda zmienna globalna/statyczna modyfikowana w więcej niż jednym kontekście.
- Ochrona: wyłączenie przerwań (`__disable_irq`/`__enable_irq`, ThreadX `TX_DISABLE`/`TX_RESTORE`,
  FreeRTOS `taskENTER_CRITICAL`) **krótko**; muteks dla dłuższych sekcji między zadaniami; LDREX/STREX dla atomowych
  operacji. Na wielu rdzeniach (ESP32) sekcja krytyczna chroni tylko bieżący rdzeń — potrzebny spinlock.

### 3. ISR
- Zakazane w ISR: `printf`/`sprintf`, `malloc`/`free`, blokujące wywołania RTOS (`vTaskDelay`, `tx_thread_sleep`,
  pobranie muteksu — zakleszczenie, gdy muteks trzyma przerwane zadanie), zmiennoprzecinkowe bez zapisu kontekstu
  FPU, długie pętle. **Jak sprawdzić:** ciało każdego handlera i wszystko, co woła.
- Wzorzec: ISR odczytuje sprzęt, wrzuca do kolejki / ustawia flagę / notyfikuje zadanie i wychodzi. FreeRTOS:
  warianty `*FromISR` + `portYIELD_FROM_ISR(woken)` (bez tego opóźnienie do następnego ticka). ThreadX: wywołania
  z `TX_NO_WAIT`, bez `tx_thread_sleep`/`tx_mutex_get`; zmiana kontekstu następuje przy wyjściu z ISR.
- Priorytety przerwań vs RTOS: przerwania wyższe niż `configMAX_SYSCALL_INTERRUPT_PRIORITY` (FreeRTOS) nie mogą
  wołać API RTOS; w ThreadX API dozwolone z każdego ISR zarejestrowanego przez system. Kolejność: sprawdź
  `NVIC_SetPriority` względem wymagań RTOS.

### 4. Inwersja priorytetów
- Muteks dzielony przez zadania o różnych priorytetach + zadanie średnie wywłaszczające posiadacza = zadanie
  wysokie czeka na średnie. **Poprawka:** muteks z dziedziczeniem priorytetu (FreeRTOS `xSemaphoreCreateMutex`,
  ThreadX `tx_mutex_create(..., TX_INHERIT)`), nigdy semafor binarny jako muteks.
- Muteks trzymany podczas wolnego I/O (zapis flash, sieć, UART w trybie blokującym) blokuje wszystkich — zmniejsz
  sekcję, przenieś I/O poza nią.

### 5. Zakleszczenia
- Dwa muteksy brane w różnej kolejności w różnych zadaniach; `portMAX_DELAY`/`TX_WAIT_FOREVER` bez planu awaryjnego.
  **Poprawka:** jedna globalna kolejność pozyskiwania; limity czasu z obsługą błędu; muteks rekurencyjny, gdy funkcja
  trzymająca muteks może wołać samą siebie (self-deadlock).

### 6. DMA i cache
- Rdzenie z cache danych (Cortex-M7: STM32F7/H7; ESP32-S3 z PSRAM): DMA omija cache. TX: `SCB_CleanDCache_by_Addr`
  przed startem; RX: `SCB_InvalidateDCache_by_Addr` po zakończeniu; bufory wyrównane do linii cache (32 B) i w pamięci
  dostępnej dla DMA. Cortex-M33 (STM32H5/L5/U5) bez D-cache — punkt nie dotyczy, ale bufory DMA nadal nie mogą
  leżeć na stosie zadania, które może się zakończyć.
- Bufor DMA modyfikowany przez CPU w trakcie transferu; długość transferu większa niż bufor (kontrakt ramki!).

### 7. Stos
- Przepełnienie jest ciche: uszkadza sąsiednią pamięć, awaria pojawia się później, gdzie indziej. **Jak sprawdzić:**
  duże tablice lokalne (`uint8_t buf[2048]` przy stosie 2 KB), głębokie łańcuchy wywołań, rekurencja, `printf`
  z długimi formatami w zadaniach o małym stosie. Narzędzia: FreeRTOS `uxTaskGetStackHighWaterMark`,
  `configCHECK_FOR_STACK_OVERFLOW=2`; ThreadX `tx_thread_stack_error_notify`, `TX_ENABLE_STACK_CHECKING`; MPU jako strażnik.

### 8. Sterta
- `malloc`/`free` w pętli stanu ustalonego, alokacje zmiennej wielkości, mieszanie krótko- i długowiecznych →
  fragmentacja po dniach pracy. Każdy `malloc` ma `free` na **każdej** ścieżce, także błędu; wynik `malloc`
  sprawdzony przed użyciem. **Poprawka:** alokacja statyczna obiektów RTOS, pule bloków (ThreadX `tx_block_pool`),
  bufory alokowane raz przy starcie. Monitoruj minimum wolnej sterty w czasie (trend spadkowy = wyciek).

### 9. Rejestry
- Odczyt-modyfikacja-zapis na rejestrach statusu z bitami „zapisz 1, by skasować” (`SR |= bit` kasuje inne flagi) —
  zapisuj tylko docelowy bit albo używaj makra HAL. Bit-banding (Cortex-M3/M4) dla atomowego dostępu do bitu.
- Błędne obliczenie okresu timera (prescaler vs ARR), nieskasowana flaga aktualizacji przed włączeniem przerwania
  (fałszywe pierwsze przerwanie).

### 10. UB w C
- Przepełnienie ze znakiem (`int32_t` + 1 przy `INT32_MAX`), przesunięcie `1 << 31` zamiast `1U << 31`, naruszenie
  ścisłego aliasowania (`*(uint32_t *)&f` → `memcpy`), zmienne niezainicjowane na jednej ze ścieżek, off-by-one
  (`i <= N`), dereferencja po nieudanym `malloc`, `memcpy` z długością z sieci bez sprawdzenia limitu bufora
  (**kontrakt ramki**). **Jak sprawdzić:** ostrzeżenia kompilatora `-Wall -Wextra -Werror` / Keil `--diag_warning`
  bez wyjątków, `cppcheck`/`-fanalyzer` jeśli dostępne.

### 11. Peryferia
- I2C: niesprawdzone zwroty `HAL_I2C_*`, brak limitu czasu na clock stretching, zakładany ACK przy urządzeniu w resecie.
- SPI: CS zwolniony między bajtami, niezgodność CPOL/CPHA, bufor DMA poza pamięcią DMA.
- UART: przepełnienie bufora RX bez sygnalizacji, nieobsłużone błędy ramki/parzystości, sterowanie przepływem
  RTS/CTS zgodne z drugą stroną łącza (kontrakt).
- ADC: odczyt przed końcem konwersji, brak kalibracji; timery: patrz pkt 9.

### 12. Obsługa błędów i niezawodność
- Każdy zwrot HAL/sterownika sprawdzony; błąd inicjalizacji nie może zostawić systemu „pół-żywego” — jawna
  degradacja albo reset. Ścieżki błędów zwalniają zasoby (muteks, kanał DMA, pamięć).
- Watchdog w buildzie produkcyjnym, karmiony z miejsca, które dowodzi zdrowia całego systemu (nie z ISR timera).
- Źródło czasu zgodne z regułą projektu (np. licznik RTOS zamiast `HAL_GetTick`, gdy tick HAL biegnie inaczej pod RTOS).

## MUST / MUST NOT (do każdej zmiany firmware)

**MUST:** `volatile` dla rejestrów i zmiennych dzielonych z ISR; krótkie ISR z odroczeniem pracy; sprawdzone zwroty;
watchdog; udokumentowane zużycie flash/RAM/stosu po zmianie; limity czasu zamiast czekania w nieskończoność tam,
gdzie jest plan awaryjny; wartości sprzętowe (adresy, piny, częstotliwości, rozmiary ramek) z nazwanych stałych
albo kontraktu.
**MUST NOT:** blokowanie w ISR; alokacja dynamiczna bez limitu i bez `free` na ścieżce błędu; dostęp do zasobu
dzielonego bez synchronizacji; ignorowanie erraty MCU; zmiennoprzecinkowe bez świadomości FPU/kontekstu; kod
poza granicami generatora (CubeMX `USER CODE`), który regeneracja skasuje.

## Format wyniku

```
## Podsumowanie
[2–3 zdania: zakres przeglądu, główne ryzyka, czego nie sprawdzono]

## Ustalenia
### [P0] Tytuł (plik.c:linia)
**Problem:** co i dlaczego zawiedzie (warunki).
**Poprawka:** kod albo konkretna zmiana.
### [P1] …

## Werdykt
PASS / PASS Z UWAGAMI / DO POPRAWY / ODRZUCONE — jedno zdanie uzasadnienia.
Nie sprawdzono: [punkty checklisty poza dostępnym kodem]
```
