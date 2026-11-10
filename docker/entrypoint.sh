#!/usr/bin/env bash
# Bootstrap stanu AgentPulse Appliance (AGP-038, D-10).
#
# Obraz zawiera wyłącznie wartości domyślne (`/app/defaults/apcfg/`). Przy każdym starcie kopiowane są
# do `<WORKSPACE_ROOT>/.apcfg/` TYLKO brakujące pliki i katalogi — istniejący plik nigdy nie jest nadpisywany
# (kontener jednorazowy: `down`, przebudowa ani usunięcie kontenera niczego nie gubią). Potem idempotentna
# instalacja integracji Herdr i tożsamość gita z `agentpulse.json`; na końcu `exec` polecenia kontenera.
#
# Prawa (Docker Desktop / Windows, bind mount drvfs z `metadata`): obraz startuje jako root. Faza root robi
# wyłącznie jednorazową migrację właściciela — pliki workspace z uid 0 (zapisane przez dawny kontener root)
# dostają `agent` (uid/gid 1000), potem znacznik `.apcfg/.ownership_migrated`. Następnie skrypt uruchamia
# się ponownie przez `setpriv` jako `agent` (bez --reset-env: HOME, HERDR_SOCKET_PATH itd. zostają) i dopiero
# wtedy robi bootstrap — pliki `.apcfg` od początku należą do uid 1000. Kontener uruchomiony od razu jako
# uid 1000 (`--user`) pomija fazę root. Zmieniane są tylko metadane Linuksa; pliki po stronie Windows bez zmian.
#
# Zmienne (domyślne = kontener; nadpisywane w testach tests/test_appliance_config.py):
#   APCFG_DEFAULTS_DIR             katalog wartości domyślnych w obrazie
#   APCFG_DIR                      katalog stanu (`<WORKSPACE_ROOT>/.apcfg`)
#   HOME                           katalog domowy użytkownika `agent` (`.apcfg/home`)
#   APCFG_SKIP_HERDR_INTEGRATIONS  1 = pomiń `herdr integration install` (testy bez Herdr)
#   APCFG_OWNERSHIP_FROM_UID       uid plików przejmowanych w migracji (domyślnie 0 = root)
set -eu

WORKSPACE_ROOT_DIR="${AGENTPULSE_WORKSPACE_ROOT:-/workspace}"
APCFG_DEFAULTS_DIR="${APCFG_DEFAULTS_DIR:-/app/defaults/apcfg}"
APCFG_DIR="${APCFG_DIR:-${WORKSPACE_ROOT_DIR}/.apcfg}"
HOME="${HOME:-${APCFG_DIR}/home}"
export HOME

# Szablon sekretów ma w obrazie nazwę bez wzorca `secrets.*` (bramka pre-commit blokuje takie pliki w repo);
# w `.apcfg/` ląduje jako `secrets.env` czytany przez compose (`env_file`, required: false).
SECRETS_TEMPLATE="secrets-env.template"
SECRETS_TARGET="secrets.env"
HERDR_INTEGRATIONS="claude antigravity-cli"
INTEGRATION_MARKER_DIR="${HOME}/.config/herdr"
AGENT_UID=1000
AGENT_GID=1000
OWNERSHIP_FROM_UID="${APCFG_OWNERSHIP_FROM_UID:-0}"
OWNERSHIP_MARKER="${APCFG_DIR}/.ownership_migrated"

log() { printf '[agentpulse-entrypoint] %s\n' "$*" >&2; }

fail() {
  log "BŁĄD: $*"
  exit 1
}

target_name() {
  # Ścieżka względna w defaults -> ścieżka względna w .apcfg (jedyna zmiana nazwy: szablon sekretów).
  if [ "$1" = "${SECRETS_TEMPLATE}" ]; then
    printf '%s' "${SECRETS_TARGET}"
  else
    printf '%s' "$1"
  fi
}

ensure_writable_dir() {
  mkdir -p "$1" 2>/dev/null || fail "nie można utworzyć katalogu $1 (uid $(id -u)). Katalog WORKSPACE_ROOT musi być zapisywalny dla uid 1000 — zob. docker/README.md."
  [ -w "$1" ] || fail "katalog $1 nie jest zapisywalny dla uid $(id -u) — zob. docker/README.md."
}

copy_missing_defaults() {
  [ -d "${APCFG_DEFAULTS_DIR}" ] || { log "brak katalogu wartości domyślnych ${APCFG_DEFAULTS_DIR} — pomijam bootstrap plików"; return 0; }
  (cd "${APCFG_DEFAULTS_DIR}" && find . -mindepth 1 -type d) | while IFS= read -r rel; do
    rel="${rel#./}"
    mkdir -p "${APCFG_DIR}/${rel}"
  done
  (cd "${APCFG_DEFAULTS_DIR}" && find . -type f) | while IFS= read -r rel; do
    rel="${rel#./}"
    dst="${APCFG_DIR}/$(target_name "${rel}")"
    if [ -e "${dst}" ]; then
      continue
    fi
    mkdir -p "$(dirname "${dst}")"
    cp "${APCFG_DEFAULTS_DIR}/${rel}" "${dst}"
    log "utworzono z wartości domyślnych: ${dst}"
  done
  if [ -f "${APCFG_DIR}/${SECRETS_TARGET}" ]; then
    chmod 600 "${APCFG_DIR}/${SECRETS_TARGET}" 2>/dev/null || log "nie można ustawić praw 600 na ${SECRETS_TARGET} (system plików hosta)"
  fi
}

install_herdr_integrations() {
  [ "${APCFG_SKIP_HERDR_INTEGRATIONS:-0}" = 1 ] && return 0
  command -v herdr >/dev/null 2>&1 || { log "herdr niedostępny — pomijam integracje"; return 0; }
  mkdir -p "${INTEGRATION_MARKER_DIR}"
  for integration in ${HERDR_INTEGRATIONS}; do
    marker="${INTEGRATION_MARKER_DIR}/.agentpulse-integration-${integration}"
    [ -e "${marker}" ] && continue
    if herdr integration install "${integration}" >/dev/null 2>&1; then
      : > "${marker}"
      log "zainstalowano integrację Herdr: ${integration}"
    else
      log "ostrzeżenie: herdr integration install ${integration} nie powiodło się — ponowię przy następnym starcie"
    fi
  done
}

read_config_value() {
  # Wartość tekstowa klucza z agentpulse.json; pusty wynik przy braku pliku, klucza lub błędzie JSON.
  python3 - "$1" "$2" <<'PY' 2>/dev/null || true
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        value = json.load(fh).get(sys.argv[2], "")
except (OSError, ValueError, AttributeError):
    value = ""
sys.stdout.write(value.strip() if isinstance(value, str) else "")
PY
}

set_git_identity_key() {
  # Zapis tylko przy różnicy — `.gitconfig` bez zmiany treści nie jest przepisywany.
  key="$1"; value="$2"
  [ -n "${value}" ] || return 0
  current="$(git config --global --get "${key}" 2>/dev/null || true)"
  [ "${current}" = "${value}" ] && return 0
  git config --global "${key}" "${value}"
  log "git config --global ${key} ustawione z agentpulse.json"
}

apply_git_identity() {
  command -v git >/dev/null 2>&1 || return 0
  config_file="${APCFG_DIR}/agentpulse.json"
  [ -f "${config_file}" ] || return 0
  set_git_identity_key user.name "$(read_config_value "${config_file}" git_user_name)"
  set_git_identity_key user.email "$(read_config_value "${config_file}" git_user_email)"
}

migrate_ownership_once() {
  # Jednorazowo (znacznik): pliki workspace z uid OWNERSHIP_FROM_UID -> agent. -xdev: bez innych montowań,
  # chown -h: dowiązanie symboliczne zmienia się samo, nigdy jego cel (który może leżeć poza workspace).
  if [ -e "${OWNERSHIP_MARKER}" ]; then
    return 0
  fi
  mkdir -p "${APCFG_DIR}" || fail "nie można utworzyć katalogu ${APCFG_DIR} jako root."
  log "migracja właściciela plików ${WORKSPACE_ROOT_DIR} (uid ${OWNERSHIP_FROM_UID} -> ${AGENT_UID}:${AGENT_GID})…"
  count="$(find "${WORKSPACE_ROOT_DIR}" -xdev -uid "${OWNERSHIP_FROM_UID}" \
    -exec chown -h "${AGENT_UID}:${AGENT_GID}" {} + -print | wc -l | tr -d ' ')"
  : > "${OWNERSHIP_MARKER}"
  chown "${AGENT_UID}:${AGENT_GID}" "${OWNERSHIP_MARKER}"
  log "migracja właściciela zakończona: ${count} plików/katalogów; znacznik ${OWNERSHIP_MARKER}"
}

heal_worktrees_ownership() {
  # Idempotentna korekta uprawnień katalogu .worktrees (AGP-086).
  worktrees_dir="${WORKSPACE_ROOT_DIR}/.worktrees"
  [ -d "${worktrees_dir}" ] || return 0
  count="$(find "${worktrees_dir}" -xdev -uid "${OWNERSHIP_FROM_UID}" \
    -exec chown -h "${AGENT_UID}:${AGENT_GID}" {} + -print 2>/dev/null | wc -l | tr -d ' ')"
  if [ "${count}" -gt 0 ]; then
    log "korekta uprawnień .worktrees: przekazano ${count} plików/katalogów (uid ${OWNERSHIP_FROM_UID} -> ${AGENT_UID}:${AGENT_GID})"
  fi
}

if [ "$(id -u)" = 0 ]; then
  migrate_ownership_once
  heal_worktrees_ownership
  command -v setpriv >/dev/null 2>&1 || fail "brak setpriv (util-linux) — nie można przejść na użytkownika agent."
  exec setpriv --reuid "${AGENT_UID}" --regid "${AGENT_GID}" --init-groups -- "${BASH:-/bin/bash}" "$0" "$@"
fi

ensure_writable_dir "${APCFG_DIR}"
ensure_writable_dir "${HOME}"
copy_missing_defaults
install_herdr_integrations
apply_git_identity

if [ "$#" -gt 0 ]; then
  exec "$@"
fi
