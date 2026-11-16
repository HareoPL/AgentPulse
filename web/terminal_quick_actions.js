// Konfigurowalny pasek Szybkich Akcji (zapisywany w Dockerze w .apcfg/quick_actions.json)
const customQaListEl = document.getElementById('custom-quick-actions-list');
const btnAddQuickAction = document.getElementById('btn-add-quick-action');
const qaModal = document.getElementById('quick-action-modal');
const btnCloseQaModal = document.getElementById('btn-close-qa-modal');
const btnCancelQaModal = document.getElementById('btn-cancel-qa-modal');
const btnSaveQaModal = document.getElementById('btn-save-qa-modal');
const qaInputLabel = document.getElementById('qa-input-label');
const qaInputCommand = document.getElementById('qa-input-command');
const qaInputEnter = document.getElementById('qa-input-enter');
let customQuickActions = [];

function renderCustomQuickActions() {
  if (!customQaListEl) return;
  if (!Array.isArray(customQuickActions) || customQuickActions.length === 0) {
    customQaListEl.innerHTML = '<span style="font-size: 11px; color: #64748b; font-style: italic;">Brak własnych skrótów — kliknij [+] obok, aby dodać własny przycisk komendy</span>';
    return;
  }
  let html = '';
  customQuickActions.forEach(function (item, idx) {
    const lbl = item.label || item.command || 'Akcja';
    const cmd = item.command || '';
    const ent = item.enter !== false;
    html += `
      <div class="custom-qa-item" title="Komenda: ${escapeHtml(cmd)}${ent ? ' (Enter)' : ' (wklej bez Enter)'}">
        <button type="button" class="custom-qa-btn" data-qa-idx="${idx}">${escapeHtml(lbl)}</button>
        <button type="button" class="custom-qa-del" data-qa-del="${idx}" title="Usuń ten przycisk">✕</button>
      </div>
    `;
  });
  customQaListEl.innerHTML = html;

  customQaListEl.querySelectorAll('.custom-qa-btn').forEach(function (b) {
    b.addEventListener('click', function () {
      const i = parseInt(this.getAttribute('data-qa-idx'), 10);
      const item = customQuickActions[i];
      if (item && item.command) {
        window.executeTerminalQuickCommand(item.command, item.enter !== false);
      }
    });
  });

  customQaListEl.querySelectorAll('.custom-qa-del').forEach(function (b) {
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      const i = parseInt(this.getAttribute('data-qa-del'), 10);
      if (!isNaN(i)) {
        customQuickActions.splice(i, 1);
        persistCustomQuickActions();
      }
    });
  });
}

function loadCustomQuickActions() {
  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'get_quick_actions' })
  })
    .then(res => res.json())
    .then(data => {
      if (data && Array.isArray(data.actions)) {
        customQuickActions = data.actions;
        try { localStorage.setItem('agentpulse_quick_actions', JSON.stringify(customQuickActions)); } catch (e) {}
        renderCustomQuickActions();
      }
    })
    .catch(() => {
      try {
        const cached = JSON.parse(localStorage.getItem('agentpulse_quick_actions') || '[]');
        if (Array.isArray(cached)) customQuickActions = cached;
      } catch (e) {}
      renderCustomQuickActions();
    });
}

function persistCustomQuickActions() {
  renderCustomQuickActions();
  try { localStorage.setItem('agentpulse_quick_actions', JSON.stringify(customQuickActions)); } catch (e) {}
  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'save_quick_actions', actions: customQuickActions })
  })
    .then(res => res.json())
    .then(data => {
      if (data && Array.isArray(data.actions)) {
        customQuickActions = data.actions;
        renderCustomQuickActions();
      }
    })
    .catch(() => {});
}

function openQaModal() {
  if (!qaModal) return;
  if (qaInputLabel) qaInputLabel.value = '';
  if (qaInputCommand) qaInputCommand.value = '';
  if (qaInputEnter) qaInputEnter.checked = true;
  qaModal.classList.add('open');
  if (qaInputLabel) setTimeout(() => qaInputLabel.focus(), 60);
}

function closeQaModal() {
  if (qaModal) qaModal.classList.remove('open');
  term.focus();
}

function saveQaFromModal() {
  const lbl = qaInputLabel ? qaInputLabel.value.trim() : '';
  const cmd = qaInputCommand ? qaInputCommand.value.trim() : '';
  const ent = qaInputEnter ? Boolean(qaInputEnter.checked) : true;
  if (!lbl || !cmd) {
    alert('Podaj zarówno nazwę przycisku, jak i komendę terminalową.');
    return;
  }
  customQuickActions.push({
    id: 'qa-' + Date.now(),
    label: lbl,
    command: cmd,
    enter: ent
  });
  persistCustomQuickActions();
  closeQaModal();
}

if (btnAddQuickAction) btnAddQuickAction.addEventListener('click', openQaModal);
if (btnCloseQaModal) btnCloseQaModal.addEventListener('click', closeQaModal);
if (btnCancelQaModal) btnCancelQaModal.addEventListener('click', closeQaModal);
if (btnSaveQaModal) btnSaveQaModal.addEventListener('click', saveQaFromModal);
if (qaModal) {
  qaModal.addEventListener('click', function (e) {
    if (e.target === qaModal) closeQaModal();
  });
}
if (qaInputCommand) {
  qaInputCommand.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      e.preventDefault();
      saveQaFromModal();
    }
  });
}
