// AGP-064: lista zadań odświeżana sama przy widocznej karcie; brak zmian ⇒ 304 bez przebudowy DOM.
const PULSE_POLL_MS = 3000;
let pulseEtag = null;
let lastPulseStatus = null;
// Klucz `repo::ticket` → status z ostatniego pulsu; `null` do pierwszego załadowania (bez dymków przy starcie).
let knownTaskStatuses = null;
// AGP-134: ostatnia migawka `runtime_health` z `/api/pulse` dla banera i kalkulatora współbieżności Demona.
let lastRuntimeHealth = null;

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

async function handlePulseServerDown(response) {
  if (response.status !== 503) return false;
  try {
    const errData = await response.json();
    if (errData && errData.status === 'server_down') {
      if (window.ServerReload && typeof window.ServerReload.showServerDown === 'function') {
        window.ServerReload.showServerDown(errData);
      }
      return true;
    }
  } catch (err) {
    console.warn('Nie udało się sparsować odpowiedzi 503 z /api/pulse:', err);
  }
  return false;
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
      if (await handlePulseServerDown(response)) return;
      throw new Error(`HTTP ${response.status}: ${response.statusText}`);
    }

    pulseEtag = response.headers.get('ETag');
    applyPulseData(await response.json());
    fetchDaemonStatus();
    if (window.ServerReload && typeof window.ServerReload.refreshRestarts === 'function') {
      window.ServerReload.refreshRestarts();
    }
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
      if (await handlePulseServerDown(response)) return;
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

  // 5. Strażnik długiej pracy (AGP-134)
  lastRuntimeHealth = data.runtime_health || null;
  if (window.RuntimeGuard && typeof window.RuntimeGuard.renderHealth === 'function') {
    window.RuntimeGuard.renderHealth(lastRuntimeHealth);
  }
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
    // AGP-140: szkic płotu (DRAFT) też czeka na pracę Planisty.
    return task.status === 'NEED_FENCE' || task.status === 'OPEN' || task.status === 'DRAFT';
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
