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

const SERVER_RESTARTS_POLL_MS = 15000;

function fetchServerRestarts() {
  if (window.ServerReload && typeof window.ServerReload.refreshRestarts === 'function') {
    return window.ServerReload.refreshRestarts();
  }
  return null;
}

document.addEventListener('DOMContentLoaded', () => {
  // Pierwszy puls wysyła od razu cykliczne odpytywanie listy (niżej) — bez drugiego żądania przy starcie.
  loadGlobalConfig();
  startVisiblePoll(fetchDaemonStatus, DAEMON_STATUS_POLL_MS);
  startVisiblePoll(fetchAiSwitchStatus, AI_SWITCH_POLL_MS);
  startVisiblePoll(refreshPulseQuietly, PULSE_POLL_MS);
  startVisiblePoll(fetchServerRestarts, SERVER_RESTARTS_POLL_MS);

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
