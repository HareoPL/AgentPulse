/*
 * AGP-239: reguły panelu bramki scalenia w oknie odbioru i przełącznika trybu w Ustawieniach — czysty moduł bez DOM
 * i sieci.
 *
 * Plik ładowany klasycznym <script> zaraz po signoff_draft.js; wszystko leży w IIFE, a jedyną nazwą globalną jest
 * `window.MergeGateView`. W node ten sam obiekt trafia do `module.exports` (testy). Pola wejścia to
 * `$defs/merge_gate_response` i `$defs/merge_gate_error_response` z `contracts/pulse-api.schema.json`.
 * Funkcje zwracają wyłącznie dane i zwykły tekst, nigdy HTML: tekst z serwera trafia do DOM przez `textContent` (D3).
 */
(function (root) {
  'use strict';

  // Długość listy domyślnej bramek (`refs`, `main-drift`, `range`, `tests`, AGP-111 p. 2); lista z profilu
  // projektu to AGP-142 — do tego czasu mianownik postępu bierze tę stałą, chyba że odpowiedź ma więcej bramek.
  var DEFAULT_GATE_COUNT = 4;
  var MIN_REASON_LENGTH = 10;
  var SHORT_SHA_LENGTH = 7;
  var MS_PER_SECOND = 1000;
  var SECONDS_PER_MINUTE = 60;
  var POLL_VERDICTS = ['queued', 'running'];
  var CONFIRMABLE_VERDICTS = ['fail', 'needs_confirmation'];
  var TESTS_GATE_ID = 'tests';
  var OFF_TEXT = 'Bramka scalenia wyłączona dla tego repozytorium';
  var UNKNOWN_TEXT = 'nieznany';
  var EMPTY_SHA = '—';

  var MODES = ['off', 'warn', 'block'];
  var MODE_LABELS = { off: 'wyłączona (off)', warn: 'ostrzega (warn)', block: 'blokuje odbiór (block)' };

  var VERDICTS = {
    off: { label: 'Wyłączona', kind: 'muted' },
    not_applicable: { label: 'Nie dotyczy (brak gałęzi zadania)', kind: 'muted' },
    missing: { label: 'Brak wyniku dla bieżącego HEAD', kind: 'warning' },
    queued: { label: 'W kolejce', kind: 'progress' },
    running: { label: 'W toku', kind: 'progress' },
    stale: { label: 'Nieaktualny (zmienił się HEAD albo main)', kind: 'warning' },
    fail: { label: 'Czerwona', kind: 'fail' },
    needs_confirmation: { label: 'Płot zmienił się — wymaga potwierdzenia', kind: 'warning' },
    pass: { label: 'Zielona', kind: 'pass' },
    confirmed: { label: 'Potwierdzona przez człowieka', kind: 'pass' },
  };

  var GATE_STATUSES = {
    pass: { label: 'zielona', kind: 'pass' },
    fail: { label: 'czerwona', kind: 'fail' },
    error: { label: 'błąd uruchomienia', kind: 'fail' },
    unavailable: { label: 'niedostępna', kind: 'warning' },
  };

  var ERROR_MESSAGES = {
    merge_gate_running: 'Przebieg bramki scalenia już trwa — poczekaj na wynik.',
    merge_gate_off: 'Bramka scalenia jest wyłączona (tryb off) dla tego repozytorium.',
    merge_gate_stale: 'Wynik bramki jest nieaktualny (zmienił się HEAD albo main) — uruchom przebieg ponownie.',
    merge_gate_not_confirmable: 'Tego wyniku nie da się potwierdzić — potwierdzenie przyjmuje tylko wynik czerwony albo zmianę płotu.',
    merge_gate_unavailable: 'Bramka scalenia jest niedostępna (błąd bazy albo serwisu).',
    reason_required: 'Podaj powód obejścia czerwonego wyniku (co najmniej 10 znaków).',
    human_session_required: 'Ta operacja wymaga zalogowanej sesji przeglądarki — zaloguj się ponownie.',
    invalid_mode: 'Nieprawidłowy tryb bramki scalenia — dozwolone: off, warn, block.',
    not_found: 'Nie znaleziono repozytorium albo zadania.',
  };

  function textOf(value) {
    return typeof value === 'string' ? value : '';
  }

  function has(map, key) {
    return Object.prototype.hasOwnProperty.call(map, key);
  }

  /** Etykieta i klasa CSS werdyktu (`merge-gate-<rodzaj>`); nieznany werdykt dostaje własną nazwę i klasę `muted`. */
  function verdictView(verdict) {
    var entry = has(VERDICTS, verdict) ? VERDICTS[verdict] : { label: textOf(verdict) || UNKNOWN_TEXT, kind: 'muted' };
    return { verdict: textOf(verdict), label: entry.label, cls: 'merge-gate-' + entry.kind };
  }

  function modeLabel(mode) {
    return has(MODE_LABELS, mode) ? MODE_LABELS[mode] : (textOf(mode) || UNKNOWN_TEXT);
  }

  function shortSha(sha) {
    var text = textOf(sha);
    return text ? text.slice(0, SHORT_SHA_LENGTH) : EMPTY_SHA;
  }

  /** Czas bramki po polsku: `850 ms`, `12,3 s`, `9 min 23 s`. */
  function durationText(ms) {
    var value = typeof ms === 'number' && ms >= 0 ? ms : 0;
    if (value < MS_PER_SECOND) return Math.round(value) + ' ms';
    var seconds = value / MS_PER_SECOND;
    if (seconds < SECONDS_PER_MINUTE) return seconds.toFixed(1).replace('.', ',') + ' s';
    var whole = Math.round(seconds);
    return Math.floor(whole / SECONDS_PER_MINUTE) + ' min ' + (whole % SECONDS_PER_MINUTE) + ' s';
  }

  function pad2(n) {
    return (n < 10 ? '0' : '') + n;
  }

  /** Czas z sekund epoki (`started_at`, `finished_at`, `confirmed_at`) w strefie przeglądarki: `RRRR-MM-DD GG:MM:SS`. */
  function timeText(epochSeconds) {
    if (typeof epochSeconds !== 'number' || !isFinite(epochSeconds)) return '';
    var d = new Date(epochSeconds * MS_PER_SECOND);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  /** Wiersze bramek w kolejności odpowiedzi; `summary` bramki `tests` jest widoczne bez rozwijania. */
  function gateRows(response) {
    var gates = response && Array.isArray(response.gates) ? response.gates : [];
    return gates.map(function (gate) {
      var status = textOf(gate && gate.status);
      var entry = has(GATE_STATUSES, status) ? GATE_STATUSES[status] : { label: status || UNKNOWN_TEXT, kind: 'muted' };
      var gateId = textOf(gate && gate.gate_id);
      return {
        gateId: gateId,
        status: status,
        statusLabel: entry.label,
        cls: 'merge-gate-' + entry.kind,
        durationText: durationText(gate && gate.duration_ms),
        summary: textOf(gate && gate.summary),
        logTail: textOf(gate && gate.log_tail),
        isSummaryVisible: gateId === TESTS_GATE_ID,
      };
    });
  }

  function shouldPoll(verdict) {
    return POLL_VERDICTS.indexOf(verdict) !== -1;
  }

  /** Postęp `n z N` przy `queued` / `running` (zakończone bramki z odpowiedzi); przy innym werdykcie `null`. */
  function progress(response) {
    if (!response || !shouldPoll(response.verdict)) return null;
    var done = Array.isArray(response.gates) ? response.gates.length : 0;
    var total = Math.max(DEFAULT_GATE_COUNT, done);
    return { done: done, total: total, text: done + ' z ' + total };
  }

  function canConfirm(verdict) {
    return CONFIRMABLE_VERDICTS.indexOf(verdict) !== -1;
  }

  /** Czy „Potwierdź” może wysłać żądanie: `fail` — powód ≥ 10 znaków po obcięciu spacji, `needs_confirmation` — dowolny. */
  function confirmCheck(verdict, reason) {
    if (!canConfirm(verdict)) return { ok: false, message: ERROR_MESSAGES.merge_gate_not_confirmable };
    if (verdict === 'fail' && textOf(reason).trim().length < MIN_REASON_LENGTH) {
      return { ok: false, message: ERROR_MESSAGES.reason_required };
    }
    return { ok: true, message: '' };
  }

  /** Tekst błędu `merge_gate_error_response`; nieznany powód ⇒ `message` serwera, a bez niego kod HTTP. */
  function errorText(response, httpStatus) {
    var reason = response ? textOf(response.reason) : '';
    if (has(ERROR_MESSAGES, reason)) return ERROR_MESSAGES[reason];
    var message = response ? textOf(response.message) : '';
    if (message) return message;
    return httpStatus ? 'HTTP ' + httpStatus : 'błąd sieci';
  }

  function confirmationText(confirmation) {
    if (!confirmation || typeof confirmation !== 'object') return '';
    var when = timeText(confirmation.confirmed_at);
    var reason = textOf(confirmation.reason);
    return 'Potwierdzono' + (when ? ' ' + when : '') + (reason ? ' — powód: ' + reason : ' — bez powodu');
  }

  /** Cały stan panelu z jednej odpowiedzi `GET …/{ticket}`: co pokazać, jakie przyciski, jakie teksty. */
  function panelView(response) {
    var data = response || {};
    var verdict = textOf(data.verdict);
    var isOff = textOf(data.mode) === 'off' || verdict === 'off';
    var view = verdictView(verdict);
    var started = timeText(data.started_at);
    var finished = timeText(data.finished_at);
    return {
      isOff: isOff,
      offText: OFF_TEXT,
      modeText: 'Tryb: ' + modeLabel(data.mode),
      verdict: verdict,
      verdictLabel: view.label,
      verdictCls: view.cls,
      shaText: 'HEAD ' + shortSha(data.head) + ' · main ' + shortSha(data.main_sha),
      timeText: finished ? 'Zakończono ' + finished : (started ? 'Rozpoczęto ' + started : ''),
      summary: textOf(data.summary),
      gates: isOff ? [] : gateRows(data),
      progress: isOff ? null : progress(data),
      showRun: !isOff && !shouldPoll(verdict),
      showConfirm: !isOff && canConfirm(verdict),
      isReasonOptional: verdict === 'needs_confirmation',
      fenceDiff: verdict === 'needs_confirmation' ? textOf(data.fence_diff) : '',
      confirmationText: verdict === 'confirmed' ? confirmationText(data.confirmation) : '',
    };
  }

  /** Czy odmowa odbioru (`signoff_error_response.reason`) dotyczy bramki scalenia i panel ma się odświeżyć (D2). */
  function isGateSignoffReason(reason) {
    return textOf(reason).indexOf('merge_gate_') === 0;
  }

  var api = {
    DEFAULT_GATE_COUNT: DEFAULT_GATE_COUNT,
    MIN_REASON_LENGTH: MIN_REASON_LENGTH,
    MODES: MODES,
    OFF_TEXT: OFF_TEXT,
    ERROR_MESSAGES: ERROR_MESSAGES,
    verdictView: verdictView,
    modeLabel: modeLabel,
    shortSha: shortSha,
    durationText: durationText,
    timeText: timeText,
    gateRows: gateRows,
    shouldPoll: shouldPoll,
    progress: progress,
    canConfirm: canConfirm,
    confirmCheck: confirmCheck,
    errorText: errorText,
    confirmationText: confirmationText,
    panelView: panelView,
    isGateSignoffReason: isGateSignoffReason,
  };

  if (root) root.MergeGateView = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : null);
