---
name: review-firmware
description: >-
  Uruchamia przegląd firmware P0–P3 w osobnym, tylko-do-odczytu subagencie `firmware-reviewer` (z załadowaną
  wiedzą `firmware-review`) dla wskazanych plików albo bieżącego diffu. Użyj: /review-firmware [ścieżki | --diff]
  przed PR dotykającym ISR, DMA, sekcji krytycznych, muteksów, buforów łączy, konfiguracji zegara/watchdoga.
  Aktywuj gdy użytkownik prosi o przegląd kodu firmware albo zmiana dotyka wymienionych obszarów.
context: fork
agent: firmware-reviewer
argument-hint: "[ścieżki plików | --diff] "
metadata:
  version: "1.0.0"
  last-reviewed: 2026-10-16
  triggers: review-firmware, przegląd firmware, ISR, DMA, HardFault
  role: orchestrator
  scope: review
---

Wykonaj przegląd firmware według wiedzy `firmware-review` (masz ją załadowaną). Zakres:

- jeśli podano ścieżki: te pliki w całości;
- jeśli podano `--diff` albo nic: `git diff --cached` (indeks), a gdy pusty — `git diff HEAD~1` (ostatni commit);
  przy diffie czytaj także kontekst funkcji, których dotyczy zmiana, i handlery ISR, które z nich korzystają.

Zanim ocenisz: przeczytaj regułę komponentu firmware w `.claude/rules/` i pliki w `contracts/` dotyczące ramek,
rozmiarów buforów i limitów — niezmienniki projektu mają pierwszeństwo przed ogólną checklistą.

Przejdź checklistę 1–12 systematycznie. Każde ustalenie z priorytetem, `plik:linia`, przyczyną awarii
i poprawką. Czego nie dało się sprawdzić w dostępnym kodzie — wypisz jako „nie sprawdzono”. Nie zgłaszaj stylu.
Nie wymyślaj ustaleń: czysty przegląd jest poprawnym wynikiem. Nie modyfikuj żadnych plików.

Zakończ w formacie z `firmware-review` (Podsumowanie / Ustalenia / Werdykt / Nie sprawdzono). Ostatnia linia:
`Werdykt: <PASS|PASS Z UWAGAMI|DO POPRAWY|ODRZUCONE>; P0=<n> P1=<n> P2=<n> P3=<n>` — ta linia trafia do opisu PR.
