#!/usr/bin/env bash
# Skrypt przygotowania hosta Linux (Ubuntu 24.04 LTS) pod AgentPulse Appliance (AGP-154).
# Sprawdza albo instaluje przypięte wersje narzędzi z docker/host-versions.env i docker/appliance.Dockerfile.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=install-host-lib.sh
. "${SCRIPT_DIR}/install-host-lib.sh"

MODE_CHECK=0
MODE_YES=0
MODE_DRY_RUN=0
WITH_PLANNER=0
WITH_LAB=0
USERMOD_DONE=0
TMP_DIR=""
APT_SOURCES_DIR="${INSTALL_HOST_APT_SOURCES_DIR:-/etc/apt/sources.list.d}"
APT_KEYRINGS_DIR="${INSTALL_HOST_APT_KEYRINGS_DIR:-/etc/apt/keyrings}"

SUPPORTED_UBUNTU=""
DOCKER_REPO_URL=""
DOCKER_GPG_URL=""
DOCKER_GPG_FINGERPRINT=""
DOCKER_CE_VERSION=""
DOCKER_CE_CLI_VERSION=""
CONTAINERD_VERSION=""
DOCKER_BUILDX_VERSION=""
DOCKER_COMPOSE_VERSION=""
DOCKER_CONFLICTS=""
SYSBOX_VERSION=""
SYSBOX_DEB_VERSION=""
SYSBOX_URL_TEMPLATE=""
SYSBOX_SHA256_AMD64=""
SYSBOX_SHA256_ARM64=""
GIT_MIN_VERSION=""
CURL_MIN_VERSION=""
CA_CERTIFICATES_MIN_VERSION=""
GNUPG_MIN_VERSION=""
PYTHON3_MIN_VERSION=""
PYTHON3_PYTEST_MIN_VERSION=""
PYTHON3_JSONSCHEMA_MIN_VERSION=""
NODEJS_MIN_VERSION=""
NPM_MIN_VERSION=""
CLAUDE_CODE_VERSION=""
CLAUDE_CODE_INTEGRITY=""
CLAUDE_CODE_LINUX_X64_VERSION=""
CLAUDE_CODE_LINUX_X64_INTEGRITY=""
AGY_VERSION=""
AGY_URL=""
AGY_SHA512=""

OS_ID=""
OS_VERSION_ID=""
OS_VERSION_CODENAME=""
ARCH=""
CUR_UID=""
CUR_GID=""
CUR_USER=""

ROW_NAME=()
ROW_INSTALLED=()
ROW_PINNED=()
ROW_STATUS=()
UBUNTU_NEEDED=()
FOUND_CONFLICTS_ARR=()
ST_DOCKER_CE=""
ST_DOCKER_CE_CLI=""
ST_CONTAINERD=""
ST_DOCKER_BUILDX=""
ST_DOCKER_COMPOSE=""
ST_DOCKER_CONFLICTS=""
ST_DOCKER_GROUP=""
ST_DOCKER_MODE=""
ST_CLAUDE=""
ST_AGY=""
ST_SYSBOX=""

usage() {
  cat <<'EOF'
Użycie: install-host.sh [--check] [--with planner|lab]... [--yes] [--dry-run]

Opcje:
  --check              Raport stanu składników bez zmian w systemie (0 = gotowy, 1 = braki, 2 = błąd wstępny)
  --with planner       Dołącza profil Planisty (Python 3, pytest, jsonschema, Node.js, npm, claude, agy; tylko amd64)
  --with lab           Dołącza profil laboratorium (sysbox-ce)
  --yes                Zgoda bez pytania na usunięcie kolidujących pakietów Dockera
  --dry-run            Weryfikuje pobrane pliki w katalogu tymczasowym i wypisuje polecenia bez zmian w systemie
EOF
}

enable_profile() {
  case "$1" in
    planner) WITH_PLANNER=1 ;;
    lab) WITH_LAB=1 ;;
    *) printf 'Nieznany profil: %s\n' "$1" >&2; usage >&2; exit 2 ;;
  esac
}

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --check) MODE_CHECK=1 ;;
      --yes) MODE_YES=1 ;;
      --dry-run) MODE_DRY_RUN=1 ;;
      --with)
        shift
        [ "$#" -gt 0 ] || { usage >&2; exit 2; }
        enable_profile "$1"
        ;;
      --with=*)
        enable_profile "${1#--with=}"
        ;;
      -h|--help) usage; exit 0 ;;
      *) printf 'Nieznana opcja: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
    shift
  done
}

ensure_tmp_dir() {
  if [ -z "${TMP_DIR}" ]; then
    TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/install-host.XXXXXX")"
    chmod 0755 "${TMP_DIR}"
  fi
}

cleanup_tmp() {
  if [ -n "${TMP_DIR:-}" ] && [ -d "${TMP_DIR}" ]; then
    rm -rf "${TMP_DIR}"
  fi
}

on_signal() {
  cleanup_tmp
  exit 1
}

trap cleanup_tmp EXIT
trap on_signal INT TERM

run_privileged() {
  if [ "${MODE_DRY_RUN}" -eq 1 ]; then
    local arg=""
    printf 'DRY-RUN:'
    for arg in "$@"; do
      printf ' %s' "${arg}"
    done
    printf '\n'
    return 0
  fi
  sudo "$@"
}

run_apt_get() {
  run_privileged env DEBIAN_FRONTEND=noninteractive apt-get "$@"
}

eval_ubuntu_pkg() {
  local pkg="$1" min_ver="$2" inst="" st=""
  if inst="$(pkg_installed_version "${pkg}")"; then
    st="$(compare_version_min "${inst}" "${min_ver}")"
  else
    inst="-"
    st="BRAK"
  fi
  add_row "${pkg}" "${inst}" ">=${min_ver}" "${st}"
  if [ "${st}" = "BRAK" ] || [ "${st}" = "STARSZA" ]; then
    UBUNTU_NEEDED+=("${pkg}")
  fi
}

eval_exact_pkg() {
  local pkg="$1" pinned="$2" inst="" st=""
  if inst="$(pkg_installed_version "${pkg}")"; then
    st="$(compare_version_exact "${inst}" "${pinned}")"
  else
    inst="-"
    st="BRAK"
  fi
  add_row "${pkg}" "${inst}" "${pinned}" "${st}"
  EVAL_LAST_STATUS="${st}"
}

eval_cli_tool() {
  local tool="$1" pinned="$2" inst="" st=""
  if inst="$(cli_installed_version "${tool}")"; then
    st="$(compare_version_exact "${inst}" "${pinned}")"
  else
    inst="-"
    st="BRAK"
  fi
  add_row "${tool}" "${inst}" "${pinned}" "${st}"
  EVAL_LAST_STATUS="${st}"
}

check_docker_conflicts() {
  local pkg="" found=""
  FOUND_CONFLICTS_ARR=()
  for pkg in ${DOCKER_CONFLICTS}; do
    if pkg_installed_version "${pkg}" >/dev/null 2>&1; then
      FOUND_CONFLICTS_ARR+=("${pkg}")
      found="${found:+${found} }${pkg}"
    fi
  done
  if [ "${#FOUND_CONFLICTS_ARR[@]}" -gt 0 ]; then
    ST_DOCKER_CONFLICTS="KOLIZJA"
    add_row "docker-conflicts" "${found}" "brak" "${ST_DOCKER_CONFLICTS}"
  else
    ST_DOCKER_CONFLICTS="OK"
    add_row "docker-conflicts" "brak" "brak" "${ST_DOCKER_CONFLICTS}"
  fi
}

check_docker_group() {
  local groups=""
  groups="$(id -nG "${CUR_USER}" 2>/dev/null || true)"
  case " ${groups} " in
    *" docker "*)
      ST_DOCKER_GROUP="OK"
      add_row "grupa-docker" "docker" "docker" "${ST_DOCKER_GROUP}"
      ;;
    *)
      ST_DOCKER_GROUP="GRUPA"
      add_row "grupa-docker" "brak" "docker" "${ST_DOCKER_GROUP}"
      ;;
  esac
}

check_docker_mode() {
  local ob="{" fmt="" out=""
  if [ "${ST_DOCKER_CE}" = "BRAK" ] || [ "${ST_DOCKER_GROUP}" = "GRUPA" ]; then
    ST_DOCKER_MODE="NIESPRAWDZONO"
    add_row "docker-tryb" "-" "rootful" "${ST_DOCKER_MODE}"
    return 0
  fi
  fmt="${ob}${ob}.SecurityOptions}}"
  if ! out="$(docker info --format "${fmt}" 2>/dev/null)"; then
    ST_DOCKER_MODE="NIESPRAWDZONO"
    add_row "docker-tryb" "-" "rootful" "${ST_DOCKER_MODE}"
    return 0
  fi
  if printf '%s\n' "${out}" | grep -q "rootless"; then
    ST_DOCKER_MODE="ROOTLESS"
    add_row "docker-tryb" "rootless" "rootful" "${ST_DOCKER_MODE}"
  else
    ST_DOCKER_MODE="OK"
    add_row "docker-tryb" "rootful" "rootful" "${ST_DOCKER_MODE}"
  fi
}

evaluate_base_profile() {
  eval_ubuntu_pkg "git" "${GIT_MIN_VERSION}"
  eval_ubuntu_pkg "curl" "${CURL_MIN_VERSION}"
  eval_ubuntu_pkg "ca-certificates" "${CA_CERTIFICATES_MIN_VERSION}"
  eval_ubuntu_pkg "gnupg" "${GNUPG_MIN_VERSION}"
  eval_exact_pkg "docker-ce" "${DOCKER_CE_VERSION}"; ST_DOCKER_CE="${EVAL_LAST_STATUS}"
  eval_exact_pkg "docker-ce-cli" "${DOCKER_CE_CLI_VERSION}"; ST_DOCKER_CE_CLI="${EVAL_LAST_STATUS}"
  eval_exact_pkg "containerd.io" "${CONTAINERD_VERSION}"; ST_CONTAINERD="${EVAL_LAST_STATUS}"
  eval_exact_pkg "docker-buildx-plugin" "${DOCKER_BUILDX_VERSION}"; ST_DOCKER_BUILDX="${EVAL_LAST_STATUS}"
  eval_exact_pkg "docker-compose-plugin" "${DOCKER_COMPOSE_VERSION}"; ST_DOCKER_COMPOSE="${EVAL_LAST_STATUS}"
  check_docker_conflicts
  check_docker_group
  check_docker_mode
}

evaluate_all() {
  ROW_NAME=()
  ROW_INSTALLED=()
  ROW_PINNED=()
  ROW_STATUS=()
  UBUNTU_NEEDED=()
  EVAL_LAST_STATUS=""
  ST_CLAUDE="OK"
  ST_AGY="OK"
  ST_SYSBOX="OK"
  evaluate_base_profile
  if [ "${WITH_PLANNER}" -eq 1 ]; then
    eval_ubuntu_pkg "python3" "${PYTHON3_MIN_VERSION}"
    eval_ubuntu_pkg "python3-pytest" "${PYTHON3_PYTEST_MIN_VERSION}"
    eval_ubuntu_pkg "python3-jsonschema" "${PYTHON3_JSONSCHEMA_MIN_VERSION}"
    eval_ubuntu_pkg "nodejs" "${NODEJS_MIN_VERSION}"
    eval_ubuntu_pkg "npm" "${NPM_MIN_VERSION}"
    eval_cli_tool "claude" "${CLAUDE_CODE_VERSION}"; ST_CLAUDE="${EVAL_LAST_STATUS}"
    eval_cli_tool "agy" "${AGY_VERSION}"; ST_AGY="${EVAL_LAST_STATUS}"
  fi
  if [ "${WITH_LAB}" -eq 1 ]; then
    eval_exact_pkg "sysbox-ce" "${SYSBOX_DEB_VERSION}"; ST_SYSBOX="${EVAL_LAST_STATUS}"
  fi
}

status_needs_install() {
  [ "$1" = "BRAK" ] || [ "$1" = "STARSZA" ]
}

docker_packages_needed() {
  status_needs_install "${ST_DOCKER_CE}" && return 0
  status_needs_install "${ST_DOCKER_CE_CLI}" && return 0
  status_needs_install "${ST_CONTAINERD}" && return 0
  status_needs_install "${ST_DOCKER_BUILDX}" && return 0
  status_needs_install "${ST_DOCKER_COMPOSE}" && return 0
  return 1
}

has_actions_needed() {
  [ "${ST_DOCKER_CONFLICTS}" = "KOLIZJA" ] && return 0
  [ "${#UBUNTU_NEEDED[@]}" -gt 0 ] && return 0
  [ "${ST_DOCKER_GROUP}" = "GRUPA" ] && return 0
  docker_packages_needed && return 0
  if [ "${WITH_PLANNER}" -eq 1 ]; then
    status_needs_install "${ST_CLAUDE}" && return 0
    status_needs_install "${ST_AGY}" && return 0
  fi
  if [ "${WITH_LAB}" -eq 1 ] && status_needs_install "${ST_SYSBOX}"; then
    return 0
  fi
  return 1
}

confirm_conflict_removal() {
  local answer=""
  printf 'Wykryto pakiety kolidujące z Docker CE: %s\n' "${FOUND_CONFLICTS_ARR[*]}" >&2
  if [ "${MODE_YES}" -eq 1 ]; then
    return 0
  fi
  if [ ! -t 0 ]; then
    printf 'Brak terminala na wejściu i brak --yes — odmowa usunięcia pakietów kolidujących.\n' >&2
    exit 1
  fi
  printf 'Usunąć? [t/N] ' >&2
  IFS= read -r answer || answer=""
  case "${answer}" in
    t|T|tak|TAK) return 0 ;;
    *) printf 'Przerwano na żądanie użytkownika.\n' >&2; exit 1 ;;
  esac
}

step_remove_conflicts() {
  [ "${ST_DOCKER_CONFLICTS}" = "KOLIZJA" ] || return 0
  if ! run_apt_get remove -y "${FOUND_CONFLICTS_ARR[@]}"; then
    step_fail "usunięcie pakietów kolidujących z Docker CE"
  fi
}

step_install_ubuntu_packages() {
  [ "${#UBUNTU_NEEDED[@]}" -gt 0 ] || return 0
  run_apt_get update || step_fail "apt-get update (pakiety Ubuntu)"
  run_apt_get install -y "${UBUNTU_NEEDED[@]}" || step_fail "instalacja pakietów Ubuntu"
}

step_install_claude() {
  status_needs_install "${ST_CLAUDE}" || return 0
  ensure_tmp_dir
  local cdir="${TMP_DIR}/claude"
  local main_tgz="claude-code-${CLAUDE_CODE_VERSION}.tgz"
  local nat_tgz="claude-code-linux-x64-${CLAUDE_CODE_LINUX_X64_VERSION}.tgz"
  local main_url="https://registry.npmjs.org/@anthropic-ai/claude-code/-/${main_tgz}"
  local nat_url="https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/${nat_tgz}"
  mkdir -p "${cdir}"
  if [ "${MODE_DRY_RUN}" -eq 1 ] && ! command -v curl >/dev/null 2>&1; then
    printf 'Uwaga: brak curl — pobieranie i weryfikacja claude niesprawdzone w --dry-run.\n' >&2
  else
    download_https "${main_url}" "${cdir}/${main_tgz}" || step_fail "pobieranie claude-code"
    download_https "${nat_url}" "${cdir}/${nat_tgz}" || step_fail "pobieranie claude-code-linux-x64"
    if ! verify_integrity_sha512 "${CLAUDE_CODE_INTEGRITY}" "${cdir}/${main_tgz}"; then
      rm -f "${cdir}/${main_tgz}" "${cdir}/${nat_tgz}"
      die_config "niezgodna suma integrity dla ${main_tgz}"
    fi
    if ! verify_integrity_sha512 "${CLAUDE_CODE_LINUX_X64_INTEGRITY}" "${cdir}/${nat_tgz}"; then
      rm -f "${cdir}/${main_tgz}" "${cdir}/${nat_tgz}"
      die_config "niezgodna suma integrity dla ${nat_tgz}"
    fi
  fi
  ( cd "${cdir}" && run_privileged npm install -g --offline "./${main_tgz}" "./${nat_tgz}" ) \
    || step_fail "instalacja claude"
}

step_install_agy() {
  status_needs_install "${ST_AGY}" || return 0
  ensure_tmp_dir
  local adir="${TMP_DIR}/agy-${AGY_VERSION}"
  local atgz="${adir}/cli_linux_x64.tar.gz"
  mkdir -p "${adir}"
  if [ "${MODE_DRY_RUN}" -eq 1 ] && ! command -v curl >/dev/null 2>&1; then
    printf 'Uwaga: brak curl — pobieranie i weryfikacja agy niesprawdzone w --dry-run.\n' >&2
  else
    download_https "${AGY_URL}" "${atgz}" || step_fail "pobieranie agy"
    if ! printf '%s  %s\n' "${AGY_SHA512}" "${atgz}" | sha512sum -c - >/dev/null 2>&1; then
      rm -f "${atgz}"
      die_config "niezgodna suma SHA-512 dla agy (${AGY_VERSION})"
    fi
    tar -xzf "${atgz}" -C "${adir}" antigravity || step_fail "rozpakowanie agy"
  fi
  run_privileged install -o root -g root -m 0755 "${adir}/antigravity" /usr/local/bin/agy \
    || step_fail "instalacja agy"
}

step_install_planner() {
  [ "${WITH_PLANNER}" -eq 1 ] || return 0
  step_install_claude
  step_install_agy
}

step_configure_docker_repo() {
  check_docker_sources_conflict
  ensure_tmp_dir
  local gpg_tmp="${TMP_DIR}/docker.asc"
  local src_tmp="${TMP_DIR}/docker.sources"
  if [ "${MODE_DRY_RUN}" -eq 1 ] && { ! command -v curl >/dev/null 2>&1 || ! command -v gpg >/dev/null 2>&1; }; then
    printf 'Uwaga: brak curl lub gpg — pobieranie i weryfikacja klucza Dockera niesprawdzone w --dry-run.\n' >&2
  else
    download_https "${DOCKER_GPG_URL}" "${gpg_tmp}" || step_fail "pobieranie klucza GPG Dockera"
    if ! verify_docker_gpg_key "${gpg_tmp}" "${DOCKER_GPG_FINGERPRINT}"; then
      rm -f "${gpg_tmp}"
      die_config "niezgodny odcisk klucza głównego GPG Dockera"
    fi
  fi
  cat > "${src_tmp}" <<EOF
Types: deb
URIs: ${DOCKER_REPO_URL}
Suites: ${OS_VERSION_CODENAME}
Components: stable
Signed-By: ${APT_KEYRINGS_DIR}/docker.asc
EOF
  run_privileged install -d -m 0755 "${APT_KEYRINGS_DIR}" || step_fail "katalog kluczy APT"
  run_privileged install -m 0644 "${gpg_tmp}" "${APT_KEYRINGS_DIR}/docker.asc" || step_fail "instalacja klucza Dockera"
  run_privileged install -m 0644 "${src_tmp}" "${APT_SOURCES_DIR}/docker.sources" || step_fail "zapis docker.sources"
}

collect_docker_pkg_specs() {
  DOCKER_SPECS=()
  status_needs_install "${ST_DOCKER_CE}" && DOCKER_SPECS+=("docker-ce=${DOCKER_CE_VERSION}")
  status_needs_install "${ST_DOCKER_CE_CLI}" && DOCKER_SPECS+=("docker-ce-cli=${DOCKER_CE_CLI_VERSION}")
  status_needs_install "${ST_CONTAINERD}" && DOCKER_SPECS+=("containerd.io=${CONTAINERD_VERSION}")
  status_needs_install "${ST_DOCKER_BUILDX}" && DOCKER_SPECS+=("docker-buildx-plugin=${DOCKER_BUILDX_VERSION}")
  status_needs_install "${ST_DOCKER_COMPOSE}" && DOCKER_SPECS+=("docker-compose-plugin=${DOCKER_COMPOSE_VERSION}")
  return 0
}

step_install_docker() {
  local all_five=("docker-ce" "docker-ce-cli" "containerd.io" "docker-buildx-plugin" "docker-compose-plugin")
  if docker_packages_needed; then
    step_configure_docker_repo
    run_apt_get update || step_fail "apt-get update (repozytorium Dockera)"
    run_privileged apt-mark unhold "${all_five[@]}" || step_fail "apt-mark unhold (Docker)"
    collect_docker_pkg_specs
    run_apt_get install -y --no-install-recommends "${DOCKER_SPECS[@]}" || step_fail "instalacja pakietów Dockera"
    run_privileged apt-mark hold "${all_five[@]}" || step_fail "apt-mark hold (Docker)"
    run_privileged systemctl enable --now docker || step_fail "uruchomienie usługi Docker (systemctl)"
  fi
  if [ "${ST_DOCKER_GROUP}" = "GRUPA" ]; then
    run_privileged usermod -aG docker "${CUR_USER}" || step_fail "dodanie użytkownika do grupy docker"
    USERMOD_DONE=1
  fi
}

check_running_containers_for_lab() {
  local running=""
  if [ "${MODE_DRY_RUN}" -eq 1 ]; then
    if [ "${ST_DOCKER_CE}" = "BRAK" ]; then
      printf 'Uwaga: docker-ce nie jest jeszcze zainstalowany — sprawdzenie kontenerów pominięte w --dry-run.\n' >&2
      return 0
    fi
    if running="$(docker ps -q 2>/dev/null)"; then
      [ -z "${running}" ] || { printf 'Błąd: wykryto działające kontenery Docker — zatrzymaj je przed instalacją sysbox-ce.\n' >&2; exit 1; }
      return 0
    fi
    run_privileged docker ps -q
    return 0
  fi
  running="$(sudo docker ps -q)" || step_fail "sprawdzenie działających kontenerów (docker ps -q)"
  if [ -n "${running}" ]; then
    printf 'Błąd: wykryto działające kontenery Docker — zatrzymaj je przed instalacją sysbox-ce.\n' >&2
    exit 1
  fi
}

fetch_and_verify_sysbox() {
  local sb_url="$1" sb_file="$2" sb_sha="$3"
  if [ "${MODE_DRY_RUN}" -eq 1 ] && ! command -v curl >/dev/null 2>&1; then
    printf 'Uwaga: brak curl — pobieranie i weryfikacja sysbox-ce niesprawdzone w --dry-run.\n' >&2
    return 0
  fi
  download_https "${sb_url}" "${TMP_DIR}/${sb_file}" || step_fail "pobieranie sysbox-ce"
  if ! printf '%s  %s\n' "${sb_sha}" "${TMP_DIR}/${sb_file}" | sha256sum -c - >/dev/null 2>&1; then
    rm -f "${TMP_DIR}/${sb_file}"
    die_config "niezgodna suma SHA-256 dla ${sb_file}"
  fi
  chmod 0644 "${TMP_DIR}/${sb_file}"
}

step_install_lab() {
  [ "${WITH_LAB}" -eq 1 ] || return 0
  status_needs_install "${ST_SYSBOX}" || return 0
  check_running_containers_for_lab
  ensure_tmp_dir
  local sb_url="${SYSBOX_URL_TEMPLATE//\{arch\}/${ARCH}}"
  local sb_file="" sb_sha=""
  validate_https_url "SYSBOX_URL" "${sb_url}"
  sb_file="$(basename "${sb_url}")"
  sb_sha="${SYSBOX_SHA256_AMD64}"
  if [ "${ARCH}" = "arm64" ]; then
    sb_sha="${SYSBOX_SHA256_ARM64}"
  fi
  fetch_and_verify_sysbox "${sb_url}" "${sb_file}" "${sb_sha}"
  if [ "${ST_SYSBOX}" = "STARSZA" ]; then
    run_privileged apt-mark unhold sysbox-ce || step_fail "apt-mark unhold (sysbox-ce)"
  fi
  ( cd "${TMP_DIR}" && run_apt_get install -y "./${sb_file}" ) || step_fail "instalacja sysbox-ce"
  run_privileged apt-mark hold sysbox-ce || step_fail "apt-mark hold (sysbox-ce)"
}

print_manual_steps() {
  cat <<'EOF'

Kroki poza zakresem skryptu (wykonaj ręcznie wg listy migracji SB-030 w secound-brain/info/MIGRACJA_LINUX.md):
- logowanie narzędzi CLI: `claude` (/login) oraz `agy`
- tożsamość i poświadczenia gita (`git config --global user.name` / `user.email`, klucze SSH / poświadczenia)
- uruchomienie stosu AgentPulse (`docker/.env`, `.apcfg/proxy/proxy.env`, `docker compose -f docker/docker-compose.yml up -d`)
- konfiguracja zapory sieciowej i stałego adresu IP hosta
EOF
}

run_install() {
  if ! has_actions_needed; then
    print_report
    print_manual_steps
    if compute_check_exit_code; then return 0; fi
    return 1
  fi
  if [ "${ST_DOCKER_CONFLICTS}" = "KOLIZJA" ]; then
    confirm_conflict_removal
  fi
  if [ "${MODE_DRY_RUN}" -eq 0 ]; then
    sudo -v || die_config "brak uprawnień sudo (sudo -v nie powiodło się)"
  fi
  step_remove_conflicts
  step_install_ubuntu_packages
  step_install_planner
  step_install_docker
  step_install_lab
  if [ "${MODE_DRY_RUN}" -eq 1 ]; then
    print_manual_steps
    if [ "${ST_DOCKER_MODE}" = "ROOTLESS" ]; then return 1; fi
    return 0
  fi
  evaluate_all
  print_report
  if [ "${USERMOD_DONE}" -eq 1 ]; then
    printf '\nDodano użytkownika %s do grupy docker: wyloguj się i zaloguj ponownie, potem --check.\n' "${CUR_USER}"
  fi
  print_manual_steps
  if compute_check_exit_code; then return 0; fi
  return 1
}

main() {
  parse_args "$@"
  load_and_validate_pins "${SCRIPT_DIR}"
  check_prerequisites
  evaluate_all
  if [ "${MODE_CHECK}" -eq 1 ]; then
    print_report
    if compute_check_exit_code; then exit 0; fi
    exit 1
  fi
  if run_install; then exit 0; fi
  exit 1
}

main "$@"
