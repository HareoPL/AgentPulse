/*
 * AGP-239: bramka scalenia w GUI — panel wyniku w oknie odbioru (`#merge-gate-panel`) i przełącznik trybu w Ustawieniach.
 *
 * Reguły (etykiety, postęp, zasady potwierdzenia, komunikaty) leżą w `MergeGateView` (web/merge_gate_view.js); tu są
 * DOM i sieć. Tekst z serwera trafia do DOM wyłącznie przez `textContent` / `createElement` (D3). Panel stoi poza
 * `<form id="signoff-form">`, a każdy jego przycisk ma `type="button"`, więc nie wysyła odbioru. GUI nie blokuje
 * „Zapisz odbiór” — blokadę w `block` daje serwer (D2); po odmowie `merge_gate_*` panel odświeża się sam.
 */
const MERGE_GATE_PANEL_ID = 'merge-gate-panel';
const MERGE_GATE_POLL_MS = 5000;
const MERGE_GATE_LOADING_TEXT = 'Sprawdzam bramkę scalenia…';
const MERGE_GATE_REASON_PLACEHOLDER = 'Powód obejścia (przy czerwonym wyniku co najmniej 10 znaków)';
const MERGE_GATE_MODE_TITLE = 'Bramka scalenia';
const mergeGateState = { openSeq: 0, repo: '', ticket: '', data: null, timer: null };

function mergeGatePanel() {
  return document.getElementById(MERGE_GATE_PANEL_ID);
}

function mergeGateEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text) el.textContent = text;
  return el;
}

function mergeGateButton(className, text, onClick) {
  const button = mergeGateEl('button', `btn btn-sm btn-secondary ${className}`, text);
  button.type = 'button';
  button.addEventListener('click', onClick);
  return button;
}

function mergeGateUrl(repo, suffix) {
  return `/api/merge-gate/${encodeURIComponent(repo)}/${suffix}`;
}

function mergeGateTaskUrl(action) {
  const base = mergeGateUrl(mergeGateState.repo, encodeURIComponent(mergeGateState.ticket));
  return action ? `${base}/${action}` : base;
}

/** Żądanie API bramki: `{ ok, status, data }`; ciało czytane jako tekst, więc odpowiedź spoza JSON daje komunikat HTTP. */
async function mergeGateRequest(method, url, body) {
  const options = { method };
  if (body !== undefined) {
    options.headers = { 'Content-Type': 'application/json' };
    options.body = jsonStringify(body);
  }
  try {
    const res = await fetch(url, options);
    const raw = await res.text();
    let data = null;
    try {
      data = raw ? JSON.parse(raw) : null;
    } catch (parseErr) {
      console.warn(`Bramka scalenia: odpowiedź ${method} ${url} nie jest JSON (HTTP ${res.status}):`, parseErr);
    }
    return { ok: res.ok && !!data && data.status === 'ok', status: res.status, data };
  } catch (err) {
    console.warn(`Bramka scalenia: błąd sieci ${method} ${url}:`, err);
    return { ok: false, status: 0, data: null };
  }
}

function stopMergeGatePolling() {
  if (mergeGateState.timer !== null) clearTimeout(mergeGateState.timer);
  mergeGateState.timer = null;
}

/** Czyści panel i zatrzymuje odpytywanie (początek `openTaskModal` i zadanie poza `READY_FOR_REVIEW`). */
function resetMergeGatePanel() {
  stopMergeGatePolling();
  Object.assign(mergeGateState, { openSeq: 0, repo: '', ticket: '', data: null });
  const panel = mergeGatePanel();
  if (!panel) return;
  panel.replaceChildren();
  panel.classList.add('hidden');
}

function isMergeGateCurrent(openSeq) {
  return mergeGateState.openSeq === openSeq && isTaskModalOpenCurrent(openSeq);
}

function mergeGateHead(view) {
  const head = mergeGateEl('div', 'merge-gate-head');
  head.append(mergeGateEl('strong', 'merge-gate-title', MERGE_GATE_MODE_TITLE));
  if (view) {
    head.append(mergeGateEl('span', `merge-gate-verdict ${view.verdictCls}`, view.verdictLabel));
    head.append(mergeGateEl('span', 'merge-gate-mode', view.modeText));
  }
  return head;
}

function mergeGateMessageBox(panel) {
  let box = panel.querySelector('.merge-gate-message');
  if (!box) {
    box = mergeGateEl('div', 'merge-gate-message hidden');
    box.setAttribute('role', 'status');
    panel.append(box);
  }
  return box;
}

function showMergeGateMessage(text, kind = 'error') {
  const panel = mergeGatePanel();
  if (!panel) return;
  if (!panel.querySelector('.merge-gate-head')) panel.append(mergeGateHead(null));
  const box = mergeGateMessageBox(panel);
  box.className = `merge-gate-message merge-gate-message-${kind}`;
  box.textContent = text;
  panel.classList.remove('hidden');
}

function mergeGateGateRow(row) {
  const details = mergeGateEl('details', `merge-gate-gate ${row.cls}`);
  details.dataset.gate = row.gateId;
  const summary = mergeGateEl('summary', 'merge-gate-gate-line');
  summary.append(
    mergeGateEl('span', 'merge-gate-gate-id', row.gateId),
    mergeGateEl('span', `merge-gate-gate-status ${row.cls}`, row.statusLabel),
    mergeGateEl('span', 'merge-gate-gate-time', row.durationText),
  );
  if (row.isSummaryVisible && row.summary) summary.append(mergeGateEl('span', 'merge-gate-gate-summary', row.summary));
  details.append(summary);
  if (!row.isSummaryVisible && row.summary) details.append(mergeGateEl('div', 'merge-gate-gate-summary', row.summary));
  const log = mergeGateEl('pre', 'merge-gate-log');
  log.textContent = row.logTail || '(brak logu)';
  details.append(log);
  return details;
}

function mergeGateProgress(progress) {
  const box = mergeGateEl('div', 'merge-gate-progress-box');
  const bar = document.createElement('progress');
  bar.max = progress.total;
  bar.value = progress.done;
  box.append(mergeGateEl('span', 'merge-gate-progress-text', `Postęp: ${progress.text} bramek`), bar);
  return box;
}

function mergeGateConfirmBox(view) {
  const box = mergeGateEl('div', 'merge-gate-confirm-box');
  const input = mergeGateEl('input', 'merge-gate-reason');
  input.type = 'text';
  input.placeholder = view.isReasonOptional ? 'Powód (opcjonalnie)' : MERGE_GATE_REASON_PLACEHOLDER;
  input.setAttribute('aria-label', 'Powód potwierdzenia bramki scalenia');
  input.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    confirmMergeGate();
  });
  box.append(input, mergeGateButton('merge-gate-confirm', '✔ Potwierdź', confirmMergeGate));
  return box;
}

function renderMergeGatePanel(data) {
  const panel = mergeGatePanel();
  if (!panel) return;
  const view = MergeGateView.panelView(data);
  panel.replaceChildren(mergeGateHead(view));
  panel.classList.remove('hidden');
  if (view.isOff) {
    panel.replaceChildren(mergeGateEl('div', 'merge-gate-off', view.offText));
    return;
  }
  panel.append(mergeGateEl('div', 'merge-gate-meta', [view.shaText, view.timeText].filter(Boolean).join(' · ')));
  if (view.progress) panel.append(mergeGateProgress(view.progress));
  if (view.gates.length > 0) {
    const list = mergeGateEl('div', 'merge-gate-gates');
    list.append(...view.gates.map(mergeGateGateRow));
    panel.append(list);
  }
  if (view.fenceDiff) {
    panel.append(mergeGateEl('div', 'merge-gate-label', 'Zmiana płotu na gałęzi bazowej:'));
    const diff = mergeGateEl('pre', 'merge-gate-fence-diff');
    diff.textContent = view.fenceDiff;
    panel.append(diff);
  }
  if (view.confirmationText) panel.append(mergeGateEl('div', 'merge-gate-confirmation', view.confirmationText));
  const actions = mergeGateEl('div', 'merge-gate-actions');
  if (view.showRun) actions.append(mergeGateButton('merge-gate-run', '↻ Uruchom ponownie', runMergeGate));
  if (view.showConfirm) actions.append(mergeGateConfirmBox(view));
  if (actions.childElementCount > 0) panel.append(actions);
  mergeGateMessageBox(panel);
}

function scheduleMergeGatePoll(openSeq) {
  stopMergeGatePolling();
  if (!mergeGateState.data || !MergeGateView.shouldPoll(mergeGateState.data.verdict)) return;
  mergeGateState.timer = setTimeout(() => {
    mergeGateState.timer = null;
    refreshMergeGateStatus(openSeq);
  }, MERGE_GATE_POLL_MS);
}

function applyMergeGateResult(result, openSeq) {
  if (!result.ok) {
    showMergeGateMessage(MergeGateView.errorText(result.data, result.status));
    return;
  }
  mergeGateState.data = result.data;
  renderMergeGatePanel(result.data);
  scheduleMergeGatePoll(openSeq);
}

async function refreshMergeGateStatus(openSeq) {
  const result = await mergeGateRequest('GET', mergeGateTaskUrl(''));
  if (!isMergeGateCurrent(openSeq)) return;
  applyMergeGateResult(result, openSeq);
}

/** Odczyt panelu na końcu `openTaskModal`; poza `READY_FOR_REVIEW` panel jest ukryty. */
async function loadMergeGatePanel(openSeq) {
  if (!currentTask || currentTask.status !== 'READY_FOR_REVIEW') {
    resetMergeGatePanel();
    return;
  }
  Object.assign(mergeGateState, { openSeq, repo: currentTask.repoName, ticket: currentTask.ticket, data: null });
  const panel = mergeGatePanel();
  if (panel) {
    panel.replaceChildren(mergeGateHead(null), mergeGateEl('div', 'merge-gate-meta', MERGE_GATE_LOADING_TEXT));
    panel.classList.remove('hidden');
  }
  await refreshMergeGateStatus(openSeq);
}

function setMergeGateButtonsBusy(isBusy) {
  const panel = mergeGatePanel();
  if (panel) panel.querySelectorAll('button').forEach((button) => { button.disabled = isBusy; });
}

async function postMergeGateAction(action, body) {
  const openSeq = mergeGateState.openSeq;
  stopMergeGatePolling();
  setMergeGateButtonsBusy(true);
  const result = await mergeGateRequest('POST', mergeGateTaskUrl(action), body);
  if (!isMergeGateCurrent(openSeq)) return;
  setMergeGateButtonsBusy(false);
  applyMergeGateResult(result, openSeq);
}

function runMergeGate() {
  if (!mergeGateState.data) return;
  postMergeGateAction('run', {});
}

function confirmMergeGate() {
  const data = mergeGateState.data;
  const panel = mergeGatePanel();
  if (!data || !panel) return;
  const input = panel.querySelector('.merge-gate-reason');
  const reason = input ? input.value : '';
  const check = MergeGateView.confirmCheck(data.verdict, reason);
  if (!check.ok) {
    showMergeGateMessage(check.message);
    return;
  }
  postMergeGateAction('confirm', { head: data.head, reason: reason.trim() });
}

/** D2: odmowa odbioru z powodem `merge_gate_*` odświeża panel otwartego zadania. */
function refreshMergeGateAfterSignoff(reason) {
  const openSeq = mergeGateState.openSeq;
  if (!MergeGateView.isGateSignoffReason(reason) || !isMergeGateCurrent(openSeq)) return;
  stopMergeGatePolling();
  refreshMergeGateStatus(openSeq);
}

// --- Ustawienia: przełącznik trybu bramki w wierszach repozytoriów demona (D4) ---

function mergeGateModeSelect(repo) {
  const select = mergeGateEl('select', 'daemon-repo-select daemon-repo-merge-gate');
  select.title = MERGE_GATE_MODE_TITLE;
  select.disabled = true;
  select.setAttribute('aria-label', `${MERGE_GATE_MODE_TITLE} — ${repo}`);
  MergeGateView.MODES.forEach((mode) => {
    const option = mergeGateEl('option', '', mode);
    option.value = mode;
    select.append(option);
  });
  select.addEventListener('change', () => saveMergeGateMode(select, repo));
  return select;
}

async function loadMergeGateMode(select, repo) {
  const result = await mergeGateRequest('GET', mergeGateUrl(repo, 'mode'));
  if (!result.ok) {
    select.title = `${MERGE_GATE_MODE_TITLE}: ${MergeGateView.errorText(result.data, result.status)}`;
    return;
  }
  select.value = result.data.mode;
  select.dataset.previous = result.data.mode;
  select.disabled = false;
}

/** D4: wybór trybu zapisuje się od razu (`POST …/mode`), niezależnie od „Zapisz” ustawień demona. */
async function saveMergeGateMode(select, repo) {
  const previous = select.dataset.previous || '';
  const mode = select.value;
  select.disabled = true;
  const result = await mergeGateRequest('POST', mergeGateUrl(repo, 'mode'), { mode });
  select.disabled = false;
  if (!result.ok) {
    select.value = previous;
    showToast(`Nie zmieniono trybu bramki scalenia ${repo}: ${MergeGateView.errorText(result.data, result.status)}`, 'error');
    return;
  }
  select.dataset.previous = result.data.mode;
  showToast(`Bramka scalenia ${repo}: ${MergeGateView.modeLabel(result.data.mode)}`, 'success', TOAST_SUCCESS_MS);
}

/** Po `renderDaemonReposConfigList`: każdy `.daemon-repo-row` dostaje przełącznik trybu z wartością z `GET …/mode`. */
function attachMergeGateModeSelects(container) {
  if (!container) return;
  container.querySelectorAll('.daemon-repo-row[data-repo]').forEach((row) => {
    const controls = row.querySelector('.daemon-repo-controls');
    const repo = row.getAttribute('data-repo');
    if (!controls || !repo) return;
    const label = mergeGateEl('label', 'daemon-repo-merge-gate-label', 'Bramka:');
    const select = mergeGateModeSelect(repo);
    label.append(select);
    controls.append(label);
    loadMergeGateMode(select, repo);
  });
}
