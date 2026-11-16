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
