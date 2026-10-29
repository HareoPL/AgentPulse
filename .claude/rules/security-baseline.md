---
description: Minimum bezpieczeństwa wspólne dla wszystkich komponentów AgentPulse — sekrety, wejście, transport, logi, zależności, urządzenia
metadata:
  version: "1.0.0"
  last-reviewed: 2026-10-29
---

# Bezpieczeństwo — minimum

Reguła ogólna (bez `paths`): ładowana zawsze. Komponent może zaostrzać, nie łagodzić.

## Sekrety
- Nigdy w kodzie, konfiguracji w repo ani w komunikatach commitów: hasła, klucze API, tokeny, PIN-y urządzeń,
  łańcuchy połączeń. Źródło: zmienne środowiskowe, magazyn sekretów, plik poza repo (`.env*` w `.gitignore`).
- Bramka pre-commit skanuje dodawane linie i blokuje pliki `.env*`, `*.pem`, `*.key`, `credentials.*`, `secrets.*`.
- Wykryty wyciek = pełna kompromitacja: rotacja natychmiast (decyzja i działanie właściciela), potem usunięcie
  z historii (`filter-repo`) jako osobna, uzgodniona operacja.
- Identyfikatory urządzeń, numery seryjne, IMEI w testach i dokumentach: wyłącznie fikcyjne, jawnie oznaczone.

## Wejście i granice
- Każde wejście z zewnątrz (sieć, port szeregowy, plik, CAN, komenda zdalna) jest walidowane na granicy
  systemu: długość, zakres, typ, format — zanim trafi do logiki. Dla ramek binarnych: długość i suma kontrolna
  przed parsowaniem, limity rozmiaru buforów są częścią kontraktu.
- Zapytania do baz wyłącznie parametryzowane; wyjście do HTML/UI kodowane.
- Komendy zdalne zmieniające stan urządzenia lub systemu: uwierzytelnienie, deduplikacja, TTL — wg kontraktu komend.

## Transport
- Szyfrowany transport w produkcji (TLS/HTTPS/MQTTS) — wyjątek wymaga decyzji D-NN z uzasadnieniem i terminem.
- Brak danych wrażliwych w URL, w nazwach tematów i w identyfikatorach widocznych w logach pośredników.

## Logi i telemetria
- Zero danych osobowych w logach (adresy e-mail, hasła, tokeny, położenie przypisane do osoby); pola wrażliwe
  maskowane; zdarzenia bezpieczeństwa (odrzucone uwierzytelnienie, odrzucona komenda, przekroczony limit) logowane.
- Logi diagnostyczne z urządzeń trafiają do magazynu z retencją, nie do repozytorium.

## Zależności i narzędzia
- Wersje przypięte (lockfile / digest obrazu / SHA akcji CI); aktualizacja = osobny commit z przeglądem zmian.
- Obcy kod wykonywalny (skrypty, pluginy, „skille” AI) wchodzi do repozytorium wyłącznie po przeczytaniu,
  z przypiętym SHA i decyzją D-NN; preferujemy przepisanie potrzebnej wiedzy własnym kodem.
- Narzędzia build/test w kontenerach z przypiętymi wersjami; brak pobierania przenośnych toolchainów bez zgody.

## Urządzenia i środowiska
- Operacje nieodwracalne na urządzeniach (OTA, flash, zmiana konfiguracji sieci) wymagają potwierdzenia
  właściciela, wersji przed/po i planu wycofania; urządzenia u klientów są poza zasięgiem AI (profil, sekcja H).
