#!/usr/bin/env bash
# Te same bramki co hooki lokalne, uruchomione na zakresie commitów (CI na pull requeście, przegląd gałęzi).
# To jest druga linia obrony: `git commit --no-verify` na laptopie nie omija tego przebiegu.
#
#   bash scripts/hooks/check-range.sh <base> <head>        # np. origin/main HEAD
#
# 1. pre-commit w trybie zakresu (GATE_BASE/GATE_HEAD): sekrety, TODO, pominięcia, FORBID, CHANGELOG, placeholdery
#    na diffie base..head (testy TEST pomijane — CI uruchamia pełny przebieg osobno: docker/run-tests.sh).
# 2. commit-msg dla KAŻDEGO commita zakresu (GATE_COMMIT): format, stopki Bez-testu/Bez-wersji/Mutacja/Test-usunięty
#    względem zmian tego commita.
# 3. bramka jakości kodu (QUALITY_GATE w gates.conf, domyślnie off): JEDNO wywołanie check_quality.py --range
#    <merge-base>..<head> przez commit-msg --quality-range (commit-msg z GATE_COMMIT narzędzia nie woła).
# Wymaga pełnej historii (actions/checkout z fetch-depth: 0) i WYMELDOWANEGO CZUBKA PR (ref: head.sha), nie
# syntetycznego refs/pull/<n>/merge — ten jest merge commitem i zostałby odrzucony. Merge commit w zakresie
# (np. „Merge branch 'main' into …”) jest celowo czerwony: historia liniowa, aktualizacja gałęzi przez rebase.
set -uo pipefail
BASE="${1:?użycie: check-range.sh <base> <head>}"; HEAD_REF="${2:-HEAD}"
cd "$(git rev-parse --show-toplevel)"
BASE_SHA="$(git rev-parse "${BASE}")" || exit 2
HEAD_SHA="$(git rev-parse "${HEAD_REF}")" || exit 2
MB="$(git merge-base "${BASE_SHA}" "${HEAD_SHA}")" || { echo "✗ brak wspólnego przodka ${BASE}..${HEAD_REF}" >&2; exit 2; }
FAIL=0
echo "== bramki treści na zakresie ${MB:0:7}..${HEAD_SHA:0:7}"
GATE_BASE="${MB}" GATE_HEAD="${HEAD_SHA}" GATE_SKIP_TEST=1 bash scripts/hooks/pre-commit || FAIL=1
echo "== bramki komunikatów commitów"
TMPM="${TMPDIR:-/tmp}/check-range.$$.msg"; trap 'rm -f "${TMPM}"' EXIT
for c in $(git rev-list --reverse "${MB}..${HEAD_SHA}"); do
  if [ "$(git rev-list --parents -n1 "${c}" | wc -w)" -gt 2 ]; then
    echo "✗ ${c:0:7} Merge commit w zakresie — historia liniowa: git rebase, nie merge (czubek PR wymeldowany jako head.sha?)"; FAIL=1; continue
  fi
  git log -1 --format=%B "${c}" > "${TMPM}"
  if GATE_COMMIT="${c}" bash scripts/hooks/commit-msg "${TMPM}"; then
    echo "✓ ${c:0:7} $(git log -1 --format=%s "${c}" | cut -c1-70)"
  else
    echo "✗ ${c:0:7} $(git log -1 --format=%s "${c}" | cut -c1-70)"; FAIL=1
  fi
done
echo "== bramka jakości kodu na zakresie ${MB:0:7}..${HEAD_SHA:0:7} (QUALITY_GATE w gates.conf)"
bash scripts/hooks/commit-msg --quality-range "${MB}..${HEAD_SHA}" "${MB:0:7}..${HEAD_SHA:0:7}" < /dev/null || FAIL=1
[ "${FAIL}" = 0 ] && echo "== bramki zakresu zielone" || echo "== bramki zakresu CZERWONE"
exit "${FAIL}"
