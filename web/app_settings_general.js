// AGP-056: bieżąca tożsamość gita procesu z `GET /api/config` (`git_identity`, tylko do odczytu).
let gitIdentity = null;

const GIT_EMAIL_RE = /^[^@\s<>]+@[^@\s<>]+$/;

/** Klucze `git config` brakujące w działającej tożsamości (puste, gdy jeszcze nie odczytano). */
function missingGitIdentityKeys() {
  if (!gitIdentity) return [];
  const missing = [];
  if (!gitIdentity.git_user_name) missing.push('user.name');
  if (!gitIdentity.git_user_email) missing.push('user.email');
  return missing;
}

function describeIdentity(name, email) {
  return `user.name = ${name || '(brak)'}, user.email = ${email || '(brak)'}`;
}

/** Zakładka „Git / Tożsamość”: ostrzeżenie oraz osobno tożsamość działająca w gicie i zapisana w agentpulse.json. */
function renderGitIdentityWarning() {
  const missing = missingGitIdentityKeys();
  const box = document.getElementById('settings-git-identity-warning');
  if (box) {
    box.textContent = missing.length
      ? `⚠️ Brak tożsamości gita (${missing.join(', ')}) — odbiór zadania jest zablokowany. Wpisz nazwę i e-mail do commitów i zapisz.`
      : '';
    box.classList.toggle('hidden', missing.length === 0);
  }
  setText('git-identity-active', gitIdentity ? describeIdentity(gitIdentity.git_user_name, gitIdentity.git_user_email) : '—');
  setText('git-identity-stored', describeIdentity(globalConfig.git_user_name, globalConfig.git_user_email));
}

function populateGitIdentityForm() {
  setVal('global-git-user-name', globalConfig.git_user_name || '');
  setVal('global-git-user-email', globalConfig.git_user_email || '');
  const feedback = document.getElementById('git-identity-feedback');
  if (feedback) feedback.className = 'feedback-msg hidden';
  renderGitIdentityWarning();
}

/** Świeża tożsamość gita z `GET /api/config` (okno odbioru, zakładka Ustawień). */
async function refreshGitIdentity() {
  try {
    const res = await fetch('/api/config');
    if (!res.ok) return;
    const data = await res.json();
    if (data.status === 'ok') {
      if (data.config) globalConfig = { ...globalConfig, ...data.config };
      gitIdentity = data.git_identity || null;
    }
  } catch (e) {
    console.warn('Nie udało się odczytać tożsamości gita:', e);
  }
}

function showFeedback(elementId, kind, text) {
  const el = document.getElementById(elementId);
  if (!el) return;
  el.className = `feedback-msg ${kind}`;
  el.textContent = text;
}

/** AGP-056 (C): zapis zakładki „Git / Tożsamość” — serwer ustawia od razu git config --global. */
async function saveGitIdentitySettings(event) {
  event.preventDefault();
  const name = (getVal('global-git-user-name') || '').trim();
  const email = (getVal('global-git-user-email') || '').trim();
  if (email && !GIT_EMAIL_RE.test(email)) {
    showFeedback('git-identity-feedback', 'error', 'E-mail do commitów musi mieć postać jan.kowalski@example.com.');
    return;
  }
  const saveBtn = document.getElementById('btn-save-git-identity');
  if (saveBtn) saveBtn.disabled = true;
  try {
    const res = await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify({ git_user_name: name, git_user_email: email }),
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') throw new Error(data.message || `HTTP ${res.status}`);
    globalConfig = { ...globalConfig, ...data.config };
    gitIdentity = data.git_identity || gitIdentity;
    renderGitIdentityWarning();
    if (data.git_identity_applied === false) {
      showFeedback('git-identity-feedback', 'alert-warning', `⚠️ Zapisano w agentpulse.json, ale git config nie powiódł się: ${data.git_identity_warning || 'brak treści gita'}`);
    } else {
      showFeedback('git-identity-feedback', 'alert-success', `✅ Tożsamość zapisana i działa w gicie: ${describeIdentity(gitIdentity && gitIdentity.git_user_name, gitIdentity && gitIdentity.git_user_email)}`);
    }
  } catch (err) {
    showFeedback('git-identity-feedback', 'error', `Błąd zapisu tożsamości: ${err.message}`);
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

/** AGP-056 (E): po odpowiedzi serwera przycisk odbioru wraca do stanu z blokady tożsamości, nigdy „na ślepo” aktywny. */
function restoreSignoffButton(submitBtn, reason, message) {
  submitBtn.disabled = false;
  const blocked = applySignoffIdentityGuard(Boolean(currentTask) && currentTask.status === 'READY_FOR_REVIEW');
  if (!blocked && reason === 'git_identity_missing') {
    // Serwer jest wyrocznią (`git var` w repozytorium zadania) — blokada do ponownego otwarcia okna.
    submitBtn.disabled = true;
    submitBtn.title = message;
  }
}

/** AGP-056 (D2): okno odbioru przy braku tożsamości — ostrzeżenie z odnośnikiem i wyłączony „Zapisz odbiór”. */
function applySignoffIdentityGuard(isReadyForReview) {
  const missing = isReadyForReview ? missingGitIdentityKeys() : [];
  const box = document.getElementById('signoff-identity-warning');
  const submitBtn = document.getElementById('btn-submit-signoff');
  const reason = missing.length ? `Odbiór zablokowany: brak tożsamości gita (${missing.join(', ')}). ${GIT_IDENTITY_HINT}` : '';
  setText('signoff-identity-warning-text', reason ? `⚠️ ${reason}` : '');
  if (box) box.classList.toggle('hidden', !reason);
  if (submitBtn) {
    submitBtn.disabled = Boolean(reason);
    submitBtn.title = reason;
  }
  return reason;
}

async function loadGlobalConfig() {
  try {
    const res = await fetch('/api/config');
    if (res.ok) {
      const data = await res.json();
      if (data.status === 'ok' && data.config) {
        globalConfig = { ...globalConfig, ...data.config };
        gitIdentity = data.git_identity || null;
        if (globalConfig.default_ai_tool) {
          localStorage.setItem('agentpulse_ai_tool', globalConfig.default_ai_tool);
        }
      }
    }
  } catch (e) {
    console.warn('Nie udało się pobrać konfiguracji z serwera:', e);
  }
  await fetchAvailableModels(globalConfig.default_ai_tool, false);
}

async function onQaToolChanged() {
  const tool = getVal('global-qa-tool-select') || 'claude';
  delete modelsByTool[tool];
  setModelSelectLoading(document.getElementById('global-qa-model-select'), tool);
  syncSettingsSaveLock();
  await fetchAvailableModels(tool, true);
}

// AGP-226: narzędzie Zarządcy z selektora Ustawień (przed otwarciem okna — z zapisanej konfiguracji).
function supervisorSettingsTool() {
  return getVal('global-supervisor-tool-select') || globalConfig.supervisor_tool || 'claude';
}

async function onSupervisorToolChanged() {
  const tool = supervisorSettingsTool();
  delete modelsByTool[tool];
  setModelSelectLoading(document.getElementById('global-supervisor-model-select'), tool);
  syncSettingsSaveLock();
  await fetchAvailableModels(tool, true);
}

function openSettingsModal(initialTab = 'daemon') {
  fetchAiSwitchStatus();
  const modal = document.getElementById('settings-modal');
  if (!modal) return;

  const savedTool = globalConfig.default_ai_tool || 'agy';
  const savedQaTool = globalConfig.qa_reviewer_tool || 'claude';
  const savedSupTool = globalConfig.supervisor_tool || 'claude';
  setVal('global-tool-select', savedTool);
  setVal('global-qa-tool-select', savedQaTool);
  setVal('global-supervisor-tool-select', savedSupTool);
  setVal('global-mode-select', globalConfig.agent_mode || 'accept-edits');
  setVal('global-effort-select', globalConfig.effort || 'high');
  setChecked('global-interactive-checkbox', globalConfig.interactive !== false);
  setChecked('global-sandbox-checkbox', Boolean(globalConfig.sandbox));
  setChecked('global-skip-permissions-checkbox', Boolean(globalConfig.skip_permissions));
  setVal('global-scan-interval', globalConfig.scan_interval_seconds || 60);
  setVal('global-supervisor-level-select', globalConfig.supervisor_level === 'Z2' ? 'Z2' : 'Z1');
  populateGitIdentityForm();

  // AGP-037: pola trybu/effort/piaskownicy wg możliwości zapisanego narzędzia; lista modeli tylko tego narzędzia.
  const modelSelect = document.getElementById('global-model-select');
  if (modelSelect) modelSelect.innerHTML = '';
  ['global-qa-model-select', 'global-supervisor-model-select'].map(id => document.getElementById(id)).filter(Boolean)
    .forEach(sel => { sel.innerHTML = ''; sel.disabled = true; });
  settingsDesired = { mode: globalConfig.agent_mode, effort: globalConfig.effort };
  if (toolCapabilities[savedTool]) {
    applyToolCapabilities('global', savedTool, settingsDesired.mode, settingsDesired.effort);
    settingsDesired = null;
  }
  populateModelDropdowns();
  if (!modelsByTool[savedTool]) fetchAvailableModels(savedTool, true);
  if (savedQaTool !== savedTool && !modelsByTool[savedQaTool]) fetchAvailableModels(savedQaTool, true);
  if (![savedTool, savedQaTool].includes(savedSupTool) && !modelsByTool[savedSupTool]) fetchAvailableModels(savedSupTool, true);
  populateDaemonSettingsForm();
  switchSettingsTab(initialTab);

  const feedback = document.getElementById('settings-feedback');
  if (feedback) {
    feedback.className = 'feedback-msg hidden';
    feedback.textContent = '';
  }
  const daemonFeedback = document.getElementById('daemon-settings-feedback');
  if (daemonFeedback) {
    daemonFeedback.className = 'feedback-msg hidden';
    daemonFeedback.textContent = '';
  }

  modal.classList.remove('hidden');
}
