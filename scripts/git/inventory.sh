#!/usr/bin/env bash
# Inwentaryzacja gałęzi zdalnych — TYLKO ODCZYT (poza `git fetch --prune`, który odświeża referencje lokalne).
# Wynik: tabela markdown na stdout + propozycja planu w pliku (domyślnie branch-plan.txt) dla archive-branches.sh.
#
#   bash scripts/git/inventory.sh [--remote origin] [--main main] [--review-days 14] [--stale-days 90] [--plan branch-plan.txt] [--no-fetch]
#   REVIEW (≥ review-days bez commita → przegląd z autorem) i STALE (≥ stale-days → propozycja archiwizacji) to progi
#   z reguły git-github.md; wartości z profilu projektu.
#
# Klasyfikacja (propozycja; ostateczny plan zatwierdza właściciel z autorami gałęzi):
#   MAIN        gałąź główna
#   LONG-LIVED  maint/develop/release/legacy/... (LONGLIVED_RE z gates.conf) → MAINT: decyzja właściciela,
#               NIGDY automatyczne DELETE — także gdy chwilowo nie ma własnych commitów (linia utrzymaniowa
#               równa z main istnieje właśnie po to, by przyjąć następny hotfix)
#   MERGED      wszystkie commity są w gałęzi głównej (przodek albo odpowiedniki łatek) → DELETE
#   STALE       niescalona, bez commitów od N dni → ARCHIVE (tag archive/<nazwa> + usunięcie)
#   ACTIVE      niescalona, świeża → KEEP (dokończyć przez PR albo zarchiwizować w ustalonym terminie)
#   UNKNOWN     porównanie z gałęzią główną nie powiodło się → KEEP (rozstrzygnąć ręcznie); błąd nie udaje scalenia
set -uo pipefail
REMOTE=origin; MAIN=main; STALE_DAYS=90; REVIEW_DAYS=14; PLAN=branch-plan.txt; FETCH=1
while [ $# -gt 0 ]; do
  case "$1" in
    --remote) REMOTE="$2"; shift 2 ;;
    --main) MAIN="$2"; shift 2 ;;
    --stale-days) STALE_DAYS="$2"; shift 2 ;;
    --review-days) REVIEW_DAYS="$2"; shift 2 ;;
    --plan) PLAN="$2"; shift 2 ;;
    --no-fetch) FETCH=0; shift ;;
    *) echo "Nieznany argument: $1" >&2; exit 2 ;;
  esac
done
cd "$(git rev-parse --show-toplevel)"
[ "${FETCH}" = 1 ] && git fetch --prune --quiet "${REMOTE}"
BASE="refs/remotes/${REMOTE}/${MAIN}"
git rev-parse -q --verify "${BASE}" >/dev/null || { echo "Brak ${BASE} — podaj --main (np. master)." >&2; exit 2; }
NOW="$(date +%s)"
CONF="scripts/hooks/gates.conf"
LONGLIVED_RE="$( [ -f "${CONF}" ] && grep -E '^SET@@LONGLIVED_RE@@' "${CONF}" | head -1 | awk -F'@@' '{print $3}' )"
LONGLIVED_RE="${LONGLIVED_RE:-^(maint|develop|dev|staging|release|releases|legacy|hotfix|production|prod)(/|$)}"

{
  echo "# Plan porządkowania gałęzi ${REMOTE} (propozycja z $(date +%Y-%m-%d)); format: AKCJA<TAB>gałąź"
  echo "# AKCJE: DELETE (scalona) | ARCHIVE (tag archive/<gałąź> + usunięcie) | KEEP | MAINT (decyzja D-NN)"
} > "${PLAN}"

echo "| Gałąź | Klasa | Propozycja | Ostatni commit | Dni | Autor | Przed/za ${MAIN} | Temat |"
echo "|---|---|---|---|---|---|---|---|"
git for-each-ref --format='%(refname)' "refs/remotes/${REMOTE}/" | while IFS= read -r ref; do
  name="${ref#refs/remotes/${REMOTE}/}"
  [ "${name}" = "HEAD" ] && continue
  ts="$(git log -1 --format=%ct "${ref}")"
  date_s="$(git log -1 --format=%cs "${ref}")"
  author="$(git log -1 --format=%an "${ref}")"
  subject="$(git log -1 --format=%s "${ref}" | cut -c1-60 | sed 's/|/\\|/g')"
  age=$(( (NOW - ts) / 86400 ))
  counts="$(git rev-list --left-right --count "${ref}...${BASE}")"
  ahead="${counts%%[[:space:]]*}"; behind="${counts##*[[:space:]]}"
  # Kolejność jest celowa: nazwa długotrwała PRZED kontrolą scalenia — maint/X.Y chwilowo równa z main
  # nie jest „scalona do usunięcia”, tylko czeka na następny hotfix. Błąd porównania nie udaje scalenia.
  if [ "${name}" = "${MAIN}" ]; then
    cls=MAIN; act=KEEP
  elif printf '%s\n' "${name}" | grep -qiE "${LONGLIVED_RE}"; then
    cls=LONG-LIVED; act=MAINT
  elif ! cherry="$(git cherry "${BASE}" "${ref}" 2>/dev/null)"; then
    cls=UNKNOWN; act=KEEP
  elif [ "${ahead}" = 0 ] || ! printf '%s\n' "${cherry}" | grep -q '^+'; then
    cls=MERGED; act=DELETE
  elif [ "${age}" -ge "${STALE_DAYS}" ]; then
    cls=STALE; act=ARCHIVE
  elif [ "${age}" -ge "${REVIEW_DAYS}" ]; then
    cls=REVIEW; act=KEEP     # próg z reguły git-github.md: przegląd z autorem — dokończyć albo zarchiwizować
  else
    cls=ACTIVE; act=KEEP
  fi
  echo "| \`${name}\` | ${cls} | ${act} | ${date_s} | ${age} | ${author} | +${ahead}/-${behind} | ${subject} |"
  case "${cls}" in
    MAIN) ;;
    LONG-LIVED) printf '%s\t%s\t# LONG-LIVED: decyzja D-NN (MAINT z datą końca albo ARCHIVE z --allow-archive-longlived)\n' "${act}" "${name}" >> "${PLAN}" ;;
    UNKNOWN)    printf '%s\t%s\t# UNKNOWN: porównanie z %s nie powiodło się — rozstrzygnij ręcznie\n' "${act}" "${name}" "${MAIN}" >> "${PLAN}" ;;
    REVIEW)     printf '%s\t%s\t# REVIEW: %s dni bez commita — przegląd z autorem (dokończyć przez PR albo ARCHIVE)\n' "${act}" "${name}" "${age}" >> "${PLAN}" ;;
    *)          printf '%s\t%s\n' "${act}" "${name}" >> "${PLAN}" ;;
  esac
done
echo
echo "Propozycja planu zapisana w ${PLAN}. Przejrzyj z właścicielem i autorami, popraw akcje, potem:"
echo "  bash scripts/git/archive-branches.sh ${PLAN}            # podgląd (nic nie zmienia)"
echo "  bash scripts/git/archive-branches.sh ${PLAN} --apply    # wykonanie — wyłącznie po zgodzie właściciela"
