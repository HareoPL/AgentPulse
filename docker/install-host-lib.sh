# Biblioteka funkcji dla docker/install-host.sh (AGP-154).
# Plik wyłącznie definiuje funkcje — nie wykonuje żadnych akcji przy załadowaniu.
# Zgodny z SHELL_PORTABILITY=1 (bez mapfile, declare -A, readlink -f, sed -i, grep -P, xargs -r, sort -V).

die_config() {
  printf 'Błąd: %s\n' "$*" >&2
  exit 2
}

step_fail() {
  printf 'Błąd kroku [%s]: operacja nie powiodła się.\n' "$1" >&2
  exit 1
}

validate_version() {
  local name="$1" value="$2"
  [ -n "${value}" ] || die_config "brak wartości pinu ${name}"
  if ! printf '%s\n' "${value}" | grep -qE '^[0-9A-Za-z.+:~-]+$'; then
    die_config "niedozwolony format wersji dla ${name}: ${value}"
  fi
}

validate_hex() {
  local name="$1" value="$2" length="$3"
  [ -n "${value}" ] || die_config "brak wartości ${name}"
  if [ "${#value}" -ne "${length}" ]; then
    die_config "niepoprawna długość ${name} (oczekiwano ${length} znaków hex)"
  fi
  if ! printf '%s\n' "${value}" | grep -qE '^[0-9A-Fa-f]+$'; then
    die_config "niedozwolone znaki w ${name} (oczekiwano hex)"
  fi
}

validate_integrity() {
  local name="$1" value="$2"
  [ -n "${value}" ] || die_config "brak wartości ${name}"
  if ! printf '%s\n' "${value}" | grep -qE '^sha512-[A-Za-z0-9+/]+={0,2}$'; then
    die_config "niepoprawny format integrity dla ${name}"
  fi
}

has_allowed_url_prefix() {
  case "$1" in
    https://download.docker.com/*) return 0 ;;
    https://registry.npmjs.org/*) return 0 ;;
    https://storage.googleapis.com/antigravity-public/*) return 0 ;;
    https://github.com/nestybox/sysbox/releases/*) return 0 ;;
    *) return 1 ;;
  esac
}

validate_https_url() {
  local name="$1" value="$2"
  [ -n "${value}" ] || die_config "brak adresu ${name}"
  has_allowed_url_prefix "${value}" || die_config "niedozwolony adres lub protokół dla ${name}: ${value}"
  case "${value}" in
    *..*) die_config "niedozwolony segment '..' w ${name}" ;;
    *\"*|*\'*) die_config "niedozwolony cudzysłów w ${name}" ;;
  esac
  if ! printf '%s\n' "${value}" | grep -qE '^https://[A-Za-z0-9._/@:%+-]+$'; then
    die_config "niedozwolone znaki w adresie ${name}: ${value}"
  fi
}

validate_sysbox_url_template() {
  local name="$1" value="$2" stripped=""
  [ -n "${value}" ] || die_config "brak adresu ${name}"
  case "${value}" in
    *"{arch}"*) ;;
    *) die_config "${name} musi zawierać zmienną {arch}" ;;
  esac
  stripped="${value//\{arch\}/amd64}"
  case "${stripped}" in
    *"{"*|*"}"*) die_config "jedyną dozwoloną zmienną w ${name} jest {arch}" ;;
  esac
  validate_https_url "${name}" "${stripped}"
}

validate_conflicts_list() {
  local value="$1"
  [ -n "${value}" ] || die_config "pusta lista DOCKER_CONFLICTS"
  if ! printf '%s\n' "${value}" | grep -qE '^[0-9A-Za-z.+:~-]+([[:space:]]+[0-9A-Za-z.+:~-]+)*$'; then
    die_config "niedozwolone znaki w DOCKER_CONFLICTS: ${value}"
  fi
}

assign_docker_env_key() {
  case "$1" in
    SUPPORTED_UBUNTU) SUPPORTED_UBUNTU="$2" ;;
    DOCKER_REPO_URL) DOCKER_REPO_URL="$2" ;;
    DOCKER_GPG_URL) DOCKER_GPG_URL="$2" ;;
    DOCKER_GPG_FINGERPRINT) DOCKER_GPG_FINGERPRINT="$2" ;;
    DOCKER_CE_VERSION) DOCKER_CE_VERSION="$2" ;;
    DOCKER_CE_CLI_VERSION) DOCKER_CE_CLI_VERSION="$2" ;;
    CONTAINERD_VERSION) CONTAINERD_VERSION="$2" ;;
    DOCKER_BUILDX_VERSION) DOCKER_BUILDX_VERSION="$2" ;;
    DOCKER_COMPOSE_VERSION) DOCKER_COMPOSE_VERSION="$2" ;;
    *) return 1 ;;
  esac
}

assign_sysbox_env_key() {
  case "$1" in
    DOCKER_CONFLICTS) DOCKER_CONFLICTS="$2" ;;
    SYSBOX_VERSION) SYSBOX_VERSION="$2" ;;
    SYSBOX_DEB_VERSION) SYSBOX_DEB_VERSION="$2" ;;
    SYSBOX_URL_TEMPLATE) SYSBOX_URL_TEMPLATE="$2" ;;
    SYSBOX_SHA256_AMD64) SYSBOX_SHA256_AMD64="$2" ;;
    SYSBOX_SHA256_ARM64) SYSBOX_SHA256_ARM64="$2" ;;
    *) return 1 ;;
  esac
}

assign_ubuntu_env_key() {
  case "$1" in
    GIT_MIN_VERSION) GIT_MIN_VERSION="$2" ;;
    CURL_MIN_VERSION) CURL_MIN_VERSION="$2" ;;
    CA_CERTIFICATES_MIN_VERSION) CA_CERTIFICATES_MIN_VERSION="$2" ;;
    GNUPG_MIN_VERSION) GNUPG_MIN_VERSION="$2" ;;
    PYTHON3_MIN_VERSION) PYTHON3_MIN_VERSION="$2" ;;
    PYTHON3_PYTEST_MIN_VERSION) PYTHON3_PYTEST_MIN_VERSION="$2" ;;
    PYTHON3_JSONSCHEMA_MIN_VERSION) PYTHON3_JSONSCHEMA_MIN_VERSION="$2" ;;
    NODEJS_MIN_VERSION) NODEJS_MIN_VERSION="$2" ;;
    NPM_MIN_VERSION) NPM_MIN_VERSION="$2" ;;
    *) return 1 ;;
  esac
}

assign_host_env_key() {
  local key="$1" val="$2"
  if assign_docker_env_key "${key}" "${val}"; then return 0; fi
  if assign_sysbox_env_key "${key}" "${val}"; then return 0; fi
  if assign_ubuntu_env_key "${key}" "${val}"; then return 0; fi
  die_config "nieznany lub zakazany klucz w host-versions.env: ${key}"
}

parse_host_versions_env() {
  local env_file="$1" line="" trimmed="" key="" val=""
  [ -r "${env_file}" ] || die_config "brak pliku pinów: ${env_file}"
  while IFS= read -r line || [ -n "${line}" ]; do
    line="${line%$'\r'}"
    trimmed="${line#"${line%%[![:space:]]*}"}"
    [ -z "${trimmed}" ] && continue
    case "${trimmed}" in \#*) continue ;; esac
    case "${line}" in
      *=*) key="${line%%=*}"; val="${line#*=}" ;;
      *) die_config "niepoprawna linia w host-versions.env: ${line}" ;;
    esac
    assign_host_env_key "${key}" "${val}"
  done < "${env_file}"
}

assign_dockerfile_pin() {
  case "$1" in
    CLAUDE_CODE_VERSION) CLAUDE_CODE_VERSION="$2" ;;
    CLAUDE_CODE_INTEGRITY) CLAUDE_CODE_INTEGRITY="$2" ;;
    CLAUDE_CODE_LINUX_X64_VERSION) CLAUDE_CODE_LINUX_X64_VERSION="$2" ;;
    CLAUDE_CODE_LINUX_X64_INTEGRITY) CLAUDE_CODE_LINUX_X64_INTEGRITY="$2" ;;
    AGY_VERSION) AGY_VERSION="$2" ;;
    AGY_URL) AGY_URL="$2" ;;
    AGY_SHA512) AGY_SHA512="$2" ;;
    *) return 0 ;;
  esac
}

parse_dockerfile_pins() {
  local df_file="$1" line="" trimmed="" rest="" key="" val=""
  [ -r "${df_file}" ] || die_config "brak pliku Dockerfile z pinami: ${df_file}"
  while IFS= read -r line || [ -n "${line}" ]; do
    line="${line%$'\r'}"
    trimmed="${line#"${line%%[![:space:]]*}"}"
    case "${trimmed}" in
      ARG\ *=*|ARG$'\t'*=*)
        rest="${trimmed#ARG}"
        rest="${rest#"${rest%%[![:space:]]*}"}"
        key="${rest%%=*}"
        val="${rest#*=}"
        assign_dockerfile_pin "${key}" "${val}"
        ;;
    esac
  done < "${df_file}"
}

validate_docker_and_sysbox_pins() {
  if ! printf '%s\n' "${SUPPORTED_UBUNTU}" | grep -qE '^[0-9]+(\.[0-9]+)+$'; then
    die_config "niepoprawny format SUPPORTED_UBUNTU: ${SUPPORTED_UBUNTU}"
  fi
  validate_https_url "DOCKER_REPO_URL" "${DOCKER_REPO_URL}"
  validate_https_url "DOCKER_GPG_URL" "${DOCKER_GPG_URL}"
  validate_hex "DOCKER_GPG_FINGERPRINT" "${DOCKER_GPG_FINGERPRINT}" 40
  validate_version "DOCKER_CE_VERSION" "${DOCKER_CE_VERSION}"
  validate_version "DOCKER_CE_CLI_VERSION" "${DOCKER_CE_CLI_VERSION}"
  validate_version "CONTAINERD_VERSION" "${CONTAINERD_VERSION}"
  validate_version "DOCKER_BUILDX_VERSION" "${DOCKER_BUILDX_VERSION}"
  validate_version "DOCKER_COMPOSE_VERSION" "${DOCKER_COMPOSE_VERSION}"
  validate_conflicts_list "${DOCKER_CONFLICTS}"
  validate_version "SYSBOX_VERSION" "${SYSBOX_VERSION}"
  validate_version "SYSBOX_DEB_VERSION" "${SYSBOX_DEB_VERSION}"
  validate_sysbox_url_template "SYSBOX_URL_TEMPLATE" "${SYSBOX_URL_TEMPLATE}"
  validate_hex "SYSBOX_SHA256_AMD64" "${SYSBOX_SHA256_AMD64}" 64
  validate_hex "SYSBOX_SHA256_ARM64" "${SYSBOX_SHA256_ARM64}" 64
}

validate_ubuntu_pins() {
  validate_version "GIT_MIN_VERSION" "${GIT_MIN_VERSION}"
  validate_version "CURL_MIN_VERSION" "${CURL_MIN_VERSION}"
  validate_version "CA_CERTIFICATES_MIN_VERSION" "${CA_CERTIFICATES_MIN_VERSION}"
  validate_version "GNUPG_MIN_VERSION" "${GNUPG_MIN_VERSION}"
  validate_version "PYTHON3_MIN_VERSION" "${PYTHON3_MIN_VERSION}"
  validate_version "PYTHON3_PYTEST_MIN_VERSION" "${PYTHON3_PYTEST_MIN_VERSION}"
  validate_version "PYTHON3_JSONSCHEMA_MIN_VERSION" "${PYTHON3_JSONSCHEMA_MIN_VERSION}"
  validate_version "NODEJS_MIN_VERSION" "${NODEJS_MIN_VERSION}"
  validate_version "NPM_MIN_VERSION" "${NPM_MIN_VERSION}"
}

validate_tool_pins() {
  validate_version "CLAUDE_CODE_VERSION" "${CLAUDE_CODE_VERSION}"
  validate_integrity "CLAUDE_CODE_INTEGRITY" "${CLAUDE_CODE_INTEGRITY}"
  validate_version "CLAUDE_CODE_LINUX_X64_VERSION" "${CLAUDE_CODE_LINUX_X64_VERSION}"
  validate_integrity "CLAUDE_CODE_LINUX_X64_INTEGRITY" "${CLAUDE_CODE_LINUX_X64_INTEGRITY}"
  validate_version "AGY_VERSION" "${AGY_VERSION}"
  validate_https_url "AGY_URL" "${AGY_URL}"
  validate_hex "AGY_SHA512" "${AGY_SHA512}" 128
}

load_and_validate_pins() {
  local script_dir="$1"
  parse_host_versions_env "${script_dir}/host-versions.env"
  parse_dockerfile_pins "${script_dir}/appliance.Dockerfile"
  validate_docker_and_sysbox_pins
  validate_ubuntu_pins
  validate_tool_pins
}

strip_outer_quotes() {
  local val="$1"
  case "${val}" in
    \"*\") val="${val#\"}"; val="${val%\"}" ;;
    \'*\') val="${val#\'}"; val="${val%\'}" ;;
  esac
  printf '%s\n' "${val}"
}

parse_os_release() {
  local os_file="$1" line="" key="" val=""
  OS_ID=""
  OS_VERSION_ID=""
  OS_VERSION_CODENAME=""
  [ -r "${os_file}" ] || die_config "nie można odczytać pliku systemu: ${os_file}"
  while IFS= read -r line || [ -n "${line}" ]; do
    line="${line%$'\r'}"
    case "${line}" in
      ID=*|VERSION_ID=*|VERSION_CODENAME=*)
        key="${line%%=*}"
        val="$(strip_outer_quotes "${line#*=}")"
        case "${key}" in
          ID) OS_ID="${val}" ;;
          VERSION_ID) OS_VERSION_ID="${val}" ;;
          VERSION_CODENAME) OS_VERSION_CODENAME="${val}" ;;
        esac
        ;;
    esac
  done < "${os_file}"
  [ -n "${OS_VERSION_CODENAME}" ] || OS_VERSION_CODENAME="noble"
}

check_prerequisites() {
  local os_file="${INSTALL_HOST_OS_RELEASE:-/etc/os-release}"
  parse_os_release "${os_file}"
  [ "${OS_ID}" = "ubuntu" ] || die_config "wspierany system to Ubuntu (jest ID=${OS_ID:-brak})"
  if [ "${OS_VERSION_ID}" != "${SUPPORTED_UBUNTU}" ]; then
    die_config "wspierana wersja to Ubuntu ${SUPPORTED_UBUNTU} (jest VERSION_ID=${OS_VERSION_ID:-brak})"
  fi
  if ! printf '%s\n' "${OS_VERSION_CODENAME}" | grep -qE '^[a-z0-9-]+$'; then
    die_config "niepoprawna nazwa kodowa systemu: ${OS_VERSION_CODENAME}"
  fi
  ARCH="$(dpkg --print-architecture 2>/dev/null || true)"
  case "${ARCH}" in
    amd64|arm64) ;;
    *) die_config "wspierane architektury to amd64 i arm64 (jest ${ARCH:-brak})" ;;
  esac
  if [ "${WITH_PLANNER}" -eq 1 ] && [ "${ARCH}" != "amd64" ]; then
    die_config "profil planner wspiera wyłącznie architekturę amd64 (jest ${ARCH})"
  fi
  check_user_identity
}

check_user_identity() {
  CUR_UID="$(id -u 2>/dev/null || true)"
  CUR_GID="$(id -g 2>/dev/null || true)"
  CUR_USER="$(id -un 2>/dev/null || true)"
  [ "${CUR_UID}" != "0" ] || die_config "nie uruchamiaj skryptu jako root (id -u = 0)"
  if [ "${CUR_UID}" != "1000" ] || [ "${CUR_GID}" != "1000" ]; then
    die_config "wymagany użytkownik uid=1000 i gid=1000 (jest uid=${CUR_UID:-?} gid=${CUR_GID:-?})"
  fi
  if ! printf '%s\n' "${CUR_USER}" | grep -qE '^[A-Za-z0-9._-]+$'; then
    die_config "niepoprawna nazwa użytkownika: ${CUR_USER:-brak}"
  fi
}

pkg_installed_version() {
  local pkg="$1" status="" ver=""
  status="$(dpkg-query -W -f '${Status}' "${pkg}" 2>/dev/null || true)"
  case "${status}" in
    "install ok installed"|"hold ok installed") ;;
    *) return 1 ;;
  esac
  ver="$(dpkg-query -W -f '${Version}' "${pkg}" 2>/dev/null || true)"
  [ -n "${ver}" ] || return 1
  printf '%s\n' "${ver}"
}

cli_installed_version() {
  local tool="$1" out="" token=""
  command -v "${tool}" >/dev/null 2>&1 || return 1
  if [ "${tool}" = "claude" ]; then
    out="$(DISABLE_AUTOUPDATER=1 claude --version 2>/dev/null)" || return 1
  else
    out="$(AGY_CLI_DISABLE_AUTO_UPDATE=true agy --version 2>/dev/null)" || return 1
  fi
  token="$(printf '%s\n' "${out}" | awk 'NF { print $1; exit }')"
  [ -n "${token}" ] || return 1
  printf '%s\n' "${token}"
}

compare_version_exact() {
  local installed="$1" pinned="$2"
  if dpkg --compare-versions "${installed}" eq "${pinned}" 2>/dev/null; then
    printf 'OK\n'
  elif dpkg --compare-versions "${installed}" lt "${pinned}" 2>/dev/null; then
    printf 'STARSZA\n'
  elif dpkg --compare-versions "${installed}" gt "${pinned}" 2>/dev/null; then
    printf 'NOWSZA\n'
  else
    printf 'STARSZA\n'
  fi
}

compare_version_min() {
  local installed="$1" min_ver="$2"
  if dpkg --compare-versions "${installed}" ge "${min_ver}" 2>/dev/null; then
    printf 'OK\n'
  else
    printf 'STARSZA\n'
  fi
}

add_row() {
  ROW_NAME+=("$1")
  ROW_INSTALLED+=("$2")
  ROW_PINNED+=("$3")
  ROW_STATUS+=("$4")
}

print_report() {
  local i=0
  printf '%-24s | %-32s | %-32s | %s\n' "składnik" "zainstalowana" "przypięta" "status"
  printf '%-24s-+-%-32s-+-%-32s-+-%s\n' \
    "------------------------" "--------------------------------" "--------------------------------" "--------------"
  while [ "${i}" -lt "${#ROW_NAME[@]}" ]; do
    printf '%-24s | %-32s | %-32s | %s\n' \
      "${ROW_NAME[${i}]}" "${ROW_INSTALLED[${i}]}" "${ROW_PINNED[${i}]}" "${ROW_STATUS[${i}]}"
    i=$((i + 1))
  done
}

compute_check_exit_code() {
  local st=""
  for st in "${ROW_STATUS[@]}"; do
    case "${st}" in
      OK|NOWSZA|NIESPRAWDZONO) ;;
      *) return 1 ;;
    esac
  done
  return 0
}

download_https() {
  local url="$1" dest="$2"
  validate_https_url "download_https" "${url}"
  curl --proto '=https' --tlsv1.2 -fsSL -o "${dest}" "${url}"
}

verify_integrity_sha512() {
  local integrity="$1" file_path="$2" hex=""
  case "${integrity}" in
    sha512-*) ;;
    *) return 1 ;;
  esac
  hex="$(printf '%s' "${integrity#sha512-}" | base64 -d 2>/dev/null | od -An -v -tx1 | tr -d ' \n')" || return 1
  [ "${#hex}" -eq 128 ] || return 1
  printf '%s  %s\n' "${hex}" "${file_path}" | sha512sum -c - >/dev/null 2>&1
}

verify_docker_gpg_key() {
  local key_file="$1" expected_fpr="$2" gpg_out="" exp_upper="" gnupg_dir="${TMP_DIR}/gnupg"
  mkdir -p "${gnupg_dir}"
  chmod 0700 "${gnupg_dir}"
  gpg_out="$(GNUPGHOME="${gnupg_dir}" gpg --show-keys --with-colons "${key_file}" 2>/dev/null)" || return 1
  exp_upper="$(printf '%s' "${expected_fpr}" | tr '[:lower:]' '[:upper:]')"
  printf '%s\n' "${gpg_out}" | awk -F: -v expected="${exp_upper}" '
    BEGIN { pub_cnt = 0; main_fpr_cnt = 0; main_fpr = ""; sec = "" }
    $1 == "pub" { pub_cnt++; sec = "pub"; next }
    $1 == "sub" || $1 == "ssb" || $1 == "sec" { sec = $1; next }
    $1 == "fpr" && sec == "pub" { main_fpr_cnt++; main_fpr = toupper($10); next }
    END { exit (pub_cnt == 1 && main_fpr_cnt == 1 && main_fpr == expected) ? 0 : 1 }
  '
}

docker_sources_signed_by_ok() {
  local src_file="$1" expected_key="$2"
  awk -v expected="${expected_key}" '
    BEGIN { seen = 0; bad = 0; in_sb = 0 }
    { sub(/\r$/, "") }
    in_sb && /^[[:space:]]/ { bad = 1; next }
    { in_sb = 0 }
    /^Signed-By:/ {
      seen++
      in_sb = 1
      val = $0
      sub(/^Signed-By:[[:space:]]*/, "", val)
      sub(/[[:space:]]*$/, "", val)
      if (val != expected) bad = 1
    }
    END { exit (seen > 0 && bad == 0) ? 0 : 1 }
  ' "${src_file}" 2>/dev/null
}

check_docker_sources_conflict() {
  local list_file="${APT_SOURCES_DIR}/docker.list"
  local src_file="${APT_SOURCES_DIR}/docker.sources"
  local expected_key="${APT_KEYRINGS_DIR}/docker.asc"
  if [ -e "${list_file}" ]; then
    if grep -Fq "${expected_key}" "${list_file}" 2>/dev/null; then
      printf 'Błąd: istnieje %s z tym samym Signed-By (%s) — podwójne źródło APT z docker.sources; usuń %s ręcznie.\n' \
        "${list_file}" "${expected_key}" "${list_file}" >&2
    else
      printf 'Błąd: istnieje %s z innym Signed-By — usuń albo uzgodnij źródło APT ręcznie.\n' "${list_file}" >&2
    fi
    exit 1
  fi
  if [ -e "${src_file}" ] && ! docker_sources_signed_by_ok "${src_file}" "${expected_key}"; then
    printf 'Błąd: istnieje %s z innym Signed-By niż %s — usuń albo uzgodnij źródło APT ręcznie.\n' \
      "${src_file}" "${expected_key}" >&2
    exit 1
  fi
}
