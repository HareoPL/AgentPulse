/*
 * AGP-140: reguła widoku okna szczegółów zadania — jedno źródło prawdy dla sekcji, akcji i not stanu.
 *
 * Plik ładowany klasycznym <script> przed qa_pipeline.js i app.js — wszystkie dzielą zakres globalny, dlatego
 * wszystko leży w IIFE, a jedyną nazwą globalną jest `window.TaskModalView`. W node ten sam obiekt trafia do
 * `module.exports` (testy). Moduł nie dotyka DOM ani sieci; zwraca czysty tekst (DOM wypełnia `textContent`).
 * Stany zgodne z `contracts/pulse-api.json` (status zadania, pole `fence_committed`).
 */
(function (root) {
  'use strict';

  var SIGNOFF_HIDDEN = 'hidden';
  var SIGNOFF_EDIT = 'edit';
  var SIGNOFF_READONLY = 'readonly';

  function viewRow(signoff, flags, note) {
    return {
      signoff: signoff,
      launch: flags.indexOf('launch') !== -1,
      planner: flags.indexOf('planner') !== -1,
      relaunchCandidate: flags.indexOf('relaunch') !== -1,
      qaPipeline: flags.indexOf('qa') !== -1,
      closedBanner: flags.indexOf('closed') !== -1,
      fencePreview: flags.indexOf('preview') !== -1,
      note: note,
    };
  }

  // Tabela widoków z płotu AGP-140 (punkt 1 „Zachowania po zmianie”).
  var VIEW_BY_STATUS = {
    NEED_FENCE: viewRow(SIGNOFF_HIDDEN, ['planner'], 'need_fence'),
    OPEN: viewRow(SIGNOFF_HIDDEN, ['planner'], 'need_fence'),
    DRAFT: viewRow(SIGNOFF_HIDDEN, ['preview'], 'draft'),
    FENCED: viewRow(SIGNOFF_HIDDEN, ['launch', 'preview'], 'fenced'),
    IN_PROGRESS: viewRow(SIGNOFF_HIDDEN, ['relaunch', 'preview'], 'in_progress'),
    IN_VERIFICATION: viewRow(SIGNOFF_HIDDEN, ['qa', 'preview'], 'qa'),
    QA_FAILED: viewRow(SIGNOFF_HIDDEN, ['relaunch', 'qa', 'preview'], 'qa'),
    READY_FOR_REVIEW: viewRow(SIGNOFF_EDIT, ['preview'], 'review'),
    CLOSED: viewRow(SIGNOFF_READONLY, ['closed', 'preview'], 'closed'),
  };
  var UNKNOWN_VIEW = viewRow(SIGNOFF_HIDDEN, [], 'unknown');
  // `fence_committed === false` w tych stanach nie jest ostrzeżeniem: DRAFT ma własną notę, CLOSED jest archiwum.
  var FENCE_WARNING_EXEMPT = { DRAFT: true, CLOSED: true };

  var LOADING_TEXT = 'Wczytywanie szczegółów…';
  var NO_PATHS_TEXT = 'Brak zdefiniowanych ścieżek płotu.';
  var SIGNOFF_TITLE_EDIT = 'Odbiór Techniczny Właściciela (4 Pytania)';
  var SIGNOFF_TITLE_READONLY = 'Odbiór Techniczny Właściciela (zapisany)';
  var EMPTY_ANSWER = '—';
  var DRAFT_NOTE = '✏️ Płot jest zapisany, ale nie zacommitowany w gałęzi bazowej — zadanie wystartuje po commicie Planisty.';
  var FENCE_CHANGED_NOTE = '⚠️ Płot różni się od wersji w gałęzi bazowej albo jego stanu nie da się ustalić — zmiana nie trafi do drzewa zadania bez commita.';

  function taskModalView(task) {
    var status = task ? task.status : undefined;
    var row = Object.prototype.hasOwnProperty.call(VIEW_BY_STATUS, status) ? VIEW_BY_STATUS[status] : UNKNOWN_VIEW;
    var view = {};
    Object.keys(row).forEach(function (key) { view[key] = row[key]; });
    view.fenceChangedLocally = Boolean(task) && task.fence_committed === false && FENCE_WARNING_EXEMPT[status] !== true;
    return view;
  }

  function blockedDescription(task) {
    var blockedBy = task.blocked_by || [];
    var byRepo = task.blocked_by_repo || {};
    return blockedBy.map(function (ticket) {
      return byRepo[ticket] ? ticket + ' (' + byRepo[ticket] + ')' : ticket;
    }).join(', ');
  }

  function fencedNote(task, context) {
    if (task.is_blocked) {
      return { kind: 'warning', text: '🔒 Zadanie jest zablokowane przez niezamknięte zadania: ' + blockedDescription(task) +
        '. Wymagane wcześniejsze zamknięcie poprzedników.' };
    }
    if (context.conflictTitle) return { kind: 'warning', text: '⚠️ ' + context.conflictTitle };
    return { kind: 'info', text: '🛡️ Zadanie posiada zdefiniowany płot i rolę (' + (task.role || 'agent') +
      '). Użyj przycisku, aby uruchomić realizację w terminalu.' };
  }

  function mainNote(view, task, context) {
    var ticket = task.ticket || '';
    switch (view.note) {
      case 'need_fence':
        return { kind: 'info', text: '⏳ Zadanie wymaga zaplanowania płotu w docs/tasks/' + ticket + '.md.' };
      case 'draft':
        return { kind: 'warning', text: DRAFT_NOTE };
      case 'fenced':
        return fencedNote(task, context);
      case 'in_progress':
        return { kind: 'info', text: '🔵 Agent aktualnie realizuje zadanie w worktree na gałęzi feat/... ' +
          'Oczekiwanie na commit ze stopką Refs: ' + ticket + '.' };
      case 'qa':
        return { kind: task.status === 'QA_FAILED' ? 'warning' : 'info', text: context.qaNote || '' };
      case 'review':
        return { kind: 'warning', text: '🟡 Zadanie posiada commity w Git — jest gotowe do odbioru technicznego.' };
      case 'closed':
        return null;
      default:
        return { kind: 'warning', text: 'Stan ' + String(task.status) + ' nie jest znany tej wersji GUI — tylko podgląd.' };
    }
  }

  /**
   * Noty stanu dla `#modal-state-note` w kolejności wyświetlania; puste teksty pominięte.
   * `context.conflictTitle` — powód kolizji ścieżek (liczy app.js), `context.qaNote` — `QaPipeline.modalStageNote`.
   */
  function stateNotes(task, context) {
    var ctx = context || {};
    var view = taskModalView(task);
    var notes = [];
    var main = task ? mainNote(view, task, ctx) : null;
    if (main && main.text) notes.push(main);
    if (view.fenceChangedLocally) notes.push({ kind: 'warning', text: FENCE_CHANGED_NOTE });
    return notes;
  }

  function relaunchConfirmText(task) {
    if (task.status === 'QA_FAILED') {
      return 'Zadanie ' + task.ticket + ' jest odrzucone przez QA, a karta nie ma agenta wykonawczego. ' +
        'Uruchomić wykonawcę ponownie w tym samym worktree? Zlecenie poprawki dostarczy nadzór QA, ' +
        'jeśli czeka na poprawkę (stan nadzoru w oknie).';
    }
    return 'Karta zadania ' + task.ticket + ' nie ma działającego agenta. Uruchomić agenta ponownie w tym samym worktree?';
  }

  function loadErrorText(code) {
    return 'Nie udało się wczytać szczegółów zadania (' + code + ') — zamknij okno i spróbuj ponownie.';
  }

  function alreadyRunningText(ticket) {
    return '✓ Agent ' + ticket + ' już działa — przełączono na jego kartę';
  }

  var api = {
    LOADING_TEXT: LOADING_TEXT,
    NO_PATHS_TEXT: NO_PATHS_TEXT,
    SIGNOFF_TITLE_EDIT: SIGNOFF_TITLE_EDIT,
    SIGNOFF_TITLE_READONLY: SIGNOFF_TITLE_READONLY,
    EMPTY_ANSWER: EMPTY_ANSWER,
    taskModalView: taskModalView,
    stateNotes: stateNotes,
    relaunchConfirmText: relaunchConfirmText,
    loadErrorText: loadErrorText,
    alreadyRunningText: alreadyRunningText,
  };

  if (root) root.TaskModalView = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : null);
