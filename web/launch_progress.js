// AGP-167: Stepper postępu startu zadania na żywo w oknie zadania (GUI i demon).

const LAUNCH_POLL_IDLE_MS = 2000;
const LAUNCH_POLL_ACTIVE_MS = 400;

const launchProgressState = {
  token: 0,
  timerId: null,
  repoName: null,
  ticket: null,
  fastOn404: false,
};

function formatLaunchSeconds(ms) {
  const value = typeof ms === 'number' ? ms : 0;
  return `${(value / 1000).toFixed(1)}s`;
}

function launchStepPresentation(step) {
  const sec = formatLaunchSeconds(step.duration_ms);
  if (step.status === 'done') return { cls: 'stepper-done', icon: '✔', spin: false, time: sec };
  if (step.status === 'running') return { cls: 'stepper-running', icon: '⏳', spin: true, time: sec };
  if (step.status === 'failed') return { cls: 'stepper-failed', icon: '❌', spin: false, time: sec };
  if (step.status === 'skipped') return { cls: 'stepper-skipped', icon: '○', spin: false, time: 'pominięto' };
  return { cls: 'stepper-pending', icon: '○', spin: false, time: '' };
}

function buildLaunchStepIcon(pres) {
  const iconWrap = document.createElement('span');
  iconWrap.className = 'stepper-icon';
  if (pres.spin) {
    const spinEl = document.createElement('span');
    spinEl.className = 'stepper-icon stepper-spin';
    spinEl.textContent = pres.icon;
    iconWrap.appendChild(spinEl);
  } else {
    iconWrap.textContent = pres.icon;
  }
  return iconWrap;
}

function buildLaunchStepItem(step = {}) {
  const pres = launchStepPresentation(step);
  const li = document.createElement('li');
  li.className = `stepper-item ${pres.cls}`;
  if (step.error) li.title = String(step.error);

  const labelSpan = document.createElement('span');
  labelSpan.className = 'stepper-label';
  labelSpan.textContent = String(step.label || step.id || '');
  if (step.status === 'failed' && step.error) {
    const errDiv = document.createElement('div');
    errDiv.className = 'stepper-step-error';
    errDiv.textContent = String(step.error);
    labelSpan.appendChild(errDiv);
  }

  const timeSpan = document.createElement('span');
  timeSpan.className = 'stepper-time';
  timeSpan.textContent = pres.time;

  li.append(buildLaunchStepIcon(pres), labelSpan, timeSpan);
  return li;
}

function renderLaunchStepper(data) {
  const container = document.getElementById('launch-stepper');
  if (!container) return;
  const payload = data || {};
  const totalTimeEl = document.getElementById('launch-total-time');
  if (totalTimeEl) totalTimeEl.textContent = formatLaunchSeconds(payload.total_duration_ms);
  const steps = Array.isArray(payload.steps) ? payload.steps : [];
  const nodes = steps.map(buildLaunchStepItem);
  const hasStepError = steps.some(s => s && s.status === 'failed' && s.error);
  if (payload.status === 'failed' && payload.error && !hasStepError) {
    nodes.push(buildLaunchStepItem({ id: 'error', label: 'Błąd startu', status: 'failed', duration_ms: 0, error: payload.error }));
  }
  container.replaceChildren(...nodes);
}

function setLaunchProgressBoxVisible(visible) {
  const box = document.getElementById('launch-progress-box');
  if (box) box.classList.toggle('hidden', !visible);
}

function clearLaunchPollTimer() {
  if (launchProgressState.timerId !== null) {
    clearTimeout(launchProgressState.timerId);
    launchProgressState.timerId = null;
  }
}

function scheduleLaunchPoll(token, delayMs) {
  if (token !== launchProgressState.token) return;
  clearLaunchPollTimer();
  launchProgressState.timerId = setTimeout(() => {
    pollLaunchProgressOnce(token);
  }, delayMs);
}

function buildLaunchProgressUrl(repoName, ticket) {
  return `/api/tasks/${encodeURIComponent(repoName)}/${encodeURIComponent(ticket)}/launch-progress`;
}

function nextLaunchPollDelay(status) {
  const fast = launchProgressState.fastOn404 || status === 'running';
  return fast ? LAUNCH_POLL_ACTIVE_MS : LAUNCH_POLL_IDLE_MS;
}

async function handleLaunchProgressResponse(res, token) {
  // AGP-167: sprawdzamy `res.status` przed `res.json()`, aby odpowiedź 404 nie wołała `Response.json`.
  if (res.status === 404) {
    if (!launchProgressState.fastOn404) setLaunchProgressBoxVisible(false);
    return nextLaunchPollDelay('');
  }
  if (!res.ok) return nextLaunchPollDelay('');
  const data = await res.json();
  if (token !== launchProgressState.token) return null;
  setLaunchProgressBoxVisible(true);
  renderLaunchStepper(data);
  return nextLaunchPollDelay(data.status);
}

async function pollLaunchProgressOnce(token) {
  if (token !== launchProgressState.token) return;
  if (document.hidden && !launchProgressState.fastOn404) {
    scheduleLaunchPoll(token, LAUNCH_POLL_IDLE_MS);
    return;
  }
  const url = buildLaunchProgressUrl(launchProgressState.repoName, launchProgressState.ticket);
  let nextDelay = nextLaunchPollDelay('');
  try {
    const res = await fetch(url);
    if (token !== launchProgressState.token) return;
    const resolved = await handleLaunchProgressResponse(res, token);
    if (resolved === null) return;
    nextDelay = resolved;
  } catch (err) {
    console.warn('Nie udało się odczytać postępu startu zadania:', err);
  }
  scheduleLaunchPoll(token, nextDelay);
}

function startLaunchProgressPolling(repoName, ticket, activeRequest = false) {
  clearLaunchPollTimer();
  launchProgressState.token += 1;
  launchProgressState.repoName = repoName;
  launchProgressState.ticket = ticket;
  launchProgressState.fastOn404 = Boolean(activeRequest);
  if (activeRequest) {
    setLaunchProgressBoxVisible(true);
    renderLaunchStepper(null);
  } else {
    setLaunchProgressBoxVisible(false);
  }
  pollLaunchProgressOnce(launchProgressState.token);
}

function finishLaunchProgressRequest(repoName, ticket) {
  const sameTask = launchProgressState.repoName === repoName && launchProgressState.ticket === ticket;
  if (!sameTask || !launchProgressState.token) return;
  launchProgressState.fastOn404 = false;
  clearLaunchPollTimer();
  launchProgressState.token += 1;
  pollLaunchProgressOnce(launchProgressState.token);
}

function stopLaunchProgressPolling() {
  launchProgressState.token += 1;
  clearLaunchPollTimer();
  launchProgressState.repoName = null;
  launchProgressState.ticket = null;
  launchProgressState.fastOn404 = false;
  setLaunchProgressBoxVisible(false);
}
