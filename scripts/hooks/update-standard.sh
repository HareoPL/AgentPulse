#!/usr/bin/env bash
# Aktualizacja standardu w istniejącym projekcie do otagowanej wersji repo standardu.
#
#   bash scripts/hooks/update-standard.sh <tag> [--repo <url|ścieżka>] [--apply]
#
# Domyślnie PODGLĄD: pokazuje, które pliki generyczne (starter-kit/MANIFEST.generic) się zmienią, i diff szablonów
# projektowych (gates.conf, CLAUDE.md.template, .claude/rules/*, docker/test.Dockerfile, Makefile) między wersją
# zapisaną w scripts/hooks/STANDARD_VERSION a <tag>. Z --apply: nadpisuje TYLKO pliki generyczne, zapisuje nową
# wersję w STANDARD_VERSION i uruchamia selftest.sh. Plików projektowych nigdy nie nadpisuje — zmiany w szablonach
# przenosi człowiek/AI świadomie (to one niosą decyzje projektu). Po aktualizacji: commit
# `build(hooks): standard <stara> -> <nowa>` z wynikiem samotestu w treści.
# Repo standardu: zmienna STANDARD_REPO, opcja --repo, albo wpis `SET@@STANDARD_REPO@@<url>` w gates.conf.
set -uo pipefail
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX GIT_COMMON_DIR
# Ten skrypt sam jest w MANIFEST.generic, więc --apply nadpisuje go w trakcie działania — bash czyta plik
# przyrostowo i pada błędem składni (lekcja z pierwszego użycia). Dlatego działamy z kopii tymczasowej.
if [ -z "${UPDATE_STANDARD_REEXEC:-}" ]; then
  SELF_COPY="$(mktemp)"; cp "$0" "${SELF_COPY}"
  UPDATE_STANDARD_REEXEC=1 UPDATE_STANDARD_ORIG="$0" bash "${SELF_COPY}" "$@"; rc=$?
  rm -f "${SELF_COPY}"; exit "${rc}"
fi
TAG="${1:?użycie: update-standard.sh <tag> [--repo <url>] [--apply]}"; shift
APPLY=0; REPO="${STANDARD_REPO:-}"
while [ $# -gt 0 ]; do case "$1" in --apply) APPLY=1; shift ;; --repo) REPO="$2"; shift 2 ;; *) echo "Nieznany argument: $1" >&2; exit 2 ;; esac; done
# Katalog projektu: z położenia ORYGINALNEGO skryptu (<projekt>/scripts/hooks/), nie z kopii tymczasowej ani z cwd.
PROJ="$(cd "$(dirname "${UPDATE_STANDARD_ORIG:-$0}")/../.." && git rev-parse --show-toplevel)" || exit 2
cd "${PROJ}"
CONF="scripts/hooks/gates.conf"
[ -z "${REPO}" ] && [ -f "${CONF}" ] && REPO="$(grep -E '^SET@@STANDARD_REPO@@' "${CONF}" | head -1 | awk -F'@@' '{print $3}')"
[ -n "${REPO}" ] || { echo "✗ Nie znam repo standardu: podaj --repo <url> albo SET@@STANDARD_REPO@@<url> w gates.conf." >&2; exit 2; }
VER_FILE="scripts/hooks/STANDARD_VERSION"
OLD="$(cat "${VER_FILE}" 2>/dev/null | tr -d '[:space:]')"; OLD="${OLD:-brak}"
TMP="$(mktemp -d)"; trap 'rm -rf "${TMP}"' EXIT

echo "== standard ${OLD} → ${TAG} z ${REPO}"
# -c advice.detachedHead=false: bez porady gita o detached HEAD; 2>/dev/null tylko dla szumu klonowania tagu
# adnotowanego z --depth 1 („is not a commit”) — błąd pobrania i tak kończy skrypt komunikatem niżej.
git -c advice.detachedHead=false clone -q --depth 1 --branch "${TAG}" "${REPO}" "${TMP}/new" 2>/dev/null || { echo "✗ nie mogę pobrać ${TAG} z ${REPO}" >&2; exit 1; }
[ -f "${TMP}/new/starter-kit/MANIFEST.generic" ] || { echo "✗ brak starter-kit/MANIFEST.generic w ${TAG} (wersja starsza niż mechanizm aktualizacji)" >&2; exit 1; }
if [ "${OLD}" != brak ]; then
  git -c advice.detachedHead=false clone -q --depth 1 --branch "${OLD}" "${REPO}" "${TMP}/old" 2>/dev/null || echo "!  nie mogę pobrać starej wersji ${OLD} — diff szablonów pominięty"
fi

echo "== pliki generyczne (nadpisywane z ${TAG})"
CHANGED=0
grep -vE '^[[:space:]]*(#|$)' "${TMP}/new/starter-kit/MANIFEST.generic" | while IFS= read -r f; do
  src="${TMP}/new/starter-kit/${f}"
  [ -f "${src}" ] || { echo "!  ${f}: brak w ${TAG} — pomijam"; continue; }
  if [ -f "${f}" ] && cmp -s "${src}" "${f}"; then echo "=  ${f}"; continue; fi
  if [ "${APPLY}" = 1 ]; then mkdir -p "$(dirname "${f}")"; cp "${src}" "${f}"; echo "+  ${f} (zaktualizowany)"; else echo "~  ${f} (zmieni się; podgląd: diff poniżej)"; diff -u "${f}" "${src}" 2>/dev/null | head -40 | sed 's/^/     /'; fi
done

echo "== szablony projektowe (NIE nadpisywane — diff ${OLD} → ${TAG} do ręcznego przeniesienia)"
if [ -d "${TMP}/old" ]; then
  for t in scripts/hooks/gates.conf CLAUDE.md.template .claude/rules docker/test.Dockerfile Makefile PROJECT_PROFILE.md; do
    if ! diff -rq "${TMP}/old/starter-kit/${t}" "${TMP}/new/starter-kit/${t}" >/dev/null 2>&1; then
      echo "~  starter-kit/${t} — zmienił się w standardzie; porównaj ze swoim ${t}:"
      diff -ru "${TMP}/old/starter-kit/${t}" "${TMP}/new/starter-kit/${t}" | head -60 | sed 's/^/     /'
    else
      echo "=  starter-kit/${t}"
    fi
  done
  echo "-- dokumenty standardu (DLA_AI.md, DLA_CZLOWIEKA.md): $(diff -q "${TMP}/old/DLA_AI.md" "${TMP}/new/DLA_AI.md" >/dev/null 2>&1 && echo 'bez zmian' || echo 'zmienione — przeczytaj historię wersji w README repo standardu')"
else
  echo "   (brak starej wersji do porównania — przejrzyj historię wersji w README repo standardu)"
fi

if [ "${APPLY}" = 1 ]; then
  echo "${TAG}" > "${VER_FILE}"
  bash scripts/hooks/install.sh >/dev/null
  echo "== samotest po aktualizacji (postęp sekcji poniżej; pełny log: ${TMP}/selftest.log)"
  bash scripts/hooks/selftest.sh 2>&1 | tee "${TMP}/selftest.log" | grep --line-buffered -E '^\[[0-9:]+\]|^== wynik|^  ✗'
  if grep -qE '^== wynik: [0-9]+ ✓, 0 ✗' "${TMP}/selftest.log"; then
    echo "== gotowe: STANDARD_VERSION=${TAG}. Teraz: przenieś zmiany szablonów (wyżej), potem commit:"
    echo "   git add scripts/hooks scripts/git docker && git commit -m 'build(hooks): standard ${OLD} -> ${TAG}'"
  else
    echo "✗ samotest czerwony po aktualizacji — nie commituj; sprawdź zmiany w gates.conf wymagane przez ${TAG}." >&2; exit 1
  fi
else
  echo "== podgląd zakończony; wykonanie: bash scripts/hooks/update-standard.sh ${TAG} --apply"
fi
