---
name: planner-plan
description: >-
  Praca Planisty w Second Brain na planie projektu ze skryptami plan_ctx.py i fence_lint.py.
  Aktywuj gdy: Planista w Second Brain wykonuje przegląd planu, triage nowej funkcji lub poprawki,
  szkic płotu zadania albo triage skrzynki. NIE aktywuj gdy: implementujesz kod, robisz odbiór
  właściciela, piszesz notatki wiedzy, zakładasz nowy projekt (użyj three-layers-planning) ani
  w repozytorium innym niż Second Brain.
metadata:
  version: "1.0.0"
  last-reviewed: "2026-12-07"
  source: "Second Brain (Project_Plan_Standard, architect-planner p. 8)"
---
# Planista — stan planu, triage i kontrola płotu (`planner-plan`)

Runbook Planisty (`claude` i `agy`, host i karta `planner` w kontenerze) minimalizujący odczyty pełnych plików planu. Polecenia uruchamiaj z korzenia Second Brain. Pełne reguły: `00_System/Project_Plan_Standard.md` (rozdz. 4–7) i `.claude/agents/architect-planner.md` (p. 8).

## Zasady
- Skrypty `scripts/plan_ctx.py` i `scripts/fence_lint.py` wyłącznie czytają (nigdy nie zapisują plików i nie blokują `.git/index`).
- Plan zmienia się wyłącznie po decyzji Właściciela (płoty i zmiany Sprintu po „Zatwierdzam”); nie uruchamiaj zadań za Właściciela.
- Szkic płotu zapisuj w `scratchpad` (katalog tymczasowy sesji), nigdy w `docs/tasks/` przed „Zatwierdzam”.
- Backlog i rejestry `01_Projects/*/README.md` edytuj dokładną zamianą fragmentu (nigdy nadpisaniem całego pliku); przed każdym commitem sprawdź `git diff --cached --stat` (przy dopisywaniu same `+`, ubytek = stop).
- Większe pliki planu (`ROADMAP.md`, backlogi, rejestry) czytaj wyłącznie punktowo fragmentami po wyniku skryptu.

## Przegląd planu
1. Uruchom punkt kontrolny startu sesji:
   `python3 scripts/plan_ctx.py status` (opcjonalnie `--product <produkt>`).
2. Dla ticketów wymagających decyzji lub wyjaśnień uruchom:
   `python3 scripts/plan_ctx.py ticket <KLUCZ-NNN>`.
3. Zaproponuj Właścicielowi odhaczenia `Gotowość:` (`[x]` z dowodem: commit, pomiar, wpis dziennika) oraz działania z sekcji `RAID do działania:` (wg `Project_Plan_Standard.md` rozdz. 4–5 i 7).

## Nowa funkcja / poprawka → triage
1. Wyszukaj kolizje i istniejące wątki w planie:
   `python3 scripts/plan_ctx.py triage "<słowa kluczowe>" [--product <produkt>] [--paths a,b]`.
2. Przedstaw Właścicielowi zwięzłą propozycję triage (rozdz. 6 standardu):
   - typ (funkcja / poprawka / dług / ryzyko), produkt, Epik,
   - wpływ na aktywny Sprint (kolizje ścieżek, zależności), proponowany horyzont i warunki `Gotowość:`,
   - opcje z rekomendacją: bieżący Sprint (tylko bez kolizji) / następny Sprint / `Next` / `Later` / odrzucenie.
3. Po decyzji Właściciela pobierz numer (`python3 scripts/plan_ctx.py next-id <KLUCZ>`) i utrwal wynik w wersjonowanych plikach (dziennik `ROADMAP.md`, tabela RAID lub wiersz backlogu), commitując z `Refs: <KLUCZ>-001` / `Refs: SB-001`.

## Szkic płotu
1. Pobierz kontekst i wolny numer:
   `python3 scripts/plan_ctx.py ticket <KLUCZ-NNN>` oraz `python3 scripts/plan_ctx.py next-id <KLUCZ>`.
2. Zweryfikuj „Stan obecny” na aktualnym `main` (pomiar i SHA w nagłówku sekcji).
3. Napisz szkic płotu w `scratchpad` według `docs/tasks/TEMPLATE.md` repozytorium docelowego.
4. Sprawdź mechaniczną część listy (a)–(i) z `architect-planner.md` p. 8:
   `python3 scripts/fence_lint.py <ścieżka_szkicu>` (opcjonalnie `--repo <repo>`). Poprawiaj szkic do zera `ERROR`.
5. Przekaż szkic do recenzji `contract-fence-reviewer` (weryfikuje punkty (b), (c), (g) oraz ostrzeżenia `WARN`). Ustalenia P0/P1 popraw przed pokazaniem Właścicielowi razem z werdyktem recenzji.
6. Dopiero po „Zatwierdzam” zapisz plik w `docs/tasks/<KLUCZ>-NNN.md`, zaktualizuj backlog i rejestr i wykonaj obustronny commit po kontroli `git diff --cached --stat`.

## Triage skrzynki
1. Sprawdź sekcję `Skrzynki:` w wyniku `python3 scripts/plan_ctx.py status`.
2. Odczytaj nieprzetworzone notatki `work/<nazwa>/inbox/*.md` i przeprowadź triage jak wyżej.
3. Po decyzji Właściciela i utrwaleniu wyniku w plikach planu dopisz w notatce linię `**Stan:** przetworzone <RRRR-MM-DD> — <odsyłacz do ticketu / RAID / dziennika>`.
