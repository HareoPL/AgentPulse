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
