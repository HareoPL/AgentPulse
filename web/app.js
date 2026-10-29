/**
 * AgentPulse — Dashboard WWW (Architektura Zero-Dependency, Standard 1.8.5).
 * Konsumuje maszynowy endpoint GET /api/pulse zgodnie z kontraktem contracts/pulse-api.json.
 */

const API_ENDPOINT = '/api/pulse';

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

  // Tabela zadań
  if (tasksTbody) {
    if (allTasks.length === 0) {
      tasksTbody.innerHTML = '<tr><td colspan="4" class="empty-state">Brak zadań w backlogu.</td></tr>';
    } else {
      tasksTbody.innerHTML = allTasks.map(task => {
        const statusClass = task.status === 'CLOSED' ? 'pill-closed' : 'pill-open';
        const paths = (task.allowed_paths || []).slice(0, 3).map(p => `<div><code>${escapeHtml(p)}</code></div>`).join('');
        const morePaths = (task.allowed_paths || []).length > 3
          ? `<div style="font-size: 0.7rem; color: var(--text-muted);">+ ${task.allowed_paths.length - 3} więcej...</div>`
          : '';

        return `
          <tr>
            <td><strong>${escapeHtml(task.ticket)}</strong></td>
            <td>
              ${escapeHtml(task.title)}
              <span style="font-size: 0.75rem; color: var(--text-muted); margin-left: 0.5rem;">(${escapeHtml(task.repoName)})</span>
            </td>
            <td><span class="pill ${statusClass}">${escapeHtml(task.status)}</span></td>
            <td class="paths-list">${paths || '—'}${morePaths}</td>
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

function setText(elementId, text) {
  const el = document.getElementById(elementId);
  if (el) el.textContent = text;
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
