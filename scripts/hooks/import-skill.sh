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
# 5. Walidator struktury i budżetu (1.9.2): validate_skill.py obok tego skryptu — po skanie na kwarantannie, a na
#    żądanie bez importu: bash scripts/hooks/import-skill.sh --validate <katalog-lub-zip> [--public] [--check-ssot <korzeń>]
set -uo pipefail
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX GIT_COMMON_DIR
HOOKS_DIR="$(cd "$(dirname "$0")" && pwd)"
# Interpreter walidatora: python3, a gdy go nie ma (Git Bash na Windows) — python.
skill_python() { if command -v python3 >/dev/null 2>&1; then echo python3; elif command -v python >/dev/null 2>&1; then echo python; fi; }
if [ "${1:-}" = "--validate" ]; then
  shift; PY="$(skill_python)"
  [ -n "${PY}" ] || { echo "✗ --validate: brak interpretera python3/python" >&2; exit 2; }
  PYTHONIOENCODING=utf-8 "${PY}" "${HOOKS_DIR}/validate_skill.py" "$@"; exit $?
fi
SRC="${1:?użycie: import-skill.sh <owner/repo@sha> <ścieżka-skilla> [--name <nazwa>] | --validate <katalog-lub-zip>}"; SKILL_PATH="${2:?brak ścieżki skilla w repo}"; shift 2
NAME="$(basename "${SKILL_PATH}")"
while [ $# -gt 0 ]; do case "$1" in --name) NAME="$2"; shift 2 ;; *) echo "Nieznany argument: $1" >&2; exit 2 ;; esac; done
# Walidacja wejścia przed klonowaniem: ścieżka skilla względna, bez '\' i bez segmentu '..' (path traversal);
# nazwa wg specyfikacji agentskills.io (do 64 znaków, bez '-' na brzegach i bez '--').
case "${SKILL_PATH}" in /*|\\*|*\\*) echo "✗ Ścieżka skilla musi być względna, bez '/' i '\\' na początku i bez '\\': ${SKILL_PATH}" >&2; exit 2 ;; esac
printf '%s\n' "${SKILL_PATH}" | grep -qE '(^|/)\.\.(/|$)' && { echo "✗ Ścieżka skilla nie może zawierać segmentu '..': ${SKILL_PATH}" >&2; exit 2; }
printf '%s\n' "${NAME}" | grep -qE '^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$' && ! printf '%s\n' "${NAME}" | grep -qF -- '--' \
  || { echo "✗ Nazwa skilla: małe litery, cyfry, pojedyncze '-' (bez '--' i bez '-' na brzegach), do 64 znaków: ${NAME}" >&2; exit 2; }
PROJ="$(git rev-parse --show-toplevel)" || exit 2; cd "${PROJ}"
CONF="scripts/hooks/gates.conf"
REPO="${SRC%@*}"; SHA="${SRC##*@}"
printf '%s\n' "${SHA}" | grep -qE '^[0-9a-f]{40}$' || { echo "✗ Źródło musi mieć PEŁNY SHA (40 znaków): ${SRC}" >&2; exit 2; }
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
# Dowiązania symboliczne w paczce blokują import, zanim cokolwiek trafi do kwarantanny (cel poza paczką).
LINKS="$(find "${SRCDIR}" -type l 2>/dev/null)"
if [ -n "${LINKS}" ]; then
  echo "✗ Paczka skilla zawiera dowiązania symboliczne — import zablokowany:" >&2
  printf '%s\n' "${LINKS}" | sed "s|^${SRCDIR}/|    |" >&2
  exit 1
fi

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
# '.' zamiast '[^\n]': w ERE '\n' w nawiasach to znaki '\' i 'n', więc klasa odrzucała każdą linię z literą 'n'.
EXFIL='(\.env|id_rsa|\.pem|api[_-]?key|secret|token|password).{0,40}(curl|wget|http|send|upload|post)|(curl|wget|http).{0,40}(\.env|id_rsa|\.pem|api[_-]?key|secret|token|password)'
scan() { n="$1"; re="$2"; hits="$(grep -rniE "${re}" "${Q}" 2>/dev/null | head -5)"; if [ -n "${hits}" ]; then echo "✗ ${n}:"; printf '%s\n' "${hits}" | cut -c1-140 | sed 's/^/    /'; FAIL=1; else echo "✓ ${n}: brak"; fi; }
scan "wstrzyknięcia instrukcji" "${INJ}"
scan "pobieranie/wykonywanie kodu" "${EXEC}"
scan "wzorce eksfiltracji sekretów" "${EXFIL}"
# Allowlista dokumentacji zakotwiczona do pełnego hosta (podciąg 'docs.' czy '.org/' przepuszczał dowolną domenę).
DOC_HOSTS='^https?://([A-Za-z0-9-]+\.)*(github\.com|arm\.com|st\.com|espressif\.com|freertos\.org|wikipedia\.org|microsoft\.com|agentskills\.io)(/|$)'
URLS="$(grep -rhoE 'https?://[^ )>"]+' "${Q}" 2>/dev/null | sort -u | grep -vE "${DOC_HOSTS}" | head -8)"
[ -n "${URLS}" ] && { echo "!  adresy spoza dokumentacji (do przejrzenia ręcznie):"; printf '%s\n' "${URLS}" | sed 's/^/    /'; }
echo "== walidator struktury i budżetu (validate_skill.py)"
PY="$(skill_python)"; VALID=""
if [ -z "${PY}" ]; then
  VALID="✗ brak interpretera python3/python — walidator nieuruchomiony"; FAIL=1
elif ! VALID="$(PYTHONIOENCODING=utf-8 "${PY}" "${HOOKS_DIR}/validate_skill.py" "${Q}" 2>&1)"; then
  FAIL=1
fi
printf '%s\n' "${VALID}" | sed 's/^/    /'

cat > "${Q}/IMPORT.md" <<EOF
# Import skilla — kwarantanna
- źródło: ${REPO}@${SHA} ścieżka ${SKILL_PATH}
- data: $(date +%Y-%m-%d); skan: $( [ "${FAIL}" = 0 ] && echo 'czysty' || echo 'TRAFIENIA — patrz raport' )
- status: KWARANTANNA (nieładowane przez asystenta). Do .claude/skills/${NAME}/ trafia dopiero po redakcji:
  usunięcie fragmentów obcych stosowi projektu, frontmatter (name, description z „aktywuj/NIE aktywuj”,
  metadata.version, metadata.source = ${REPO}@${SHA:0:12}), wpis w _INVENTORY.md, commit z decyzją D-NN.
- walidator (validate_skill.py):
$(printf '%s\n' "${VALID}" | sed 's/^/    /')
EOF
if [ "${FAIL}" = 0 ]; then
  echo "== OK: ${Q}/ gotowe do redakcji (nie jest ładowane). Następny krok: przepisz pod stos projektu do .claude/skills/${NAME}/ i dopisz do _INVENTORY.md."
else
  echo "== ✗ Skan wykrył treści podejrzane — kwarantanna ${Q}/ zostaje do wglądu właściciela; NIE przenoś do .claude/skills/ bez decyzji." >&2
  exit 1
fi
