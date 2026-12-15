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
  worktree_path_mismatch: 'worktree z innego środowiska (host / kontener)',
  dirty_main_tree: 'niezatwierdzone zmiany w głównym repozytorium',
  already_closed: 'zadanie już zamknięte',
  branch_checkout_failed: 'nie udało się przełączyć gałęzi',
  merge_failed: 'scalenie do main nie powiodło się',
  signoff_failed: 'odbiór nie powiódł się',
  rebase_failed: 'rebase nie powiódł się (bez konfliktu w plikach)',
  git_locked: 'repozytorium zajęte przez inny proces git',
  git_identity_missing: 'brak tożsamości gita (Ustawienia → Git / Tożsamość)',
  dirty_task_worktree: 'niezatwierdzone zmiany w worktree zadania',
  merge_gate_missing: 'brak aktualnego zielonego wyniku bramki scalenia',
  merge_gate_running: 'bramka scalenia jest w toku',
  merge_gate_failed: 'bramka scalenia jest czerwona',
  merge_gate_fence_changed: 'płot zadania zmienił się na gałęzi bazowej',
  merge_gate_unavailable: 'bramka scalenia jest niedostępna',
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
