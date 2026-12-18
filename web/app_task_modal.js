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

const SIGNOFF_FIELD_KEYS = {
  'signoff-zmieniono': 'zmieniono',
  'signoff-zmierzono': 'zmierzono',
  'signoff-nie-uruchomiono': 'nie_uruchomiono',
  'signoff-co-by-to-obalilo': 'co_by_to_obaliło',
};
// Pola zadania przepisywane ze szczegółów serwera (AGP-140); `qa_dispatch` i inne pola pulsu zostają z `loadedTasks`.
const TASK_DETAIL_FIELDS = [
  'title', 'allowed_paths', 'fence_committed', 'verification_round', 'primary_role', 'verifier_role',
  'depends_on', 'dependency_warnings', 'is_blocked', 'blocked_by', 'blocked_by_repo', 'path_conflicts_with',
];
// Numer otwarcia okna: odpowiedź starszego otwarcia (okno przełączone albo zamknięte) jest pomijana.
let taskModalOpenSeq = 0;

function isTaskModalOpenCurrent(openSeq) {
  return openSeq === taskModalOpenSeq && currentTask !== null;
}

/** Okno bez akcji i bez sekcji odbioru (wczytywanie albo błąd szczegółów); `text` w polach roli, stanu, zależności i ścieżek. */
function showTaskModalPlaceholder(text) {
  ['modal-task-role', 'modal-status-badge', 'modal-task-deps', 'modal-allowed-paths'].forEach(id => setText(id, text));
  const statusBadge = document.getElementById('modal-status-badge');
  if (statusBadge) statusBadge.className = 'pill';
  ['modal-agent-actions', 'signoff-section', 'closed-task-section', 'modal-qa-pipeline', 'modal-state-note', 'btn-modal-fence-preview']
    .forEach(id => {
      const el = document.getElementById(id);
      if (el) el.classList.add('hidden');
    });
}

async function fetchTaskDetails(repoName, ticket) {
  try {
    const res = await fetch(`/api/tasks/${encodeURIComponent(repoName)}/${encodeURIComponent(ticket)}`);
    if (!res.ok) return { error: `HTTP ${res.status}` };
    return { details: await res.json() };
  } catch (err) {
    console.warn('Nie udało się pobrać szczegółów zadania:', err);
    return { error: err.message || 'błąd sieci' };
  }
}

function renderModalAllowedPaths(paths) {
  const pathsBox = document.getElementById('modal-allowed-paths');
  if (!pathsBox) return;
  if (paths && paths.length > 0) {
    pathsBox.innerHTML = paths.map(p => `<div><code>${escapeHtml(p)}</code></div>`).join('');
  } else {
    pathsBox.textContent = TaskModalView.NO_PATHS_TEXT;
  }
}

async function openTaskModal(repoName, ticket) {
  const modal = document.getElementById('task-modal');
  if (!modal) return;
  modal.querySelectorAll('.launch-agent-feedback, .task-status-change-note').forEach(el => el.remove());
  if (typeof stopLaunchProgressPolling === 'function') stopLaunchProgressPolling();
  const openSeq = ++taskModalOpenSeq;

  const listed = loadedTasks.find(t => t.repoName === repoName && t.ticket === ticket);
  currentTask = { ...(listed || { title: ticket }), ticket, repoName };

  setText('modal-ticket-badge', ticket);
  setText('modal-task-title', currentTask.title || ticket);
  setText('modal-repo-name', repoName);
  showTaskModalPlaceholder(TaskModalView.LOADING_TEXT);
  Object.keys(SIGNOFF_FIELD_KEYS).forEach(id => setVal(id, ''));
  resetSignoffDraft();
  resetMergeGatePanel();
  const feedback = document.getElementById('signoff-feedback');
  if (feedback) feedback.className = 'feedback-msg hidden';
  const conflictBox = document.getElementById('signoff-conflict-box');
  if (conflictBox) conflictBox.classList.add('hidden');
  modal.classList.remove('hidden');

  const { details, error } = await fetchTaskDetails(repoName, ticket);
  if (!isTaskModalOpenCurrent(openSeq)) return;
  if (error) {
    showTaskModalPlaceholder(TaskModalView.loadErrorText(error));
    return;
  }

  TASK_DETAIL_FIELDS.forEach(field => {
    if (details[field] !== undefined) currentTask[field] = details[field];
  });
  if (details.role) currentTask.role = details.role;
  if (details.status) currentTask.status = details.status;
  const receipt = details.receipt || {};
  Object.entries(SIGNOFF_FIELD_KEYS).forEach(([id, key]) => setVal(id, receipt[key] || ''));

  setText('modal-task-title', currentTask.title || ticket);
  setText('modal-task-role', currentTask.role || '—');
  const statusBadge = document.getElementById('modal-status-badge');
  const updateBadge = (status) => {
    if (!statusBadge) return;
    const presentation = QaPipeline.taskStatusPresentation({ ...currentTask, status });
    statusBadge.className = `pill ${presentation.pillClass}`;
    statusBadge.textContent = presentation.label;
  };
  updateBadge(currentTask.status);
  renderModalAllowedPaths(currentTask.allowed_paths);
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
  if (!isTaskModalOpenCurrent(openSeq)) return;
  updateModalViewByStatus(currentTask.status);
  loadSignoffDraft(openSeq);
  loadMergeGatePanel(openSeq);
  if (typeof startLaunchProgressPolling === 'function') startLaunchProgressPolling(repoName, ticket);
}

/** Sekcja odbioru według `view.signoff`: `hidden` — cała ukryta, `edit` — pola edytowalne, `readonly` — zapis tylko do odczytu. */
function applySignoffSectionView(signoff) {
  const section = document.getElementById('signoff-section');
  if (section) section.classList.toggle('hidden', signoff === 'hidden');
  const isReadonly = signoff === 'readonly';
  setText('signoff-section-title', isReadonly ? TaskModalView.SIGNOFF_TITLE_READONLY : TaskModalView.SIGNOFF_TITLE_EDIT);
  Object.keys(SIGNOFF_FIELD_KEYS).forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    if (el.dataset.placeholder === undefined) el.dataset.placeholder = el.placeholder;
    el.readOnly = isReadonly;
    el.disabled = signoff !== 'edit';
    el.placeholder = isReadonly ? '' : el.dataset.placeholder;
    if (isReadonly && !el.value.trim()) el.value = TaskModalView.EMPTY_ANSWER;
  });
  applySignoffDraftView(signoff);
}

/** Noty stanu w `#modal-state-note` nad paskiem akcji (`#signoff-feedback` niesie tylko wynik zapisu odbioru). */
function renderModalStateNotes(task) {
  const box = document.getElementById('modal-state-note');
  if (!box) return;
  const hasConflict = taskPathConflicts(task).length > 0;
  const notes = TaskModalView.stateNotes(task, {
    conflictTitle: hasConflict ? (sequentialConflictBlockTitle(task) || PATH_CONFLICT_PILL_TITLES.worktree) : '',
    qaNote: QaPipeline.isQaStatus(task.status) ? QaPipeline.modalStageNote(task) : '',
  });
  box.replaceChildren(...notes.map(note => {
    const line = document.createElement('div');
    line.className = `feedback-msg alert-${note.kind}`;
    line.textContent = note.text;
    return line;
  }));
  box.classList.toggle('hidden', notes.length === 0);
}

function openFencePreviewFromModal() {
  if (currentTask) openTaskPreviewModal(currentTask.repoName, currentTask.ticket);
}

function updateModalViewByStatus(status) {
  const task = { ...(currentTask || {}), status };
  const view = TaskModalView.taskModalView(task);
  const isReadyForReview = view.signoff === 'edit';
  const isQaStage = view.qaPipeline;

  const submitBtn = document.getElementById('btn-submit-signoff');
  const cleanupBtn = document.getElementById('btn-cleanup-worktree');
  const closedSection = document.getElementById('closed-task-section');
  const agentActions = document.getElementById('modal-agent-actions');
  const btnLaunchAgent = document.getElementById('btn-modal-launch-agent');
  const btnLaunchPlanner = document.getElementById('btn-modal-launch-planner');
  const btnFencePreview = document.getElementById('btn-modal-fence-preview');

  if (cleanupBtn) {
    cleanupBtn.classList.add('hidden');
    cleanupBtn.style.display = 'none';
  }

  applySignoffSectionView(view.signoff);
  if (submitBtn) {
    submitBtn.style.display = isReadyForReview ? 'inline-block' : 'none';
  }
  applySignoffIdentityGuard(isReadyForReview);

  if (closedSection) closedSection.classList.toggle('hidden', !view.closedBanner);
  if (btnFencePreview) btnFencePreview.classList.toggle('hidden', !view.fencePreview);

  // Obsługa przycisków launchera agenta / planera w modalu — wyłącznie według tabeli `TaskModalView`.
  if (agentActions) {
    if (view.launch) {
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
    } else if (view.planner) {
      agentActions.classList.remove('hidden');
      if (btnLaunchAgent) btnLaunchAgent.classList.add('hidden');
      if (btnLaunchPlanner) btnLaunchPlanner.classList.remove('hidden');
    } else if (isQaStage) {
      // AGP-052: pasek akcji niesie przycisk weryfikacji QA (widoczność z refreshModalQaPanel) i ponowny start dla QA_FAILED.
      agentActions.classList.remove('hidden');
      if (btnLaunchAgent) btnLaunchAgent.classList.add('hidden');
      if (btnLaunchPlanner) btnLaunchPlanner.classList.add('hidden');
    } else if (view.relaunchCandidate) {
      // AGP-080: „Uruchom agenta ponownie” pojawia się dopiero po sprawdzeniu `/api/terminal/agents`.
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
  renderModalStateNotes(task);
}

function closeTaskModal() {
  if (typeof stopLaunchProgressPolling === 'function') stopLaunchProgressPolling();
  const modal = document.getElementById('task-modal');
  if (modal) modal.classList.add('hidden');
  resetSignoffDraft();
  resetMergeGatePanel();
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
