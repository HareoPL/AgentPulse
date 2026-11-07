#!/usr/bin/env bash
# Bootstrap stanu AgentPulse Appliance (AGP-038, D-10).
#
# Obraz zawiera wyłącznie wartości domyślne (`/app/defaults/apcfg/`). Przy każdym starcie kopiowane są
# do `<WORKSPACE_ROOT>/.apcfg/` TYLKO brakujące pliki i katalogi — istniejący plik nigdy nie jest nadpisywany
# (kontener jednorazowy: `down`, przebudowa ani usunięcie kontenera niczego nie gubią). Potem idempotentna
# instalacja integracji Herdr i tożsamość gita z `agentpulse.json`; na końcu `exec` polecenia kontenera.
#
# Zmienne (domyślne = kontener; nadpisywane w testach tests/test_appliance_config.py):
#   APCFG_DEFAULTS_DIR             katalog wartości domyślnych w obrazie
#   APCFG_DIR                      katalog stanu (`<WORKSPACE_ROOT>/.apcfg`)
#   HOME                           katalog domowy użytkownika `agent` (`.apcfg/home`)
#   APCFG_SKIP_HERDR_INTEGRATIONS  1 = pomiń `herdr integration install` (testy bez Herdr)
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

ensure_writable_dir "${APCFG_DIR}"
ensure_writable_dir "${HOME}"
copy_missing_defaults
install_herdr_integrations
apply_git_identity

if [ "$#" -gt 0 ]; then
  exec "$@"
fi
