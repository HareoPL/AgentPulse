async function onGlobalToolChanged() {
  const tool = getVal('global-tool-select') || 'agy';
  // AGP-037: natychmiastowe wyczyszczenie i blokada listy — bez modeli poprzedniego narzędzia.
  settingsDesired = { mode: getVal('global-mode-select'), effort: getVal('global-effort-select') };
  delete modelsByTool[tool];
  setModelSelectLoading(document.getElementById('global-model-select'), tool);
  syncSettingsSaveLock();
  if (toolCapabilities[tool]) {
    applyToolCapabilities('global', tool, settingsDesired.mode, settingsDesired.effort);
  }
  await fetchAvailableModels(tool, true);
}

function settingsTool() {
  return getVal('global-tool-select') || globalConfig.default_ai_tool || 'agy';
}

function qaSettingsTool() {
  return getVal('global-qa-tool-select') || globalConfig.qa_reviewer_tool || 'claude';
}

function plannerTool() {
  return globalConfig.default_ai_tool || 'agy';
}

async function fetchAvailableModels(tool, updateStatus = true) {
  const selectedTool = tool || settingsTool();
  const seq = ++modelsRequestSeq;
  latestModelsSeqByTool[selectedTool] = seq;
  const statusEl = document.getElementById('models-fetch-status');
  // AGP-225 / AGP-226: przyciski i listy modeli selektora głównego, recenzenta QA i Zarządcy.
  const fetchButtons = ['btn-fetch-models', 'btn-fetch-qa-models', 'btn-fetch-supervisor-models']
    .map(id => document.getElementById(id)).filter(Boolean);
  fetchButtons.forEach(btn => { btn.disabled = true; });
  [[settingsTool(), 'global-model-select'], [qaSettingsTool(), 'global-qa-model-select'],
    [supervisorSettingsTool(), 'global-supervisor-model-select']].forEach(([tool, id]) => {
    if (selectedTool === tool) setModelSelectLoading(document.getElementById(id), selectedTool);
  });
  syncSettingsSaveLock();
  if (statusEl && updateStatus) {
    statusEl.textContent = `Wczytywanie modeli dla ${selectedTool}…`;
    statusEl.style.color = 'var(--text-muted)';
  }

  try {
    const res = await fetch(`/api/models/available?tool=${encodeURIComponent(selectedTool)}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    // Odpowiedź starszego żądania dla tego narzędzia jest ignorowana (licznik żądań).
    if (latestModelsSeqByTool[selectedTool] !== seq) return;
    if (data.status === 'ok' && Array.isArray(data.models)) {
      const respTool = data.cli_tool || selectedTool;
      modelsByTool[respTool] = data.models;
      if (data.capabilities) toolCapabilities[respTool] = data.capabilities;
      availableModelsList = modelsByTool[plannerTool()] || [];
      if (respTool === settingsTool()) {
        const desired = settingsDesired || {};
        applyToolCapabilities('global', respTool, desired.mode, desired.effort);
        settingsDesired = null;
      }
      if (respTool === plannerTool()) applyToolCapabilities('planner', respTool);
      populateModelDropdowns();
      if (statusEl && updateStatus && seq === modelsRequestSeq) {
        statusEl.textContent = describeModelsSource(data.source, data.models.length, respTool);
        statusEl.style.color = String(data.source || '').startsWith('static') ? 'var(--text-muted)' : 'var(--accent-green)';
      }
    }
  } catch (err) {
    console.error('Błąd pobierania modeli:', err);
    if (latestModelsSeqByTool[selectedTool] !== seq) return;
    if (!modelsByTool[selectedTool]) modelsByTool[selectedTool] = FALLBACK_MODELS[selectedTool] || [];
    populateModelDropdowns();
    if (statusEl && updateStatus) {
      statusEl.textContent = `Błąd pobierania modeli dla ${selectedTool}: ${err.message} — lista awaryjna`;
      statusEl.style.color = 'var(--accent-red)';
    }
  } finally {
    if (seq === modelsRequestSeq) fetchButtons.forEach(btn => { btn.disabled = false; });
    syncSettingsSaveLock();
  }
}

// AGP-031: uczciwy opis pochodzenia listy modeli (pole `source` z /api/models/available).
function describeModelsSource(source, count, tool) {
  const base = String(source || 'static').split('+')[0];
  const withConfig = String(source || '').includes('+config') ? ' + extra_models z konfiguracji' : '';
  if (base === 'api') return `✓ Pobrano ${count} modeli z Anthropic API${withConfig}`;
  if (base === 'cli') return `✓ Pobrano ${count} modeli z \`${tool} models\`${withConfig}`;
  if (tool === 'claude') return `Lista wbudowana (aliasy + rodzina 5.x)${withConfig} — ${count} modeli`;
  return `Lista wbudowana dla ${tool}${withConfig} — ${count} modeli`;
}

function setModelSelectLoading(selectEl, tool) {
  if (!selectEl) return;
  selectEl.innerHTML = '';
  const opt = document.createElement('option');
  opt.value = '';
  opt.textContent = `Wczytywanie modeli dla ${tool}…`;
  selectEl.appendChild(opt);
  selectEl.disabled = true;
}

// AGP-037: lista wyłącznie modeli danego narzędzia; zapisany model tylko, gdy należy do tego narzędzia.
function fillModelSelect(selectEl, tool, preferred) {
  if (!selectEl) return;
  const models = modelsByTool[tool];
  if (!models) {
    setModelSelectLoading(selectEl, tool);
    return;
  }
  const appendOption = (id, label) => {
    const opt = document.createElement('option');
    opt.value = id;
    opt.textContent = label;
    selectEl.appendChild(opt);
  };
  selectEl.innerHTML = '';
  models.forEach(m => appendOption(m.id, m.name ? `${m.name} (${m.id})` : m.id));
  const savedVal = tool === (globalConfig.default_ai_tool || 'agy') ? globalConfig.default_model : '';
  const wanted = [preferred, savedVal].find(v => v && models.some(m => m.id === v));
  if (wanted) {
    selectEl.value = wanted;
  } else if (savedVal) {
    // Zapisany model TEGO narzędzia spoza listy: jawnie zamiast cichej podmiany (AGP-031).
    appendOption(savedVal, `${savedVal} (zapisany, niezweryfikowany)`);
    selectEl.value = savedVal;
  } else if (models.length > 0) {
    selectEl.value = models[0].id;
  }
  selectEl.disabled = false;
}

// AGP-225 / AGP-226: lista modeli recenzenta QA albo Zarządcy z pustą opcją domyślną (bez --model).
function fillQaModelSelect(selectEl, tool, preferred, savedTool = globalConfig.qa_reviewer_tool || 'claude',
  savedModel = globalConfig.qa_reviewer_model || '') {
  if (!selectEl) return;
  const models = modelsByTool[tool];
  if (!models) {
    setModelSelectLoading(selectEl, tool);
    return;
  }
  const appendOption = (id, label) => {
    const opt = document.createElement('option');
    opt.value = id;
    opt.textContent = label;
    selectEl.appendChild(opt);
  };
  const items = models
    .map(m => (typeof m === 'string' ? { id: m, name: '' } : { id: m && m.id ? m.id : '', name: (m && m.name) || '' }))
    .filter(m => m.id);
  selectEl.innerHTML = '';
  appendOption('', 'Domyślny model narzędzia (bez --model)');
  items.forEach(m => appendOption(m.id, m.name ? `${m.name} (${m.id})` : m.id));
  const savedVal = tool === savedTool ? savedModel : '';
  const desired = preferred !== undefined ? preferred : savedVal;
  if (!desired) {
    selectEl.value = '';
  } else if (items.some(m => m.id === desired)) {
    selectEl.value = desired;
  } else {
    appendOption(desired, `${desired} (zapisany, niezweryfikowany)`);
    selectEl.value = desired;
  }
  selectEl.disabled = false;
}

function populateModelDropdowns() {
  const globalSelect = document.getElementById('global-model-select');
  const qaSelect = document.getElementById('global-qa-model-select');
  const supSelect = document.getElementById('global-supervisor-model-select');
  const plannerSelect = document.getElementById('planner-model-select');
  fillModelSelect(globalSelect, settingsTool(), globalSelect && !globalSelect.disabled ? globalSelect.value : '');
  fillQaModelSelect(qaSelect, qaSettingsTool(), qaSelect && !qaSelect.disabled ? qaSelect.value : undefined);
  fillQaModelSelect(supSelect, supervisorSettingsTool(), supSelect && !supSelect.disabled ? supSelect.value : undefined,
    globalConfig.supervisor_tool || 'claude', globalConfig.supervisor_model || '');
  fillModelSelect(plannerSelect, plannerTool(), plannerSelect && !plannerSelect.disabled ? plannerSelect.value : '');
  updateEffortState('global');
  updateEffortState('planner');
  syncSettingsSaveLock();
}

function syncSettingsSaveLock() {
  const saveBtn = document.getElementById('btn-save-settings');
  const modelSelect = document.getElementById('global-model-select');
  const qaModelSelect = document.getElementById('global-qa-model-select');
  const supModelSelect = document.getElementById('global-supervisor-model-select');
  if (!saveBtn || saveBtn.textContent === 'Zapisywanie...') return;
  const mainLoading = Boolean(modelSelect && modelSelect.disabled);
  const qaLoading = Boolean(qaModelSelect && qaModelSelect.disabled);
  const supLoading = Boolean(supModelSelect && supModelSelect.disabled);
  const loading = mainLoading || qaLoading || supLoading;
  saveBtn.disabled = loading;
  const waitTool = mainLoading ? settingsTool() : (qaLoading ? qaSettingsTool() : supervisorSettingsTool());
  saveBtn.title = loading ? `Poczekaj na wczytanie modeli dla ${waitTool}` : '';
}

function rebuildOptions(selectEl, items, value) {
  if (!selectEl) return;
  selectEl.innerHTML = '';
  items.forEach(([val, label]) => {
    const opt = document.createElement('option');
    opt.value = val;
    opt.textContent = label;
    selectEl.appendChild(opt);
  });
  selectEl.value = value;
}

// AGP-037: tryby, effort, piaskownica i etykieta trybu interaktywnego z `capabilities` narzędzia.
function applyToolCapabilities(prefix, tool, desiredMode, desiredEffort) {
  const caps = toolCapabilities[tool];
  if (!caps) return;
  const modeSel = document.getElementById(`${prefix}-mode-select`);
  const effortSel = document.getElementById(`${prefix}-effort-select`);
  const wantedMode = desiredMode !== undefined ? desiredMode : (modeSel ? modeSel.value : globalConfig.agent_mode);
  const wantedEffort = desiredEffort !== undefined ? desiredEffort : (effortSel ? effortSel.value : globalConfig.effort);
  const mode = caps.modes.find(m => m.value === wantedMode || m.flag === wantedMode);
  rebuildOptions(modeSel, caps.modes.map(m => [m.value, m.label]), mode ? mode.value : caps.default_mode);
  const effort = caps.effort_levels.includes(wantedEffort) ? wantedEffort : caps.default_effort;
  rebuildOptions(effortSel, caps.effort_levels.map(l => [l, EFFORT_LABELS[l] || l]), effort);

  if (prefix === 'global') {
    const flagEl = document.getElementById('global-mode-flag');
    if (flagEl) flagEl.textContent = caps.mode_flag;
    const interactiveEl = document.getElementById('global-interactive-label');
    if (interactiveEl) interactiveEl.textContent = caps.interactive_label;
    const sandbox = document.getElementById('global-sandbox-checkbox');
    const label = sandbox ? sandbox.closest('label') : null;
    if (sandbox) sandbox.disabled = !caps.sandbox;
    if (label) {
      label.classList.toggle('is-unsupported', !caps.sandbox);
      label.setAttribute('data-tooltip', caps.sandbox
        ? 'Izolacja piaskownicy (--sandbox): uruchamia agenta w restrykcyjnej piaskownicy z ograniczeniami uprawnień terminala.'
        : `${tool} nie ma flagi --sandbox (specyfikacja ${tool} --help) — opcja nie jest przekazywana do tego narzędzia.`);
    }
  }
  updateEffortState(prefix);
}

function effortLevelInModel(caps, model) {
  if (!caps || !caps.effort_in_model || !model) return null;
  const levels = [...caps.effort_levels].sort((a, b) => b.length - a.length);
  const match = String(model).toLowerCase().match(new RegExp(`-(${levels.join('|')})$`));
  return match ? match[1] : null;
}

// AGP-037: agy z modelem `-low|-medium|-high…` — poziom z modelu, pole effort nieaktywne (bez --effort).
function updateEffortState(prefix) {
  const tool = prefix === 'global' ? settingsTool() : plannerTool();
  const effortSel = document.getElementById(`${prefix}-effort-select`);
  const hint = document.getElementById(`${prefix}-effort-hint`);
  const level = effortLevelInModel(toolCapabilities[tool], getVal(`${prefix}-model-select`));
  if (effortSel) effortSel.disabled = Boolean(level);
  if (hint) {
    hint.textContent = level ? `Poziom zawarty w modelu: ${level} (flaga --effort nie jest przekazywana)` : '';
    hint.classList.toggle('hidden', !level);
  }
}

async function saveGlobalSettings(event) {
  event.preventDefault();
  const feedback = document.getElementById('settings-feedback');
  const saveBtn = document.getElementById('btn-save-settings');

  const payload = {
    default_ai_tool: getVal('global-tool-select') || 'agy',
    default_model: getVal('global-model-select') || 'gemini-3.8-flash-high',
    agent_mode: getVal('global-mode-select') || 'accept-edits',
    effort: getVal('global-effort-select') || 'high',
    interactive: isChecked('global-interactive-checkbox'),
    sandbox: isChecked('global-sandbox-checkbox'),
    skip_permissions: isChecked('global-skip-permissions-checkbox'),
    scan_interval_seconds: parseInt(getVal('global-scan-interval'), 10) || 60,
    supervisor_level: getVal('global-supervisor-level-select') === 'Z2' ? 'Z2' : 'Z1',
    qa_reviewer_tool: getVal('global-qa-tool-select') || 'claude',
    qa_reviewer_model: getVal('global-qa-model-select') || '',
    supervisor_tool: getVal('global-supervisor-tool-select') || 'claude',
    supervisor_model: getVal('global-supervisor-model-select') || '',
  };

  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = 'Zapisywanie...';
  }

  try {
    const res = await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify(payload),
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    globalConfig = { ...globalConfig, ...data.config };
    localStorage.setItem('agentpulse_ai_tool', globalConfig.default_ai_tool);
    availableModelsList = modelsByTool[plannerTool()] || [];
    populateModelDropdowns();
    if (data.ai_switch) renderAiSwitch(data.ai_switch);
    const switchState = data.ai_switch ? data.ai_switch.state : 'idle';
    const restart = data.supervisor_restart || null;  // AGP-048 / AGP-226: zmiana poziomu, narzędzia albo modelu Zarządcy

    if (feedback) {
      const failed = switchState === 'failed' || (restart && restart.ok === false);
      feedback.className = `feedback-msg ${failed ? 'error' : 'alert-success'}`;
      feedback.textContent = (switchState === 'idle'
        ? '✅ Konfiguracja została pomyślnie zapisana!'
        : `✅ Konfiguracja zapisana. ${data.ai_switch.message || ''}`) + (restart ? ` ${restart.message || ''}` : '');
      feedback.classList.remove('hidden');
      if (switchState === 'idle' && !restart) {
        setTimeout(() => {
          closeSettingsModal();
        }, 1200);
      }
    }
  } catch (err) {
    console.error('Błąd zapisu konfiguracji:', err);
    if (feedback) {
      feedback.className = 'feedback-msg error';
      feedback.textContent = `Błąd zapisu: ${err.message}`;
      feedback.classList.remove('hidden');
    }
  } finally {
    if (saveBtn) {
      saveBtn.textContent = '💾 Zapisz konfigurację';
      saveBtn.disabled = false;
      syncSettingsSaveLock();
    }
  }
}

function syncPlannerSubrepoVisibility(projectName) {
  const subrepoGroup = document.getElementById('planner-subrepo-group');
  const subrepoSelect = document.getElementById('planner-subrepo-select');
  if (!subrepoGroup || !subrepoSelect) return;

  const products = loadedProducts || [];
  const prod = products.find(p => p.id === projectName || p.title === projectName);

  if (prod && Array.isArray(prod.repos) && prod.repos.length > 1) {
    subrepoGroup.classList.remove('hidden');
    let optsHtml = '<option value="wszystkie">Cały projekt</option>';
    prod.repos.forEach(r => {
      const tag = r.domain ? ` [${escapeHtml(r.domain)}]` : '';
      optsHtml += `<option value="${escapeHtml(r.name)}">${escapeHtml(r.name)}${tag}</option>`;
    });
    subrepoSelect.innerHTML = optsHtml;
  } else {
    subrepoGroup.classList.add('hidden');
    subrepoSelect.innerHTML = '<option value="wszystkie">Cały projekt</option>';
  }
}

function onPlannerProjectChanged() {
  const select = document.getElementById('planner-repo-select');
  const projName = select ? select.value.trim() : 'AgentPulse';
  syncPlannerSubrepoVisibility(projName);
  loadIdeasForSelectedRepo();
}

function onPlannerSubrepoChanged() {
  loadIdeasForSelectedRepo();
}
