#!/usr/bin/env bash
# Pętla nadzorująca serwer AgentPulse bez restartu kontenera (AGP-135).
#
# Uruchamia polecenie serwera w tle (przekazując TERM/INT i kończąc kodem 0),
# przechwytuje stderr przez tee (z oczekiwaniem na tee przed zapisem),
# mierzy czas przebiegu w ms (EPOCHREALTIME), zapisuje zdarzenia przez
# docker/serve_support.py i po limicie szybkich porażek uruchamia stronę
# awaryjną 503 bez zamykania kontenera (Herdr i workerzy działają dalej).
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUPPORT_PY="${AP_SERVE_SUPPORT:-${SCRIPT_DIR}/serve_support.py}"
RELOAD_EXIT_CODE=3
FAIL_WINDOW_S="${AP_SERVE_FAIL_WINDOW_S:-10}"
BACKOFF_STEP_S="${AP_SERVE_BACKOFF_STEP_S:-2}"
MAX_FAILS="${AP_SERVE_MAX_FAILS:-5}"
FALLBACK_PORT="${AP_SERVE_PORT:-8765}"
RETRY_S="${AP_SERVE_RETRY_S:-60}"

if [ "$#" -eq 0 ]; then
  printf '[agentpulse-serve] BŁĄD: użycie: serve.sh <polecenie serwera...>\n' >&2
  exit 2
fi

STDERR_FILE="$(mktemp "${TMPDIR:-/tmp}/agentpulse-serve-stderr.XXXXXX")"
CHILD_PID=""
TEE_PID=""
FALLBACK_PID=""
SLEEP_PID=""
STOPPING=0

log() {
  printf '[agentpulse-serve] %s\n' "$*" >&2
}

now_ms() {
  local raw="${EPOCHREALTIME/,/.}"
  local sec="${raw%.*}"
  local frac="${raw#*.}000"
  printf '%s' "$(( 10#${sec} * 1000 + 10#${frac:0:3} ))"
}

to_ms() {
  local val="${1/,/.}"
  if [[ "${val}" == *.* ]]; then
    local sec="${val%.*}"
    local frac="${val#*.}000"
    printf '%s' "$(( 10#${sec:-0} * 1000 + 10#${frac:0:3} ))"
  else
    printf '%s' "$(( 10#${val:-0} * 1000 ))"
  fi
}

format_ms_as_s() {
  local ms="$1"
  [ "${ms}" -lt 0 ] && ms=0
  printf '%d.%03d' "$(( ms / 1000 ))" "$(( ms % 1000 ))"
}

stop_pid() {
  local pid="$1"
  if [ -n "${pid}" ]; then
    kill -TERM "${pid}" 2>/dev/null || true
  fi
}

wait_pid() {
  local pid="$1"
  if [ -n "${pid}" ]; then
    wait "${pid}" 2>/dev/null || true
  fi
}

cleanup() {
  rm -f "${STDERR_FILE}"
}

on_signal() {
  if [ "${STOPPING}" -eq 1 ]; then
    return
  fi
  STOPPING=1
  stop_pid "${CHILD_PID}"
  stop_pid "${FALLBACK_PID}"
  stop_pid "${SLEEP_PID}"
  wait_pid "${CHILD_PID}"
  wait_pid "${FALLBACK_PID}"
  wait_pid "${SLEEP_PID}"
  stop_pid "${TEE_PID}"
  wait_pid "${TEE_PID}"
  cleanup
  exit 0
}

trap on_signal TERM INT
trap cleanup EXIT

sleep_interruptible() {
  local secs="$1"
  [ "${secs}" = "0" ] && return 0
  sleep "${secs}" &
  SLEEP_PID=$!
  wait "${SLEEP_PID}" 2>/dev/null || true
  SLEEP_PID=""
}

record_event() {
  local kind="$1"
  local rc="$2"
  local ran_s="$3"
  local attempts="$4"
  python3 "${SUPPORT_PY}" record \
    --kind "${kind}" \
    --rc "${rc}" \
    --ran "${ran_s}" \
    --attempts "${attempts}" \
    --stderr "${STDERR_FILE}" || true
}

run_fallback_window() {
  local since="$1"
  local attempts="$2"
  local error_text="$3"
  log "tryb awaryjny 503 na porcie ${FALLBACK_PORT} przez ${RETRY_S}s (prób=${attempts}, błąd=${error_text})"
  python3 "${SUPPORT_PY}" fallback \
    --since "${since}" \
    --attempts "${attempts}" \
    --error "${error_text}" \
    --port "${FALLBACK_PORT}" &
  FALLBACK_PID=$!
  sleep_interruptible "${RETRY_S}"
  stop_pid "${FALLBACK_PID}"
  wait_pid "${FALLBACK_PID}"
  FALLBACK_PID=""
}

FAIL_WINDOW_MS="$(to_ms "${FAIL_WINDOW_S}")"
fail_count=0
fallback_since=""

log "start pętli serve.sh (okno=${FAIL_WINDOW_S}s, limit=${MAX_FAILS}, ponowienie=${RETRY_S}s)"

while [ "${STOPPING}" -eq 0 ]; do
  : > "${STDERR_FILE}"
  start_ms="$(now_ms)"
  exec 3> >(tee "${STDERR_FILE}" >&2)
  TEE_PID=$!
  "$@" 2>&3 3>&- &
  CHILD_PID=$!
  exec 3>&-

  wait "${CHILD_PID}"
  rc=$?
  CHILD_PID=""
  wait_pid "${TEE_PID}"
  TEE_PID=""

  [ "${STOPPING}" -eq 1 ] && break

  end_ms="$(now_ms)"
  elapsed_ms=$(( end_ms - start_ms ))
  [ "${elapsed_ms}" -lt 0 ] && elapsed_ms=0
  ran_s="$(format_ms_as_s "${elapsed_ms}")"

  if [ "${rc}" -eq "${RELOAD_EXIT_CODE}" ]; then
    log "przeładowanie serwera (rc=${rc}, czas=${ran_s}s) — natychmiastowy restart"
    record_event "reload" "${rc}" "${ran_s}" "${fail_count}" >/dev/null
    continue
  fi

  if [ "${elapsed_ms}" -ge "${FAIL_WINDOW_MS}" ]; then
    fail_count=0
    fallback_since=""
    log "wyjście serwera po ${ran_s}s (rc=${rc}) — restart za 1s"
    record_event "exit" "${rc}" "${ran_s}" "${fail_count}" >/dev/null
    sleep_interruptible 1
    continue
  fi

  fail_count=$(( fail_count + 1 ))
  log "nieudany start #${fail_count} po ${ran_s}s (rc=${rc})"
  err_out="$(record_event "failed_start" "${rc}" "${ran_s}" "${fail_count}")"

  if [ "${fail_count}" -ge "${MAX_FAILS}" ]; then
    if [ -z "${fallback_since}" ]; then
      fallback_since="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    fi
    fb_err="$(record_event "fallback" "${rc}" "${ran_s}" "${fail_count}")"
    error_text="${fb_err:-${err_out:-kod wyjścia ${rc}}}"
    run_fallback_window "${fallback_since}" "${fail_count}" "${error_text}"
    continue
  fi

  delay_s=$(( BACKOFF_STEP_S * fail_count + 1 ))
  log "przerwa ${delay_s}s przed kolejną próbą"
  sleep_interruptible "${delay_s}"
done
