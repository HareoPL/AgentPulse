/**
 * AgentPulse — Dashboard WWW (Architektura Zero-Dependency, Standard 1.8.5).
 * Konsumuje maszynowy endpoint GET /api/pulse zgodnie z kontraktem contracts/pulse-api.json
 * oraz obsługuje panel odbioru technicznego zadań (AGP-007).
 */

const API_ENDPOINT = '/api/pulse';
let loadedTasks = [];
let currentTask = null;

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

    const data = await response.json();
    renderDashboard(data);
  } catch (err) {
    console.error('Błąd pobierania pulsu:', err);
    if (statusBadge) {
      statusBadge.className = 'badge status-badge error';
      statusBadge.textContent = 'Błąd połączenia';
    }
  } finally {
    if (refreshBtn) refreshBtn.disabled = false;
  }
}

function renderDashboard(data) {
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

  if (repositories.length === 0) {
    tbody.innerHTML = '<tr><td colspan="5" class="empty-state">Brak monitorowanych repozytoriów.</td></tr>';
    return;
  }

  tbody.innerHTML = repositories.map(repo => {
    const cleanBadge = repo.clean
      ? '<span class="pill pill-clean">✓ Czyste</span>'
      : '<span class="pill pill-dirty">✗ Zmiany robocze</span>';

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
          <strong>${escapeHtml(repo.name)}</strong>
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

  // Tabela zadań
  if (tasksTbody) {
    if (allTasks.length === 0) {
      tasksTbody.innerHTML = '<tr><td colspan="5" class="empty-state">Brak zadań w backlogu.</td></tr>';
    } else {
      tasksTbody.innerHTML = allTasks.map(task => {
        let statusBadge = '';
        let actionBtn = '';

        if (task.status === 'CLOSED') {
          statusBadge = '<span class="pill pill-closed">✓ ZAMKNIĘTE</span>';
          actionBtn = `<button class="btn btn-sm btn-inspect" onclick="event.stopPropagation(); openTaskModal('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">👁 Szczegóły</button>`;
        } else if (task.status === 'IN_PROGRESS' || task.status === 'READY_FOR_REVIEW') {
          statusBadge = '<span class="pill pill-review">🟡 DO ODBIORU</span>';
          actionBtn = `<button class="btn btn-sm btn-action-review" onclick="event.stopPropagation(); openTaskModal('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">✍️ Odbierz</button>`;
        } else {
          statusBadge = '<span class="pill pill-open">⏳ PLANOWANE</span>';
          actionBtn = `<button class="btn btn-sm btn-inspect" onclick="event.stopPropagation(); openTaskModal('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">📋 Płot zadania</button>`;
        }

        const paths = (task.allowed_paths || []).slice(0, 3).map(p => `<div><code>${escapeHtml(p)}</code></div>`).join('');
        const morePaths = (task.allowed_paths || []).length > 3
          ? `<div style="font-size: 0.7rem; color: var(--text-muted);">+ ${task.allowed_paths.length - 3} więcej...</div>`
          : '';

        return `
          <tr style="cursor: pointer;" onclick="openTaskModal('${escapeHtml(task.repoName)}', '${escapeHtml(task.ticket)}')">
            <td><strong>${escapeHtml(task.ticket)}</strong></td>
            <td>
              ${escapeHtml(task.title)}
              <span style="font-size: 0.75rem; color: var(--text-muted); margin-left: 0.5rem;">(${escapeHtml(task.repoName)})</span>
            </td>
            <td>${statusBadge}</td>
            <td class="paths-list">${paths || '—'}${morePaths}</td>
            <td>${actionBtn}</td>
          </tr>
        `;
      }).join('');
    }
  }

  // Tabela kontraktów
  if (contractsTbody) {
    if (allContracts.length === 0) {
      contractsTbody.innerHTML = '<tr><td colspan="5" class="empty-state">Brak zarejestrowanych kontraktów maszynowych.</td></tr>';
    } else {
      contractsTbody.innerHTML = allContracts.map(c => {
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
  }
}

async function openTaskModal(repoName, ticket) {
  const modal = document.getElementById('task-modal');
  if (!modal) return;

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

  const statusBadge = document.getElementById('modal-status-badge');
  const updateBadge = (status) => {
    if (!statusBadge) return;
    if (status === 'CLOSED') {
      statusBadge.className = 'pill pill-closed';
      statusBadge.textContent = '✓ ZAMKNIĘTE';
    } else if (status === 'IN_PROGRESS' || status === 'READY_FOR_REVIEW') {
      statusBadge.className = 'pill pill-review';
      statusBadge.textContent = '🟡 DO ODBIORU';
    } else {
      statusBadge.className = 'pill pill-open';
      statusBadge.textContent = '⏳ PLANOWANE';
    }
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

  const launcherStatus = document.getElementById('launcher-status');
  if (launcherStatus) launcherStatus.textContent = '';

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
      if (details.status) {
        currentTask.status = details.status;
        updateBadge(details.status);
      }
    }
  } catch (err) {
    console.warn('Nie udało się pobrać szczegółów zadania:', err);
  }

  updateModalViewByStatus(currentTask.status);
  modal.classList.remove('hidden');
}

function updateModalViewByStatus(status) {
  const isClosed = status === 'CLOSED';
  const submitBtn = document.getElementById('btn-submit-signoff');
  const closedSection = document.getElementById('closed-task-section');

  const textareas = [
    'signoff-zmieniono',
    'signoff-zmierzono',
    'signoff-nie-uruchomiono',
    'signoff-co-by-to-obalilo',
  ];

  textareas.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.disabled = isClosed;
  });

  if (submitBtn) {
    submitBtn.style.display = isClosed ? 'none' : 'inline-block';
  }

  if (closedSection) {
    if (isClosed) {
      closedSection.classList.remove('hidden');
    } else {
      closedSection.classList.add('hidden');
    }
  }

  const feedback = document.getElementById('signoff-feedback');
  if (feedback && !isClosed) {
    feedback.className = 'feedback-msg ' + (status === 'IN_PROGRESS' || status === 'READY_FOR_REVIEW' ? 'alert-warning' : 'alert-info');
    feedback.textContent = (status === 'IN_PROGRESS' || status === 'READY_FOR_REVIEW')
      ? '🟡 Zadanie posiada commity w Git — jest gotowe do odbioru technicznego.'
      : '⏳ Zadanie zaplanowane w backlogu (brak powiązanych commitów w historii Git).';
  }
}

function closeTaskModal() {
  const modal = document.getElementById('task-modal');
  if (modal) modal.classList.add('hidden');
  currentTask = null;
}

function handleBackdropClick(event) {
  if (event.target.id === 'task-modal') {
    closeTaskModal();
  }
}

async function submitSignoff(event) {
  event.preventDefault();
  if (!currentTask) return;

  const feedback = document.getElementById('signoff-feedback');
  const submitBtn = document.getElementById('btn-submit-signoff');

  const zmieniono = getVal('signoff-zmieniono').trim();
  const zmierzono = getVal('signoff-zmierzono').trim();
  const nie_uruchomiono = getVal('signoff-nie-uruchomiono').trim();
  const co_by_to_obaliło = getVal('signoff-co-by-to-obalilo').trim();

  if (!zmieniono || !zmierzono || !nie_uruchomiono || !co_by_to_obaliło) {
    if (feedback) {
      feedback.className = 'feedback-msg error';
      feedback.textContent = 'Wszystkie 4 pola odbioru są wymagane.';
    }
    return;
  }

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = 'Zapisywanie odbioru...';
  }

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
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `Błąd serwera (HTTP ${res.status})`);
    }

    // Sukces sign-off
    currentTask.status = 'CLOSED';
    updateModalViewByStatus('CLOSED');

    const statusBadge = document.getElementById('modal-status-badge');
    if (statusBadge) {
      statusBadge.className = 'pill pill-closed';
      statusBadge.textContent = '✓ ZAMKNIĘTE';
    }

    const successBanner = document.getElementById('signoff-success-banner');
    if (successBanner) {
      successBanner.textContent = `✅ Zadanie zamknięte pomyślnie (commit: ${data.commit_sha || 'HEAD'}).`;
    }

    // Odświeżenie danych na całym pulpicie
    fetchPulse();
  } catch (err) {
    console.error('Błąd signoff:', err);
    if (feedback) {
      feedback.className = 'feedback-msg error';
      feedback.textContent = `Błąd zapisu odbioru: ${err.message}`;
    }
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = '✅ Zapisz odbiór i zamknij zadanie';
    }
  }
}

async function launchPlanner() {
  if (!currentTask) return;

  const btn = document.getElementById('btn-launch-planner');
  const launcherStatus = document.getElementById('launcher-status');

  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Uruchamianie...';
  }
  if (launcherStatus) {
    launcherStatus.textContent = 'Inicjalizowanie terminala Planera...';
  }

  try {
    const url = `/api/tasks/${encodeURIComponent(currentTask.repoName)}/launch-planner`;
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify({ ticket: currentTask.ticket }),
    });

    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    if (launcherStatus) {
      launcherStatus.textContent = '✓ Terminal Planera Second Brain został uruchomiony.';
    }
  } catch (err) {
    console.error('Błąd launch-planner:', err);
    if (launcherStatus) {
      launcherStatus.textContent = `✗ Błąd uruchamiania: ${err.message}`;
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '🧠 Uruchom Planera Second Brain (CLI)';
    }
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

function jsonStringify(obj) {
  return JSON.stringify(obj);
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

document.addEventListener('DOMContentLoaded', () => {
  fetchPulse();
});
