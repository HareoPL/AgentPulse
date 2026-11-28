/*
 * AGP-052: prezentacja potoku ról (wykonawca ➔ recenzent QA ➔ odbiór) dla pulpitu AgentPulse.
 *
 * Plik ładowany klasycznym <script> przed app.js — oba dzielą zakres globalny, dlatego wszystko leży w IIFE,
 * a jedyną nazwą globalną jest `window.QaPipeline`. W node ten sam obiekt trafia do `module.exports` (testy).
 * Funkcje zwracają wyłącznie czysty tekst: kodowanie do HTML (`escapeHtml`) albo `textContent` robi app.js.
 * Stany i pola zgodne z `contracts/pulse-api.json` (status zadania, `$defs/qa_dispatch`, odpowiedzi `/verify`).
 */
(function (root) {
  'use strict';

  // Liczba rund weryfikacji QA (D-09): runda 2 z wynikiem FAIL to eskalacja do Właściciela.
  var MAX_VERIFICATION_ROUNDS = 2;
  var VERIFY_START_LABEL = '🔍 Uruchom weryfikację QA';
  var VERIFY_RESUME_LABEL = '🔁 Wznów weryfikację QA';
  // Stany `qa_dispatch`, w których recenzent nie pracuje i Właściciel może zlecić próbę ręcznie (`force` w wartości).
  var VERIFY_FORCE_BY_STATE = { cooldown: false, exhausted: true, config_error: true };
  // Stany `qa_dispatch`, przy których notatka okna zadania dopisuje ostatni błąd nadzoru (AGP-182).
  var STAGE_NOTE_ERROR_STATES = { exhausted: true, config_error: true, cooldown: true };

  var ACTION_PLAN = { kind: 'plan', label: '🧠 Zaplanuj płot' };
  var ACTION_LAUNCH = { kind: 'launch', label: '🚀 Realizuj zadanie' };
  var ACTION_REVIEW = { kind: 'review', label: '✍️ Odbierz zadanie' };
  var ACTION_DETAILS = { kind: 'details', label: '👁 Szczegóły' };

  var STATUS_PRESENTATION = {
    NEED_FENCE: { label: '⏳ DO ZAPLANOWANIA', pillClass: 'pill-need-fence', action: ACTION_PLAN },
    OPEN: { label: '⏳ DO ZAPLANOWANIA', pillClass: 'pill-need-fence', action: ACTION_PLAN },
    DRAFT: { label: '✏️ SZKIC — CZEKA NA COMMIT', pillClass: 'pill-draft', action: ACTION_DETAILS },
    FENCED: { label: '🛡️ ZAPŁOTOWANE', pillClass: 'pill-fenced', action: ACTION_LAUNCH },
    IN_PROGRESS: { label: '🔵 W REALIZACJI', pillClass: 'pill-in-progress', action: ACTION_DETAILS },
    IN_VERIFICATION: { label: '🟣 W WERYFIKACJI QA', pillClass: 'pill-verification', action: ACTION_DETAILS },
    QA_FAILED: { label: '🔴 ODRZUCONE PRZEZ QA', pillClass: 'pill-qa-failed', action: ACTION_DETAILS },
    READY_FOR_REVIEW: { label: '🟡 DO ODBIORU', pillClass: 'pill-review', action: ACTION_REVIEW },
    CLOSED: { label: '✓ ZAMKNIĘTE', pillClass: 'pill-closed', action: ACTION_DETAILS },
  };
  var QA_STATUSES = { IN_VERIFICATION: true, QA_FAILED: true };

  function isQaStatus(status) {
    return QA_STATUSES[status] === true;
  }

  /** Runda z `verification_round`; brak, zero albo nie-liczba ⇒ null (etykieta bez dopisku rundy). */
  function verificationRound(task) {
    var round = task ? task.verification_round : null;
    return typeof round === 'number' && round % 1 === 0 && round > 0 ? round : null;
  }

  function roundSuffix(round) {
    return round === null ? '' : ' (runda ' + round + '/' + MAX_VERIFICATION_ROUNDS + ')';
  }

  /** Etykieta, klasa plakietki i akcja wiersza dla każdego stanu; nieznany stan nigdy nie prowadzi do planisty. */
  function taskStatusPresentation(task) {
    var status = task && task.status ? String(task.status) : '';
    var known = STATUS_PRESENTATION[status];
    if (!known) {
      return { label: '❔ ' + (status || 'BRAK STANU'), pillClass: 'pill-unknown', action: ACTION_DETAILS };
    }
    var label = known.label;
    if (isQaStatus(status)) {
      var round = verificationRound(task);
      label += roundSuffix(round);
      if (status === 'QA_FAILED' && round !== null && round >= MAX_VERIFICATION_ROUNDS) {
        label += ' — eskalacja do Właściciela';
      }
    }
    return { label: label, pillClass: known.pillClass, action: known.action };
  }

  function pad2(value) {
    return value < 10 ? '0' + value : String(value);
  }

  /** Czas lokalny HH:MM z ISO 8601; niepoprawna data ⇒ null. */
  function formatClock(iso) {
    if (!iso) return null;
    var date = new Date(iso);
    if (isNaN(date.getTime())) return null;
    return pad2(date.getHours()) + ':' + pad2(date.getMinutes());
  }

  function attemptsText(qa) {
    return (qa.attempts || 0) + '/' + (qa.max_attempts || 0);
  }

  function errorText(qa) {
    return qa.last_error ? String(qa.last_error) : 'brak opisu błędu';
  }

  function runningText(qa) {
    if (qa.reviewer_status === 'blocked') return 'recenzent czeka na odpowiedź — Centrum Decyzji';
    if (qa.reviewer_status === 'idle') return 'recenzent bezczynny — oczekiwanie na werdykt';
    if (qa.reviewer_status === 'done') return 'recenzent zakończył — zapis werdyktu';
    if (qa.reviewer_status === 'missing') return 'recenzent nie odpowiada — brak karty agenta';
    return 'recenzent pracuje';
  }

  /** Jedno zdanie o stanie nadzoru recenzji (`$defs/qa_dispatch`); `null` ⇒ recenzent nie został uruchomiony. */
  function qaDispatchText(qa) {
    if (!qa) return 'recenzent nie został uruchomiony';
    switch (qa.state) {
      case 'queued':
        return 'recenzja w kolejce (próba ' + attemptsText(qa) + ')';
      case 'starting':
        return 'uruchamianie recenzenta (próba ' + attemptsText(qa) + ')';
      case 'running':
        return runningText(qa);
      case 'blocked':
        return 'recenzent czeka na odpowiedź — Centrum Decyzji';
      case 'cooldown': {
        var clock = formatClock(qa.next_retry_at);
        var when = clock ? 'ponowienie po ' + clock : 'ponowienie wkrótce';
        return when + ' (próba ' + attemptsText(qa) + '): ' + errorText(qa);
      }
      case 'exhausted':
        return 'wyczerpano próby (' + attemptsText(qa) + '): ' + errorText(qa);
      case 'awaiting_fix':
        return 'czeka na poprawkę wykonawcy';
      case 'escalated':
        return 'eskalacja do Właściciela — odrzucone w rundzie ' + MAX_VERIFICATION_ROUNDS;
      case 'config_error':
        return 'błąd konfiguracji recenzji: ' + errorText(qa);
      case 'limit_wait': {
        // AGP-137: recenzent czeka na reset limitu konta w tej samej karcie; brak czasu w trakcie sprawdzenia.
        var resetClock = formatClock(qa.next_retry_at);
        return resetClock
          ? 'limit konta recenzenta — wznowienie po ' + resetClock + ' (ta sama karta)'
          : 'limit konta recenzenta — wznowienie po resecie limitu';
      }
      default:
        return 'stan nadzoru: ' + String(qa.state || 'nieznany');
    }
  }

  /** Jedyne źródło reguł przycisku weryfikacji (wiersz i modal), pkt 3 płotu AGP-052. */
  function verifyButtonState(task) {
    var hidden = { visible: false, label: '', force: false };
    if (!task || task.status !== 'IN_VERIFICATION') return hidden;
    var qa = task.qa_dispatch || null;
    if (!qa) return { visible: true, label: VERIFY_START_LABEL, force: false };
    if (!Object.prototype.hasOwnProperty.call(VERIFY_FORCE_BY_STATE, qa.state)) return hidden;
    var force = VERIFY_FORCE_BY_STATE[qa.state];
    return { visible: true, label: force ? VERIFY_RESUME_LABEL : VERIFY_START_LABEL, force: force };
  }

  /** Treść `confirm()` przed wznowieniem z `force: true` — zawiera ostatni błąd nadzoru. */
  function verifyConfirmText(task) {
    var qa = (task && task.qa_dispatch) || {};
    return 'Wznowić weryfikację QA zadania ' + String(task && task.ticket) + '?\n\nOstatni błąd: ' + errorText(qa);
  }

  /** Oś potoku ról z zaznaczonym bieżącym etapem: wykonawca / recenzent / odbiór. */
  function pipelineStages(task) {
    var status = task ? task.status : '';
    var current = 'executor';
    if (status === 'IN_VERIFICATION') current = 'reviewer';
    if (status === 'QA_FAILED' && (verificationRound(task) || 0) >= MAX_VERIFICATION_ROUNDS) current = 'signoff';
    if (status === 'READY_FOR_REVIEW' || status === 'CLOSED') current = 'signoff';
    var executorRole = (task && (task.primary_role || task.role)) || '—';
    var reviewerRole = (task && task.verifier_role) || '—';
    return [
      { key: 'executor', label: 'Wykonawca', role: String(executorRole), current: current === 'executor' },
      { key: 'reviewer', label: 'Recenzent', role: String(reviewerRole), current: current === 'reviewer' },
      { key: 'signoff', label: 'Odbiór', role: 'Właściciel', current: current === 'signoff' },
    ];
  }

  /** Komunikat modalu dla stanów QA; inne stany ⇒ ''. */
  function modalStageNote(task) {
    var status = task ? task.status : '';
    var round = verificationRound(task);
    if (status === 'IN_VERIFICATION') {
      var note = '🟣 Recenzent ' + String(task.verifier_role || 'QA') + ' weryfikuje zadanie' + roundSuffix(round)
        + '. Odbiór będzie możliwy po werdykcie PASS.';
      var qa = task.qa_dispatch || null;
      // AGP-182: przy wstrzymanej recenzji notatka okna zadania podaje powód (jak wiersz i okno „Wznów”).
      return qa && STAGE_NOTE_ERROR_STATES[qa.state] ? note + ' Ostatni błąd: ' + errorText(qa) : note;
    }
    if (status === 'QA_FAILED' && round !== null && round >= MAX_VERIFICATION_ROUNDS) {
      return '🔴 Zadanie odrzucone przez QA w rundzie ' + MAX_VERIFICATION_ROUNDS + ' — eskalacja do Właściciela.';
    }
    if (status === 'QA_FAILED') {
      return '🔴 Zadanie odrzucone przez QA' + roundSuffix(round)
        + ' — wykonawca poprawia i ponownie oznacza `Etap: implementacja-gotowa`.';
    }
    return '';
  }

  function responseMessage(body, fallback) {
    return body && body.message ? String(body.message) : fallback;
  }

  /** `POST /api/tasks/{repo}/{ticket}/verify`; wynik `{ok, kind, message}` z czystym tekstem dla dymku. */
  async function verifyTask(repoName, ticket, force) {
    var url = '/api/tasks/' + encodeURIComponent(repoName) + '/' + encodeURIComponent(ticket) + '/verify';
    var response;
    try {
      response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ force: Boolean(force) }),
      });
    } catch (err) {
      return { ok: false, kind: 'error', message: 'Błąd sieci przy zlecaniu weryfikacji QA ' + ticket + ': ' + (err && err.message) };
    }
    var body = null;
    try {
      body = await response.json();
    } catch (err) {
      console.warn('Odpowiedź /verify bez treści JSON (' + ticket + ', HTTP ' + response.status + '):', err);
    }
    if (response.status === 202) {
      var attempt = body && typeof body.attempt === 'number' ? ' (próba ' + body.attempt + ')' : '';
      return { ok: true, kind: 'success', message: 'Weryfikacja QA przyjęta: ' + ticket + attempt };
    }
    if (response.status === 409) {
      var reason = body && body.reason ? String(body.reason) : 'rejected';
      return { ok: false, kind: 'warning', message: 'Weryfikacja QA odrzucona (' + reason + '): ' + responseMessage(body, ticket) };
    }
    return {
      ok: false,
      kind: 'error',
      message: 'Błąd weryfikacji QA ' + ticket + ' (HTTP ' + response.status + '): ' + responseMessage(body, 'brak opisu'),
    };
  }

  var api = {
    MAX_VERIFICATION_ROUNDS: MAX_VERIFICATION_ROUNDS,
    isQaStatus: isQaStatus,
    taskStatusPresentation: taskStatusPresentation,
    qaDispatchText: qaDispatchText,
    verifyButtonState: verifyButtonState,
    verifyConfirmText: verifyConfirmText,
    pipelineStages: pipelineStages,
    modalStageNote: modalStageNote,
    verifyTask: verifyTask,
  };

  if (root) root.QaPipeline = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : null);
