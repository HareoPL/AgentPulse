# Mapa publikacji w Confluence — AgentPulse

Repozytorium jest źródłem prawdy. Confluence służy odbiorcom spoza zespołu deweloperskiego (biznes, wsparcie,
wdrożenia, klient, inne zespoły) i zawiera **publikację** treści z repo w formie dla nich czytelnej.
Publikuje człowiek albo AI na jawne polecenie właściciela, dla konkretnej strony.

## Zasady

1. Każda strona zaczyna się blokiem informacyjnym:
   „Źródło: `<plik w repo>` @ `<tag lub commit>` · stan na `<2026-10-29>` · zmiany wyłącznie przez repozytorium”.
2. Treść edytujemy w repo, potem publikujemy ponownie. Edycja w Confluence, która nie wróciła do repo, jest
   rozjazdem — przy kolejnej publikacji zostanie nadpisana.
3. Publikujemy przy wydaniu (strony wersji) i przy zmianie kontraktu (strony integracyjne). Inne strony —
   gdy zmieni się ich źródło.
4. Bez danych wrażliwych (hasła, klucze, PIN-y, adresy wewnętrzne, dane klientów).
5. Język odbiorcy; dla biznesu bez żargonu, z odwołaniem do strony technicznej.

## Drzewo stron

| Strona | Źródło w repo | Odbiorca | Kiedy aktualizować |
|---|---|---|---|
| AgentPulse — strona główna | `README.md` (cel, komponenty) + profil | wszyscy | przy zmianie zakresu |
| ├─ Architektura | `docs/architektura*.md` | zespoły integrujące | przy zmianie architektury |
| ├─ Kontrakty i integracja | generowane z `contracts/*.json` | integratorzy, inne zespoły | każda zmiana kontraktu |
| ├─ Wydania | `docs/CHANGELOG.md` + `RELEASES.md` | wsparcie, wdrożenia, biznes | każde wydanie |
| ├─ Instrukcje operacyjne (runbooki) | `docs/runbooks/` | operacje, wsparcie | przy zmianie procedury |
| ├─ Decyzje | `docs/decisions.md` | biznes, kierownictwo | przy nowej decyzji |
| └─ Standard prowadzenia projektu | `docs/standard-prowadzenia-projektu.md` (kopia przewodnika z pakietu, utrzymywana w repo) | zespół, nowe osoby | przy zmianie standardu |

<!-- WYPEŁNIJ: przestrzeń Confluence, identyfikator strony nadrzędnej, osoby z prawem publikacji. -->
