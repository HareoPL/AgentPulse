---
description: Minimum bezpieczeństwa AgentPulse — sekrety, wejście, transport, logi, zależności, urządzenia
metadata:
  version: "1.2.0"
  last-reviewed: "2026-12-18"
---

# Bezpieczeństwo — minimum

Ładowana zawsze; komponent może zaostrzać, nie łagodzić.

- **Sekrety** (hasła, klucze API, tokeny, PIN-y, łańcuchy połączeń) nigdy w kodzie, konfiguracji w repo ani w commitach —
  tylko zmienne środowiskowe, magazyn sekretów, plik poza repo (`.env*` w `.gitignore`). Pre-commit skanuje dodawane linie
  i blokuje `.env*`, `*.pem`, `*.key`, `credentials.*`, `secrets.*`. Wyciek = rotacja natychmiast (decyzja właściciela),
  potem `filter-repo` jako osobna, uzgodniona operacja. Numery seryjne, IMEI w testach i dokumentach — fikcyjne, oznaczone.
- **Konstrukcje niebezpieczne (`SECURITY_GATE`):** pre-commit i `check-range.sh` blokują w dodawanych liniach kodu poza
  testami wzorce z `scripts/hooks/security-catalog.txt` dla wybranych profili `SECURITY_PROFILES`, podając bezpieczny
  zamiennik; świadome użycie wymaga powodu w tej samej linii (`bezpieczne(<KLUCZ>-NNN): <powód, ≥ 10 znaków>`).
- **Wejście z zewnątrz** (sieć, port szeregowy, plik, CAN, komenda zdalna) walidowane na granicy: długość, zakres, typ,
  format; ramki binarne — długość i suma kontrolna przed parsowaniem, limity buforów w kontrakcie. Zapytania do baz
  parametryzowane, wyjście do HTML/UI kodowane; komendy zmieniające stan — uwierzytelnienie, deduplikacja, TTL.
- **Transport** w produkcji szyfrowany (TLS/HTTPS/MQTTS); wyjątek — D-NN z terminem. Bez danych wrażliwych w URL i tematach.
- **Logi**: zero danych osobowych (e-mail, hasła, tokeny, położenie osoby), pola wrażliwe maskowane, zdarzenia
  bezpieczeństwa logowane; logi z urządzeń do magazynu z retencją, nie do repo.
- **Zależności** przypięte (lockfile, digest obrazu, SHA akcji CI); aktualizacja = osobny commit z przeglądem. Obcy kod
  wykonywalny (skrypty, pluginy, skille AI) tylko po przeczytaniu, z przypiętym SHA i D-NN. Bez pobierania przenośnych
  toolchainów bez zgody.
- **Urządzenia**: operacje nieodwracalne (OTA, flash, konfiguracja sieci) — potwierdzenie właściciela, wersja przed i po,
  plan wycofania; urządzenia u klientów są poza zasięgiem AI (profil, sekcja H).
