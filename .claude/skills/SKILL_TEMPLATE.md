---
name: <!-- WYPEŁNIJ: nazwa-kebab (== nazwa katalogu) -->
description: >-
  <!-- WYPEŁNIJ: jedno zdanie, co skill wie; po nim „Aktywuj gdy: …; NIE aktywuj gdy: …” — to na podstawie
  tego opisu asystent decyduje o załadowaniu -->
metadata:
  version: "1.0.0"
  last-reviewed: <!-- WYPEŁNIJ: RRRR-MM-DD -->
  source: <!-- WYPEŁNIJ: skąd wiedza (norma/dokumentacja/pomiar własny), z datą; przy imporcie: owner/repo@sha (import-skill.sh) -->
  # Pola opcjonalne poprawiające trafność automatycznej aktywacji (konwencja z bibliotek skilli):
  triggers: <!-- WYPEŁNIJ: słowa kluczowe rozdzielone przecinkami -->
  role: <!-- specialist | orchestrator | reviewer -->
  scope: <!-- implementation | review | analysis | procedure -->
  related-skills: <!-- nazwy skilli powiązanych albo pusto -->
# Uruchomienie w subagencie zamiast w głównym kontekście: context: fork + agent: <nazwa z .claude/agents/>
---

# <!-- WYPEŁNIJ: tytuł -->

## Kiedy aktywować
- …
## Kiedy NIE aktywować (i co zamiast)
- …

## Wiedza
<!-- Fakty sprawdzalne: odwołania do norm/dokumentacji, do kontraktów w contracts/, do reguł. Bez wartości
     dzielonych między komponentami (te są w kontrakcie). Przykłady kodu minimalne i poprawne dla stosu projektu. -->

## Pułapki potwierdzone w praktyce
- `<objaw>` — `<przyczyna>` — `<rozwiązanie>` (`<data/ticket>`)

## Procedura / checklista
1. …

## Powiązania
- kontrakty: `contracts/…`; reguły: `.claude/rules/…`; testy dowodowe: `tests/external/…`
