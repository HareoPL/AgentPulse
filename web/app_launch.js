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

/** Przycisk tylko dla `relaunchCandidate` (`IN_PROGRESS`, `QA_FAILED`) bez wpisu w `/api/terminal/agents`; nieznana lista ⇒ ukryty. */
async function refreshRelaunchButton(task) {
  const btn = ensureRelaunchButton();
  if (!btn) return;
  if (!task || !TaskModalView.taskModalView(task).relaunchCandidate) {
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

function hideRelaunchButtonFor(repoName, ticket) {
  const btn = document.getElementById(RELAUNCH_BUTTON_ID);
  const isModalTask = currentTask && currentTask.repoName === repoName && currentTask.ticket === ticket;
  if (btn && isModalTask) btn.classList.add('hidden');
}

function relaunchAgentFromModal() {
  if (!currentTask) return;
  const { repoName, ticket } = currentTask;
  if (!confirm(TaskModalView.relaunchConfirmText(currentTask))) return;
  launchAgentForTask(repoName, ticket);
}

function isLaunchModalOpenFor(repoName, ticket) {
  const modal = document.getElementById('task-modal');
  return Boolean(modal && !modal.classList.contains('hidden') && currentTask && currentTask.repoName === repoName && currentTask.ticket === ticket);
}

function beginModalLaunchProgress(repoName, ticket) {
  if (!isLaunchModalOpenFor(repoName, ticket) || typeof startLaunchProgressPolling !== 'function') return false;
  startLaunchProgressPolling(repoName, ticket, true);
  return true;
}

function endModalLaunchProgress(active, repoName, ticket) {
  if (active && typeof finishLaunchProgressRequest === 'function') {
    finishLaunchProgressRequest(repoName, ticket);
  }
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
  const modalProgressActive = beginModalLaunchProgress(repoName, ticket);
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

    const message = data.already_running ? TaskModalView.alreadyRunningText(ticket) : `✓ Agent ${ticket} uruchomiony w karcie Herdr`;
    showToast(message, 'success', TOAST_SUCCESS_MS, toast);
    // AGP-140: działający agent ⇒ fokus jego karty bez nowego startu — bez czekania na zmianę stanu i bez ponownego startu.
    showLaunchAgentFeedback(ticket, data.already_running ? message : `✓ ${data.message || message}`, false);
    if (data.already_running) hideRelaunchButtonFor(repoName, ticket);
    if (data.trust_warning) {
      // AGP-071: korzeń repozytorium niezaufany w agy/claude — agent zapyta o zaufanie folderu.
      showToast(`⚠️ ${ticket}: ${data.trust_warning}`, 'warning');
    }
    if (!data.already_running) beginAwaitingLaunchStatus(repoName, ticket);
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
    endModalLaunchProgress(modalProgressActive, repoName, ticket);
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
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify({ ticket }),
    });

    const data = await res.json();
    if (res.status === 409 && data.reason === 'planner_busy') {
      alert(data.message || 'Rozmowa z Planistą w karcie planner już trwa.');
      return;
    }
    if (!res.ok || data.status === 'error') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    alert(data.message || `Uruchomiono Planistę w karcie planner dla ${ticket}`);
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
