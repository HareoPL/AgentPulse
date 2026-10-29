#!/usr/bin/env bash
# Wykonuje zatwierdzony plan porządkowania gałęzi (z inventory.sh, poprawiony przez właściciela).
# DOMYŚLNIE PODGLĄD: wypisuje polecenia, niczego nie zmienia. Wykonanie wymaga --apply i zgody właściciela.
#
#   bash scripts/git/archive-branches.sh <plan> [--remote origin] [--main main] [--reason "tekst"] [--apply]
#
# Plan: linie "AKCJA<TAB>gałąź"; # = komentarz.
#   DELETE   gałąź scalona — usunięcie na remote (weryfikacja scalenia jeszcze raz przed usunięciem)
#   ARCHIVE  tag adnotowany archive/<gałąź> na końcu gałęzi, push tagu, usunięcie gałęzi
#   KEEP / MAINT — bez zmian (MAINT: gałąź utrzymaniowa wg decyzji D-NN; zmiana nazwy na maint/X.Y ręcznie)
# Gałąź długotrwała (LONGLIVED_RE z gates.conf: maint/, legacy/, release/...) NIE podlega DELETE — nawet gdy
# chwilowo nie ma własnych commitów; jej usunięcie wymaga ARCHIVE (tag) i jawnego --allow-archive-longlived.
# Bezpieczeństwo: tag jest tworzony i WYSŁANY przed usunięciem gałęzi; niepowodzenie któregokolwiek kroku
# przerywa obsługę tej gałęzi (gałąź zostaje). Gdy tag już istnieje na innym commicie — gałąź jest pomijana.
set -uo pipefail
PLAN=""; ALLOW_LL=0; REMOTE=origin; REASON="porządkowanie gałęzi (standard: jedna linia rozwoju)"; APPLY=0; MAIN=main
while [ $# -gt 0 ]; do
  case "$1" in
    --remote) REMOTE="$2"; shift 2 ;;
    --reason) REASON="$2"; shift 2 ;;
    --main) MAIN="$2"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    --allow-archive-longlived) ALLOW_LL=1; shift ;;
    -*) echo "Nieznany argument: $1" >&2; exit 2 ;;
    *) PLAN="$1"; shift ;;
  esac
done
[ -f "${PLAN}" ] || { echo "Użycie: $0 <plan> [--remote origin] [--main main] [--reason ...] [--apply]" >&2; exit 2; }
cd "$(git rev-parse --show-toplevel)"
git fetch --prune --quiet "${REMOTE}" || { echo "✗ git fetch ${REMOTE} nie powiódł się — przerywam." >&2; exit 1; }
BASE="refs/remotes/${REMOTE}/${MAIN}"
git rev-parse -q --verify "${BASE}" >/dev/null || { echo "✗ Brak ${BASE} — podaj --main (np. master) i nazwę remote, nie URL." >&2; exit 1; }
TODAY="$(date +%Y-%m-%d)"
CONF="scripts/hooks/gates.conf"
LONGLIVED_RE="$( [ -f "${CONF}" ] && grep -E '^SET@@LONGLIVED_RE@@' "${CONF}" | head -1 | awk -F'@@' '{print $3}' )"
LONGLIVED_RE="${LONGLIVED_RE:-^(maint|develop|dev|staging|release|releases|legacy|hotfix|production|prod)(/|$)}"
is_longlived() { printf '%s
' "$1" | grep -qiE "${LONGLIVED_RE}"; }
# Wykonuje polecenie (albo tylko je wypisuje w podglądzie); zwraca kod wyjścia polecenia.
run() {
  if [ "${APPLY}" = 1 ]; then echo "+ $*"; "$@"; else echo "[podgląd] $*"; fi
}
[ "${APPLY}" = 1 ] && echo "=== WYKONANIE na ${REMOTE} ===" || echo "=== PODGLĄD (bez --apply nic nie jest zmieniane) ==="

ERR=0
# Trzecia kolumna (komentarz inventory.sh, np. "# LONG-LIVED: …") jest ignorowana.
while IFS="$(printf '\t')" read -r action branch _comment; do
  case "${action}" in ''|\#*) continue ;; esac
  [ -z "${branch}" ] && { echo "!  linia '${action}': brak nazwy gałęzi (pola rozdziela tabulator)"; ERR=1; continue; }
  ref="refs/remotes/${REMOTE}/${branch}"
  if ! git rev-parse -q --verify "${ref}" >/dev/null; then echo "!  ${branch}: brak na ${REMOTE} — pomijam"; continue; fi
  sha="$(git rev-parse "${ref}")"
  case "${action}" in
    DELETE)
      if is_longlived "${branch}"; then
        echo "!  ${branch}: gałąź długotrwała — DELETE zabronione (linia utrzymaniowa równa z ${MAIN} istnieje po to, by przyjąć hotfix); użyj MAINT albo ARCHIVE z --allow-archive-longlived"; ERR=1; continue
      fi
      if ! cherry="$(git cherry "${BASE}" "${ref}" 2>/dev/null)"; then
        echo "!  ${branch}: nie mogę porównać z ${MAIN} — pomijam"; ERR=1; continue
      fi
      if printf '%s\n' "${cherry}" | grep -q '^+'; then
        echo "!  ${branch}: ma commity spoza ${MAIN} (albo scalona przez squash) — zmień akcję na ARCHIVE; pomijam"; ERR=1; continue
      fi
      run git push "${REMOTE}" --delete "${branch}" || { echo "!  ${branch}: usunięcie nie powiodło się"; ERR=1; }
      ;;
    ARCHIVE)
      if is_longlived "${branch}" && [ "${ALLOW_LL}" != 1 ]; then
        echo "!  ${branch}: gałąź długotrwała — archiwizacja wymaga decyzji D-NN i --allow-archive-longlived"; ERR=1; continue
      fi
      tag="archive/${branch}"
      if git rev-parse -q --verify "refs/tags/${tag}" >/dev/null; then
        if [ "$(git rev-parse "refs/tags/${tag}^{commit}")" != "${sha}" ]; then
          echo "!  ${branch}: tag ${tag} istnieje na innym commicie — pomijam (rozstrzygnij ręcznie)"; ERR=1; continue
        fi
      else
        author="$(git log -1 --format='%an, %cs' "${sha}")"
        run git tag -a "${tag}" "${sha}" -m "Archiwum gałęzi ${branch} (${TODAY}). Powód: ${REASON}. Ostatni commit: ${author}. Przywrócenie: git switch -c <nowa-nazwa> ${tag}" \
          || { echo "!  ${branch}: utworzenie tagu nie powiodło się — gałąź zostaje"; ERR=1; continue; }
      fi
      run git push "${REMOTE}" "refs/tags/${tag}" \
        || { echo "!  ${branch}: push tagu nie powiódł się — gałąź zostaje (tag lokalny: ${tag})"; ERR=1; continue; }
      run git push "${REMOTE}" --delete "${branch}" || { echo "!  ${branch}: usunięcie nie powiodło się (tag ${tag} jest na remote)"; ERR=1; }
      ;;
    KEEP|MAINT) echo "=  ${branch}: ${action} — bez zmian" ;;
    *) echo "!  ${branch}: nieznana akcja '${action}'"; ERR=1 ;;
  esac
done < "${PLAN}"
[ "${APPLY}" = 1 ] || echo "Podgląd zakończony. Wykonanie: dodaj --apply (po zgodzie właściciela)."
exit "${ERR}"
