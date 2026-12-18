const SETTINGS_TABS = ['daemon', 'general', 'git'];

function switchSettingsTab(tabName) {
  const active = SETTINGS_TABS.includes(tabName) ? tabName : 'general';
  SETTINGS_TABS.forEach(name => {
    const btn = document.getElementById(`tab-btn-${name}`);
    const pane = document.getElementById(`settings-tab-pane-${name}`);
    if (btn) btn.classList.toggle('active', name === active);
    if (pane) pane.classList.toggle('hidden', name !== active);
  });
  if (active === 'git') refreshGitIdentity().then(renderGitIdentityWarning);
}

function syncDaemonIntervalFromSlider(val) {
  const numInput = document.getElementById('daemon-poll-interval');
  if (numInput) numInput.value = val;
}

function syncDaemonIntervalFromNumber(val) {
  const slider = document.getElementById('daemon-poll-interval-slider');
  if (slider) slider.value = val;
}

function syncDaemonIdleIntervalFromSlider(val) {
  const numInput = document.getElementById('daemon-idle-poll-interval');
  if (numInput) numInput.value = val;
}

function syncDaemonIdleIntervalFromNumber(val) {
  const slider = document.getElementById('daemon-idle-poll-interval-slider');
  if (slider) slider.value = val;
}

function syncDaemonIdleAfterFromSlider(val) {
  const numInput = document.getElementById('daemon-idle-after');
  if (numInput) numInput.value = val;
}

function syncDaemonIdleAfterFromNumber(val) {
  const slider = document.getElementById('daemon-idle-after-slider');
  if (slider) slider.value = val;
}

function daemonNumberOrDefault(raw, fallback) {
  const candidate = raw ?? fallback;
  const parsed = typeof candidate === 'number' ? candidate : parseInt(candidate, 10);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function onDaemonModeChanged() {}
function onDaemonGlobalPauseChanged() {}

function populateDaemonSettingsForm() {
  const modeVal = daemonState.mode || 'manual';
  const manualRadio = document.getElementById('daemon-mode-manual');
  const autoRadio = document.getElementById('daemon-mode-auto');
  if (modeVal === 'auto') {
    if (autoRadio) autoRadio.checked = true;
  } else {
    if (manualRadio) manualRadio.checked = true;
  }

  setChecked('daemon-global-pause', Boolean(daemonState.global_pause));
  const interval = daemonNumberOrDefault(daemonState.poll_interval_sec, 5);
  setVal('daemon-poll-interval', interval);
  setVal('daemon-poll-interval-slider', Math.min(Math.max(interval, 1), 60));

  const idleInterval = daemonNumberOrDefault(daemonState.idle_poll_interval_sec, 30);
  setVal('daemon-idle-poll-interval', idleInterval);
  setVal('daemon-idle-poll-interval-slider', Math.min(Math.max(idleInterval, 5), 600));

  const idleAfter = daemonNumberOrDefault(daemonState.idle_after_sec, 120);
  setVal('daemon-idle-after', idleAfter);
  setVal('daemon-idle-after-slider', Math.min(Math.max(idleAfter, 0), 3600));

  renderDaemonReposConfigList();
}

function renderDaemonReposConfigList() {
  const container = document.getElementById('daemon-repos-config-list');
  if (!container) return;

  const repos = loadedRepositories || [];
  const products = loadedProducts || [];
  if (repos.length === 0 && products.length === 0) {
    container.innerHTML = '<div class="empty-state">Brak zarejestrowanych repozytoriów</div>';
    updateDaemonConcurrencyEstimate(container);
    return;
  }

  const configuredRepos = daemonState.repositories || {};
  const configuredProducts = daemonState.products || {};
  let html = '';

  const assignedRepoNames = new Set();

  products.forEach((prod) => {
    const prodId = prod.id;
    const prodCfg = configuredProducts[prodId] || {
      enabled: true,
      max_concurrent_agents: 2,
    };
    const prodEnabled = prodCfg.enabled !== false;
    const prodWip = prodCfg.max_concurrent_agents || 2;

    html += `
      <div class="daemon-product-group" data-product="${escapeHtml(prodId)}">
        <div class="daemon-product-header">
          <div class="daemon-product-title">
            <label class="checkbox-label" style="margin: 0;">
              <input type="checkbox" class="daemon-product-enabled" ${prodEnabled ? 'checked' : ''}>
              <span><strong>📦 Produkt: ${escapeHtml(prod.title || prodId)}</strong></span>
            </label>
          </div>
          <div class="daemon-product-controls">
            <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
              WIP produktu:
              <input type="number" class="daemon-product-wip" min="1" max="20" value="${prodWip}">
            </label>
          </div>
        </div>
    `;

    (prod.repos || []).forEach((r) => {
      const repoName = r.name;
      assignedRepoNames.add(repoName);
      const repoCfg = configuredRepos[repoName] || configuredRepos['default'] || {
        enabled: true,
        execution_mode: 'sequential',
      };
      const isEnabled = repoCfg.enabled !== false;
      const execMode = repoCfg.execution_mode || 'sequential';
      const repoLimit = (repoCfg.max_concurrent_agents !== undefined && repoCfg.max_concurrent_agents !== null)
        ? repoCfg.max_concurrent_agents
        : '';
      const domainTag = r.domain ? ` [${escapeHtml(r.domain)}]` : '';

      html += `
        <div class="daemon-repo-row daemon-repo-child" data-repo="${escapeHtml(repoName)}" data-product="${escapeHtml(prodId)}">
          <div class="daemon-repo-name">
            <label class="checkbox-label" style="margin: 0;">
              <input type="checkbox" class="daemon-repo-enabled" ${isEnabled ? 'checked' : ''}>
              <span>${escapeHtml(repoName)}${domainTag}</span>
            </label>
          </div>
          <div class="daemon-repo-controls">
            <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
              Tryb:
              <select class="daemon-repo-select daemon-repo-mode">
                <option value="sequential" ${execMode === 'sequential' ? 'selected' : ''}>sequential (sekwencyjny)</option>
                <option value="worktree" ${execMode === 'worktree' ? 'selected' : ''}>worktree (równoległy)</option>
              </select>
            </label>
            <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
              Limit:
              <input type="text" class="daemon-repo-limit" placeholder="—" value="${escapeHtml(String(repoLimit))}" title="Limit repozytorium (puste lub — oznacza tylko limit WIP produktu)">
            </label>
          </div>
        </div>
      `;
    });

    html += `</div>`;
  });

  const standaloneRepos = repos.filter(r => !assignedRepoNames.has(r.name));
  if (standaloneRepos.length > 0 && products.length > 0) {
    html += `<div style="font-size: 0.85rem; font-weight: 600; color: var(--text-muted); margin: 0.5rem 0 0.25rem 0;">Repozytoria samodzielne (spoza produktów):</div>`;
  }

  standaloneRepos.forEach((r) => {
    const repoName = r.name;
    const repoCfg = configuredRepos[repoName] || configuredRepos['default'] || {
      enabled: true,
      execution_mode: 'sequential',
      max_concurrent_agents: 1,
    };
    const isEnabled = repoCfg.enabled !== false;
    const execMode = repoCfg.execution_mode || 'sequential';
    const maxAgents = repoCfg.max_concurrent_agents || 1;

    html += `
      <div class="daemon-repo-row" data-repo="${escapeHtml(repoName)}">
        <div class="daemon-repo-name">
          <label class="checkbox-label" style="margin: 0;">
            <input type="checkbox" class="daemon-repo-enabled" ${isEnabled ? 'checked' : ''}>
            <span><strong>${escapeHtml(repoName)}</strong></span>
          </label>
        </div>
        <div class="daemon-repo-controls">
          <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
            Tryb:
            <select class="daemon-repo-select daemon-repo-mode">
              <option value="sequential" ${execMode === 'sequential' ? 'selected' : ''}>sequential (sekwencyjny)</option>
              <option value="worktree" ${execMode === 'worktree' ? 'selected' : ''}>worktree (równoległy)</option>
            </select>
          </label>
          <label style="font-size: 0.8rem; display: flex; align-items: center; gap: 0.35rem;">
            Max agentów:
            <input type="number" class="daemon-repo-limit" min="1" max="10" value="${maxAgents}">
          </label>
        </div>
      </div>
    `;
  });

  container.innerHTML = html;
  attachMergeGateModeSelects(container);
  bindDaemonConcurrencyEstimateListeners(container);
  updateDaemonConcurrencyEstimate(container);
}

function bindDaemonConcurrencyEstimateListeners(container) {
  if (!container || container.dataset.guardEstimateBound === '1') return;
  container.dataset.guardEstimateBound = '1';
  const recalc = () => updateDaemonConcurrencyEstimate(container);
  container.addEventListener('input', recalc);
  container.addEventListener('change', recalc);
}

function updateDaemonConcurrencyEstimate(container) {
  if (!window.RuntimeGuard || typeof window.RuntimeGuard.renderConcurrencyEstimate !== 'function') return;
  const health = typeof lastRuntimeHealth !== 'undefined' ? lastRuntimeHealth : window.RuntimeGuard.getLastHealth();
  window.RuntimeGuard.renderConcurrencyEstimate(health, container || document.getElementById('daemon-repos-config-list'));
}

async function saveDaemonSettings(event) {
  event.preventDefault();
  const feedback = document.getElementById('daemon-settings-feedback');
  const saveBtn = document.getElementById('btn-save-daemon-settings');

  const modeAuto = document.getElementById('daemon-mode-auto')?.checked;
  const mode = modeAuto ? 'auto' : 'manual';
  const globalPause = isChecked('daemon-global-pause');
  const pollInterval = daemonNumberOrDefault(getVal('daemon-poll-interval'), 5);
  const idlePollInterval = daemonNumberOrDefault(getVal('daemon-idle-poll-interval'), 30);
  const idleAfter = daemonNumberOrDefault(getVal('daemon-idle-after'), 120);

  const productGroups = document.querySelectorAll('.daemon-product-group');
  const productsConfig = {};
  productGroups.forEach((group) => {
    const prodId = group.getAttribute('data-product');
    if (!prodId) return;
    const enabled = group.querySelector('.daemon-product-enabled')?.checked ?? true;
    const wip = parseInt(group.querySelector('.daemon-product-wip')?.value, 10) || 2;
    productsConfig[prodId] = {
      enabled: enabled,
      max_concurrent_agents: wip,
    };
  });

  const repoRows = document.querySelectorAll('.daemon-repo-row');
  const reposConfig = {};
  repoRows.forEach((row) => {
    const repoName = row.getAttribute('data-repo');
    if (!repoName) return;
    const enabled = row.querySelector('.daemon-repo-enabled')?.checked ?? true;
    const execMode = row.querySelector('.daemon-repo-mode')?.value || 'sequential';
    const limitRaw = row.querySelector('.daemon-repo-limit')?.value?.trim();
    let limit = null;
    if (limitRaw && limitRaw !== '—' && limitRaw !== '-') {
      const parsed = parseInt(limitRaw, 10);
      if (!isNaN(parsed) && parsed >= 1) limit = parsed;
    }
    const isChild = row.classList.contains('daemon-repo-child');
    if (!isChild && limit === null) limit = 1;

    reposConfig[repoName] = {
      enabled: enabled,
      execution_mode: execMode,
      max_concurrent_agents: limit,
    };
  });

  const payload = {
    mode: mode,
    global_pause: globalPause,
    poll_interval_sec: pollInterval,
    idle_poll_interval_sec: idlePollInterval,
    idle_after_sec: idleAfter,
    products: productsConfig,
    repositories: reposConfig,
  };

  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = 'Zapisywanie...';
  }

  try {
    const res = await fetch('/api/daemon/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify(payload),
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    if (feedback) {
      feedback.className = 'feedback-msg alert-success';
      feedback.textContent = '✅ Konfiguracja demona została pomyślnie zaktualizowana!';
      feedback.classList.remove('hidden');
    }

    await fetchDaemonStatus();

    setTimeout(() => {
      closeSettingsModal();
    }, 1200);
  } catch (err) {
    console.error('Błąd zapisu konfiguracji demona:', err);
    if (feedback) {
      feedback.className = 'feedback-msg error';
      feedback.textContent = `Błąd zapisu: ${err.message}`;
      feedback.classList.remove('hidden');
    }
  } finally {
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = '💾 Zapisz konfigurację demona';
    }
  }
}

function closeSettingsModal() {
  const modal = document.getElementById('settings-modal');
  if (modal) modal.classList.add('hidden');
}

function handleSettingsBackdropClick(event) {
  if (event.target.id === 'settings-modal') {
    closeSettingsModal();
  }
}
