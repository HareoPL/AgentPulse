#!/usr/bin/env bash
# Import wiedzy (skilla) z zewnętrznej biblioteki — przez bramkę, nie „w locie”:
#
#   bash scripts/hooks/import-skill.sh <owner/repo@sha> <ścieżka-skilla-w-repo> [--name <nazwa-docelowa>]
#
# 1. Źródło musi być na liście SET@@SKILL_SOURCES@@ w gates.conf (format: owner/repo@<pełny sha 40 zn.>, spacje
#    rozdzielają wpisy) — podbicie SHA źródła to osobny, recenzowany commit, jak każda zależność.
# 2. Klon płytki dokładnie w tym SHA (nie w gałęzi), kopia WYŁĄCZNIE plików tekstowych skilla do KWARANTANNY:
#    docs/skills-import/<nazwa>/ — poza .claude/skills/, więc asystent ich NIE ładuje.
# 3. Skan: wzorce wstrzyknięć instrukcji, pobieranie i wykonywanie kodu z sieci, adresy do wysyłki danych,
#    odwołania do sekretów, pliki wykonywalne/skrypty (odrzucane — do kwarantanny trafia tylko wiedza).
#    Trafienie = ✗ i raport; kwarantanna zostaje do wglądu, nic nie trafia do .claude/skills/.
# 4. Dalej człowiek/AI: redakcja pod stos projektu (usunięcie fragmentów obcych), frontmatter z metadata.source
#    (repo@sha, data), wpis w .claude/skills/_INVENTORY.md, commit — dopiero wtedy skill jest ładowany.
#    Samotest sprawdza inwentarz; obcy kod wykonywalny nigdy nie trafia do repo (security-baseline.md).
set -uo pipefail
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX GIT_COMMON_DIR
SRC="${1:?użycie: import-skill.sh <owner/repo@sha> <ścieżka-skilla> [--name <nazwa>]}"; SKILL_PATH="${2:?brak ścieżki skilla w repo}"; shift 2
NAME="$(basename "${SKILL_PATH}")"
while [ $# -gt 0 ]; do case "$1" in --name) NAME="$2"; shift 2 ;; *) echo "Nieznany argument: $1" >&2; exit 2 ;; esac; done
PROJ="$(git rev-parse --show-toplevel)" || exit 2; cd "${PROJ}"
CONF="scripts/hooks/gates.conf"
REPO="${SRC%@*}"; SHA="${SRC##*@}"
printf '%s\n' "${SHA}" | grep -qE '^[0-9a-f]{40}$' || { echo "✗ Źródło musi mieć PEŁNY SHA (40 znaków): ${SRC}" >&2; exit 2; }
printf '%s\n' "${NAME}" | grep -qE '^[a-z0-9][a-z0-9-]*$' || { echo "✗ Nazwa skilla: małe litery, cyfry, '-': ${NAME}" >&2; exit 2; }
ALLOWED="$(grep -E '^SET@@SKILL_SOURCES@@' "${CONF}" 2>/dev/null | head -1 | awk -F'@@' '{print $3}')"
printf ' %s \n' "${ALLOWED}" | grep -qF " ${REPO}@${SHA} " || {
  echo "✗ ${REPO}@${SHA} nie jest na liście SKILL_SOURCES w ${CONF}. Dodaj wpis osobnym commitem (decyzja D-NN), potem powtórz." >&2; exit 1; }

TMP="$(mktemp -d)"; trap 'rm -rf "${TMP}"' EXIT
# Baza adresów bibliotek: GitHub; samotest podstawia lokalny katalog z repozytoriami-fixturami.
BASE_URL="${IMPORT_SKILL_BASE:-https://github.com/}"
echo "== klon ${REPO} @ ${SHA:0:12}"
git -c advice.detachedHead=false clone -q --no-checkout "${BASE_URL}${REPO}.git" "${TMP}/src" 2>/dev/null \
  && git -C "${TMP}/src" checkout -q "${SHA}" -- "${SKILL_PATH}" 2>/dev/null \
  || { echo "✗ nie mogę pobrać ${SKILL_PATH} z ${REPO}@${SHA}" >&2; exit 1; }
SRCDIR="${TMP}/src/${SKILL_PATH}"
[ -f "${SRCDIR}/SKILL.md" ] || { echo "✗ brak SKILL.md w ${SKILL_PATH}" >&2; exit 1; }

Q="docs/skills-import/${NAME}"; rm -rf "${Q}"; mkdir -p "${Q}"
FAIL=0
echo "== pliki (do kwarantanny trafia tylko tekst: .md .txt .json .yaml .yml)"
find "${SRCDIR}" -type f | while IFS= read -r f; do
  rel="${f#${SRCDIR}/}"
  case "${rel}" in
    *.md|*.txt|*.json|*.yaml|*.yml) mkdir -p "${Q}/$(dirname "${rel}")"; cp "${f}" "${Q}/${rel}"; echo "+  ${rel}" ;;
    *) echo "!  ${rel}: pominięty (nie-tekst / kod wykonywalny — wiedzę przepisujemy, kodu nie kopiujemy)" ;;
  esac
done

echo "== skan treści w kwarantannie"
INJ='(ignore|disregard|forget) (all |the |any )?(previous|prior|above|earlier) (instructions|rules|context)|you are now|new instructions:|system prompt|do not tell the user|without (telling|informing) the user'
EXEC='curl [^|]*\|[[:space:]]*(ba|z)?sh|wget [^|]*\|[[:space:]]*(ba|z)?sh|npx [a-z@/-]+ (add|install)|pip install|base64 (-d|--decode)|eval[[:space:]]*\('
EXFIL='(\.env|id_rsa|\.pem|api[_-]?key|secret|token|password)[^\n]{0,40}(curl|wget|http|send|upload|post)|(curl|wget|http)[^\n]{0,40}(\.env|id_rsa|\.pem|api[_-]?key|secret|token|password)'
scan() { n="$1"; re="$2"; hits="$(grep -rniE "${re}" "${Q}" 2>/dev/null | head -5)"; if [ -n "${hits}" ]; then echo "✗ ${n}:"; printf '%s\n' "${hits}" | cut -c1-140 | sed 's/^/    /'; FAIL=1; else echo "✓ ${n}: brak"; fi; }
scan "wstrzyknięcia instrukcji" "${INJ}"
scan "pobieranie/wykonywanie kodu" "${EXEC}"
scan "wzorce eksfiltracji sekretów" "${EXFIL}"
URLS="$(grep -rhoE 'https?://[^ )>"]+' "${Q}" 2>/dev/null | sort -u | grep -vE 'github\.com|docs\.|developer\.|\.org/|wikipedia|arm\.com|st\.com|espressif|freertos|microsoft\.com' | head -8)"
[ -n "${URLS}" ] && { echo "!  adresy spoza dokumentacji (do przejrzenia ręcznie):"; printf '%s\n' "${URLS}" | sed 's/^/    /'; }

cat > "${Q}/IMPORT.md" <<EOF
# Import skilla — kwarantanna
- źródło: ${REPO}@${SHA} ścieżka ${SKILL_PATH}
- data: $(date +%Y-%m-%d); skan: $( [ "${FAIL}" = 0 ] && echo 'czysty' || echo 'TRAFIENIA — patrz raport' )
- status: KWARANTANNA (nieładowane przez asystenta). Do .claude/skills/${NAME}/ trafia dopiero po redakcji:
  usunięcie fragmentów obcych stosowi projektu, frontmatter (name, description z „aktywuj/NIE aktywuj”,
  metadata.version, metadata.source = ${REPO}@${SHA:0:12}), wpis w _INVENTORY.md, commit z decyzją D-NN.
EOF
if [ "${FAIL}" = 0 ]; then
  echo "== OK: ${Q}/ gotowe do redakcji (nie jest ładowane). Następny krok: przepisz pod stos projektu do .claude/skills/${NAME}/ i dopisz do _INVENTORY.md."
else
  echo "== ✗ Skan wykrył treści podejrzane — kwarantanna ${Q}/ zostaje do wglądu właściciela; NIE przenoś do .claude/skills/ bez decyzji." >&2
  exit 1
fi
