# .claude/skills/ — wiedza dziedzinowa dla asystenta AI

Skill = pakiet wiedzy ładowany **na żądanie** (przez kontekst zadania albo `/nazwa`), w odróżnieniu od reguł
`.claude/rules/`, które są normą ładowaną automatycznie. Reguła mówi „jak pracujemy”; skill mówi „co trzeba
wiedzieć o dziedzinie/technologii, żeby zrobić to dobrze” (protokół, biblioteka, sprzęt, procedura).

## Zasady

1. Jeden katalog na skill: `.claude/skills/<nazwa>/SKILL.md` (+ opcjonalnie `references/`, `scripts/`).
   Szablon: `SKILL_TEMPLATE.md`. Frontmatter z `name`, `description` (kiedy aktywować / kiedy NIE), `metadata.version`,
   `metadata.last-reviewed`, `metadata.source` (skąd wiedza: norma, dokumentacja, własne pomiary — z datą).
2. **Inwentarz** `_INVENTORY.md`: tabela wszystkich skilli z jednym zdaniem celu. Samotest bramek sprawdza
   zgodność inwentarza z katalogami i obecność `version` — skill bez wpisu albo wpis bez skilla = czerwono.
3. Skill zawiera **wiedzę, nie kod wykonywalny**. Skrypty pomocnicze w `scripts/` tylko własne, przeczytane,
   z testem; obce repozytoria skilli traktujemy jak każdy obcy kod (`security-baseline.md`): przepisujemy
   potrzebną wiedzę, nie kopiujemy plików.
4. Skill nie powtarza reguł ani kontraktów — odwołuje się do nich (`contracts/`, `.claude/rules/`). Wartości
   liczbowe dzielone między komponentami należą do kontraktu, nie do skilla.
5. Zmiana skilla = podbicie `metadata.version` (jak w regułach); przegląd co najmniej przy każdej wersji głównej
   standardu (`last-reviewed`).
6. Skille importowane z innych projektów: usunąć fragmenty specyficzne dla źródła (nazwy, stos, konwencje),
   zapisać pochodzenie w `metadata.source`, zweryfikować twierdzenia z dokumentacją pierwotną.

## Co nadaje się na skill (przykłady)

- protokół wymiany danych z urządzeniem/serwerem (z odwołaniem do kontraktu),
- pułapki konkretnej platformy potwierdzone w praktyce (gdy przerastają sekcję w regule komponentu),
- procedura odbioru na sprzęcie krok po kroku,
- checklista przeglądu kodu dla danej technologii (np. firmware: ISR, sekcje krytyczne, DMA, UB w C).
