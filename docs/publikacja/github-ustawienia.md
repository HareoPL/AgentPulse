# Ustawienia GitHub — lista kontrolna AgentPulse

Wykonuje osoba z uprawnieniami administratora repozytorium (albo AI na jawne polecenie właściciela).
Po wykonaniu: eksport rulesetów (Settings → Rules → Export) dołączony do raportu odbioru.

## Repozytorium (Settings → General)

- [ ] Gałąź domyślna: `main`.
- [ ] Pull Requests: **wyłączone** „Allow merge commits”; **włączone** „Allow rebase merging” (domyślne —
      zachowuje commity ze stopkami `Bez-testu:`/`Bez-wersji:`/`Mutacja:`, które są śladem decyzji);
      „Allow squash merging” tylko gdy profil tak stanowi — squash składa commit z tytułu i opisu PR, więc
      stopki trzeba przenieść do opisu PR (szablon PR ma na to pola), inaczej znikają z historii `main`.
- [ ] **Włączone** „Automatically delete head branches”.
- [ ] „Always suggest updating pull request branches” — włączone.
- [ ] Wiki i Projects — wyłączone, jeśli dokumentacja żyje w repo i Confluence (jedno miejsce na jedną wiedzę).

## Ruleset `main` (Settings → Rules → Rulesets → New branch ruleset)

- Cel: gałąź domyślna **oraz wzorzec `maint/**`** (linia utrzymaniowa jest w terenie — ta sama ochrona).
  Egzekwowanie: **Active**. Lista obejść (bypass): pusta albo wyłącznie właściciel z uzasadnieniem w D-NN
  (ścieżka hotfixu z profilu, sekcja H).
- [ ] Restrict deletions.
- [ ] Block force pushes.
- [ ] Require linear history.
- [ ] Require a pull request before merging — wymagane zatwierdzenia: <!-- WYPEŁNIJ: 1 (zespół) / 0 (jednoosobowy) -->;
      odrzucanie nieaktualnych zatwierdzeń po nowych commitach; wymagane rozwiązanie wątków.
- [ ] Require status checks to pass — checki `tests` (`.github/workflows/tests.yml`, przebieg recenzenta)
      **i `gates`** (`.github/workflows/gates.yml`: samotest bramek + te same bramki co hooki na diffie PR
      i każdym commicie — druga linia, której `--no-verify` nie omija); „Require branches to be up to date
      before merging” (autor aktualizuje gałąź przez `git rebase main` + `git push --force-with-lease`).
- [ ] Require review from Code Owners (gdy jest `CODEOWNERS`). W `CODEOWNERS` kod produktu (`*`) należy do
      zespołu, a kanon (`contracts/`, `.claude/`, hooki, `.github/`, `RELEASES.md`) do właściciela — inaczej
      właściciel staje się wąskim gardłem każdego PR.

## Ruleset tagów (New tag ruleset)

- Cel: `v*`, `*/v*`, `archive/*`.
- [ ] Restrict creations — tylko rola maintainer / właściciel.
- [ ] Restrict updates.
- [ ] Restrict deletions.

## Ruleset nazw gałęzi (opcjonalnie, plan GitHub z obsługą wzorców nazw)

- Cel: wszystkie gałęzie poza `main`; „Restrict creations” z wyjątkiem nazw pasujących do
  `{feat,fix,refactor,perf,test,docs,build,ci,chore}/AGP-*` i `maint/*` (lista typów = `BRANCH_RE`
  w `gates.conf`; samotest sprawdza zgodność tego dokumentu). Lokalnie to samo pilnuje `pre-push`.

## Pliki w repozytorium

- [ ] `.github/workflows/tests.yml` — CI uruchamia `sh docker/run-tests.sh` (ta sama komenda co recenzent).
      Akcje przypięte do SHA commita, nie do ruchomego tagu.
- [ ] `.github/pull_request_template.md`.
- [ ] `.github/CODEOWNERS` — właściciele katalogów (kontrakty, reguły, hooki zawsze z właścicielem projektu).
- [ ] `.gitattributes` — końce wierszy; `.gitignore` — materiał poufny i artefakty build.
- [ ] Gałęzie po scaleniu PR usuwa GitHub (auto-delete). Ręczne usunięcie gałęzi niescalonej albo scalonej przez
      squash wyłącznie przez `scripts/git/archive-branches.sh` (tag `archive/*`).

## Sekrety i bezpieczeństwo (Settings → Code security)

- [ ] Secret scanning + push protection — włączone (jeśli dostępne w planie).
- [ ] Dependabot alerts — włączone; aktualizacje wersji przypiętych = osobne PR.
- [ ] Sekrety CI w Settings → Secrets, nigdy w plikach repo.
