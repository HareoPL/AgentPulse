---
description: Reguły dokumentacji AgentPulse — repo jako źródło prawdy, CHANGELOG, RELEASES, backlog, decyzje, README, publikacja w Confluence
paths:
  - "docs/**"
  - "!docs/tasks/**"
  - "**/README.md"
  - "RELEASES.md"
  - "contracts/**"
metadata:
  version: "1.1.0"
  last-reviewed: "2026-12-04"
---

# Dokumentacja — reguły

## Gdzie co żyje

| Dokument | Miejsce | Odbiorca | Aktualizacja |
|---|---|---|---|
| Jak zbudować, przetestować, uruchomić | `README.md` (korzeń + każdy katalog najwyższego poziomu) | deweloper, recenzent | razem ze zmianą komend/struktury |
| Historia zmian | `docs/CHANGELOG.md` (sekcja per komponent, wpis per wersja) | zespół, wsparcie | każdy commit kodu produkcyjnego |
| Wydania i wdrożenia | `RELEASES.md` (wersja, tag, commit, SHA-256, gdzie wdrożone, kiedy) | wdrożenia, wsparcie, audyt | każde wydanie/wdrożenie |
| Odstępstwa od kontraktów, dług z kryterium zamknięcia | `docs/plans/backlog.md` (`AGP-NNN`) | zespół | razem z wpisem w `deviations` |
| Decyzje właściciela | `docs/decisions.md` (D-NN: kontekst, decyzja, skutki, data) | wszyscy | przy każdej decyzji |
| Kontrakty (czytelna postać) | generowane z `contracts/*.json` | integratorzy, inne zespoły | generator, nie ręcznie |
| Architektura, runbooki, audyty | `docs/` | zespół, operacje | przy zmianie |
| Publikacja dla odbiorców spoza zespołu | Confluence — wg `docs/publikacja/confluence.md` | biznes, wsparcie, klient | przy wydaniu, na polecenie właściciela |

## Zasady

1. **Repozytorium jest źródłem prawdy.** Confluence jest publikacją z repo, nigdy odwrotnie. Każda strona
   Confluence ma nagłówek: „Źródło: `<plik w repo>` @ `<tag lub commit>`, stan na `<data>`”. Zmiana treści
   = zmiana w repo, potem ponowna publikacja.
2. **Publikacja tylko na polecenie właściciela.** AI przygotowuje treść (markdown gotowy do przeniesienia);
   publikuje człowiek albo AI na jawne polecenie dla konkretnej strony.
3. **Dokumentacja jest weryfikowalna**: komendy w README działają na czystym klonie; ścieżki istnieją;
   twierdzenia o zachowaniu mają odwołanie do testu albo kodu. Dokument sprzeczny z kodem jest błędem —
   poprawiamy albo usuwamy.
4. **Jedno miejsce na jedną wiedzę.** Zamiast kopiować — linkujemy. Duplikat, który się rozjedzie, jest gorszy
   niż brak dokumentu.
5. **CHANGELOG** w formacie: `## <komponent> X.Y.Z — RRRR-MM-DD` + punkty `Dodano / Zmieniono / Naprawiono /
   Usunięto`, każdy z ticketem. Pisany dla czytelnika, który nie widział kodu: *co się zmieniło w zachowaniu*.
6. **Język**: polski, poprawna ortografia; identyfikatory, komendy, nazwy protokołów w oryginale.
7. **Materiał procesowy** (plany robocze, raporty z wdrożeń, notatki ze spotkań) nie trafia do repo, dopóki
   właściciel nie zdecyduje inaczej. Repo zawiera to, czego potrzebuje produkt i jego utrzymanie.
8. **Przegląd zastanych dokumentów**: decyzja `KEEP` / `REWRITE` / `DELETE` / `MOVE` / `FREEZE` dla każdego,
   po weryfikacji z kodem.
9. Dane wrażliwe (hasła, klucze, PIN-y, dane klientów, adresy wewnętrzne) nie trafiają do dokumentacji w repo
   ani w Confluence; odwołujemy się do magazynu sekretów.
