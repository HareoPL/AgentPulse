/*
 * AGP-212: reguły szkicu odbioru w oknie odbioru — czysty moduł bez DOM i sieci.
 *
 * Plik ładowany klasycznym <script> zaraz po task_modal_view.js; wszystko leży w IIFE, a jedyną nazwą globalną
 * jest `window.SignoffDraft`. W node ten sam obiekt trafia do `module.exports` (testy). Klucze pól są kluczami
 * `POST …/signoff` i `signoff_draft_response` z `contracts/pulse-api.json`.
 */
(function (root) {
  'use strict';

  var FIELD_KEYS = ['zmieniono', 'zmierzono', 'nie_uruchomiono', 'co_by_to_obaliło'];
  var CHECKING_TEXT = 'Sprawdzam szkic odbioru…';
  var STALE_NOTE = 'Werdykt QA w szkicu jest nieaktualny: Recenzja-HEAD różni się od ostatniego commitu implementacji.';
  var FETCH_ERROR_PREFIX = 'Nie udało się pobrać szkicu: ';
  var NO_DRAFT_PREFIX = 'Brak szkicu: ';
  var UNKNOWN_ERROR = 'nieznany błąd';
  var UNKNOWN_REASON = 'brak powodu w odpowiedzi';
  var UNKNOWN_SOURCE = 'nieznane źródło';
  var AGENTPULSE_SOURCE = 'agentpulse';

  function textOf(value) {
    return typeof value === 'string' ? value : '';
  }

  /** Plan wstawienia szkicu do bieżących pól: puste uzupełnia, inne nadpisuje, takie same zostawia. */
  function planInsert(current, draft) {
    var now = current || {};
    var source = draft || {};
    var plan = { values: {}, filled: [], overwritten: [], previous: {} };
    FIELD_KEYS.forEach(function (key) {
      var next = textOf(source[key]);
      var old = textOf(now[key]);
      plan.values[key] = next;
      if (old === next) return;
      if (old.trim() === '') {
        plan.filled.push(key);
        return;
      }
      plan.overwritten.push(key);
      plan.previous[key] = old;
    });
    return plan;
  }

  function errorText(error) {
    if (error && typeof error === 'object') return textOf(error.message) || UNKNOWN_ERROR;
    return textOf(error) || UNKNOWN_ERROR;
  }

  /** Czy przycisk „Wstaw szkic” jest aktywny i dlaczego nie; `stale` — werdykt QA w szkicu nieaktualny. */
  function draftAvailability(response, error) {
    if (error) return { enabled: false, reason: FETCH_ERROR_PREFIX + errorText(error), stale: false };
    if (!response || response.status !== 'ok') {
      var message = response ? textOf(response.message) : '';
      return { enabled: false, reason: FETCH_ERROR_PREFIX + (message || UNKNOWN_ERROR), stale: false };
    }
    if (response.available !== true || !response.draft) {
      return { enabled: false, reason: NO_DRAFT_PREFIX + (textOf(response.reason) || UNKNOWN_REASON), stale: false };
    }
    return { enabled: true, reason: '', stale: response.verdict_stale === true };
  }

  /** Etykieta przy polu wypełnionym szkicem; `source` to pole `source` odpowiedzi. */
  function labelText(source) {
    var name = source === AGENTPULSE_SOURCE ? 'AgentPulse (fakty gałęzi)' : (textOf(source) || UNKNOWN_SOURCE);
    return 'Szkic — ' + name + ', przejrzyj';
  }

  /** Ostrzeżenie o nadpisanych polach; `labels` mapuje klucz pola na jego nazwę w oknie. */
  function overwriteWarning(overwritten, labels) {
    if (!overwritten || overwritten.length === 0) return '';
    var names = overwritten.map(function (key) { return (labels && labels[key]) || key; });
    return 'Szkic nadpisał pola: ' + names.join(', ') + '. „Cofnij” przywraca ich poprzedni tekst.';
  }

  var api = {
    FIELD_KEYS: FIELD_KEYS,
    CHECKING_TEXT: CHECKING_TEXT,
    STALE_NOTE: STALE_NOTE,
    planInsert: planInsert,
    draftAvailability: draftAvailability,
    labelText: labelText,
    overwriteWarning: overwriteWarning,
  };

  if (root) root.SignoffDraft = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : null);
