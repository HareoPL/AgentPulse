---
description: Zasady jakości kodu wspólne dla wszystkich komponentów AgentPulse — odpowiedzialność, nazewnictwo, higiena, dokumentacja
metadata:
  version: "1.1.0"
  last-reviewed: 2026-11-15
---

# Jakość kodu — zasady ogólne

Reguła ogólna (bez `paths`): ładowana zawsze. Reguły komponentów mogą ją uzupełniać niezmiennikami
dziedzinowymi, nie mogą jej znosić.

## Zasady
- **Jedna odpowiedzialność**: funkcja/klasa/moduł robi jedną rzecz; funkcja dłuższa niż 50 linii to sygnał do podziału,
  ponad 100 linii — blokada bramki jakości (progi normy jakości kodu Second Brain `02_Areas/Code_Quality/`, dyrektywa
  `QUALITY_GATE` w `scripts/hooks/gates.conf`; wyjątek tylko stopką `Wyjątek-jakości:` z pozycją na liście startowej).
- **DRY z umiarem**: wspólną logikę wyciągamy przy trzecim użyciu, nie przy pierwszym podobieństwie.
- **KISS / YAGNI**: najprostsze rozwiązanie spełniające wymaganie; nic „na przyszłość” bez ticketu.
- **Jawne zamiast sprytnego**: czytelność ważniejsza niż zwięzłość; magiczne liczby → nazwane stałe (zwłaszcza
  jednostki, skale, identyfikatory pól — te należą do kontraktu w `contracts/`).

## Nazewnictwo
- Nazwy mówią o intencji (`oblicz_sume_brutto()`, nie `calc()`); booleany `is_*`/`has_*`/`can_*`/`should_*`.
- Jeden termin na jedno pojęcie w całym repozytorium (słownik w `docs/`); skróty tylko powszechne (`id`, `url`, `crc`).
- Język identyfikatorów ustala profil projektu i jest jeden dla całego kodu.

## Higiena
- Zero zakomentowanego kodu — historia jest w gicie.
- Dług wyłącznie jako `TODO(AGP-NNN): <czynność>` (bramka pre-commit); inne znaczniki długu są zakazane.
- Zero pustych bloków `except`/`catch` — co najmniej log z kontekstem; błąd połknięty to błąd ukryty.
- Zasoby (pliki, gniazda, uchwyty) zamykane także na ścieżce wyjątku (`with`/`try-finally`/RAII).
- Wyciszenia ostrzeżeń: najmniejszy zakres, identyfikator reguły, przyczyna w tej samej linii.

## Dokumentacja w kodzie
- Kod samoopisujący najpierw; komentarz tłumaczy **trwałą przyczynę albo kontrakt** (niezmiennik, tryb awarii,
  ograniczenie sprzętowe, obejście z numerem błędu dostawcy), nigdy widoczne „co”.
- Zastany komentarz to hipoteza: przed zachowaniem sprawdź implementację, konsumentów, testy i konfigurację;
  decyzja `KEEP` / `REWRITE` / `DELETE` / `MOVE`.
- README w każdym katalogu najwyższego poziomu: cel, jak zbudować/przetestować, kluczowe decyzje (odwołania do D-NN).
