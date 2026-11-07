#!/usr/bin/env bash
# Instaluje lokalne hooki Git z scripts/hooks/ przez core.hooksPath i ustawia konfigurację zgodną ze standardem.
# Uruchamia KAŻDY po sklonowaniu (hooki są per klon):  bash scripts/hooks/install.sh
# Odinstalowanie:  git config --unset core.hooksPath
# Hooki są bramką lokalną; nie zastępują przebiegu recenzenta (docker/run-tests.sh) ani CI.
set -euo pipefail
REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "${REPO_ROOT}"
CONF="scripts/hooks/gates.conf"
# Placeholdery w dyrektywach (nie w komentarzach) blokują instalację: niewypełniony BRANCH_RE odrzuciłby każdy push.
if grep -nE '^[^#].*\{\{' "${CONF}" >/dev/null; then
  echo "✗ ${CONF} zawiera niewypełnione placeholdery {{…}} — wypełnij i uruchom ponownie:" >&2
  grep -nE '^[^#].*\{\{' "${CONF}" | sed 's/^/    /' >&2
  exit 1
fi
# Wykonywalne: wszystkie skrypty w scripts/hooks/ (poza .conf/.txt) i scripts/git/*.sh — także pomocnicze
# wywoływane z dyrektyw TEST (np. run-c-harness.sh).
HOOK_FILES=""
for f in scripts/hooks/* scripts/git/*.sh; do
  case "$f" in *.conf|*.txt|*/STANDARD_VERSION|*\*) ;; *) [ -f "$f" ] && HOOK_FILES="${HOOK_FILES} $f" ;; esac
done
chmod +x ${HOOK_FILES}
git update-index --chmod=+x ${HOOK_FILES} 2>/dev/null || true
git config core.hooksPath scripts/hooks
# Historia liniowa: pull bez merge commitów (commit-msg odrzuca "Merge ...").
git config pull.rebase true
echo "✓ core.hooksPath = scripts/hooks (pre-commit, commit-msg, pre-push); pull.rebase = true"
for h in pre-commit commit-msg pre-push; do
  if [ -e ".git/hooks/${h}" ] && [ ! -L ".git/hooks/${h}" ]; then
    echo "!  .git/hooks/${h} istnieje, ale przy core.hooksPath nie jest używany — przenieś jego logikę do scripts/hooks/."
  fi
done
