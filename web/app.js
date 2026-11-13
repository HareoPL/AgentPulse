/**
 * AgentPulse — Dashboard WWW (Architektura Zero-Dependency, Standard 1.8.5).
 * Konsumuje maszynowy endpoint GET /api/pulse zgodnie z kontraktem contracts/pulse-api.json
 * oraz obsługuje panel odbioru technicznego zadań (AGP-007).
 */

const API_ENDPOINT = '/api/pulse';
let loadedTasks = [];
let loadedRepositories = [];
let currentTask = null;
let currentTaskStatusFilter = 'ALL';
let expandedRepos = new Set();
let currentIdeaFilter = 'ACTIVE';
let cachedIdeasForCurrentRepo = [];

let globalConfig = {
  default_ai_tool: 'agy',
  default_model: 'gemini-3.8-flash-high',
  agent_mode: 'accept-edits',
  effort: 'high',
  interactive: true,
  sandbox: false,
  skip_permissions: false,
  scan_interval_seconds: 60,
};
let availableModelsList = [];
// AGP-037: modele i możliwości per narzędzie CLI; licznik żądań odrzuca odpowiedzi starszych zapytań.
let modelsByTool = {};
let toolCapabilities = {};
let modelsRequestSeq = 0;
const latestModelsSeqByTool = {};
let settingsDesired = null;
const FALLBACK_MODELS = {
  claude: [
    { id: 'sonnet', name: 'Sonnet — najnowszy dostępny w subskrypcji (alias)' },
    { id: 'opus', name: 'Opus — najnowszy dostępny w subskrypcji (alias)' },
  ],
  agy: [
    { id: 'gemini-3.8-flash-high', name: 'Gemini 3.8 Flash (High)' },
    { id: 'gemini-4-argon-medium', name: 'Gemini 4 Argon (Medium)' },
  ],
};
const EFFORT_LABELS = {
  low: 'low (Niski wysiłek — szybka odpowiedź, oszczędność tokenów)',
  medium: 'medium (Średni wysiłek — zrównoważony tryb standardowy)',
  high: 'high (Wysoki wysiłek — głębokie rozumowanie, zalecany dla Standardu 1.8.5)',
  xhigh: 'xhigh (Bardzo wysoki wysiłek — rozszerzony budżet myślenia)',
  max: 'max (Maksymalny wysiłek — pełny budżet myślenia)',
};

// AGP-060: odpytywanie wyłącznie przy widocznej karcie, bez nakładania się żądań.
function startVisiblePoll(fn, intervalMs) {
  let timerId = null;
  let isInFlight = false;
  const tick = () => {
    if (document.hidden || isInFlight) return;
    isInFlight = true;
    Promise.resolve()
      .then(fn)
      .catch(err => console.warn('Cykliczne odpytywanie nie powiodło się:', err))
      .finally(() => { isInFlight = false; });
  };
  const resume = () => {
    if (timerId === null) timerId = setInterval(tick, intervalMs);
  };
  const pause = () => {
    if (timerId !== null) {
      clearInterval(timerId);
      timerId = null;
    }
  };
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') {
      pause();
      return;
    }
    tick();
    resume();
  });
  tick();
  if (document.visibilityState !== 'hidden') resume();
}

// AGP-060: przebudowa DOM tylko przy zmianie sygnatury danych; zachowanie przewinięcia i fokusu.
const renderedSignatures = new WeakMap();

function scrollableAncestors(el) {
  const nodes = [];
  for (let node = el; node && node !== document.body; node = node.parentElement) {
    if (node.scrollHeight > node.clientHeight || node.scrollWidth > node.clientWidth) nodes.push(node);
  }
  return nodes;
}

function focusedChildPath(el) {
  const path = [];
  let node = document.activeElement;
  if (!node || node === el || !el.contains(node)) return null;
  while (node && node !== el) {
    path.unshift(Array.prototype.indexOf.call(node.parentElement.children, node));
    node = node.parentElement;
  }
  return path;
}

function restoreFocusedChild(el, path) {
  if (!path) return;
  let node = el;
  for (const index of path) {
    node = node && node.children[index];
  }
  if (node && typeof node.focus === 'function') node.focus({ preventScroll: true });
}

function renderIfChanged(el, signature, buildHtml) {
  if (!el) return false;
  if (renderedSignatures.get(el) === signature) return false;
  const focusPath = focusedChildPath(el);
  const scrolls = scrollableAncestors(el).map(node => [node, node.scrollTop, node.scrollLeft]);
  el.innerHTML = buildHtml();
  renderedSignatures.set(el, signature);
  scrolls.forEach(([node, top, left]) => {
    node.scrollTop = top;
    node.scrollLeft = left;
  });
  restoreFocusedChild(el, focusPath);
  return true;
}

window.startVisiblePoll = startVisiblePoll;
window.renderIfChanged = renderIfChanged;

// AGP-069: obsługa zakładek głównych („🎯 Produkty & Scrum” / „🔧 Repozytoria & Infrastruktura”)
let activeMainTab = 'infra';
let loadedProducts = [];

function getStoredMainTab() {
  try {
    return localStorage.getItem('agentpulse_active_tab');
  } catch (e) {
    return null;
  }
}

function setStoredMainTab(tabName) {
  try {
    localStorage.setItem('agentpulse_active_tab', tabName);
  } catch (e) {
    // ignorujemy błędy localStorage
  }
}

function switchMainTab(tabName) {
  activeMainTab = tabName;
  setStoredMainTab(tabName);

  const btnScrum = document.getElementById('tab-btn-scrum');
  const btnInfra = document.getElementById('tab-btn-infra');
  const viewScrum = document.getElementById('tab-view-scrum');
  const viewInfra = document.getElementById('tab-view-infra');

  if (btnScrum) btnScrum.classList.toggle('active', tabName === 'scrum');
  if (btnInfra) btnInfra.classList.toggle('active', tabName === 'infra');
  if (viewScrum) viewScrum.classList.toggle('hidden', tabName !== 'scrum');
  if (viewInfra) viewInfra.classList.toggle('hidden', tabName !== 'infra');

  if (tabName === 'scrum' && window.ScrumBoard && typeof window.ScrumBoard.onTabActivated === 'function') {
    window.ScrumBoard.onTabActivated();
  } else if (tabName === 'infra') {
    fetchPulse();
  }
}
window.switchMainTab = switchMainTab;

window.onScrumProductsUpdated = function (newProducts) {
  loadedProducts = newProducts || [];
  renderTasksAccordion(loadedRepositories);
};

async function initMainTabs() {
  let products = [];
  try {
    const resp = await fetch('/api/products');
    if (resp.ok) {
      const data = await resp.json();
      products = data.products || [];
      loadedProducts = products;
      if (window.ScrumBoard && typeof window.ScrumBoard.setProducts === 'function') {
        window.ScrumBoard.setProducts(products);
      }
    }
  } catch (e) {
    console.warn('Nie udało się pobrać listy produktów przy starcie:', e);
  }

  let savedTab = getStoredMainTab();
  if (!products || products.length === 0) {
    savedTab = 'infra';
  } else if (savedTab !== 'scrum' && savedTab !== 'infra') {
    savedTab = 'scrum';
  }
  switchMainTab(savedTab);
}

let daemonState = {
  mode: 'manual',
  global_pause: false,
  poll_interval_sec: 5,
  active_agents_count: 0,
  max_concurrent_agents: 1,
  repositories: {},
  last_cycle_started_at: null,
  last_cycle_duration_ms: null,
};
const DAEMON_STATUS_POLL_MS = 5000;
const MS_PER_SECOND = 1000;

function formatSecondsPl(seconds) {
  return `${seconds.toLocaleString('pl-PL', { maximumFractionDigits: 1 })} s`;
}

// AGP-057/AGP-060: czas ostatniego cyklu demona względem interwału z GET /api/daemon/status.
function describeDaemonCycle(state) {
  const intervalSec = Number(state.poll_interval_sec) || 0;
  const durationMs = state.last_cycle_duration_ms;
  const intervalText = `interwał ${formatSecondsPl(intervalSec)}`;
  if (durationMs === null || durationMs === undefined) {
    return { isSlow: false, text: `Ostatni cykl: brak cyklu (${intervalText})` };
  }
  const isSlow = intervalSec > 0 && durationMs > intervalSec * MS_PER_SECOND;
  const text = `Ostatni cykl: ${formatSecondsPl(durationMs / MS_PER_SECOND)} (${intervalText})`;
  return { isSlow, text: isSlow ? `${text} — cykl dłuższy niż interwał` : text };
}

async function fetchDaemonStatus() {
  try {
    const res = await fetch('/api/daemon/status');
    if (res.ok) {
      const data = await res.json();
      if (data.status === 'ok') {
        daemonState = { ...daemonState, ...data };
        updateDaemonBadge(daemonState);
        return daemonState;
      }
    }
  } catch (e) {
    console.warn('Nie udało się pobrać statusu demona:', e);
  }
  return null;
}

function updateDaemonBadge(state) {
  const badge = document.getElementById('daemon-status-badge');
  if (!badge) return;
  const s = state || daemonState;
  let modeClass = 'daemon-badge-manual';
  let text = '⏸️ DEMON: MANUAL';
  let title = 'Demon w trybie ręcznym (MANUAL).';

  if (s.global_pause) {
    modeClass = 'daemon-badge-paused';
    text = '⏸️ DEMON: PAUSED';
    title = 'Demon wstrzymany (global_pause: true).';
  } else if (s.mode === 'auto') {
    const active = s.active_agents_count || 0;
    const maxA = s.max_concurrent_agents || 1;
    modeClass = 'daemon-badge-auto';
    text = `🟢 DEMON: AUTO (${active}/${maxA})`;
    title = `Demon aktywny w trybie AUTO (agenci: ${active}/${maxA}).`;
  }

  const cycle = describeDaemonCycle(s);
  badge.className = `badge daemon-badge ${modeClass}${cycle.isSlow ? ' daemon-badge-slow' : ''}`;
  badge.textContent = cycle.isSlow ? `${text} ⚠️` : text;
  badge.title = `${title} ${cycle.text}. Kliknij, aby skonfigurować.`;
}

// AGP-036: przyczyny `signoff_error_response` (contracts/pulse-api.schema.json).
const SIGNOFF_REASON_LABELS = {
  worktree_path_mismatch: 'worktree z innego środowiska (Windows / Docker)',
  dirty_main_tree: 'niezatwierdzone zmiany w głównym repozytorium',
  already_closed: 'zadanie już zamknięte',
  branch_checkout_failed: 'nie udało się przełączyć gałęzi',
  merge_failed: 'scalenie do main nie powiodło się',
  signoff_failed: 'odbiór nie powiódł się',
  rebase_failed: 'rebase nie powiódł się (bez konfliktu w plikach)',
  git_locked: 'repozytorium zajęte przez inny proces git',
  git_identity_missing: 'brak tożsamości gita (Ustawienia → Git / Tożsamość)',
};
// AGP-056: komunikaty dla błędów gita, które nie są konfliktem.
const GIT_LOCKED_MESSAGE = 'Repozytorium zajęte przez inny proces git — spróbuj ponownie za chwilę';
const GIT_IDENTITY_HINT = 'Ustaw nazwę i e-mail do commitów w Ustawieniach → Git / Tożsamość.';
const GIT_IDENTITY_ERROR_RE = /Please tell me who you are|identity unknown|unable to auto-detect email/i;

/** AGP-036 / AGP-056: tekst błędu odbioru (`signoff_error_response`) z przyczyną i wskazówką. */
function describeSignoffError(data, httpStatus) {
  const message = data.message || `Błąd serwera (HTTP ${httpStatus})`;
  if (data.reason === 'git_locked') {
    return `${GIT_LOCKED_MESSAGE}. Szczegóły gita: ${message}`;
  }
  const label = SIGNOFF_REASON_LABELS[data.reason] ? ` [${SIGNOFF_REASON_LABELS[data.reason]}]` : '';
  const needsHint = GIT_IDENTITY_ERROR_RE.test(message) && !message.includes(GIT_IDENTITY_HINT);
  return `${message}${label}${needsHint ? ` ${GIT_IDENTITY_HINT}` : ''}`;
}

// AGP-035: globalne przełączenie AI (active / requested, oczekiwanie na zakończenie workerów w Herdr).
let aiSwitchState = null;
const AI_SWITCH_POLL_MS = 5000;

function aiSelectionLabel(sel) {
  if (!sel || !sel.tool) return '—';
  // AGP-055: effort i tryb też należą do wyboru AI (ich zmiana restartuje Zarządcę).
  return [sel.tool, sel.model, sel.effort, sel.mode].filter(Boolean).join(' · ');
}

async function fetchAiSwitchStatus() {
  try {
    const res = await fetch('/api/ai-switch');
    if (res.ok) {
      const data = await res.json();
      if (data.status === 'ok') {
        renderAiSwitch(data);
        return data;
      }
    }
  } catch (e) {
    console.warn('Nie udało się pobrać stanu przełączenia AI:', e);
  }
  return null;
}

function renderAiSwitch(data) {
  aiSwitchState = data;
  const state = data.state || 'idle';
  const target = aiSelectionLabel(data.requested);
  let text = `AI: ${aiSelectionLabel(data.active)}`;
  let title = 'AI, na którym działa cały system (Zarządca, „Realizuj zadanie”, Demon, Planer, Konsultant).';
  if (state === 'pending' || state === 'switching') {
    const waiting = (data.waiting_for || []).join(', ') || 'restart Zarządcy';
    text = `⏳ Zmiana AI na ${data.requested ? data.requested.tool : '?'} — czekam na: ${waiting}`;
    title = `Zmiana na ${target} nastąpi po zakończeniu kart workerów w Herdr. Do tego czasu nowe starty agentów są wstrzymane.`;
  } else if (state === 'failed') {
    text = `❌ Zmiana AI nieudana: ${data.last_error || 'nieznany błąd'}`;
    title = `Nie udało się przełączyć na ${target}. Nowe starty agentów są wstrzymane do ponowienia.`;
  }

  const badge = document.getElementById('ai-switch-badge');
  if (badge) {
    badge.className = `badge ai-switch-badge ai-switch-${state}`;
    badge.textContent = text;
    badge.title = title;
  }
  const box = document.getElementById('settings-ai-switch-status');
  if (box) {
    box.className = `ai-switch-status ai-switch-${state}`;
    box.textContent = state === 'idle' ? `${text} (działa)` : `${text}. ${title}`;
  }
  const retryBtn = document.getElementById('btn-ai-switch-retry');
  if (retryBtn) retryBtn.classList.toggle('hidden', state !== 'failed');
}

async function retryAiSwitch() {
  const retryBtn = document.getElementById('btn-ai-switch-retry');
  if (retryBtn) retryBtn.disabled = true;
  try {
    const res = await fetch('/api/ai-switch/retry', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const data = await res.json();
    if (data.status === 'ok') renderAiSwitch(data);
  } catch (e) {
    console.warn('Ponowienie przełączenia AI nie powiodło się:', e);
  } finally {
    if (retryBtn) retryBtn.disabled = false;
  }
}

// AGP-055: ręczny reset sesji Zarządcy — karty workerów nietknięte, historia rozmowy przepada (stąd potwierdzenie).
const SUPERVISOR_RESET_CONFIRM = 'Zresetować sesję Agenta Zarządcy? Historia rozmowy z Zarządcą zostanie utracona. Karty workerów pracują dalej.';

async function resetSupervisorSession() {
  if (!confirm(SUPERVISOR_RESET_CONFIRM)) return;
  const btn = document.getElementById('btn-supervisor-reset');
  if (btn) btn.disabled = true;
  try {
    const res = await fetch('/api/herdr/supervisor/reset', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const data = await res.json();
    showToast(data.message || (res.ok ? 'Sesja Zarządcy zresetowana.' : 'Reset sesji Zarządcy nieudany.'), res.ok ? 'success' : 'error', res.ok ? TOAST_SUCCESS_MS : 0);
  } catch (e) {
    console.warn('Reset sesji Zarządcy nie powiódł się:', e);
    showToast(`Reset sesji Zarządcy nieudany: ${e}`, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

// AGP-064: lista zadań odświeżana sama przy widocznej karcie; brak zmian ⇒ 304 bez przebudowy DOM.
const PULSE_POLL_MS = 3000;
let pulseEtag = null;
let lastPulseStatus = null;
// Klucz `repo::ticket` → status z ostatniego pulsu; `null` do pierwszego załadowania (bez dymków przy starcie).
let knownTaskStatuses = null;

/** AGP-052: etykieta stanu z `web/qa_pipeline.js`; bez rundy (dymek zmiany stanu nie zna `verification_round`). */
function statusLabel(status) {
  return QaPipeline.taskStatusPresentation({ status }).label;
}

function showPulseConnectionError() {
  const statusBadge = document.getElementById('system-status');
  if (statusBadge) {
    statusBadge.className = 'badge status-badge error';
    statusBadge.textContent = 'Błąd połączenia';
  }
}

async function fetchPulse() {
  const statusBadge = document.getElementById('system-status');
  const refreshBtn = document.getElementById('refresh-btn');

  if (refreshBtn) refreshBtn.disabled = true;
  if (statusBadge) {
    statusBadge.className = 'badge status-badge';
    statusBadge.textContent = 'Pobieranie...';
  }

  try {
    const response = await fetch(API_ENDPOINT);
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}: ${response.statusText}`);
    }

    pulseEtag = response.headers.get('ETag');
    applyPulseData(await response.json());
    fetchDaemonStatus();
  } catch (err) {
    console.error('Błąd pobierania pulsu:', err);
    showPulseConnectionError();
  } finally {
    if (refreshBtn) refreshBtn.disabled = false;
  }
}

/** Cykliczny puls (AGP-064): bez znaczka „Pobieranie...”, bez blokady „Odśwież”, bez dymków przy błędzie. */
async function refreshPulseQuietly() {
  if (activeMainTab !== 'infra') return;
  try {
    const headers = pulseEtag ? { 'If-None-Match': pulseEtag } : {};
    const response = await fetch(API_ENDPOINT, { headers });
    if (response.status === 304) {
      restorePulseStatusBadge();
      return;
    }
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}: ${response.statusText}`);
    }
    pulseEtag = response.headers.get('ETag');
    applyPulseData(await response.json());
  } catch (err) {
    console.warn('Cykliczny puls nie powiódł się:', err);
    showPulseConnectionError();
  }
}

function restorePulseStatusBadge() {
  const statusBadge = document.getElementById('system-status');
  if (!statusBadge || !lastPulseStatus || !statusBadge.classList.contains('error')) return;
  statusBadge.className = `badge status-badge ${lastPulseStatus}`;
  statusBadge.textContent = lastPulseStatus.toUpperCase();
}

/** Wspólna ścieżka pulsu ręcznego i cyklicznego: przejścia statusów, oczekujące starty, pulpit, modal. */
function applyPulseData(data) {
  lastPulseStatus = data.status || 'unknown';
  const statuses = collectTaskStatuses(data.repositories || []);
  notifyReadyForReview(knownTaskStatuses, statuses);
  knownTaskStatuses = statuses;
  settleAwaitingLaunches(statuses);
  settleQaVerifyRequests(data.repositories || []);
  renderDashboard(data);
  noteModalStatusChange(statuses);
  refreshModalQaPanel(modalPulseTask(data.repositories || []));
}

function collectTaskStatuses(repositories) {
  const statuses = new Map();
  repositories.forEach(repo => {
    (repo.tasks || []).forEach(t => statuses.set(launchKey(repo.name, t.ticket), t.status));
  });
  return statuses;
}

function notifyReadyForReview(previous, current) {
  if (!previous) return;
  current.forEach((status, key) => {
    const before = previous.get(key);
    if (status === 'READY_FOR_REVIEW' && before !== undefined && before !== 'READY_FOR_REVIEW') {
      showToast(`${key.split('::')[1]}: gotowe do odbioru`, 'success', TOAST_SUCCESS_MS);
    }
  });
}

/** Otwarty modal szczegółów nie jest przebudowywany — dostaje tylko informację o nowym statusie. */
function noteModalStatusChange(statuses) {
  const modal = document.getElementById('task-modal');
  if (!modal || modal.classList.contains('hidden') || !currentTask) return;
  const status = statuses.get(launchKey(currentTask.repoName, currentTask.ticket));
  let note = modal.querySelector('.task-status-change-note');
  if (status === undefined || status === currentTask.status) {
    if (note) note.remove();
    return;
  }
  const actions = document.getElementById('modal-agent-actions');
  if (!actions) return;
  // Element tworzony dynamicznie (web/index.html poza płotem AGP-064) — identyfikowany klasą, nie id.
  if (!note) {
    note = document.createElement('div');
    note.className = 'task-status-change-note feedback-msg alert-warning';
    note.setAttribute('role', 'status');
    actions.insertAdjacentElement('beforebegin', note);
  }
  note.textContent = `Status zmienił się na ${statusLabel(status)}`;
}

function renderDashboard(data) {
  loadedRepositories = data.repositories || [];

  // 1. Nagłówek i status systemu
  const statusBadge = document.getElementById('system-status');
  const versionBadge = document.getElementById('app-version');
  const syncTime = document.getElementById('last-sync-time');

  if (statusBadge) {
    const status = data.status || 'unknown';
    statusBadge.className = `badge status-badge ${status}`;
    statusBadge.textContent = status.toUpperCase();
  }

  if (versionBadge && data.version) {
    versionBadge.textContent = `v${data.version}`;
  }

  if (syncTime && data.timestamp) {
    const d = new Date(data.timestamp);
    syncTime.textContent = `Ostatni puls: ${d.toLocaleTimeString()} (${d.toLocaleDateString()})`;
  }

  // 2. Metryki sumaryczne
  const summary = data.summary || {};
  setText('metric-repos', summary.total_repositories ?? 0);
  setText('metric-clean-repos', `${summary.clean_repositories ?? 0} czystych`);
  setText('metric-fences', summary.active_fences ?? 0);
  setText('metric-tasks', summary.open_tasks ?? 0);
  setText('metric-missing-oracles', summary.missing_oracles ?? 0);
  setText('metric-deviations', summary.open_deviations ?? 0);

  // 3. Monitorowane repozytoria
  renderRepositories(data.repositories || []);

  // 4. Płoty zadań i kontrakty
  renderTasksAndContracts(data.repositories || []);
}

function renderRepositories(repositories) {
  const tbody = document.getElementById('repos-tbody');
  if (!tbody) return;

  const signature = JSON.stringify(repositories.map(repo => [
    repo.name, repo.path, repo.branch, repo.clean, repo.trailers_summary, repo.last_sync, repo.scan_warnings,
  ]));
  renderIfChanged(tbody, signature, () => buildRepositoriesHtml(repositories));
}

function buildRepositoriesHtml(repositories) {
  if (repositories.length === 0) {
    return '<tr><td colspan="5" class="empty-state">Brak monitorowanych repozytoriów.</td></tr>';
  }

  return repositories.map(repo => {
    const cleanBadge = repo.clean
      ? '<span class="pill pill-clean">✓ Czyste</span>'
      : '<span class="pill pill-dirty">✗ Zmiany robocze</span>';

    const hasWarnings = Array.isArray(repo.scan_warnings) && repo.scan_warnings.length > 0;
    const warningBadge = hasWarnings
      ? ` <span class="repo-scan-warning" title="${escapeHtml(repo.scan_warnings.join('\n'))}" aria-label="Ostrzeżenia repozytorium" style="color: var(--accent-amber, #f59e0b); cursor: help;">⚠</span>`
      : '';

    const trailers = repo.trailers_summary || {};
    const trailersHtml = `
      <div class="trailers-tags">
        <span class="tag-item" title="Stopki Wyrocznia">Wyrocznia: ${trailers.oracle_count ?? 0}</span>
        <span class="tag-item" title="Stopki Mutacja">Mutacja: ${trailers.mutation_count ?? 0}</span>
        <span class="tag-item" title="Stopki Stanowisko">Stanowisko: ${trailers.bench_count ?? 0}</span>
        ${trailers.missing_trailers > 0 ? `<span class="tag-item" style="color: var(--accent-red)" title="Brakujące stopki">Braki: ${trailers.missing_trailers}</span>` : ''}
      </div>
    `;

    const syncDate = repo.last_sync ? new Date(repo.last_sync).toLocaleString() : '—';

    return `
      <tr>
        <td>
          <strong>${escapeHtml(repo.name)}</strong>${warningBadge}
          <div style="font-size: 0.75rem; color: var(--text-muted);">${escapeHtml(repo.path)}</div>
        </td>
        <td><span class="pill pill-branch">⎇ ${escapeHtml(repo.branch)}</span></td>
        <td>${cleanBadge}</td>
        <td>${trailersHtml}</td>
        <td style="color: var(--text-muted); font-size: 0.8125rem;">${syncDate}</td>
      </tr>
    `;
  }).join('');
}

function formatTaskCount(total, active) {
  const taskPlural = total === 1 ? 'zadanie' : (total >= 2 && total <= 4 ? 'zadania' : 'zadań');
  const activePlural = active === 1 ? 'aktywne' : (active >= 2 && active <= 4 ? 'aktywne' : 'aktywnych');
  return `${total} ${taskPlural} (${active} ${activePlural})`;
}

function matchesTaskStatusFilter(task, filter) {
  if (!filter || filter === 'ALL') {
    // Domyślny stan przy wejściu / Wszystkie: ukrywa odebrane (CLOSED)
    return task.status !== 'CLOSED';
  }
  if (filter === 'FENCED') {
    return task.status === 'FENCED';
  }
  if (filter === 'IN_PROGRESS') {
    return task.status === 'IN_PROGRESS';
  }
  if (filter === 'READY_FOR_REVIEW' || filter === 'READY_FOR_SIGNOFF') {
    return task.status === 'READY_FOR_REVIEW';
  }
  if (filter === 'CLOSED') {
    return task.status === 'CLOSED';
  }
  if (filter === 'NEED_FENCE') {
    return task.status === 'NEED_FENCE' || task.status === 'OPEN';
  }
  if (filter === QA_STATUS_FILTER) {
    return QaPipeline.isQaStatus(task.status);
  }
  return true;
}

function setTaskStatusFilter(filterKey) {
  currentTaskStatusFilter = filterKey;
  const bar = document.getElementById('tasks-filter-bar');
  if (bar) {
    bar.querySelectorAll('.filter-pill').forEach(btn => {
      if (btn.getAttribute('data-filter') === filterKey) {
        btn.classList.add('active');
      } else {
        btn.classList.remove('active');
      }
    });
  }
  renderTasksAccordion(loadedRepositories);
}

function toggleRepoAccordion(repoName) {
  if (expandedRepos.has(repoName)) {
    expandedRepos.delete(repoName);
  } else {
    expandedRepos.add(repoName);
  }
  renderTasksAccordion(loadedRepositories);
}

// AGP-039: natychmiastowa informacja o starcie i ochrona przed wielokrotnym kliknięciem „Realizuj zadanie”.
const LAUNCH_IDLE_LABEL = '🚀 Realizuj zadanie';
const LAUNCH_BUSY_LABEL = '⏳ Uruchamiam…';
// AGP-064: po udanym starcie przycisk czeka na pierwszy puls ze statusem innym niż FENCED (najdłużej 15 s).
const LAUNCH_STARTED_LABEL = '✓ Uruchomiono — odświeżam status…';
const LAUNCH_STATUS_TIMEOUT_MS = 15000;
const TOAST_SUCCESS_MS = 5000;
const LAUNCH_REASON_LABELS = {
  agent_limit: 'limit agentów',
  terminal_unavailable: 'terminal niedostępny',
  dependency_blocked: 'zależności',
  dependency_cycle: 'cykl zależności',
  ai_switch_pending: 'zmiana AI',
  launch_in_progress: 'start już trwa',
  path_conflict: 'kolizja ścieżek',
  git_locked: 'repozytorium zajęte',
};
// AGP-074: dymek pigułki kolizji ścieżek zależny od trybu repozytorium (`execution_mode` z /api/pulse).
const PATH_CONFLICT_PILL_TITLES = {
  worktree: 'Te same pliki co zadanie w trakcie — start możliwy w osobnym worktree, konflikt przy scalaniu.',
  sequential: 'Te same pliki co zadanie w trakcie — start zablokowany do jego zakończenia.',
};

/** Tryb repozytorium z ostatniego pulsu; brak pola ⇒ `sequential`, jak domyślna reguła serwera (AGP-074). */
function repoExecutionMode(repoName) {
  const repo = (loadedRepositories || []).find(r => r.name === repoName);
  return repo && repo.execution_mode === 'worktree' ? 'worktree' : 'sequential';
}

function taskPathConflicts(task) {
  return (task && task.path_conflicts_with) || [];
}

/** Jedna pigułka kolizji dla listy i okna szczegółów (AGP-074). */
function buildPathConflictPill(task) {
  const conflicts = taskPathConflicts(task);
  if (conflicts.length === 0) return '';
  const title = PATH_CONFLICT_PILL_TITLES[repoExecutionMode(task.repoName)];
  return `<span class="pill pill-conflict" title="${escapeHtml(title)}">⚠️ Kolizja: ${escapeHtml(conflicts.join(', '))}</span>`;
}

/** Dymek wyłączonego przycisku startu w trybie `sequential` przy kolizji; pusty tekst ⇒ start dozwolony. */
function sequentialConflictBlockTitle(task) {
  const conflicts = taskPathConflicts(task);
  if (conflicts.length === 0 || repoExecutionMode(task.repoName) !== 'sequential') return '';
  const others = conflicts.join(', ');
  return `Tryb sekwencyjny: zadanie zmienia te same pliki co ${others} (w trakcie). Start po zakończeniu ${others}.`;
}

/** AGP-079: dymek wyłączonego „Realizuj” w repozytorium na limicie (`used + starting >= limit`); `agent_slots` null ⇒ ''. */
function agentLimitBlockTitle(repoName) {
  const repo = (loadedRepositories || []).find(r => r.name === repoName);
  const slots = repo ? repo.agent_slots : null;
  if (!slots || slots.used + slots.starting < slots.limit) return '';
  const starting = slots.starting > 0 ? `, w tym ${slots.starting} uruchamiane` : '';
  return `Osiągnięto limit równoległych agentów (${slots.used + slots.starting}/${slots.limit}${starting}) dla ${repoName} — `
    + 'zamknij kartę agenta tego repozytorium w Herdr albo zwiększ „Max agentów” (tryb worktree) w ustawieniach Demona.';
}

/** Tryb `worktree` z kolizją: świadoma decyzja przed startem; bez kolizji — `true` bez pytania. */
function confirmPathConflictLaunch(task) {
  const conflicts = taskPathConflicts(task);
  if (conflicts.length === 0 || repoExecutionMode(task.repoName) !== 'worktree') return true;
  return confirm(`${task.ticket} zmienia te same pliki co ${conflicts.join(', ')} (w trakcie). Konflikt wyjdzie przy scalaniu. Uruchomić mimo to?`);
}
const launchingTickets = new Set();
// Klucz `repo::ticket` → identyfikator timera limitu oczekiwania na zmianę statusu po starcie.
const awaitingLaunchStatus = new Map();

// AGP-052: stan nadzoru recenzenta (`qa_dispatch`) i przycisk „Uruchom / Wznów weryfikację QA” (`POST /verify`).
const QA_STATUS_FILTER = 'QA_VERIFICATION';
const QA_VERIFY_BUTTON_ID = 'btn-modal-verify-qa';
// Klucze `repo::ticket` przyjętych weryfikacji: przycisk zablokowany, dopóki puls nie pokaże stanu bez przycisku.
const qaVerifyPending = new Set();

function buildQaDispatchNote(task) {
  if (task.status !== 'IN_VERIFICATION' && !(task.status === 'QA_FAILED' && task.qa_dispatch)) return '';
  return `<div class="qa-dispatch-text">${escapeHtml(QaPipeline.qaDispatchText(task.qa_dispatch))}</div>`;
}

/** Repozytorium i ticket w `data-*` (nie w literale JS w `onclick`) — tekst z API nie trafia do kodu skryptu. */
function buildQaVerifyButtonHtml(task) {
  const state = QaPipeline.verifyButtonState(task);
  if (!state.visible) return '';
  const busyAttr = qaVerifyPending.has(launchKey(task.repoName, task.ticket)) ? 'disabled aria-busy="true"' : '';
  return `<button type="button" class="btn btn-sm btn-action-review" data-qa-verify-repo="${escapeHtml(task.repoName)}" data-qa-verify-ticket="${escapeHtml(task.ticket)}" ${busyAttr} onclick="event.stopPropagation(); startQaVerificationFromButton(this)">${escapeHtml(state.label)}</button>`;
}

function startQaVerificationFromButton(btn) {
  startQaVerification(btn.dataset.qaVerifyRepo, btn.dataset.qaVerifyTicket);
}

function verifyQaFromModal() {
  if (currentTask) startQaVerification(currentTask.repoName, currentTask.ticket);
}

function qaVerifyButtonsFor(repoName, ticket) {
  const buttons = Array.from(document.querySelectorAll('[data-qa-verify-ticket]'))
    .filter(b => b.dataset.qaVerifyTicket === ticket && b.dataset.qaVerifyRepo === repoName);
  const modalBtn = document.getElementById(QA_VERIFY_BUTTON_ID);
  if (modalBtn && currentTask && currentTask.ticket === ticket && currentTask.repoName === repoName) buttons.push(modalBtn);
  return buttons;
}

function setQaVerifyButtonsBusy(repoName, ticket, busy) {
  qaVerifyButtonsFor(repoName, ticket).forEach(btn => {
    btn.disabled = busy;
    if (busy) btn.setAttribute('aria-busy', 'true');
    else btn.removeAttribute('aria-busy');
  });
}

/** Reguły przycisku z `QaPipeline.verifyButtonState`; `force` (wznowienie) dopiero po potwierdzeniu z ostatnim błędem. */
async function startQaVerification(repoName, ticket) {
  const key = launchKey(repoName, ticket);
  if (qaVerifyPending.has(key)) return;
  const isModalTask = currentTask && currentTask.repoName === repoName && currentTask.ticket === ticket;
  const task = loadedTasks.find(t => t.repoName === repoName && t.ticket === ticket) || (isModalTask ? currentTask : null);
  const state = QaPipeline.verifyButtonState(task);
  if (!state.visible) return;
  if (state.force && !confirm(QaPipeline.verifyConfirmText(task))) return;
  qaVerifyPending.add(key);
  setQaVerifyButtonsBusy(repoName, ticket, true);
  const result = await QaPipeline.verifyTask(repoName, ticket, state.force);
  showToast(result.message, result.kind, result.ok ? TOAST_SUCCESS_MS : 0);
  if (!result.ok) {
    qaVerifyPending.delete(key);
    setQaVerifyButtonsBusy(repoName, ticket, false);
  }
}

/** Po pulsie: zlecenie kończy się, gdy zadanie przestało wymagać przycisku (recenzent ruszył albo zmienił się stan). */
function settleQaVerifyRequests(repositories) {
  if (qaVerifyPending.size === 0) return;
  const tasks = new Map();
  repositories.forEach(repo => (repo.tasks || []).forEach(t => tasks.set(launchKey(repo.name, t.ticket), t)));
  [...qaVerifyPending].forEach(key => {
    if (!QaPipeline.verifyButtonState(tasks.get(key)).visible) qaVerifyPending.delete(key);
  });
}

/** Zadanie otwartego modalu w danych pulsu (z `repoName`); modal zamknięty albo brak zadania ⇒ null. */
function modalPulseTask(repositories) {
  const modal = document.getElementById('task-modal');
  if (!modal || modal.classList.contains('hidden') || !currentTask) return null;
  const repo = repositories.find(r => r.name === currentTask.repoName);
  const task = repo ? (repo.tasks || []).find(t => t.ticket === currentTask.ticket) : null;
  return task ? { ...task, repoName: repo.name } : null;
}

/** Cichy puls zmienia w modalu tylko przycisk QA i tekst stanu nadzoru — bez przebudowy modalu i formularza Odbioru. */
function refreshModalQaPanel(task) {
  const btn = document.getElementById(QA_VERIFY_BUTTON_ID);
  const text = document.getElementById('modal-qa-dispatch-text');
  if (!btn || !text || !task) return;
  const state = QaPipeline.verifyButtonState(task);
  const isBusy = qaVerifyPending.has(launchKey(task.repoName, task.ticket));
  btn.classList.toggle('hidden', !state.visible);
  if (state.visible) btn.textContent = state.label;
  btn.disabled = isBusy;
  if (isBusy) btn.setAttribute('aria-busy', 'true');
  else btn.removeAttribute('aria-busy');
  text.textContent = QaPipeline.qaDispatchText(task.qa_dispatch);
}

/** Oś potoku ról `primary_role ➔ verifier_role ➔ Odbiór` z zaznaczonym bieżącym etapem (DOM przez `textContent`). */
function renderModalQaPipeline(task, isVisible) {
  const panel = document.getElementById('modal-qa-pipeline');
  const stagesBox = document.getElementById('modal-qa-stages');
  if (!panel || !stagesBox) return;
  panel.classList.toggle('hidden', !isVisible || !task);
  stagesBox.replaceChildren();
  if (!isVisible || !task) return;
  QaPipeline.pipelineStages(task).forEach((stage, index) => {
    if (index > 0) {
      const arrow = document.createElement('span');
      arrow.className = 'qa-stage-arrow';
      arrow.setAttribute('aria-hidden', 'true');
      arrow.textContent = '➔';
      stagesBox.appendChild(arrow);
    }
    const item = document.createElement('span');
    item.className = stage.current ? 'qa-stage qa-stage-current' : 'qa-stage';
    if (stage.current) item.setAttribute('aria-current', 'step');
    item.textContent = `${stage.label}: ${stage.role}`;
    stagesBox.appendChild(item);
  });
}

function renderTaskRowHtml(task) {
  const presentation = QaPipeline.taskStatusPresentation(task);
  const actionKind = presentation.action.kind;
  const statusBadge = `<span class="pill ${escapeHtml(presentation.pillClass)}">${escapeHtml(presentation.label)}</span>${buildQaDispatchNote(task)}`;
  let actionBtn = '';

  if (actionKind === 'review') {
    actionBtn = `<button type="button" class="btn btn-sm btn-action-review" onclick="event.stopPropagation(); openTaskModal('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">${escapeHtml(presentation.action.label)}</button>`;
  } else if (actionKind === 'launch') {
    const isBlocked = Boolean(task.is_blocked);
    const conflictBlock = sequentialConflictBlockTitle(task);
    const limitBlock = agentLimitBlockTitle(task.repoName);
    let disabledAttr = '';
    if (isBlocked) {
      const blockedByRepo = task.blocked_by_repo || {};
      const blockedDesc = (task.blocked_by || []).map(b => {
        const repo = blockedByRepo[b];
        return repo ? `${b} (${repo})` : b;
      }).join(', ');
      disabledAttr = 'disabled title="Zadanie zablokowane przez: ' + escapeHtml(blockedDesc || (task.blocked_by || []).join(', ')) + '"';
    } else if (conflictBlock) {
      disabledAttr = `disabled title="${escapeHtml(conflictBlock)}"`;
    } else if (limitBlock) {
      disabledAttr = `disabled title="${escapeHtml(limitBlock)}"`;
    }
    const taskKey = launchKey(task.repoName, task.ticket);
    const isLaunching = launchingTickets.has(taskKey);
    const isAwaitingStatus = awaitingLaunchStatus.has(taskKey);
    const launchAttr = (isLaunching || isAwaitingStatus) ? 'disabled aria-busy="true"' : disabledAttr;
    const launchLabel = isLaunching ? LAUNCH_BUSY_LABEL : (isAwaitingStatus ? LAUNCH_STARTED_LABEL : LAUNCH_IDLE_LABEL);
    actionBtn = `<button type="button" class="btn btn-sm btn-action-launch" data-launch-ticket="${escapeHtml(task.ticket)}" ${launchAttr} onclick="event.stopPropagation(); launchAgentForTask('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">${launchLabel}</button>`;
  } else if (actionKind === 'plan') {
    actionBtn = `<button type="button" class="btn btn-sm btn-action-plan" onclick="event.stopPropagation(); launchPlannerForTask('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">${escapeHtml(presentation.action.label)}</button>`;
  } else {
    actionBtn = buildQaVerifyButtonHtml(task)
      || `<button type="button" class="btn btn-sm btn-inspect" onclick="event.stopPropagation(); openTaskModal('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">${escapeHtml(presentation.action.label)}</button>`;
  }

  const roleBadge = task.role
    ? `<span class="pill pill-role">🤖 ${escapeHtml(task.role)}</span>`
    : '<span style="color: var(--text-muted); font-size: 0.75rem;">—</span>';

  let depsBadge = '';
  const depWarning = buildDependencyWarningBadge(task.dependency_warnings);
  if (task.depends_on && task.depends_on.length > 0) {
    if (task.is_blocked) {
      const blockedByRepo = task.blocked_by_repo || {};
      const formatDep = t => {
        const repo = blockedByRepo[t];
        return repo ? `${escapeHtml(t)} <span title="${escapeHtml(repo)}">↗ ${escapeHtml(repo)}</span>` : escapeHtml(t);
      };
      const blockedDesc = (task.blocked_by || []).map(b => {
        const repo = blockedByRepo[b];
        return repo ? `${b} (${repo})` : b;
      }).join(', ');
      depsBadge = `<div class="task-deps-badge"><span class="pill pill-blocked" title="Zablokowane przez: ${escapeHtml(blockedDesc || (task.blocked_by || []).join(', '))}">🔒 Wymaga: ${task.depends_on.map(formatDep).join(', ')}</span>${depWarning}</div>`;
    } else {
      depsBadge = `<div class="task-deps-badge"><span class="pill pill-dep" title="Wszystkie wymagane zadania zamknięte">✓ Wymaga: ${escapeHtml(task.depends_on.join(', '))}</span>${depWarning}</div>`;
    }
  } else if (depWarning) {
    depsBadge = `<div class="task-deps-badge">${depWarning}</div>`;
  }

  const conflictPill = buildPathConflictPill(task);
  const conflictBadge = conflictPill ? `<div class="task-deps-badge">${conflictPill}</div>` : '';

  const paths = (task.allowed_paths || []).slice(0, 3).map(p => `<div><code>${escapeHtml(p)}</code></div>`).join('');
  const morePaths = (task.allowed_paths || []).length > 3
    ? `<div style="font-size: 0.7rem; color: var(--text-muted);">+ ${task.allowed_paths.length - 3} więcej...</div>`
    : '';

  return `
    <tr style="cursor: pointer;" onclick="openTaskModal('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">
      <td>
        <button type="button" class="ticket-badge-btn" onclick="event.stopPropagation(); openTaskPreviewModal('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')" title="Podgląd pliku docs/tasks/${escapeHtml(task.ticket)}.md">
          ${escapeHtml(task.ticket)}
        </button>
      </td>
      <td>
        ${escapeHtml(task.title)}
        <span style="font-size: 0.75rem; color: var(--text-muted); margin-left: 0.5rem;">(${escapeHtml(task.repoName)})</span>
        ${depsBadge}
        ${conflictBadge}
      </td>
      <td>${roleBadge}</td>
      <td>${statusBadge}</td>
      <td class="paths-list">${paths || '—'}${morePaths}</td>
      <td>${actionBtn}</td>
    </tr>
  `;
}

function renderTasksAccordion(repositories) {
  const container = document.getElementById('tasks-accordion-container');
  if (!container) return;

  const repos = repositories || [];
  const signature = JSON.stringify({
    filter: currentTaskStatusFilter,
    expanded: [...expandedRepos].sort(),
    launching: [...launchingTickets].sort(),
    awaiting: [...awaitingLaunchStatus.keys()].sort(),
    qaVerifying: [...qaVerifyPending].sort(),
    products: (loadedProducts || []).map(p => [p.id, p.title, (p.repos || []).map(r => r.name)]),
    repos: repos.map(repo => [repo.name, repo.branch, repo.execution_mode, repo.agent_slots || null, repo.tasks || []]),
  });
  renderIfChanged(container, signature, () => buildTasksAccordionHtml(repos));
}

function buildSingleRepoAccordionHtml(repo) {
  const repoTasks = repo.tasks || [];
  const totalCount = repoTasks.length;
  const activeCount = repoTasks.filter(t => t.status !== 'CLOSED').length;
  const isExpanded = expandedRepos.has(repo.name);
  const chevronIcon = isExpanded ? '▼' : '▶';

  const visibleTasks = repoTasks.filter(t => matchesTaskStatusFilter(t, currentTaskStatusFilter));

  let tableRows = '';
  if (visibleTasks.length === 0) {
    const emptyNote = currentTaskStatusFilter === 'ALL'
      ? (totalCount > 0 ? 'Brak aktywnych zadań w tym projekcie (zadania zamknięte są ukryte).' : 'Brak zadań w backlogu tego projektu.')
      : 'Brak zadań spełniających wybrane kryteria filtru.';
    tableRows = `<tr><td colspan="6" class="empty-state">${emptyNote}</td></tr>`;
  } else {
    tableRows = visibleTasks.map(t => renderTaskRowHtml({ ...t, repoName: repo.name })).join('');
  }

  return `
    <div class="accordion-item" data-repo="${escapeHtml(repo.name)}">
      <div class="accordion-header" onclick="toggleRepoAccordion('${escapeHtml(repo.name)}')">
        <div class="accordion-header-left">
          <span class="accordion-chevron">${chevronIcon}</span>
          <span class="accordion-repo-title">📂 ${escapeHtml(repo.name)}</span>
          <span class="pill pill-branch" style="font-size: 0.72rem;">⎇ ${escapeHtml(repo.branch)}</span>
        </div>
        <div class="accordion-header-right">
          <span class="accordion-task-count">${formatTaskCount(totalCount, activeCount)}</span>
        </div>
      </div>
      <div class="accordion-body ${isExpanded ? '' : 'hidden'}">
        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th>Ticket</th>
                <th>Tytuł zadania</th>
                <th>Rola agenta</th>
                <th>Status</th>
                <th>Dozwolone ścieżki płotu</th>
                <th>Akcje</th>
              </tr>
            </thead>
            <tbody>
              ${tableRows}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;
}

function buildTasksAccordionHtml(repositories) {
  if (repositories.length === 0) {
    return '<div class="empty-state">Brak monitorowanych repozytoriów.</div>';
  }

  if (!loadedProducts || loadedProducts.length === 0) {
    return repositories.map(buildSingleRepoAccordionHtml).join('');
  }

  const sectionsHtml = [];
  const assignedRepoNames = new Set();

  loadedProducts.forEach(product => {
    const pRepos = repositories.filter(r => (product.repos || []).some(pr => pr.name === r.name));
    if (pRepos.length > 0) {
      pRepos.forEach(r => assignedRepoNames.add(r.name));
      sectionsHtml.push(`
        <div class="product-accordion-group">
          <div class="product-group-header">
            <span class="product-group-icon">🎯</span>
            <span class="product-group-title">${escapeHtml(product.title || product.id)}</span>
          </div>
          ${pRepos.map(buildSingleRepoAccordionHtml).join('')}
        </div>
      `);
    }
  });

  const remainingRepos = repositories.filter(r => !assignedRepoNames.has(r.name));
  if (remainingRepos.length > 0) {
    if (sectionsHtml.length > 0) {
      sectionsHtml.push(`
        <div class="product-accordion-group">
          <div class="product-group-header">
            <span class="product-group-icon">🔧</span>
            <span class="product-group-title">Pozostałe</span>
          </div>
          ${remainingRepos.map(buildSingleRepoAccordionHtml).join('')}
        </div>
      `);
    } else {
      sectionsHtml.push(remainingRepos.map(buildSingleRepoAccordionHtml).join(''));
    }
  }

  return sectionsHtml.join('');
}

let currentTaskPreviewContent = '';
let currentTaskPreviewRepo = '';
let currentTaskPreviewMode = 'rendered';

function setTaskPreviewMode(mode) {
  currentTaskPreviewMode = mode;
  const renderedEl = document.getElementById('task-preview-rendered');
  const contentEl = document.getElementById('task-preview-content');
  const btnRendered = document.getElementById('btn-task-preview-rendered');
  const btnRaw = document.getElementById('btn-task-preview-raw');

  if (mode === 'raw') {
    if (btnRaw) btnRaw.classList.add('active');
    if (btnRendered) btnRendered.classList.remove('active');
    if (renderedEl) renderedEl.classList.add('hidden');
    if (contentEl) contentEl.classList.remove('hidden');
  } else {
    if (btnRendered) btnRendered.classList.add('active');
    if (btnRaw) btnRaw.classList.remove('active');
    if (contentEl) contentEl.classList.add('hidden');
    if (renderedEl) {
      renderedEl.classList.remove('hidden');
      if (window.renderMarkdownToElement && currentTaskPreviewContent) {
        window.renderMarkdownToElement(renderedEl, currentTaskPreviewContent, {
          repoId: currentTaskPreviewRepo,
          baseDir: 'docs/tasks',
        });
      }
    }
  }
}

async function openTaskPreviewModal(repoName, ticket) {
  const modal = document.getElementById('task-preview-modal');
  if (!modal) return;

  currentTaskPreviewContent = '';
  currentTaskPreviewRepo = repoName;

  setText('task-preview-ticket-badge', ticket);
  setText('task-preview-modal-title', ticket);
  setText('task-preview-repo-badge', repoName);
  setText('task-preview-file-path', `docs/tasks/${ticket}.md`);

  const loadingEl = document.getElementById('task-preview-loading');
  const contentEl = document.getElementById('task-preview-content');
  const renderedEl = document.getElementById('task-preview-rendered');
  if (loadingEl) loadingEl.classList.remove('hidden');
  if (contentEl) {
    contentEl.classList.add('hidden');
    contentEl.textContent = '';
  }
  if (renderedEl) {
    renderedEl.classList.remove('hidden');
    renderedEl.innerHTML = '';
  }

  setTaskPreviewMode('rendered');
  modal.classList.remove('hidden');

  try {
    const res = await fetch(`/api/tasks/${encodeURIComponent(repoName)}/${encodeURIComponent(ticket)}`);
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    }
    const details = await res.json();

    if (details.title) {
      setText('task-preview-modal-title', details.title);
    }
    if (details.file_path) {
      setText('task-preview-file-path', details.file_path);
    }
    currentTaskPreviewContent = details.content || 'Brak treści w pliku zadania.';
    if (contentEl) {
      contentEl.textContent = currentTaskPreviewContent;
    }
    if (renderedEl && window.renderMarkdownToElement) {
      window.renderMarkdownToElement(renderedEl, currentTaskPreviewContent, {
        repoId: repoName,
        baseDir: 'docs/tasks',
      });
    }
    setTaskPreviewMode(currentTaskPreviewMode);
  } catch (err) {
    console.error('Błąd pobierania podglądu zadania:', err);
    currentTaskPreviewContent = `Błąd pobierania pliku zadania: ${err.message}`;
    if (contentEl) {
      contentEl.textContent = currentTaskPreviewContent;
    }
    if (renderedEl) {
      renderedEl.innerHTML = `<div class="empty-state">${escapeHtml(currentTaskPreviewContent)}</div>`;
    }
  } finally {
    if (loadingEl) loadingEl.classList.add('hidden');
  }
}

function closeTaskPreviewModal() {
  const modal = document.getElementById('task-preview-modal');
  if (modal) modal.classList.add('hidden');
}

function handleTaskPreviewBackdropClick(event) {
  if (event && event.target && event.target.id === 'task-preview-modal') {
    closeTaskPreviewModal();
  }
}

function renderTasksAndContracts(repositories) {
  const tasksTbody = document.getElementById('tasks-tbody');
  const contractsTbody = document.getElementById('contracts-tbody');

  const allTasks = [];
  const allContracts = [];

  repositories.forEach(repo => {
    (repo.tasks || []).forEach(t => allTasks.push({ ...t, repoName: repo.name }));
    (repo.contracts || []).forEach(c => allContracts.push({ ...c, repoName: repo.name }));
  });

  loadedTasks = allTasks;

  // Renderowanie struktury akordeonowej per projekt (AGP-024)
  renderTasksAccordion(repositories);

  // Tabela zadań (fallback dla DOM)
  const tasksSignature = JSON.stringify({
    launching: [...launchingTickets].sort(),
    awaiting: [...awaitingLaunchStatus.keys()].sort(),
    tasks: allTasks,
  });
  renderIfChanged(tasksTbody, tasksSignature, () => (allTasks.length === 0
    ? '<tr><td colspan="6" class="empty-state">Brak zadań w backlogu.</td></tr>'
    : allTasks.map(task => renderTaskRowHtml(task)).join('')));

  // Tabela kontraktów
  renderIfChanged(contractsTbody, JSON.stringify(allContracts), () => buildContractsHtml(allContracts));
}

function buildContractsHtml(allContracts) {
  if (allContracts.length === 0) {
    return '<tr><td colspan="5" class="empty-state">Brak zarejestrowanych kontraktów maszynowych.</td></tr>';
  }
  return allContracts.map(c => {
    const isClean = c.status === 'CLEAN';
    const statusBadge = isClean
      ? '<span class="pill pill-clean">✓ Czysty</span>'
      : '<span class="pill pill-dirty">⚠ Odstępstwa</span>';

    return `
      <tr>
        <td><strong>${escapeHtml(c.name)}</strong></td>
        <td><code>${escapeHtml(c.path)}</code></td>
        <td><span class="badge version-badge">v${escapeHtml(c.version)}</span></td>
        <td>${statusBadge}</td>
        <td>${c.deviations_count > 0 ? `<strong style="color: var(--accent-yellow)">${c.deviations_count}</strong>` : '0'}</td>
      </tr>
    `;
  }).join('');
}

window.openTaskModal = openTaskModal;

async function openTaskModal(repoName, ticket) {
  const modal = document.getElementById('task-modal');
  if (!modal) return;
  modal.querySelectorAll('.launch-agent-feedback, .task-status-change-note').forEach(el => el.remove());

  const task = loadedTasks.find(t => t.repoName === repoName && t.ticket === ticket) || {
    ticket,
    repoName,
    title: ticket,
    status: 'OPEN',
    allowed_paths: [],
  };

  currentTask = task;

  // Ustawienie podstawowych pól modala
  setText('modal-ticket-badge', task.ticket);
  setText('modal-task-title', task.title);
  setText('modal-repo-name', task.repoName);
  setText('modal-task-role', task.role || '—');

  const statusBadge = document.getElementById('modal-status-badge');
  const updateBadge = (status) => {
    if (!statusBadge) return;
    const presentation = QaPipeline.taskStatusPresentation({ ...currentTask, status });
    statusBadge.className = `pill ${presentation.pillClass}`;
    statusBadge.textContent = presentation.label;
  };
  updateBadge(task.status);

  const pathsBox = document.getElementById('modal-allowed-paths');
  if (pathsBox) {
    if (task.allowed_paths && task.allowed_paths.length > 0) {
      pathsBox.innerHTML = task.allowed_paths.map(p => `<div><code>${escapeHtml(p)}</code></div>`).join('');
    } else {
      pathsBox.textContent = 'Brak zdefiniowanych ścieżek płotu.';
    }
  }

  // Czyszczenie pól formularza
  setVal('signoff-zmieniono', '');
  setVal('signoff-zmierzono', '');
  setVal('signoff-nie-uruchomiono', '');
  setVal('signoff-co-by-to-obalilo', '');

  const feedback = document.getElementById('signoff-feedback');
  if (feedback) feedback.className = 'feedback-msg hidden';
  const conflictBox = document.getElementById('signoff-conflict-box');
  if (conflictBox) conflictBox.classList.add('hidden');

  // Pobranie szczegółów z backendu
  try {
    const res = await fetch(`/api/tasks/${encodeURIComponent(repoName)}/${encodeURIComponent(ticket)}`);
    if (res.ok) {
      const details = await res.json();
      if (details.receipt) {
        setVal('signoff-zmieniono', details.receipt.zmieniono || '');
        setVal('signoff-zmierzono', details.receipt.zmierzono || '');
        setVal('signoff-nie-uruchomiono', details.receipt.nie_uruchomiono || '');
        setVal('signoff-co-by-to-obalilo', details.receipt.co_by_to_obaliło || '');
      }
      if (details.role) {
        currentTask.role = details.role;
        setText('modal-task-role', details.role);
      }
      if (details.status) {
        currentTask.status = details.status;
        updateBadge(details.status);
      }
      if (details.depends_on !== undefined) currentTask.depends_on = details.depends_on;
      if (details.dependency_warnings !== undefined) currentTask.dependency_warnings = details.dependency_warnings;
      if (details.is_blocked !== undefined) currentTask.is_blocked = details.is_blocked;
      if (details.blocked_by !== undefined) currentTask.blocked_by = details.blocked_by;
      if (details.blocked_by_repo !== undefined) currentTask.blocked_by_repo = details.blocked_by_repo;
      if (details.path_conflicts_with !== undefined) currentTask.path_conflicts_with = details.path_conflicts_with;
    }
  } catch (err) {
    console.warn('Nie udało się pobrać szczegółów zadania:', err);
  }

  const depsEl = document.getElementById('modal-task-deps');
  if (depsEl) {
    const modalDepWarning = buildDependencyWarningBadge(currentTask.dependency_warnings);
    if (currentTask.depends_on && currentTask.depends_on.length > 0) {
      if (currentTask.is_blocked) {
        const blockedByRepo = currentTask.blocked_by_repo || {};
        const formatDep = t => {
          const repo = blockedByRepo[t];
          return repo ? `${escapeHtml(t)} <span title="${escapeHtml(repo)}">↗ ${escapeHtml(repo)}</span>` : escapeHtml(t);
        };
        const blockedDesc = (currentTask.blocked_by || []).map(b => {
          const repo = blockedByRepo[b];
          return repo ? `${b} (${repo})` : b;
        }).join(', ');
        depsEl.innerHTML = `<span class="pill pill-blocked">🔒 Wymaga: ${currentTask.depends_on.map(formatDep).join(', ')} (blokuje: ${escapeHtml(blockedDesc || (currentTask.blocked_by || []).join(', '))})</span>${modalDepWarning}`;
      } else {
        depsEl.innerHTML = `<span class="pill pill-dep">✓ Wymaga: ${escapeHtml(currentTask.depends_on.join(', '))}</span>${modalDepWarning}`;
      }
    } else {
      depsEl.innerHTML = `<span style="color: var(--text-muted); font-size: 0.75rem;">brak</span>${modalDepWarning}`;
    }
    const modalConflictPill = buildPathConflictPill(currentTask);
    if (modalConflictPill) depsEl.innerHTML += ` ${modalConflictPill}`;
  }

  if (currentTask.status === 'READY_FOR_REVIEW') await refreshGitIdentity();
  updateModalViewByStatus(currentTask.status);
  modal.classList.remove('hidden');
}

function updateModalViewByStatus(status) {
  const isClosed = status === 'CLOSED';
  const isInProgress = status === 'IN_PROGRESS';
  const isReadyForReview = status === 'READY_FOR_REVIEW';
  const isQaStage = QaPipeline.isQaStatus(status);
  // AGP-052: w weryfikacji QA i po odrzuceniu formularz Odbioru jest ukryty i zablokowany jak w realizacji.
  const isSignoffLocked = isInProgress || isQaStage;

  const submitBtn = document.getElementById('btn-submit-signoff');
  const cleanupBtn = document.getElementById('btn-cleanup-worktree');
  const closedSection = document.getElementById('closed-task-section');
  const agentActions = document.getElementById('modal-agent-actions');
  const btnLaunchAgent = document.getElementById('btn-modal-launch-agent');
  const btnLaunchPlanner = document.getElementById('btn-modal-launch-planner');

  if (cleanupBtn) {
    cleanupBtn.classList.add('hidden');
    cleanupBtn.style.display = 'none';
  }

  const textareas = [
    'signoff-zmieniono',
    'signoff-zmierzono',
    'signoff-nie-uruchomiono',
    'signoff-co-by-to-obalilo',
  ];

  textareas.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.disabled = isClosed || isSignoffLocked;
  });

  // Ukrycie lub pokazanie pól formularza odbioru w zależności od stanu
  const signoffFormGroups = document.querySelectorAll('#signoff-form .form-group');
  signoffFormGroups.forEach(grp => {
    grp.style.display = isSignoffLocked ? 'none' : '';
  });

  if (submitBtn) {
    submitBtn.style.display = isReadyForReview ? 'inline-block' : 'none';
  }
  applySignoffIdentityGuard(isReadyForReview);

  if (closedSection) {
    if (isClosed) {
      closedSection.classList.remove('hidden');
    } else {
      closedSection.classList.add('hidden');
    }
  }

  // Obsługa przycisków launchera agenta / planera w modalu
  if (agentActions) {
    if (status === 'FENCED') {
      agentActions.classList.remove('hidden');
      if (btnLaunchAgent) {
        btnLaunchAgent.classList.remove('hidden');
        const modalConflictBlock = currentTask ? sequentialConflictBlockTitle(currentTask) : '';
        const modalLimitBlock = currentTask ? agentLimitBlockTitle(currentTask.repoName) : '';
        if (currentTask && currentTask.is_blocked) {
          btnLaunchAgent.disabled = true;
          const blockedByRepo = currentTask.blocked_by_repo || {};
          const blockedDesc = (currentTask.blocked_by || []).map(b => {
            const repo = blockedByRepo[b];
            return repo ? `${b} (${repo})` : b;
          }).join(', ');
          btnLaunchAgent.title = `Zadanie zablokowane przez: ${blockedDesc || (currentTask.blocked_by || []).join(', ')}`;
        } else if (modalConflictBlock) {
          btnLaunchAgent.disabled = true;
          btnLaunchAgent.title = modalConflictBlock;
        } else if (modalLimitBlock) {
          btnLaunchAgent.disabled = true;
          btnLaunchAgent.title = modalLimitBlock;
        } else {
          btnLaunchAgent.disabled = false;
          btnLaunchAgent.title = '';
        }
        if (currentTask && launchingTickets.has(launchKey(currentTask.repoName, currentTask.ticket))) {
          setLaunchButtonsBusy(currentTask.repoName, currentTask.ticket, true);
        }
      }
      if (btnLaunchPlanner) btnLaunchPlanner.classList.add('hidden');
    } else if (status === 'NEED_FENCE' || status === 'OPEN') {
      agentActions.classList.remove('hidden');
      if (btnLaunchAgent) btnLaunchAgent.classList.add('hidden');
      if (btnLaunchPlanner) btnLaunchPlanner.classList.remove('hidden');
    } else if (isInProgress) {
      // AGP-080: „Uruchom agenta ponownie” pojawia się dopiero po sprawdzeniu `/api/terminal/agents`.
      agentActions.classList.remove('hidden');
      if (btnLaunchAgent) btnLaunchAgent.classList.add('hidden');
      if (btnLaunchPlanner) btnLaunchPlanner.classList.add('hidden');
    } else if (isQaStage) {
      // AGP-052: pasek akcji niesie tylko przycisk weryfikacji QA (widoczność z refreshModalQaPanel).
      agentActions.classList.remove('hidden');
      if (btnLaunchAgent) btnLaunchAgent.classList.add('hidden');
      if (btnLaunchPlanner) btnLaunchPlanner.classList.add('hidden');
    } else {
      agentActions.classList.add('hidden');
    }
  }
  refreshRelaunchButton(currentTask);
  renderModalQaPipeline(currentTask, isQaStage);
  refreshModalQaPanel(currentTask);

  const feedback = document.getElementById('signoff-feedback');
  if (feedback && !isClosed) {
    if (isReadyForReview) {
      feedback.className = 'feedback-msg alert-warning';
      feedback.textContent = '🟡 Zadanie posiada commity w Git — jest gotowe do odbioru technicznego.';
    } else if (isInProgress) {
      feedback.className = 'feedback-msg alert-info';
      feedback.textContent = `🔵 Agent aktualnie realizuje zadanie w worktree na gałęzi feat/... Oczekiwanie na commit ze stopką Refs: ${currentTask?.ticket || ''}.`;
    } else if (status === 'FENCED') {
      if (currentTask && currentTask.is_blocked) {
        feedback.className = 'feedback-msg alert-warning';
        const blockedByRepo = currentTask.blocked_by_repo || {};
        const blockedDesc = (currentTask.blocked_by || []).map(b => {
          const repo = blockedByRepo[b];
          return repo ? `${b} (${repo})` : b;
        }).join(', ');
        feedback.textContent = `🔒 Zadanie jest zablokowane przez niezamknięte zadania: ${blockedDesc || (currentTask.blocked_by || []).join(', ')}. Wymagane wcześniejsze zamknięcie poprzedników.`;
      } else if (currentTask && taskPathConflicts(currentTask).length > 0) {
        feedback.className = 'feedback-msg alert-warning';
        feedback.textContent = `⚠️ ${sequentialConflictBlockTitle(currentTask) || PATH_CONFLICT_PILL_TITLES.worktree}`;
      } else {
        feedback.className = 'feedback-msg alert-info';
        feedback.textContent = `🛡️ Zadanie posiada zdefiniowany płot i rolę (${currentTask?.role || 'agent'}). Użyj przycisku, aby uruchomić realizację w terminalu.`;
      }
    } else if (isQaStage) {
      feedback.className = status === 'QA_FAILED' ? 'feedback-msg alert-warning' : 'feedback-msg alert-info';
      feedback.textContent = QaPipeline.modalStageNote(currentTask ? { ...currentTask, status } : { status });
    } else if (status === 'NEED_FENCE' || status === 'OPEN') {
      feedback.className = 'feedback-msg alert-info';
      feedback.textContent = `⏳ Zadanie wymaga zaplanowania płotu w docs/tasks/${currentTask?.ticket || ''}.md.`;
    } else {
      feedback.className = 'feedback-msg alert-warning';
      feedback.textContent = `${statusLabel(status)} — nieznany stan zadania; sprawdź wersję AgentPulse Core.`;
    }
  }
}

function closeTaskModal() {
  const modal = document.getElementById('task-modal');
  if (modal) modal.classList.add('hidden');
  const progressBox = document.getElementById('signoff-progress-box');
  if (progressBox) progressBox.classList.add('hidden');
  const sbWarning = document.getElementById('signoff-sb-warning');
  if (sbWarning) sbWarning.classList.add('hidden');
  currentTask = null;
}

function handleBackdropClick(event) {
  if (event.target.id === 'task-modal') {
    closeTaskModal();
  }
}

const SIGNOFF_FIELDS = [
  ['signoff-zmieniono', '1. Co zmieniono'],
  ['signoff-zmierzono', '2. Co zmierzono'],
  ['signoff-nie-uruchomiono', '3. Czego nie uruchomiono'],
  ['signoff-co-by-to-obalilo', '4. Co by to obaliło'],
];

const SIGNOFF_STEPS = [
  { id: 'pre_check', label: 'Sprawdzenie stanu i tożsamości Gita' },
  { id: 'worktree_commit', label: 'Zapis sekcji Odbiór, backlogu i commit w worktree' },
  { id: 'git_merge', label: 'Scalenie gałęzi z gałęzią główną (main)' },
  { id: 'herdr_cleanup', label: 'Zamknięcie karty i procesu agenta w Herdr' },
  { id: 'worktree_remove', label: 'Usunięcie dedykowanego worktree i gałęzi' },
  { id: 'second_brain_sync', label: 'Synchronizacja notatki i commit w Second Brain' },
];

function renderSignoffStepper(progressData) {
  const container = document.getElementById('signoff-stepper');
  if (!container) return;

  const totalTimeEl = document.getElementById('signoff-total-time');
  if (totalTimeEl) {
    const totalMs = (progressData && typeof progressData.total_duration_ms === 'number')
      ? progressData.total_duration_ms
      : 0;
    totalTimeEl.textContent = `${(totalMs / 1000).toFixed(1)}s`;
  }

  const stepsMap = {};
  if (progressData && Array.isArray(progressData.steps)) {
    progressData.steps.forEach(s => { stepsMap[s.id] = s; });
  }

  let html = '';
  SIGNOFF_STEPS.forEach(def => {
    const stepData = stepsMap[def.id] || { status: 'pending', duration_ms: 0 };
    let statusClass = 'stepper-pending';
    let icon = '○';
    let timeText = '';

    if (stepData.status === 'done') {
      statusClass = 'stepper-done';
      icon = '✔';
      timeText = `${(stepData.duration_ms / 1000).toFixed(1)}s`;
    } else if (stepData.status === 'running') {
      statusClass = 'stepper-running';
      icon = '<span class="stepper-icon stepper-spin">⏳</span>';
      timeText = `${(stepData.duration_ms / 1000).toFixed(1)}s`;
    } else if (stepData.status === 'failed') {
      statusClass = 'stepper-failed';
      icon = '❌';
      timeText = `${(stepData.duration_ms / 1000).toFixed(1)}s`;
    } else if (stepData.status === 'skipped') {
      statusClass = 'stepper-skipped';
      icon = '○';
      timeText = 'pominięto';
    }

    const errTitle = stepData.error ? ` title="${escapeHtml(stepData.error)}"` : '';
    html += `<li class="stepper-item ${statusClass}"${errTitle}>` +
      `<span class="stepper-icon">${icon}</span>` +
      `<span class="stepper-label">${escapeHtml(def.label)}</span>` +
      `<span class="stepper-time">${timeText}</span>` +
      `</li>`;
  });

  container.innerHTML = html;
}

async function submitSignoff(event) {
  event.preventDefault();
  if (!currentTask) return;

  const feedback = document.getElementById('signoff-feedback');
  const submitBtn = document.getElementById('btn-submit-signoff');
  const cleanupBtn = document.getElementById('btn-cleanup-worktree');

  const zmieniono = getVal('signoff-zmieniono').trim();
  const zmierzono = getVal('signoff-zmierzono').trim();
  const nie_uruchomiono = getVal('signoff-nie-uruchomiono').trim();
  const co_by_to_obaliło = getVal('signoff-co-by-to-obalilo').trim();

  // AGP-056 (D1): formularz ma `novalidate` — natywna walidacja `required` blokowała zdarzenie submit bez
  // komunikatu i bez POST; brak pól i brak tożsamości zawsze dają widoczną informację tutaj.
  const emptyFields = SIGNOFF_FIELDS.filter(([id]) => !getVal(id).trim());
  if (emptyFields.length > 0) {
    showFeedback('signoff-feedback', 'error', `Uzupełnij pola odbioru: ${emptyFields.map(([, label]) => label).join(', ')}. Wszystkie 4 pola są wymagane.`);
    const first = document.getElementById(emptyFields[0][0]);
    if (first && first.focus) first.focus();
    return;
  }
  const identityBlock = applySignoffIdentityGuard(currentTask.status === 'READY_FOR_REVIEW');
  if (identityBlock) {
    showFeedback('signoff-feedback', 'error', identityBlock);
    return;
  }

  const progressBox = document.getElementById('signoff-progress-box');
  const sbWarning = document.getElementById('signoff-sb-warning');
  if (sbWarning) sbWarning.classList.add('hidden');
  if (progressBox) progressBox.classList.remove('hidden');
  renderSignoffStepper(null);

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = 'Zapisywanie odbioru...';
  }

  let isPolling = true;
  const pollSignoffProgress = async () => {
    while (isPolling) {
      try {
        if (!currentTask) break;
        const pUrl = `/api/tasks/${encodeURIComponent(currentTask.repoName)}/${encodeURIComponent(currentTask.ticket)}/signoff-progress`;
        const pRes = await fetch(pUrl);
        if (pRes.ok) {
          const pData = await pRes.json();
          renderSignoffStepper(pData);
        }
      } catch (_) {}
      await new Promise(r => setTimeout(r, 400));
    }
  };
  pollSignoffProgress();

  let serverReason = '';
  let serverMessage = '';
  try {
    const url = `/api/tasks/${encodeURIComponent(currentTask.repoName)}/${encodeURIComponent(currentTask.ticket)}/signoff`;
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify({
        zmieniono,
        zmierzono,
        nie_uruchomiono,
        co_by_to_obaliło,
      }),
    });

    const data = await res.json();
    isPolling = false;
    serverReason = data.reason || '';
    serverMessage = data.message || '';

    try {
      const pUrl = `/api/tasks/${encodeURIComponent(currentTask.repoName)}/${encodeURIComponent(currentTask.ticket)}/signoff-progress`;
      const pRes = await fetch(pUrl);
      if (pRes.ok) {
        const pData = await pRes.json();
        renderSignoffStepper(pData);
      }
    } catch (_) {}

    const conflictBox = document.getElementById('signoff-conflict-box');
    const conflictMsg = document.getElementById('signoff-conflict-message');
    const conflictList = document.getElementById('signoff-conflict-list');
    if (conflictBox) conflictBox.classList.add('hidden');

    // AGP-036 / AGP-056: ramka konfliktu wyłącznie przy prawdziwym konflikcie rebase z niepustą listą plików.
    const conflictedFiles = Array.isArray(data.conflicted_files) ? data.conflicted_files : [];
    if (data.is_conflict === true && conflictedFiles.length > 0) {
      if (conflictBox) {
        if (conflictMsg) {
          conflictMsg.textContent = data.message || `Zadanie ${currentTask.ticket} ukończone, konflikt do zatwierdzenia przez człowieka.`;
        }
        if (conflictList) {
          conflictList.innerHTML = '';
          conflictedFiles.forEach(f => {
            const li = document.createElement('li');
            li.className = 'conflict-file-item';
            li.textContent = f;
            conflictList.appendChild(li);
          });
        }
        conflictBox.classList.remove('hidden');
      }
      if (feedback) {
        feedback.className = 'feedback-msg error';
        feedback.textContent = `⚠️ Konflikt Git podczas scalania: ${data.message || 'wymagana weryfikacja przez człowieka'}`;
      }
      if (submitBtn) {
        restoreSignoffButton(submitBtn, serverReason, serverMessage);
        submitBtn.textContent = '🔄 Ponów próbę po rozwiązaniu konfliktu';
      }
      return;
    }

    if (!res.ok || data.status !== 'ok') {
      // AGP-036: `signoff_error_response` — konkretna przyczyna zamiast „konfliktu Git”.
      throw new Error(describeSignoffError(data, res.status));
    }

    if (!data.commit_sha) {
      throw new Error('Brak potwierdzenia zatwierdzenia commita w Git (brak commit_sha).');
    }

    if (data.second_brain_committed === false && sbWarning) {
      sbWarning.classList.remove('hidden');
    }

    warnIfTerminalNotClosed(currentTask.ticket, data);
    if (data.worktree_cleanup_pending) {
      if (feedback) {
        feedback.className = 'feedback-msg alert-warning';
        feedback.textContent = `✅ Zadanie odebrane i scalone do main! ${data.cleanup_message || 'Zamknij okno terminala agenta i dokończ sprzątanie.'}`;
      }
      if (submitBtn) submitBtn.style.display = 'none';
      if (cleanupBtn) {
        cleanupBtn.classList.remove('hidden');
        cleanupBtn.style.display = 'inline-block';
      }
      fetchPulse();
      return;
    }

    // Sukces sign-off — wyświetlamy komunikat sukcesu i zamykamy modal po krótkim opóźnieniu (~1 s)
    showToast(`✓ ${data.message || 'Zadanie odebrane i zamknięte.'}`, 'success', TOAST_SUCCESS_MS);
    if (feedback) {
      feedback.className = 'feedback-msg success';
      feedback.textContent = `✅ ${data.message || 'Zadanie odebrane i zamknięte.'}`;
      feedback.classList.remove('hidden');
    }

    setTimeout(() => {
      closeTaskModal();
      fetchPulse();
    }, 1000);
  } catch (err) {
    isPolling = false;
    console.error('Błąd signoff:', err);
    if (feedback) {
      feedback.className = 'feedback-msg error';
      feedback.textContent = `Błąd zapisu odbioru: ${err.message}`;
    }
    if (submitBtn) {
      restoreSignoffButton(submitBtn, serverReason, serverMessage);
      submitBtn.textContent = '🔄 Spróbuj ponownie zatwierdzić odbiór';
    }
  } finally {
    isPolling = false;
    if (submitBtn && submitBtn.textContent === 'Zapisywanie odbioru...') {
      restoreSignoffButton(submitBtn, serverReason, serverMessage);
      submitBtn.textContent = '✅ Zapisz odbiór i zamknij zadanie';
    }
  }
}

// AGP-056: bieżąca tożsamość gita procesu z `GET /api/config` (`git_identity`, tylko do odczytu).
let gitIdentity = null;

const GIT_EMAIL_RE = /^[^@\s<>]+@[^@\s<>]+$/;

/** Klucze `git config` brakujące w działającej tożsamości (puste, gdy jeszcze nie odczytano). */
function missingGitIdentityKeys() {
  if (!gitIdentity) return [];
  const missing = [];
  if (!gitIdentity.git_user_name) missing.push('user.name');
  if (!gitIdentity.git_user_email) missing.push('user.email');
  return missing;
}

function describeIdentity(name, email) {
  return `user.name = ${name || '(brak)'}, user.email = ${email || '(brak)'}`;
}

/** Zakładka „Git / Tożsamość”: ostrzeżenie oraz osobno tożsamość działająca w gicie i zapisana w agentpulse.json. */
function renderGitIdentityWarning() {
  const missing = missingGitIdentityKeys();
  const box = document.getElementById('settings-git-identity-warning');
  if (box) {
    box.textContent = missing.length
      ? `⚠️ Brak tożsamości gita (${missing.join(', ')}) — odbiór zadania jest zablokowany. Wpisz nazwę i e-mail do commitów i zapisz.`
      : '';
    box.classList.toggle('hidden', missing.length === 0);
  }
  setText('git-identity-active', gitIdentity ? describeIdentity(gitIdentity.git_user_name, gitIdentity.git_user_email) : '—');
  setText('git-identity-stored', describeIdentity(globalConfig.git_user_name, globalConfig.git_user_email));
}

function populateGitIdentityForm() {
  setVal('global-git-user-name', globalConfig.git_user_name || '');
  setVal('global-git-user-email', globalConfig.git_user_email || '');
  const feedback = document.getElementById('git-identity-feedback');
  if (feedback) feedback.className = 'feedback-msg hidden';
  renderGitIdentityWarning();
}

/** Świeża tożsamość gita z `GET /api/config` (okno odbioru, zakładka Ustawień). */
async function refreshGitIdentity() {
  try {
    const res = await fetch('/api/config');
    if (!res.ok) return;
    const data = await res.json();
    if (data.status === 'ok') {
      if (data.config) globalConfig = { ...globalConfig, ...data.config };
      gitIdentity = data.git_identity || null;
    }
  } catch (e) {
    console.warn('Nie udało się odczytać tożsamości gita:', e);
  }
}

function showFeedback(elementId, kind, text) {
  const el = document.getElementById(elementId);
  if (!el) return;
  el.className = `feedback-msg ${kind}`;
  el.textContent = text;
}

/** AGP-056 (C): zapis zakładki „Git / Tożsamość” — serwer ustawia od razu git config --global. */
async function saveGitIdentitySettings(event) {
  event.preventDefault();
  const name = (getVal('global-git-user-name') || '').trim();
  const email = (getVal('global-git-user-email') || '').trim();
  if (email && !GIT_EMAIL_RE.test(email)) {
    showFeedback('git-identity-feedback', 'error', 'E-mail do commitów musi mieć postać jan.kowalski@example.com.');
    return;
  }
  const saveBtn = document.getElementById('btn-save-git-identity');
  if (saveBtn) saveBtn.disabled = true;
  try {
    const res = await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify({ git_user_name: name, git_user_email: email }),
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') throw new Error(data.message || `HTTP ${res.status}`);
    globalConfig = { ...globalConfig, ...data.config };
    gitIdentity = data.git_identity || gitIdentity;
    renderGitIdentityWarning();
    if (data.git_identity_applied === false) {
      showFeedback('git-identity-feedback', 'alert-warning', `⚠️ Zapisano w agentpulse.json, ale git config nie powiódł się: ${data.git_identity_warning || 'brak treści gita'}`);
    } else {
      showFeedback('git-identity-feedback', 'alert-success', `✅ Tożsamość zapisana i działa w gicie: ${describeIdentity(gitIdentity && gitIdentity.git_user_name, gitIdentity && gitIdentity.git_user_email)}`);
    }
  } catch (err) {
    showFeedback('git-identity-feedback', 'error', `Błąd zapisu tożsamości: ${err.message}`);
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

/** AGP-056 (E): po odpowiedzi serwera przycisk odbioru wraca do stanu z blokady tożsamości, nigdy „na ślepo” aktywny. */
function restoreSignoffButton(submitBtn, reason, message) {
  submitBtn.disabled = false;
  const blocked = applySignoffIdentityGuard(Boolean(currentTask) && currentTask.status === 'READY_FOR_REVIEW');
  if (!blocked && reason === 'git_identity_missing') {
    // Serwer jest wyrocznią (`git var` w repozytorium zadania) — blokada do ponownego otwarcia okna.
    submitBtn.disabled = true;
    submitBtn.title = message;
  }
}

/** AGP-056 (D2): okno odbioru przy braku tożsamości — ostrzeżenie z odnośnikiem i wyłączony „Zapisz odbiór”. */
function applySignoffIdentityGuard(isReadyForReview) {
  const missing = isReadyForReview ? missingGitIdentityKeys() : [];
  const box = document.getElementById('signoff-identity-warning');
  const submitBtn = document.getElementById('btn-submit-signoff');
  const reason = missing.length ? `Odbiór zablokowany: brak tożsamości gita (${missing.join(', ')}). ${GIT_IDENTITY_HINT}` : '';
  setText('signoff-identity-warning-text', reason ? `⚠️ ${reason}` : '');
  if (box) box.classList.toggle('hidden', !reason);
  if (submitBtn) {
    submitBtn.disabled = Boolean(reason);
    submitBtn.title = reason;
  }
  return reason;
}

async function loadGlobalConfig() {
  try {
    const res = await fetch('/api/config');
    if (res.ok) {
      const data = await res.json();
      if (data.status === 'ok' && data.config) {
        globalConfig = { ...globalConfig, ...data.config };
        gitIdentity = data.git_identity || null;
        if (globalConfig.default_ai_tool) {
          localStorage.setItem('agentpulse_ai_tool', globalConfig.default_ai_tool);
        }
      }
    }
  } catch (e) {
    console.warn('Nie udało się pobrać konfiguracji z serwera:', e);
  }
  await fetchAvailableModels(globalConfig.default_ai_tool, false);
}

function openSettingsModal(initialTab = 'daemon') {
  fetchAiSwitchStatus();
  const modal = document.getElementById('settings-modal');
  if (!modal) return;

  const savedTool = globalConfig.default_ai_tool || 'agy';
  setVal('global-tool-select', savedTool);
  setVal('global-mode-select', globalConfig.agent_mode || 'accept-edits');
  setVal('global-effort-select', globalConfig.effort || 'high');
  setChecked('global-interactive-checkbox', globalConfig.interactive !== false);
  setChecked('global-sandbox-checkbox', Boolean(globalConfig.sandbox));
  setChecked('global-skip-permissions-checkbox', Boolean(globalConfig.skip_permissions));
  setVal('global-scan-interval', globalConfig.scan_interval_seconds || 60);
  populateGitIdentityForm();

  // AGP-037: pola trybu/effort/piaskownicy wg możliwości zapisanego narzędzia; lista modeli tylko tego narzędzia.
  const modelSelect = document.getElementById('global-model-select');
  if (modelSelect) modelSelect.innerHTML = '';
  settingsDesired = { mode: globalConfig.agent_mode, effort: globalConfig.effort };
  if (toolCapabilities[savedTool]) {
    applyToolCapabilities('global', savedTool, settingsDesired.mode, settingsDesired.effort);
    settingsDesired = null;
  }
  populateModelDropdowns();
  if (!modelsByTool[savedTool]) fetchAvailableModels(savedTool, true);
  populateDaemonSettingsForm();
  switchSettingsTab(initialTab);

  const feedback = document.getElementById('settings-feedback');
  if (feedback) {
    feedback.className = 'feedback-msg hidden';
    feedback.textContent = '';
  }
  const daemonFeedback = document.getElementById('daemon-settings-feedback');
  if (daemonFeedback) {
    daemonFeedback.className = 'feedback-msg hidden';
    daemonFeedback.textContent = '';
  }

  modal.classList.remove('hidden');
}

const SETTINGS_TABS = ['daemon', 'general', 'git'];

function switchSettingsTab(tabName) {
  const active = SETTINGS_TABS.includes(tabName) ? tabName : 'general';
  SETTINGS_TABS.forEach(name => {
    const btn = document.getElementById(`tab-btn-${name}`);
    const pane = document.getElementById(`settings-tab-pane-${name}`);
    if (btn) btn.classList.toggle('active', name === active);
    if (pane) pane.classList.toggle('hidden', name !== active);
  });
  if (active === 'git') refreshGitIdentity().then(renderGitIdentityWarning);
}

function syncDaemonIntervalFromSlider(val) {
  const numInput = document.getElementById('daemon-poll-interval');
  if (numInput) numInput.value = val;
}

function syncDaemonIntervalFromNumber(val) {
  const slider = document.getElementById('daemon-poll-interval-slider');
  if (slider) slider.value = val;
}

function onDaemonModeChanged() {}
function onDaemonGlobalPauseChanged() {}

function populateDaemonSettingsForm() {
  const modeVal = daemonState.mode || 'manual';
  const manualRadio = document.getElementById('daemon-mode-manual');
  const autoRadio = document.getElementById('daemon-mode-auto');
  if (modeVal === 'auto') {
    if (autoRadio) autoRadio.checked = true;
  } else {
    if (manualRadio) manualRadio.checked = true;
  }

  setChecked('daemon-global-pause', Boolean(daemonState.global_pause));
  const interval = daemonState.poll_interval_sec || 5;
  setVal('daemon-poll-interval', interval);
  setVal('daemon-poll-interval-slider', Math.min(interval, 60));

  renderDaemonReposConfigList();
}

function renderDaemonReposConfigList() {
  const container = document.getElementById('daemon-repos-config-list');
  if (!container) return;

  const repos = loadedRepositories || [];
  const products = loadedProducts || [];
  if (repos.length === 0 && products.length === 0) {
    container.innerHTML = '<div class="empty-state">Brak zarejestrowanych repozytoriów</div>';
    return;
  }

  const configuredRepos = daemonState.repositories || {};
  const configuredProducts = daemonState.products || {};
  let html = '';

  const assignedRepoNames = new Set();

  products.forEach((prod) => {
    const prodId = prod.id;
    const prodCfg = configuredProducts[prodId] || {
      enabled: true,
      max_concurrent_agents: 2,
    };
    const prodEnabled = prodCfg.enabled !== false;
    const prodWip = prodCfg.max_concurrent_agents || 2;

    html += `
      <div class="daemon-product-group" data-product="${escapeHtml(prodId)}">
        <div class="daemon-product-header">
          <div class="daemon-product-title">
            <label class="checkbox-label" style="margin: 0;">
              <input type="checkbox" class="daemon-product-enabled" ${prodEnabled ? 'checked' : ''}>
              <span><strong>📦 Produkt: ${escapeHtml(prod.title || prodId)}</strong></span>
            </label>
          </div>
          <div class="daemon-product-controls">
            <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
              WIP produktu:
              <input type="number" class="daemon-product-wip" min="1" max="20" value="${prodWip}">
            </label>
          </div>
        </div>
    `;

    (prod.repos || []).forEach((r) => {
      const repoName = r.name;
      assignedRepoNames.add(repoName);
      const repoCfg = configuredRepos[repoName] || configuredRepos['default'] || {
        enabled: true,
        execution_mode: 'sequential',
      };
      const isEnabled = repoCfg.enabled !== false;
      const execMode = repoCfg.execution_mode || 'sequential';
      const repoLimit = (repoCfg.max_concurrent_agents !== undefined && repoCfg.max_concurrent_agents !== null)
        ? repoCfg.max_concurrent_agents
        : '';
      const domainTag = r.domain ? ` [${escapeHtml(r.domain)}]` : '';

      html += `
        <div class="daemon-repo-row daemon-repo-child" data-repo="${escapeHtml(repoName)}" data-product="${escapeHtml(prodId)}">
          <div class="daemon-repo-name">
            <label class="checkbox-label" style="margin: 0;">
              <input type="checkbox" class="daemon-repo-enabled" ${isEnabled ? 'checked' : ''}>
              <span>${escapeHtml(repoName)}${domainTag}</span>
            </label>
          </div>
          <div class="daemon-repo-controls">
            <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
              Tryb:
              <select class="daemon-repo-select daemon-repo-mode">
                <option value="sequential" ${execMode === 'sequential' ? 'selected' : ''}>sequential (sekwencyjny)</option>
                <option value="worktree" ${execMode === 'worktree' ? 'selected' : ''}>worktree (równoległy)</option>
              </select>
            </label>
            <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
              Limit:
              <input type="text" class="daemon-repo-limit" placeholder="—" value="${escapeHtml(String(repoLimit))}" title="Limit repozytorium (puste lub — oznacza tylko limit WIP produktu)">
            </label>
          </div>
        </div>
      `;
    });

    html += `</div>`;
  });

  const standaloneRepos = repos.filter(r => !assignedRepoNames.has(r.name));
  if (standaloneRepos.length > 0 && products.length > 0) {
    html += `<div style="font-size: 0.85rem; font-weight: 600; color: var(--text-muted); margin: 0.5rem 0 0.25rem 0;">Repozytoria samodzielne (spoza produktów):</div>`;
  }

  standaloneRepos.forEach((r) => {
    const repoName = r.name;
    const repoCfg = configuredRepos[repoName] || configuredRepos['default'] || {
      enabled: true,
      execution_mode: 'sequential',
      max_concurrent_agents: 1,
    };
    const isEnabled = repoCfg.enabled !== false;
    const execMode = repoCfg.execution_mode || 'sequential';
    const maxAgents = repoCfg.max_concurrent_agents || 1;

    html += `
      <div class="daemon-repo-row" data-repo="${escapeHtml(repoName)}">
        <div class="daemon-repo-name">
          <label class="checkbox-label" style="margin: 0;">
            <input type="checkbox" class="daemon-repo-enabled" ${isEnabled ? 'checked' : ''}>
            <span><strong>${escapeHtml(repoName)}</strong></span>
          </label>
        </div>
        <div class="daemon-repo-controls">
          <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
            Tryb:
            <select class="daemon-repo-select daemon-repo-mode">
              <option value="sequential" ${execMode === 'sequential' ? 'selected' : ''}>sequential (sekwencyjny)</option>
              <option value="worktree" ${execMode === 'worktree' ? 'selected' : ''}>worktree (równoległy)</option>
            </select>
          </label>
          <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
            Max agentów:
            <input type="number" class="daemon-repo-limit" min="1" max="10" value="${maxAgents}">
          </label>
        </div>
      </div>
    `;
  });

  container.innerHTML = html;
}

async function saveDaemonSettings(event) {
  event.preventDefault();
  const feedback = document.getElementById('daemon-settings-feedback');
  const saveBtn = document.getElementById('btn-save-daemon-settings');

  const modeAuto = document.getElementById('daemon-mode-auto')?.checked;
  const mode = modeAuto ? 'auto' : 'manual';
  const globalPause = isChecked('daemon-global-pause');
  const pollInterval = parseInt(getVal('daemon-poll-interval'), 10) || 5;

  const productGroups = document.querySelectorAll('.daemon-product-group');
  const productsConfig = {};
  productGroups.forEach((group) => {
    const prodId = group.getAttribute('data-product');
    if (!prodId) return;
    const enabled = group.querySelector('.daemon-product-enabled')?.checked ?? true;
    const wip = parseInt(group.querySelector('.daemon-product-wip')?.value, 10) || 2;
    productsConfig[prodId] = {
      enabled: enabled,
      max_concurrent_agents: wip,
    };
  });

  const repoRows = document.querySelectorAll('.daemon-repo-row');
  const reposConfig = {};
  repoRows.forEach((row) => {
    const repoName = row.getAttribute('data-repo');
    if (!repoName) return;
    const enabled = row.querySelector('.daemon-repo-enabled')?.checked ?? true;
    const execMode = row.querySelector('.daemon-repo-mode')?.value || 'sequential';
    const limitRaw = row.querySelector('.daemon-repo-limit')?.value?.trim();
    let limit = null;
    if (limitRaw && limitRaw !== '—' && limitRaw !== '-') {
      const parsed = parseInt(limitRaw, 10);
      if (!isNaN(parsed) && parsed >= 1) limit = parsed;
    }
    const isChild = row.classList.contains('daemon-repo-child');
    if (!isChild && limit === null) limit = 1;

    reposConfig[repoName] = {
      enabled: enabled,
      execution_mode: execMode,
      max_concurrent_agents: limit,
    };
  });

  const payload = {
    mode: mode,
    global_pause: globalPause,
    poll_interval_sec: pollInterval,
    products: productsConfig,
    repositories: reposConfig,
  };

  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = 'Zapisywanie...';
  }

  try {
    const res = await fetch('/api/daemon/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify(payload),
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    if (feedback) {
      feedback.className = 'feedback-msg alert-success';
      feedback.textContent = '✅ Konfiguracja demona została pomyślnie zaktualizowana!';
      feedback.classList.remove('hidden');
    }

    await fetchDaemonStatus();

    setTimeout(() => {
      closeSettingsModal();
    }, 1200);
  } catch (err) {
    console.error('Błąd zapisu konfiguracji demona:', err);
    if (feedback) {
      feedback.className = 'feedback-msg error';
      feedback.textContent = `Błąd zapisu: ${err.message}`;
      feedback.classList.remove('hidden');
    }
  } finally {
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = '💾 Zapisz konfigurację demona';
    }
  }
}

function closeSettingsModal() {
  const modal = document.getElementById('settings-modal');
  if (modal) modal.classList.add('hidden');
}

function handleSettingsBackdropClick(event) {
  if (event.target.id === 'settings-modal') {
    closeSettingsModal();
  }
}

async function onGlobalToolChanged() {
  const tool = getVal('global-tool-select') || 'agy';
  // AGP-037: natychmiastowe wyczyszczenie i blokada listy — bez modeli poprzedniego narzędzia.
  settingsDesired = { mode: getVal('global-mode-select'), effort: getVal('global-effort-select') };
  delete modelsByTool[tool];
  setModelSelectLoading(document.getElementById('global-model-select'), tool);
  syncSettingsSaveLock();
  if (toolCapabilities[tool]) {
    applyToolCapabilities('global', tool, settingsDesired.mode, settingsDesired.effort);
  }
  await fetchAvailableModels(tool, true);
}

function settingsTool() {
  return getVal('global-tool-select') || globalConfig.default_ai_tool || 'agy';
}

function plannerTool() {
  return globalConfig.default_ai_tool || 'agy';
}

async function fetchAvailableModels(tool, updateStatus = true) {
  const selectedTool = tool || settingsTool();
  const seq = ++modelsRequestSeq;
  latestModelsSeqByTool[selectedTool] = seq;
  const statusEl = document.getElementById('models-fetch-status');
  const btnFetch = document.getElementById('btn-fetch-models');

  if (btnFetch) btnFetch.disabled = true;
  if (selectedTool === settingsTool()) {
    setModelSelectLoading(document.getElementById('global-model-select'), selectedTool);
    syncSettingsSaveLock();
  }
  if (statusEl && updateStatus) {
    statusEl.textContent = `Wczytywanie modeli dla ${selectedTool}…`;
    statusEl.style.color = 'var(--text-muted)';
  }

  try {
    const res = await fetch(`/api/models/available?tool=${encodeURIComponent(selectedTool)}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    // Odpowiedź starszego żądania dla tego narzędzia jest ignorowana (licznik żądań).
    if (latestModelsSeqByTool[selectedTool] !== seq) return;
    if (data.status === 'ok' && Array.isArray(data.models)) {
      const respTool = data.cli_tool || selectedTool;
      modelsByTool[respTool] = data.models;
      if (data.capabilities) toolCapabilities[respTool] = data.capabilities;
      availableModelsList = modelsByTool[plannerTool()] || [];
      if (respTool === settingsTool()) {
        const desired = settingsDesired || {};
        applyToolCapabilities('global', respTool, desired.mode, desired.effort);
        settingsDesired = null;
      }
      if (respTool === plannerTool()) applyToolCapabilities('planner', respTool);
      populateModelDropdowns();
      if (statusEl && updateStatus && seq === modelsRequestSeq) {
        statusEl.textContent = describeModelsSource(data.source, data.models.length, respTool);
        statusEl.style.color = String(data.source || '').startsWith('static') ? 'var(--text-muted)' : 'var(--accent-green)';
      }
    }
  } catch (err) {
    console.error('Błąd pobierania modeli:', err);
    if (latestModelsSeqByTool[selectedTool] !== seq) return;
    if (!modelsByTool[selectedTool]) modelsByTool[selectedTool] = FALLBACK_MODELS[selectedTool] || [];
    populateModelDropdowns();
    if (statusEl && updateStatus) {
      statusEl.textContent = `Błąd pobierania modeli dla ${selectedTool}: ${err.message} — lista awaryjna`;
      statusEl.style.color = 'var(--accent-red)';
    }
  } finally {
    if (btnFetch && seq === modelsRequestSeq) btnFetch.disabled = false;
    syncSettingsSaveLock();
  }
}

// AGP-031: uczciwy opis pochodzenia listy modeli (pole `source` z /api/models/available).
function describeModelsSource(source, count, tool) {
  const base = String(source || 'static').split('+')[0];
  const withConfig = String(source || '').includes('+config') ? ' + extra_models z konfiguracji' : '';
  if (base === 'api') return `✓ Pobrano ${count} modeli z Anthropic API${withConfig}`;
  if (base === 'cli') return `✓ Pobrano ${count} modeli z \`${tool} models\`${withConfig}`;
  if (tool === 'claude') return `Lista wbudowana (aliasy + rodzina 5.x)${withConfig} — ${count} modeli`;
  return `Lista wbudowana dla ${tool}${withConfig} — ${count} modeli`;
}

function setModelSelectLoading(selectEl, tool) {
  if (!selectEl) return;
  selectEl.innerHTML = '';
  const opt = document.createElement('option');
  opt.value = '';
  opt.textContent = `Wczytywanie modeli dla ${tool}…`;
  selectEl.appendChild(opt);
  selectEl.disabled = true;
}

// AGP-037: lista wyłącznie modeli danego narzędzia; zapisany model tylko, gdy należy do tego narzędzia.
function fillModelSelect(selectEl, tool, preferred) {
  if (!selectEl) return;
  const models = modelsByTool[tool];
  if (!models) {
    setModelSelectLoading(selectEl, tool);
    return;
  }
  const appendOption = (id, label) => {
    const opt = document.createElement('option');
    opt.value = id;
    opt.textContent = label;
    selectEl.appendChild(opt);
  };
  selectEl.innerHTML = '';
  models.forEach(m => appendOption(m.id, m.name ? `${m.name} (${m.id})` : m.id));
  const savedVal = tool === (globalConfig.default_ai_tool || 'agy') ? globalConfig.default_model : '';
  const wanted = [preferred, savedVal].find(v => v && models.some(m => m.id === v));
  if (wanted) {
    selectEl.value = wanted;
  } else if (savedVal) {
    // Zapisany model TEGO narzędzia spoza listy: jawnie zamiast cichej podmiany (AGP-031).
    appendOption(savedVal, `${savedVal} (zapisany, niezweryfikowany)`);
    selectEl.value = savedVal;
  } else if (models.length > 0) {
    selectEl.value = models[0].id;
  }
  selectEl.disabled = false;
}

function populateModelDropdowns() {
  const globalSelect = document.getElementById('global-model-select');
  const plannerSelect = document.getElementById('planner-model-select');
  fillModelSelect(globalSelect, settingsTool(), globalSelect && !globalSelect.disabled ? globalSelect.value : '');
  fillModelSelect(plannerSelect, plannerTool(), plannerSelect && !plannerSelect.disabled ? plannerSelect.value : '');
  updateEffortState('global');
  updateEffortState('planner');
  syncSettingsSaveLock();
}

function syncSettingsSaveLock() {
  const saveBtn = document.getElementById('btn-save-settings');
  const modelSelect = document.getElementById('global-model-select');
  if (!saveBtn || saveBtn.textContent === 'Zapisywanie...') return;
  const loading = Boolean(modelSelect && modelSelect.disabled);
  saveBtn.disabled = loading;
  saveBtn.title = loading ? `Poczekaj na wczytanie modeli dla ${settingsTool()}` : '';
}

function rebuildOptions(selectEl, items, value) {
  if (!selectEl) return;
  selectEl.innerHTML = '';
  items.forEach(([val, label]) => {
    const opt = document.createElement('option');
    opt.value = val;
    opt.textContent = label;
    selectEl.appendChild(opt);
  });
  selectEl.value = value;
}

// AGP-037: tryby, effort, piaskownica i etykieta trybu interaktywnego z `capabilities` narzędzia.
function applyToolCapabilities(prefix, tool, desiredMode, desiredEffort) {
  const caps = toolCapabilities[tool];
  if (!caps) return;
  const modeSel = document.getElementById(`${prefix}-mode-select`);
  const effortSel = document.getElementById(`${prefix}-effort-select`);
  const wantedMode = desiredMode !== undefined ? desiredMode : (modeSel ? modeSel.value : globalConfig.agent_mode);
  const wantedEffort = desiredEffort !== undefined ? desiredEffort : (effortSel ? effortSel.value : globalConfig.effort);
  const mode = caps.modes.find(m => m.value === wantedMode || m.flag === wantedMode);
  rebuildOptions(modeSel, caps.modes.map(m => [m.value, m.label]), mode ? mode.value : caps.default_mode);
  const effort = caps.effort_levels.includes(wantedEffort) ? wantedEffort : caps.default_effort;
  rebuildOptions(effortSel, caps.effort_levels.map(l => [l, EFFORT_LABELS[l] || l]), effort);

  if (prefix === 'global') {
    const flagEl = document.getElementById('global-mode-flag');
    if (flagEl) flagEl.textContent = caps.mode_flag;
    const interactiveEl = document.getElementById('global-interactive-label');
    if (interactiveEl) interactiveEl.textContent = caps.interactive_label;
    const sandbox = document.getElementById('global-sandbox-checkbox');
    const label = sandbox ? sandbox.closest('label') : null;
    if (sandbox) sandbox.disabled = !caps.sandbox;
    if (label) {
      label.classList.toggle('is-unsupported', !caps.sandbox);
      label.setAttribute('data-tooltip', caps.sandbox
        ? 'Izolacja piaskownicy (--sandbox): uruchamia agenta w restrykcyjnej piaskownicy z ograniczeniami uprawnień terminala.'
        : `${tool} nie ma flagi --sandbox (specyfikacja ${tool} --help) — opcja nie jest przekazywana do tego narzędzia.`);
    }
  }
  updateEffortState(prefix);
}

function effortLevelInModel(caps, model) {
  if (!caps || !caps.effort_in_model || !model) return null;
  const levels = [...caps.effort_levels].sort((a, b) => b.length - a.length);
  const match = String(model).toLowerCase().match(new RegExp(`-(${levels.join('|')})$`));
  return match ? match[1] : null;
}

// AGP-037: agy z modelem `-low|-medium|-high…` — poziom z modelu, pole effort nieaktywne (bez --effort).
function updateEffortState(prefix) {
  const tool = prefix === 'global' ? settingsTool() : plannerTool();
  const effortSel = document.getElementById(`${prefix}-effort-select`);
  const hint = document.getElementById(`${prefix}-effort-hint`);
  const level = effortLevelInModel(toolCapabilities[tool], getVal(`${prefix}-model-select`));
  if (effortSel) effortSel.disabled = Boolean(level);
  if (hint) {
    hint.textContent = level ? `Poziom zawarty w modelu: ${level} (flaga --effort nie jest przekazywana)` : '';
    hint.classList.toggle('hidden', !level);
  }
}

async function saveGlobalSettings(event) {
  event.preventDefault();
  const feedback = document.getElementById('settings-feedback');
  const saveBtn = document.getElementById('btn-save-settings');

  const payload = {
    default_ai_tool: getVal('global-tool-select') || 'agy',
    default_model: getVal('global-model-select') || 'gemini-3.8-flash-high',
    agent_mode: getVal('global-mode-select') || 'accept-edits',
    effort: getVal('global-effort-select') || 'high',
    interactive: isChecked('global-interactive-checkbox'),
    sandbox: isChecked('global-sandbox-checkbox'),
    skip_permissions: isChecked('global-skip-permissions-checkbox'),
    scan_interval_seconds: parseInt(getVal('global-scan-interval'), 10) || 60,
  };

  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = 'Zapisywanie...';
  }

  try {
    const res = await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify(payload),
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    globalConfig = { ...globalConfig, ...data.config };
    localStorage.setItem('agentpulse_ai_tool', globalConfig.default_ai_tool);
    availableModelsList = modelsByTool[plannerTool()] || [];
    populateModelDropdowns();
    if (data.ai_switch) renderAiSwitch(data.ai_switch);
    const switchState = data.ai_switch ? data.ai_switch.state : 'idle';

    if (feedback) {
      feedback.className = `feedback-msg ${switchState === 'failed' ? 'error' : 'alert-success'}`;
      feedback.textContent = switchState === 'idle'
        ? '✅ Konfiguracja została pomyślnie zapisana!'
        : `✅ Konfiguracja zapisana. ${data.ai_switch.message || ''}`;
      feedback.classList.remove('hidden');
      if (switchState === 'idle') {
        setTimeout(() => {
          closeSettingsModal();
        }, 1200);
      }
    }
  } catch (err) {
    console.error('Błąd zapisu konfiguracji:', err);
    if (feedback) {
      feedback.className = 'feedback-msg error';
      feedback.textContent = `Błąd zapisu: ${err.message}`;
      feedback.classList.remove('hidden');
    }
  } finally {
    if (saveBtn) {
      saveBtn.textContent = '💾 Zapisz konfigurację';
      saveBtn.disabled = false;
      syncSettingsSaveLock();
    }
  }
}

function syncPlannerSubrepoVisibility(projectName) {
  const subrepoGroup = document.getElementById('planner-subrepo-group');
  const subrepoSelect = document.getElementById('planner-subrepo-select');
  if (!subrepoGroup || !subrepoSelect) return;

  const products = loadedProducts || [];
  const prod = products.find(p => p.id === projectName || p.title === projectName);

  if (prod && Array.isArray(prod.repos) && prod.repos.length > 1) {
    subrepoGroup.classList.remove('hidden');
    let optsHtml = '<option value="wszystkie">Cały projekt</option>';
    prod.repos.forEach(r => {
      const tag = r.domain ? ` [${escapeHtml(r.domain)}]` : '';
      optsHtml += `<option value="${escapeHtml(r.name)}">${escapeHtml(r.name)}${tag}</option>`;
    });
    subrepoSelect.innerHTML = optsHtml;
  } else {
    subrepoGroup.classList.add('hidden');
    subrepoSelect.innerHTML = '<option value="wszystkie">Cały projekt</option>';
  }
}

function onPlannerProjectChanged() {
  const select = document.getElementById('planner-repo-select');
  const projName = select ? select.value.trim() : 'AgentPulse';
  syncPlannerSubrepoVisibility(projName);
  loadIdeasForSelectedRepo();
}

function onPlannerSubrepoChanged() {
  loadIdeasForSelectedRepo();
}

function openPlannerModal(defaultRepoName) {
  const select = document.getElementById('planner-repo-select');
  if (select) {
    select.innerHTML = '';
    const products = loadedProducts || [];
    const repos = loadedRepositories || [];
    const prodRepoNames = new Set();
    products.forEach(p => (p.repos || []).forEach(r => prodRepoNames.add(r.name)));
    const standaloneRepos = repos.filter(r => !prodRepoNames.has(r.name));

    if (products.length === 0 && standaloneRepos.length === 0) {
      const opt = document.createElement('option');
      opt.value = 'AgentPulse';
      opt.textContent = 'AgentPulse';
      select.appendChild(opt);
    } else {
      products.forEach(p => {
        const opt = document.createElement('option');
        opt.value = p.id;
        opt.textContent = p.title ? `${p.title} (${p.id})` : p.id;
        select.appendChild(opt);
      });
      standaloneRepos.forEach(r => {
        const opt = document.createElement('option');
        opt.value = r.name;
        opt.textContent = r.name;
        select.appendChild(opt);
      });
    }

    if (defaultRepoName) {
      const matchedProd = products.find(p => p.id === defaultRepoName || (p.repos || []).some(r => r.name === defaultRepoName));
      if (matchedProd) {
        select.value = matchedProd.id;
      } else {
        select.value = defaultRepoName;
      }
    }
  }

  const selectedProj = select ? select.value.trim() : 'AgentPulse';
  syncPlannerSubrepoVisibility(selectedProj);
  if (defaultRepoName) {
    const subrepoSelect = document.getElementById('planner-subrepo-select');
    if (subrepoSelect && Array.from(subrepoSelect.options).some(o => o.value === defaultRepoName)) {
      subrepoSelect.value = defaultRepoName;
    }
  }

  // Wypełnienie opcji planera wartościami zapisanego narzędzia (AGP-037: tylko jego modele i tryby)
  const plannerModelSelect = document.getElementById('planner-model-select');
  if (plannerModelSelect) plannerModelSelect.innerHTML = '';
  applyToolCapabilities('planner', plannerTool(), globalConfig.agent_mode, globalConfig.effort);
  populateModelDropdowns();
  if (!modelsByTool[plannerTool()]) fetchAvailableModels(plannerTool(), false);

  // Resetujemy formularz do trybu zwiniętego i wczytujemy listę szkiców
  cancelIdeaForm();
  currentIdeaFilter = 'ACTIVE';
  const ideasBar = document.getElementById('ideas-filter-bar');
  if (ideasBar) {
    ideasBar.querySelectorAll('.filter-pill-sm').forEach(btn => {
      if (btn.getAttribute('data-idea-filter') === 'ACTIVE') {
        btn.classList.add('active');
      } else {
        btn.classList.remove('active');
      }
    });
  }
  loadIdeasForSelectedRepo();

  const feedback = document.getElementById('planner-feedback');
  if (feedback) {
    feedback.classList.add('hidden');
    feedback.textContent = '';
  }

  const modal = document.getElementById('planner-modal');
  if (modal) modal.classList.remove('hidden');
}

function openIdeasModal(defaultRepoName) {
  return openPlannerModal(defaultRepoName);
}

function setIdeaDescMode(mode) {
  const descEl = document.getElementById('planner-feature-desc');
  const previewEl = document.getElementById('idea-desc-preview');
  const btnEdit = document.getElementById('btn-idea-desc-edit');
  const btnPreview = document.getElementById('btn-idea-desc-preview');
  const repoSelect = document.getElementById('planner-repo-select');
  const repoName = repoSelect ? repoSelect.value.trim() : 'AgentPulse';

  if (mode === 'preview') {
    if (btnPreview) btnPreview.classList.add('active');
    if (btnEdit) btnEdit.classList.remove('active');
    if (descEl) descEl.classList.add('hidden');
    if (previewEl) {
      previewEl.classList.remove('hidden');
      const text = descEl ? descEl.value : '';
      if (window.renderMarkdownToElement) {
        window.renderMarkdownToElement(previewEl, text, {
          repoId: repoName,
          baseDir: `work/${repoName}/inbox`,
        });
      }
    }
  } else {
    if (btnEdit) btnEdit.classList.add('active');
    if (btnPreview) btnPreview.classList.remove('active');
    if (previewEl) previewEl.classList.add('hidden');
    if (descEl) descEl.classList.remove('hidden');
  }
}

function toggleNewIdeaForm(show) {
  const formContainer = document.getElementById('idea-form-container');
  const listSection = document.getElementById('ideas-list-section');
  const toggleBtn = document.getElementById('btn-toggle-new-idea');
  if (!formContainer) return;

  const shouldShow = (typeof show === 'boolean') ? show : formContainer.classList.contains('hidden');

  if (shouldShow) {
    closeIdeaDetailView();
    formContainer.classList.remove('hidden');
    if (listSection) listSection.classList.add('hidden');
    if (toggleBtn) toggleBtn.textContent = '📋 Pokaż listę szkiców';
    const titleInput = document.getElementById('idea-title-input');
    if (titleInput && !titleInput.value) titleInput.focus();
  } else {
    formContainer.classList.add('hidden');
    if (listSection) listSection.classList.remove('hidden');
    if (toggleBtn) toggleBtn.textContent = '+ Nowy pomysł';
  }
}

function cancelIdeaForm() {
  clearPlannerDraft();
  const editId = document.getElementById('idea-edit-id');
  if (editId) editId.value = '';
  const formTitle = document.getElementById('idea-form-title');
  if (formTitle) formTitle.textContent = 'Dodaj nowy pomysł';
  const submitBtn = document.getElementById('btn-submit-planner');
  if (submitBtn) submitBtn.textContent = '💾 Zapisz w Second Brain';
  toggleNewIdeaForm(false);
}

function clearPlannerDraft() {
  const title = document.getElementById('idea-title-input');
  if (title) title.value = '';
  const desc = document.getElementById('planner-feature-desc');
  if (desc) desc.value = '';
  const statusSelect = document.getElementById('idea-status-select');
  if (statusSelect) statusSelect.value = 'NOWY_DO_ANALIZY';
  const ticketsInput = document.getElementById('idea-tickets-input');
  if (ticketsInput) ticketsInput.value = '';
  const editId = document.getElementById('idea-edit-id');
  if (editId) editId.value = '';
  setIdeaDescMode('edit');
  try {
    localStorage.removeItem('agentpulse_planner_draft');
  } catch (e) {}
}

function closePlannerModal() {
  const modal = document.getElementById('planner-modal');
  if (modal) modal.classList.add('hidden');
  closeIdeaDetailView();
}

function closeIdeasModal() {
  closePlannerModal();
}

function handlePlannerBackdropClick(event) {
  if (event && event.target && event.target.id === 'planner-modal') {
    closePlannerModal();
  }
}

function handleIdeasBackdropClick(event) {
  handlePlannerBackdropClick(event);
}

async function launchPlannerFromHeader() {
  const defaultRepo = (loadedTasks && loadedTasks.length > 0 && loadedTasks[0].repoName)
    ? loadedTasks[0].repoName
    : (loadedRepositories && loadedRepositories.length > 0 ? loadedRepositories[0].name : 'AgentPulse');
  openPlannerModal(defaultRepo);
}

function formatIdeaCount(count) {
  if (count === 1) return 'pomysł';
  if (count >= 2 && count <= 4) return 'pomysły';
  return 'pomysłów';
}

function matchesIdeaFilter(idea, filter) {
  let cat = idea.status_category;
  if (!cat) {
    const status = (idea.status || '').toUpperCase();
    if (status.includes('ZREALIZOWAN') || status.includes('ZAMKNI') || status.includes('DONE')) {
      cat = 'DONE';
    } else if (status.includes('ZAPLANOWAN') || (idea.linked_tickets && idea.linked_tickets.length > 0)) {
      cat = 'PLANNED';
    } else {
      cat = 'NEW';
    }
  }
  cat = cat.toUpperCase();

  if (filter === 'ACTIVE') {
    return cat !== 'DONE';
  }
  if (filter === 'NEW') {
    return cat === 'NEW';
  }
  if (filter === 'PLANNED') {
    return cat === 'PLANNED';
  }
  if (filter === 'DONE') {
    return cat === 'DONE';
  }
  return true;
}

function setIdeaStatusFilter(filterKey) {
  currentIdeaFilter = filterKey;
  const bar = document.getElementById('ideas-filter-bar');
  if (bar) {
    bar.querySelectorAll('.filter-pill-sm').forEach(btn => {
      if (btn.getAttribute('data-idea-filter') === filterKey) {
        btn.classList.add('active');
      } else {
        btn.classList.remove('active');
      }
    });
  }
  renderIdeasList(cachedIdeasForCurrentRepo || []);
}

let currentViewedIdea = null;

function openIdeaDetailView(ideaOrId) {
  let idea = typeof ideaOrId === 'string'
    ? (cachedIdeasForCurrentRepo || []).find(i => i.id === ideaOrId)
    : ideaOrId;

  if (!idea) return;
  currentViewedIdea = idea;

  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : 'AgentPulse';

  const viewContainer = document.getElementById('idea-view-container');
  const listContainer = document.getElementById('ideas-list-container');
  const filterBar = document.getElementById('ideas-filter-bar');

  if (listContainer) listContainer.classList.add('hidden');
  if (filterBar) filterBar.classList.add('hidden');
  if (viewContainer) viewContainer.classList.remove('hidden');

  setText('idea-view-title', idea.title || 'Pomysł');

  const badgeEl = document.getElementById('idea-view-status-badge');
  if (badgeEl) {
    const rawStatus = idea.status || 'NOWY_DO_ANALIZY';
    badgeEl.textContent = rawStatus;
    const cat = (idea.status_category || 'NEW').toUpperCase();
    let badgeClass = 'pill pill-yellow';
    if (cat === 'DONE') badgeClass = 'pill pill-green';
    else if (cat === 'PLANNED') badgeClass = 'pill pill-purple';
    badgeEl.className = badgeClass;
  }

  const ticketsContainer = document.getElementById('idea-view-tickets-container');
  if (ticketsContainer) {
    if (idea.linked_tickets && idea.linked_tickets.length > 0) {
      ticketsContainer.innerHTML = idea.linked_tickets.map(t =>
        `<button type="button" class="ticket-badge-btn" onclick="openTaskPreviewModal('${escapeHtml(repoName)}', '${escapeHtml(t)}')" title="Podgląd zadania ${escapeHtml(t)}">${escapeHtml(t)}</button>`
      ).join(' ');
      ticketsContainer.classList.remove('hidden');
    } else {
      ticketsContainer.innerHTML = '';
      ticketsContainer.classList.add('hidden');
    }
  }

  const toggleBtn = document.getElementById('btn-idea-view-status-toggle');
  if (toggleBtn) {
    if (idea.status_category === 'DONE') {
      toggleBtn.textContent = '↩️ Przywróć';
      toggleBtn.className = 'btn btn-sm btn-action-restore';
    } else {
      toggleBtn.textContent = '✓ Zrealizuj';
      toggleBtn.className = 'btn btn-sm btn-action-done';
    }
  }

  const rawEl = document.getElementById('idea-view-raw');
  const renderedEl = document.getElementById('idea-view-rendered');
  if (rawEl) rawEl.textContent = idea.content || '';
  if (renderedEl && window.renderMarkdownToElement) {
    window.renderMarkdownToElement(renderedEl, idea.content || '', {
      repoId: repoName,
      baseDir: `work/${repoName}/inbox`,
    });
  }

  setIdeaViewMode('rendered');
}

function closeIdeaDetailView() {
  const viewContainer = document.getElementById('idea-view-container');
  const listContainer = document.getElementById('ideas-list-container');
  const filterBar = document.getElementById('ideas-filter-bar');

  if (viewContainer) viewContainer.classList.add('hidden');
  if (listContainer) listContainer.classList.remove('hidden');
  if (filterBar) filterBar.classList.remove('hidden');
  currentViewedIdea = null;
}

function setIdeaViewMode(mode) {
  const renderedEl = document.getElementById('idea-view-rendered');
  const rawEl = document.getElementById('idea-view-raw');
  const btnRendered = document.getElementById('btn-idea-view-rendered');
  const btnRaw = document.getElementById('btn-idea-view-raw');

  if (mode === 'raw') {
    if (btnRaw) btnRaw.classList.add('active');
    if (btnRendered) btnRendered.classList.remove('active');
    if (renderedEl) renderedEl.classList.add('hidden');
    if (rawEl) rawEl.classList.remove('hidden');
  } else {
    if (btnRendered) btnRendered.classList.add('active');
    if (btnRaw) btnRaw.classList.remove('active');
    if (rawEl) rawEl.classList.add('hidden');
    if (renderedEl) renderedEl.classList.remove('hidden');
  }
}

function toggleCurrentIdeaStatus() {
  if (!currentViewedIdea) return;
  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : 'AgentPulse';
  const newStatus = (currentViewedIdea.status_category === 'DONE') ? 'NOWY_DO_ANALIZY' : 'ZREALIZOWANY';
  changeIdeaStatus(repoName, currentViewedIdea.id, newStatus);
}

function editCurrentIdea() {
  if (!currentViewedIdea) return;
  const id = currentViewedIdea.id;
  closeIdeaDetailView();
  editIdea(id);
}

async function changeIdeaStatus(repoName, ideaId, newStatus, tickets = null) {
  try {
    const payload = { status: newStatus };
    if (tickets) payload.tickets = tickets;

    const res = await fetch(`/api/ideas/${encodeURIComponent(repoName)}/${encodeURIComponent(ideaId)}/status`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify(payload),
    });

    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    showToast(`Zaktualizowano status pomysłu: ${newStatus}`, 'success', 3000);
    await loadIdeasForSelectedRepo();

    if (currentViewedIdea && currentViewedIdea.id === ideaId) {
      if (data.idea) {
        openIdeaDetailView(data.idea);
      } else {
        closeIdeaDetailView();
      }
    }
  } catch (err) {
    console.error('Błąd zmiany statusu pomysłu:', err);
    showToast(`Błąd zmiany statusu: ${err.message}`, 'error', 5000);
  }
}

function renderIdeasList(ideas) {
  const countBadge = document.getElementById('ideas-count-badge');
  const container = document.getElementById('ideas-list-container');
  if (!container) return;

  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : 'AgentPulse';

  const countActive = (ideas || []).filter(i => matchesIdeaFilter(i, 'ACTIVE')).length;
  const countNew = (ideas || []).filter(i => matchesIdeaFilter(i, 'NEW')).length;
  const countPlanned = (ideas || []).filter(i => matchesIdeaFilter(i, 'PLANNED')).length;
  const countDone = (ideas || []).filter(i => matchesIdeaFilter(i, 'DONE')).length;
  const countAll = (ideas || []).length;

  const btnActive = document.getElementById('filter-idea-active');
  const btnNew = document.getElementById('filter-idea-new');
  const btnPlanned = document.getElementById('filter-idea-planned');
  const btnDone = document.getElementById('filter-idea-done');
  const btnAll = document.getElementById('filter-idea-all');

  if (btnActive) btnActive.textContent = `🔥 Aktywne (${countActive})`;
  if (btnNew) btnNew.textContent = `🆕 Nowe (${countNew})`;
  if (btnPlanned) btnPlanned.textContent = `📋 Zaplanowane (${countPlanned})`;
  if (btnDone) btnDone.textContent = `✓ Zrealizowane (${countDone})`;
  if (btnAll) btnAll.textContent = `Wszystkie (${countAll})`;

  if (!ideas || ideas.length === 0) {
    if (countBadge) countBadge.textContent = '0 pomysłów';
    container.innerHTML = `<div class="empty-state">Brak zapisanych pomysłów w skrzynce <code>work/${escapeHtml(repoName)}/inbox</code>.<br>Kliknij <strong>+ Nowy pomysł</strong> powyżej, aby dodać pierwszy szkic.</div>`;
    return;
  }

  const visibleIdeas = ideas.filter(idea => matchesIdeaFilter(idea, currentIdeaFilter));

  if (countBadge) {
    if (currentIdeaFilter === 'ACTIVE' && countActive !== countAll) {
      countBadge.textContent = `${countActive} z ${countAll} pomysłów`;
    } else {
      countBadge.textContent = `${visibleIdeas.length} ${formatIdeaCount(visibleIdeas.length)}`;
    }
  }

  if (visibleIdeas.length === 0) {
    let emptyText = 'Brak aktywnych pomysłów w tym projekcie.';
    if (currentIdeaFilter === 'DONE') emptyText = 'Brak zrealizowanych pomysłów w tym projekcie.';
    else if (currentIdeaFilter === 'PLANNED') emptyText = 'Brak zaplanowanych pomysłów w tym projekcie.';
    else if (currentIdeaFilter === 'NEW') emptyText = 'Brak nowych pomysłów do analizy.';
    container.innerHTML = `<div class="empty-state">${emptyText}</div>`;
    return;
  }

  container.innerHTML = '';
  visibleIdeas.forEach(idea => {
    const rawStatus = idea.status || 'NOWY_DO_ANALIZY';
    const cat = (idea.status_category || 'NEW').toUpperCase();
    let statusClass = 'idea-status-default';
    if (cat === 'DONE') {
      statusClass = 'idea-status-done';
    } else if (cat === 'PLANNED') {
      statusClass = 'idea-status-planned';
    } else if (cat === 'NEW') {
      statusClass = 'idea-status-new';
    }

    const row = document.createElement('div');
    row.className = 'idea-card idea-row';
    row.title = idea.content || '';

    let ticketsHtml = '';
    if (idea.linked_tickets && idea.linked_tickets.length > 0) {
      ticketsHtml = idea.linked_tickets.map(t =>
        `<button type="button" class="ticket-badge-btn" onclick="event.stopPropagation(); openTaskPreviewModal('${escapeHtml(repoName)}', '${escapeHtml(t)}')" title="Podgląd zadania ${escapeHtml(t)}">${escapeHtml(t)}</button>`
      ).join(' ');
    }

    const analysisHtml = idea.has_planner_analysis
      ? `<span class="badge-analysis" title="Pomysł zawiera sekcję '## Analiza Planisty'">🔍 Po analizie</span>`
      : '';

    const isDone = (cat === 'DONE');
    const actionBtnHtml = isDone
      ? `<button type="button" class="btn-action-restore" title="Przywróć do analizy" onclick="event.stopPropagation(); changeIdeaStatus('${escapeHtml(repoName)}', '${escapeHtml(idea.id)}', 'NOWY_DO_ANALIZY')">↩️ Przywróć</button>`
      : `<button type="button" class="btn-action-done" title="Oznacz jako zrealizowany" onclick="event.stopPropagation(); changeIdeaStatus('${escapeHtml(repoName)}', '${escapeHtml(idea.id)}', 'ZREALIZOWANY')">✓ Zrealizuj</button>`;

    const repoBadgeHtml = idea.repo
      ? `<span class="pill idea-repo-badge" title="Repozytorium docelowe: ${escapeHtml(idea.repo)}">📦 ${escapeHtml(idea.repo === 'wszystkie' ? 'Cały projekt' : idea.repo)}</span>`
      : '';

    row.innerHTML = `
      <div class="idea-row-main" onclick="openIdeaDetailView('${escapeHtml(idea.id)}')" title="Kliknij, aby otworzyć podgląd pomysłu">
        <span class="idea-row-date">${escapeHtml(idea.date)}</span>
        ${repoBadgeHtml}
        <span class="idea-status-badge ${statusClass}">${escapeHtml(rawStatus)}</span>
        ${analysisHtml}
        ${ticketsHtml}
        <span class="idea-row-title">${escapeHtml(idea.title)}</span>
      </div>
      <div class="idea-row-actions">
        ${actionBtnHtml}
        <button type="button" class="btn-idea-copy" title="Skopiuj gotowy prompt do czatu Second Brain" onclick="event.stopPropagation(); copyIdeaPrompt('${escapeHtml(idea.id)}')">📋 Kopiuj prompt</button>
        <button type="button" class="btn-idea-edit" title="Edytuj pomysł" onclick="event.stopPropagation(); editIdea('${escapeHtml(idea.id)}')">✏️ Edytuj</button>
        <button type="button" class="btn-idea-delete" title="Usuń pomysł ze skrzynki" onclick="event.stopPropagation(); deleteIdea('${escapeHtml(idea.id)}')">🗑️ Usuń</button>
      </div>
    `;
    row._ideaData = idea;
    container.appendChild(row);
  });
}

async function loadIdeasForSelectedRepo() {
  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : (loadedRepositories && loadedRepositories.length > 0 ? loadedRepositories[0].name : 'AgentPulse');

  syncPlannerSubrepoVisibility(repoName);

  const subrepoSelect = document.getElementById('planner-subrepo-select');
  const subrepoGroup = document.getElementById('planner-subrepo-group');
  const isMultiRepo = subrepoGroup && !subrepoGroup.classList.contains('hidden');
  const subrepoVal = (subrepoSelect && isMultiRepo) ? subrepoSelect.value.trim() : '';

  const labelEl = document.getElementById('ideas-current-repo-label');
  if (labelEl) {
    labelEl.textContent = (isMultiRepo && subrepoVal && subrepoVal !== 'wszystkie')
      ? `${repoName}/${subrepoVal}`
      : repoName;
  }

  const container = document.getElementById('ideas-list-container');
  if (!container) return;

  closeIdeaDetailView();
  container.innerHTML = '<div class="empty-state">Ładowanie pomysłów z Second Brain...</div>';

  try {
    const query = (isMultiRepo && subrepoVal && subrepoVal !== 'wszystkie')
      ? `?target_repo=${encodeURIComponent(subrepoVal)}`
      : '';
    const res = await fetch(`/api/ideas/${encodeURIComponent(repoName)}${query}`);
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    const ideas = data.ideas || [];
    cachedIdeasForCurrentRepo = ideas;
    renderIdeasList(ideas);
  } catch (err) {
    console.error('Błąd pobierania pomysłów:', err);
    container.innerHTML = `<div class="feedback-msg error">Błąd odczytu pomysłów: ${escapeHtml(err.message)}</div>`;
  }
}

async function submitIdeaForm(event) {
  if (event) event.preventDefault();

  const repoSelect = document.getElementById('planner-repo-select');
  const titleInput = document.getElementById('idea-title-input');
  const descEl = document.getElementById('planner-feature-desc');
  const statusSelect = document.getElementById('idea-status-select');
  const ticketsInput = document.getElementById('idea-tickets-input');
  const editIdInput = document.getElementById('idea-edit-id');
  const btn = document.getElementById('btn-submit-planner');
  const feedback = document.getElementById('planner-feedback');

  const repoName = repoSelect ? repoSelect.value.trim() : 'AgentPulse';
  const title = titleInput ? titleInput.value.trim() : '';
  const content = descEl ? descEl.value.trim() : '';
  const ideaId = editIdInput ? editIdInput.value.trim() : '';
  const status = statusSelect ? statusSelect.value : undefined;
  const ticketsRaw = ticketsInput ? ticketsInput.value.trim() : '';
  const tickets = ticketsRaw ? ticketsRaw.split(/[,\s]+/).map(t => t.trim()).filter(Boolean) : undefined;

  const subrepoGroup = document.getElementById('planner-subrepo-group');
  const subrepoSelect = document.getElementById('planner-subrepo-select');
  const targetRepo = (subrepoGroup && !subrepoGroup.classList.contains('hidden') && subrepoSelect)
    ? subrepoSelect.value.trim()
    : 'wszystkie';

  if (!title || !content) {
    if (feedback) {
      feedback.textContent = 'Proszę podać zarówno tytuł, jak i treść pomysłu.';
      feedback.className = 'feedback-msg error';
      feedback.classList.remove('hidden');
    }
    return;
  }

  const originalText = btn ? btn.textContent : '💾 Zapisz w Second Brain';
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Zapisywanie...';
  }

  try {
    const payload = {
      title,
      content,
      idea_id: ideaId || null,
      target_repo: targetRepo,
    };
    if (status) payload.status = status;
    if (tickets) payload.tickets = tickets;

    const res = await fetch(`/api/ideas/${encodeURIComponent(repoName)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify(payload),
    });

    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    if (feedback) {
      feedback.textContent = `✅ Zapisano pomysł '${escapeHtml(title)}' w work/${escapeHtml(repoName)}/inbox! Możesz go teraz skopiować do czatu.`;
      feedback.className = 'feedback-msg alert-success';
      feedback.classList.remove('hidden');
      setTimeout(() => feedback.classList.add('hidden'), 4000);
    }

    cancelIdeaForm();
    await loadIdeasForSelectedRepo();
  } catch (err) {
    console.error('Błąd zapisu pomysłu:', err);
    if (feedback) {
      feedback.textContent = `Błąd: ${err.message}`;
      feedback.className = 'feedback-msg error';
      feedback.classList.remove('hidden');
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = originalText;
    }
  }
}

// Alias dla wstecznej kompatybilności submitPlanner
async function submitPlanner(event) {
  return submitIdeaForm(event);
}

function editIdea(ideaId) {
  const container = document.getElementById('ideas-list-container');
  if (!container) return;
  const cards = container.querySelectorAll('.idea-card, .idea-row');
  let targetIdea = null;
  cards.forEach(c => {
    if (c._ideaData && c._ideaData.id === ideaId) {
      targetIdea = c._ideaData;
    }
  });

  if (!targetIdea && cachedIdeasForCurrentRepo) {
    targetIdea = cachedIdeasForCurrentRepo.find(i => i.id === ideaId);
  }

  if (!targetIdea) return;

  const titleInput = document.getElementById('idea-title-input');
  const descEl = document.getElementById('planner-feature-desc');
  const statusSelect = document.getElementById('idea-status-select');
  const ticketsInput = document.getElementById('idea-tickets-input');
  const editIdInput = document.getElementById('idea-edit-id');
  const formTitle = document.getElementById('idea-form-title');
  const submitBtn = document.getElementById('btn-submit-planner');

  if (titleInput) titleInput.value = targetIdea.title;
  if (descEl) descEl.value = targetIdea.content;
  if (editIdInput) editIdInput.value = targetIdea.id;
  if (statusSelect) {
    statusSelect.value = targetIdea.status_category === 'DONE' ? 'ZREALIZOWANY' : (targetIdea.status_category === 'PLANNED' ? 'ZAPLANOWANY' : 'NOWY_DO_ANALIZY');
  }
  if (ticketsInput) {
    ticketsInput.value = (targetIdea.linked_tickets && targetIdea.linked_tickets.length > 0) ? targetIdea.linked_tickets.join(', ') : '';
  }
  const subrepoSelect = document.getElementById('planner-subrepo-select');
  if (subrepoSelect && targetIdea.repo) {
    subrepoSelect.value = targetIdea.repo;
  }
  if (formTitle) formTitle.textContent = `Edycja pomysłu: ${targetIdea.title}`;
  if (submitBtn) submitBtn.textContent = '💾 Zapisz zmiany';

  closeIdeaDetailView();
  setIdeaDescMode('edit');
  toggleNewIdeaForm(true);
  if (titleInput) titleInput.focus();
}

async function deleteIdea(ideaId) {
  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : 'AgentPulse';

  if (!confirm(`Czy na pewno chcesz usunąć pomysł "${ideaId}" ze skrzynki Second Brain?`)) {
    return;
  }

  try {
    const res = await fetch(`/api/ideas/${encodeURIComponent(repoName)}/${encodeURIComponent(ideaId)}`, {
      method: 'DELETE',
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    const feedback = document.getElementById('planner-feedback');
    if (feedback) {
      feedback.textContent = `🗑️ Usunięto pomysł '${escapeHtml(ideaId)}'.`;
      feedback.className = 'feedback-msg alert-success';
      feedback.classList.remove('hidden');
      setTimeout(() => feedback.classList.add('hidden'), 3000);
    }

    loadIdeasForSelectedRepo();
  } catch (err) {
    console.error('Błąd usuwania pomysłu:', err);
    alert(`Nie udało się usunąć pomysłu: ${err.message}`);
  }
}

async function copyIdeaPrompt(ideaId) {
  const container = document.getElementById('ideas-list-container');
  if (!container) return;
  const cards = container.querySelectorAll('.idea-card');
  let targetIdea = null;
  cards.forEach(c => {
    if (c._ideaData && c._ideaData.id === ideaId) {
      targetIdea = c._ideaData;
    }
  });

  if (!targetIdea || !targetIdea.prompt) return;

  try {
    await navigator.clipboard.writeText(targetIdea.prompt);
    const feedback = document.getElementById('planner-feedback');
    if (feedback) {
      feedback.textContent = `📋 Skopiowano prompt dla Architekta do schowka! Wklej go w czacie Second Brain.`;
      feedback.className = 'feedback-msg alert-success';
      feedback.classList.remove('hidden');
      setTimeout(() => feedback.classList.add('hidden'), 5000);
    } else {
      alert('Skopiowano prompt do schowka! Wklej go w czacie Second Brain.');
    }
  } catch (err) {
    console.error('Błąd kopiowania do schowka:', err);
    prompt('Skopiuj poniższy prompt i wklej w czacie Second Brain:', targetIdea.prompt);
  }
}


function launchKey(repoName, ticket) {
  return `${repoName}::${ticket}`;
}

function ensureToastContainer() {
  let box = document.querySelector('.toast-container');
  if (!box) {
    box = document.createElement('div');
    box.className = 'toast-container';
    box.setAttribute('aria-live', 'polite');
    document.body.appendChild(box);
  }
  return box;
}

/** Nieblokujące powiadomienie; `autoHideMs` > 0 ⇒ znika samo, inaczej zostaje do zamknięcia (×). */
function showToast(message, kind = 'info', autoHideMs = 0, toast = null) {
  const el = toast || document.createElement('div');
  el.className = `toast toast-${kind}`;
  el.setAttribute('role', kind === 'error' ? 'alert' : 'status');
  el.textContent = '';
  const text = document.createElement('span');
  text.className = 'toast-text';
  text.textContent = message;
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'toast-close';
  close.setAttribute('aria-label', 'Zamknij powiadomienie');
  close.textContent = '×';
  close.addEventListener('click', () => el.remove());
  el.append(text, close);
  if (!el.isConnected) ensureToastContainer().appendChild(el);
  clearTimeout(el._hideTimer);
  if (autoHideMs > 0) el._hideTimer = setTimeout(() => el.remove(), autoHideMs);
  return el;
}

function launchButtonsFor(repoName, ticket) {
  const buttons = Array.from(document.querySelectorAll('[data-launch-ticket]')).filter(b => b.dataset.launchTicket === ticket);
  const isModalTask = currentTask && currentTask.ticket === ticket && currentTask.repoName === repoName;
  const modalBtn = document.getElementById('btn-modal-launch-agent');
  if (modalBtn && isModalTask) buttons.push(modalBtn);
  const relaunchBtn = document.getElementById(RELAUNCH_BUTTON_ID);
  if (relaunchBtn && isModalTask) buttons.push(relaunchBtn);
  return buttons;
}

function setLaunchButtonsBusy(repoName, ticket, busy) {
  launchButtonsFor(repoName, ticket).forEach(btn => {
    if (busy) {
      if (!btn.dataset.idleLabel) btn.dataset.idleLabel = btn.textContent;
      btn.textContent = LAUNCH_BUSY_LABEL;
      btn.disabled = true;
      btn.setAttribute('aria-busy', 'true');
    } else {
      btn.textContent = btn.dataset.idleLabel || LAUNCH_IDLE_LABEL;
      delete btn.dataset.idleLabel;
      btn.disabled = false;
      btn.removeAttribute('aria-busy');
    }
  });
}

function setLaunchButtonsStarted(repoName, ticket) {
  launchButtonsFor(repoName, ticket).forEach(btn => {
    delete btn.dataset.idleLabel;
    btn.textContent = LAUNCH_STARTED_LABEL;
    btn.disabled = true;
    btn.setAttribute('aria-busy', 'true');
  });
}

function beginAwaitingLaunchStatus(repoName, ticket) {
  const key = launchKey(repoName, ticket);
  clearTimeout(awaitingLaunchStatus.get(key));
  const timerId = setTimeout(() => {
    if (!awaitingLaunchStatus.has(key)) return;
    awaitingLaunchStatus.delete(key);
    renderTasksAndContracts(loadedRepositories);
    restoreModalLaunchButton(repoName, ticket, knownTaskStatuses && knownTaskStatuses.get(key));
    showToast(`⚠️ ${ticket}: Agent uruchomiony, ale status karty się nie odświeżył — kliknij Odśwież`, 'warning');
  }, LAUNCH_STATUS_TIMEOUT_MS);
  awaitingLaunchStatus.set(key, timerId);
}

function settleAwaitingLaunches(statuses) {
  awaitingLaunchStatus.forEach((timerId, key) => {
    const status = statuses.get(key);
    if (status === undefined || status === 'FENCED') return;
    clearTimeout(timerId);
    awaitingLaunchStatus.delete(key);
    const [repoName, ticket] = key.split('::');
    restoreModalLaunchButton(repoName, ticket, status);
  });
}

/** Stan z ostatniego pulsu dla przycisku w modalu; przyciski na liście odtwarza sygnatura `renderIfChanged`. */
function restoreModalLaunchButton(repoName, ticket, status) {
  const modalBtn = document.getElementById('btn-modal-launch-agent');
  if (!modalBtn || !currentTask || currentTask.ticket !== ticket || currentTask.repoName !== repoName) return;
  modalBtn.textContent = LAUNCH_IDLE_LABEL;
  modalBtn.disabled = status !== 'FENCED' || Boolean(sequentialConflictBlockTitle(currentTask)) || Boolean(agentLimitBlockTitle(repoName));
  modalBtn.removeAttribute('aria-busy');
  refreshRelaunchButton(currentTask);
}

// AGP-080: zadanie „W realizacji”, którego karta nie ma działającego agenta, wznawia się tym samym startem co „Realizuj”.
const RELAUNCH_BUTTON_ID = 'btn-modal-relaunch-agent';
const RELAUNCH_IDLE_LABEL = '🔁 Uruchom agenta ponownie';

/** Przycisk tworzony dynamicznie w `#modal-agent-actions` (web/index.html poza płotem AGP-080). */
function ensureRelaunchButton() {
  let btn = document.getElementById(RELAUNCH_BUTTON_ID);
  const actions = document.getElementById('modal-agent-actions');
  if (!btn && actions) {
    btn = document.createElement('button');
    btn.type = 'button';
    btn.id = RELAUNCH_BUTTON_ID;
    btn.className = 'btn btn-action-launch hidden';
    btn.textContent = RELAUNCH_IDLE_LABEL;
    btn.addEventListener('click', relaunchAgentFromModal);
    actions.appendChild(btn);
  }
  return btn;
}

/** Nazwy kart z działającym agentem wg `/api/terminal/agents` (wielkie litery); błąd odczytu ⇒ null. */
async function fetchRunningAgentNames() {
  try {
    const res = await fetch('/api/terminal/agents');
    if (!res.ok) return null;
    const data = await res.json();
    return new Set((data.agents || []).map(a => String(a.name || '').toUpperCase()));
  } catch (err) {
    console.warn('Nie udało się odczytać listy agentów:', err);
    return null;
  }
}

/** Przycisk widoczny tylko dla `IN_PROGRESS` bez wpisu w `/api/terminal/agents`; nieznana lista ⇒ ukryty. */
async function refreshRelaunchButton(task) {
  const btn = ensureRelaunchButton();
  if (!btn) return;
  if (!task || task.status !== 'IN_PROGRESS') {
    btn.classList.add('hidden');
    return;
  }
  const key = launchKey(task.repoName, task.ticket);
  if (launchingTickets.has(key) || awaitingLaunchStatus.has(key)) return;
  const runningNames = await fetchRunningAgentNames();
  if (currentTask !== task || launchingTickets.has(key)) return;
  const hasAgent = runningNames === null || runningNames.has(String(task.ticket).toUpperCase());
  btn.classList.toggle('hidden', hasAgent);
  btn.textContent = RELAUNCH_IDLE_LABEL;
  btn.disabled = false;
  btn.removeAttribute('aria-busy');
}

function relaunchAgentFromModal() {
  if (!currentTask) return;
  const { repoName, ticket } = currentTask;
  if (!confirm(`Karta zadania ${ticket} nie ma działającego agenta. Uruchomić agenta ponownie w tym samym worktree?`)) return;
  launchAgentForTask(repoName, ticket);
}

async function launchAgentForTask(repoName, ticket) {
  const key = launchKey(repoName, ticket);
  if (launchingTickets.has(key)) return;
  // AGP-074: okno szczegółów ma świeższe pola zadania niż lista; anulowanie nie wysyła żądania ani nie włącza „busy”.
  const isModalTask = currentTask && currentTask.repoName === repoName && currentTask.ticket === ticket;
  const task = (isModalTask ? currentTask : loadedTasks.find(t => t.repoName === repoName && t.ticket === ticket)) || { repoName, ticket };
  if (!confirmPathConflictLaunch(task)) return;
  launchingTickets.add(key);
  setLaunchButtonsBusy(repoName, ticket, true);
  const toast = showToast(`${ticket}: przygotowuję worktree i terminal agenta…`, 'info');
  try {
    const aiTool = globalConfig.default_ai_tool || localStorage.getItem('agentpulse_ai_tool') || 'agy';
    const url = `/api/tasks/${encodeURIComponent(repoName)}/${encodeURIComponent(ticket)}/launch-agent`;
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify({
        ai_tool: aiTool,
        model: globalConfig.default_model,
        mode: globalConfig.agent_mode,
        effort: globalConfig.effort,
        interactive: globalConfig.interactive !== false,
        sandbox: Boolean(globalConfig.sandbox),
        skip_permissions: Boolean(globalConfig.skip_permissions),
        use_worktree: true,
      }),
    });

    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      // AGP-034: 409 (agent_limit / zależności / launch_in_progress) i 503 (terminal_unavailable) — terminal NIE powstał.
      const reason = LAUNCH_REASON_LABELS[data.reason] ? ` [${LAUNCH_REASON_LABELS[data.reason]}]` : '';
      const message = `❌ ${ticket}: agent nie został uruchomiony${reason} (HTTP ${res.status}): ${data.message || 'nieznany błąd'}`;
      showToast(message, 'error', 0, toast);
      showLaunchAgentFeedback(ticket, message, true);
      return;
    }

    const message = data.already_running ? `✓ Agent ${ticket} już działa` : `✓ Agent ${ticket} uruchomiony w karcie Herdr`;
    showToast(message, 'success', TOAST_SUCCESS_MS, toast);
    showLaunchAgentFeedback(ticket, `✓ ${data.message || message}`, false);
    if (data.trust_warning) {
      // AGP-071: korzeń repozytorium niezaufany w agy/claude — agent zapyta o zaufanie folderu.
      showToast(`⚠️ ${ticket}: ${data.trust_warning}`, 'warning');
    }
    beginAwaitingLaunchStatus(repoName, ticket);
  } catch (err) {
    console.error('Błąd uruchamiania agenta:', err);
    showToast(`❌ ${ticket}: błąd uruchamiania agenta: ${err.message}`, 'error', 0, toast);
  } finally {
    launchingTickets.delete(key);
    if (awaitingLaunchStatus.has(key)) {
      setLaunchButtonsStarted(repoName, ticket);
    } else {
      setLaunchButtonsBusy(repoName, ticket, false);
    }
    fetchPulse();
  }
}

function showLaunchAgentFeedback(ticket, message, isError) {
  const modal = document.getElementById('task-modal');
  const actions = document.getElementById('modal-agent-actions');
  const modalOpen = modal && !modal.classList.contains('hidden') && currentTask && currentTask.ticket === ticket;
  if (!modalOpen || !actions) return;
  // Element tworzony dynamicznie (web/index.html poza płotem AGP-034) — identyfikowany klasą, nie id.
  let box = modal.querySelector('.launch-agent-feedback');
  if (!box) {
    box = document.createElement('div');
    box.setAttribute('role', 'alert');
    actions.insertAdjacentElement('afterend', box);
  }
  box.className = `launch-agent-feedback feedback-msg ${isError ? 'error' : 'alert-success'}`;
  box.textContent = message;
}

function warnIfTerminalNotClosed(ticket, data) {
  if (data && data.terminal_closed === false) {
    showToast(`⚠️ ${ticket}: Karta terminala nie została zamknięta — zamknij ją ręcznie w Herdr.`, 'warning');
  }
}

async function cleanupWorktree(repoName, ticket) {
  try {
    const url = `/api/tasks/${encodeURIComponent(repoName)}/${encodeURIComponent(ticket)}/cleanup-worktree`;
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }
    showToast(`✓ ${data.message || `Posprzątano drzewo robocze dla zadania ${ticket}`}`, 'success', TOAST_SUCCESS_MS);
    warnIfTerminalNotClosed(ticket, data);
    closeTaskModal();
    fetchPulse();
  } catch (err) {
    console.error('Błąd czyszczenia worktree:', err);
    showToast(`❌ Nie udało się posprzątać worktree ${ticket}: ${err.message}`, 'error');
  }
}

function cleanupWorktreeFromModal() {
  if (currentTask) {
    cleanupWorktree(currentTask.repoName, currentTask.ticket);
  }
}

async function launchPlannerForTask(repoName, ticket) {
  try {
    const url = `/api/tasks/${encodeURIComponent(repoName)}/launch-planner`;
    const model = getVal('planner-model-select') || globalConfig.default_model;
    const mode = getVal('planner-mode-select') || globalConfig.agent_mode;
    const effort = getVal('planner-effort-select') || globalConfig.effort;
    const aiTool = globalConfig.default_ai_tool || 'agy';

    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify({
        ticket,
        ai_tool: aiTool,
        model,
        mode,
        effort,
        interactive: globalConfig.interactive !== false,
        sandbox: Boolean(globalConfig.sandbox),
        skip_permissions: Boolean(globalConfig.skip_permissions),
      }),
    });

    const data = await res.json();
    if (!res.ok || data.status === 'error') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    alert(data.message || `Uruchomiono terminal planera dla ${ticket}`);
    fetchPulse();
  } catch (err) {
    console.error('Błąd uruchamiania planera dla zadania:', err);
    alert(`Błąd uruchamiania planera: ${err.message}`);
  }
}

function launchAgentFromModal() {
  if (currentTask) {
    launchAgentForTask(currentTask.repoName, currentTask.ticket);
  }
}

function launchPlannerFromModal() {
  if (currentTask) {
    launchPlannerForTask(currentTask.repoName, currentTask.ticket);
  }
}

function setText(elementId, text) {
  const el = document.getElementById(elementId);
  if (el) el.textContent = text;
}

function setVal(elementId, val) {
  const el = document.getElementById(elementId);
  if (el) el.value = val;
}

function getVal(elementId) {
  const el = document.getElementById(elementId);
  return el ? el.value : '';
}

function isChecked(elementId) {
  const el = document.getElementById(elementId);
  return el ? Boolean(el.checked) : false;
}

function setChecked(elementId, val) {
  const el = document.getElementById(elementId);
  if (el) el.checked = Boolean(val);
}

function jsonStringify(obj) {
  return JSON.stringify(obj);
}

// AGP-063: znaczek ⚠ przy „Wymaga” z podpowiedzią listującą ostrzeżenia pola (dependency_warnings z API).
function buildDependencyWarningBadge(warnings) {
  if (!Array.isArray(warnings) || warnings.length === 0) return '';
  return `<span class="dep-warning" title="${escapeHtml(warnings.join('\n'))}" aria-label="Ostrzeżenia pola Wymaga">⚠</span>`;
}

function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}

// Web Terminal Zarządcy (AGP-027) oraz Herder Multi-Agent Grid (AGP-029)
function openTerminalTab() {
  window.open('/terminal', '_blank');
}

async function selectTerminalLayout(layout) {
  try {
    const res = await fetch('/api/terminal/layout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ layout: layout || 'tiled' })
    });
    return await res.json();
  } catch (err) {
    console.warn('Błąd zmiany układu kafelków terminala:', err);
    return null;
  }
}

async function fetchTerminalGrid() {
  try {
    const res = await fetch('/api/terminal/grid');
    if (res.ok) {
      return await res.json();
    }
  } catch (err) {
    console.warn('Błąd pobierania kafelków siatki:', err);
  }
  return null;
}

async function fetchTerminalStatus() {
  try {
    const res = await fetch('/api/terminal/status');
    if (res.ok) {
      return await res.json();
    }
  } catch (err) {
    console.warn('Błąd pobierania statusu terminala:', err);
  }
  return null;
}

document.addEventListener('DOMContentLoaded', () => {
  // Pierwszy puls wysyła od razu cykliczne odpytywanie listy (niżej) — bez drugiego żądania przy starcie.
  loadGlobalConfig();
  startVisiblePoll(fetchDaemonStatus, DAEMON_STATUS_POLL_MS);
  startVisiblePoll(fetchAiSwitchStatus, AI_SWITCH_POLL_MS);
  startVisiblePoll(refreshPulseQuietly, PULSE_POLL_MS);

  if (window.ScrumBoard && typeof window.ScrumBoard.init === 'function') {
    window.ScrumBoard.init();
  }
  initMainTabs();

  const plannerDesc = document.getElementById('planner-feature-desc');
  if (plannerDesc) {
    plannerDesc.addEventListener('input', () => {
      try {
        localStorage.setItem('agentpulse_planner_draft', plannerDesc.value);
      } catch (e) {}
    });
  }

  const btnResolveConflict = document.getElementById('btn-open-conflict-resolver');
  if (btnResolveConflict) {
    btnResolveConflict.addEventListener('click', () => {
      if (currentTask && window.ConflictResolver) {
        window.ConflictResolver.open(currentTask.repoName, currentTask.ticket);
      }
    });
  }

  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      const conflictModal = document.getElementById('conflict-resolver-modal');
      if (conflictModal && !conflictModal.classList.contains('hidden')) {
        if (window.ConflictResolver) window.ConflictResolver.close();
        return;
      }
      closeTaskModal();
      closeTaskPreviewModal();
      closePlannerModal();
      closeSettingsModal();
    }
  });
});
