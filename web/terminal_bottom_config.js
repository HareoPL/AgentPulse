// Zarządzanie konfiguracją dodatkową terminala i modalem przycisków stopki (AGP-090)
const chkHideSpacesBar = document.getElementById('chk-hide-spaces-bar');
const btnOpenBottomButtonsModal = document.getElementById('btn-open-bottom-buttons-modal');
const bottomButtonsModal = document.getElementById('bottom-buttons-modal');
const btnCloseBbModal = document.getElementById('btn-close-bb-modal');
const btnCloseBbModalFooter = document.getElementById('bb-btn-close');
const btnResetBbDefaults = document.getElementById('bb-btn-reset-defaults');
const bbItemsList = document.getElementById('bb-items-list');
const bbFormTitle = document.getElementById('bb-form-title');
const bbInputEditId = document.getElementById('bb-input-edit-id');
const bbInputLabel = document.getElementById('bb-input-label');
const bbInputKind = document.getElementById('bb-input-kind');
const bbInputCommand = document.getElementById('bb-input-command');
const bbCommandGroup = document.getElementById('bb-command-group');
const bbInputVariant = document.getElementById('bb-input-variant');
const bbInputTitle = document.getElementById('bb-input-title');
const bbInputEnter = document.getElementById('bb-input-enter');
const bbEnterGroup = document.getElementById('bb-enter-group');
const bbBtnSaveItem = document.getElementById('bb-btn-save-item');
const bbBtnCancelEdit = document.getElementById('bb-btn-cancel-edit');

function saveTerminalUiConfigToServer(payload) {
  const bodyPayload = payload || {
    hide_spaces_bar: terminalUiConfig.hide_spaces_bar,
    bottom_actions: terminalUiConfig.bottom_actions
  };
  cacheTerminalUiConfig();

  fetch('/api/terminal/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(bodyPayload)
  })
    .then(res => res.json())
    .then(data => {
      if (data && data.status === 'ok' && data.config) {
        terminalUiConfig = data.config;
        cacheTerminalUiConfig();
        applyTerminalUiConfig();
        if (bottomButtonsModal && (bottomButtonsModal.classList.contains('open') || bottomButtonsModal.classList.contains('active'))) {
          renderModalActionsList();
        }
      } else {
        console.warn('Serwer odrzucił konfigurację terminala:', data);
      }
    })
    .catch(err => {
      console.error('Błąd zapisu konfiguracji terminala:', err);
    });
}

function loadTerminalUiConfigFromServer() {
  fetch('/api/terminal/config')
    .then(res => res.json())
    .then(data => {
      if (data && data.status === 'ok' && data.config) {
        terminalUiConfig = data.config;
        cacheTerminalUiConfig();
        applyTerminalUiConfig();
      }
    })
    .catch(err => {
      console.warn('Nie udało się pobrać konfiguracji terminala:', err);
    });
}

function applyTerminalUiConfig() {
  if (chkHideSpacesBar) {
    chkHideSpacesBar.checked = Boolean(terminalUiConfig.hide_spaces_bar);
  }
  if (spacesBarContainer) {
    if (terminalUiConfig.hide_spaces_bar) {
      spacesBarContainer.style.display = 'none';
    } else {
      renderSpacesList();
    }
  }
  renderBottomActions();
  refitTerminal();
}

if (chkHideSpacesBar) {
  chkHideSpacesBar.checked = Boolean(terminalUiConfig.hide_spaces_bar);
  chkHideSpacesBar.addEventListener('change', function () {
    terminalUiConfig.hide_spaces_bar = Boolean(chkHideSpacesBar.checked);
    if (spacesBarContainer) {
      if (terminalUiConfig.hide_spaces_bar) {
        spacesBarContainer.style.display = 'none';
      } else {
        renderSpacesList();
      }
    }
    refitTerminal();
    saveTerminalUiConfigToServer();
  });
}

function resetActionForm() {
  if (bbInputEditId) bbInputEditId.value = '';
  if (bbInputLabel) bbInputLabel.value = '';
  if (bbInputKind) bbInputKind.value = 'command';
  if (bbInputCommand) bbInputCommand.value = '';
  if (bbInputVariant) bbInputVariant.value = 'default';
  if (bbInputTitle) bbInputTitle.value = '';
  if (bbInputEnter) bbInputEnter.checked = true;
  if (bbFormTitle) bbFormTitle.textContent = 'Dodaj nowy przycisk:';
  if (bbBtnCancelEdit) bbBtnCancelEdit.style.display = 'none';
  updateKindFields();
}

function updateKindFields() {
  if (!bbInputKind) return;
  const kind = bbInputKind.value;
  if (kind === 'command') {
    if (bbCommandGroup) bbCommandGroup.style.display = 'block';
    if (bbEnterGroup) bbEnterGroup.style.display = 'block';
  } else {
    if (bbCommandGroup) bbCommandGroup.style.display = 'none';
    if (bbEnterGroup) bbEnterGroup.style.display = 'none';
    if (!bbInputEditId || !bbInputEditId.value) {
      bbInputVariant.value = (kind === 'ctrl_c') ? 'danger' : 'action';
    }
  }
}
if (bbInputKind) bbInputKind.addEventListener('change', updateKindFields);

function renderModalActionsList() {
  if (!bbItemsList) return;
  const actions = Array.isArray(terminalUiConfig.bottom_actions)
    ? terminalUiConfig.bottom_actions
    : [];

  if (actions.length === 0) {
    bbItemsList.innerHTML = '<div style="font-size: 11px; color: #64748b; font-style: italic; padding: 8px;">Brak zdefiniowanych przycisków stopki.</div>';
    return;
  }

  let html = '';
  actions.forEach((item, idx) => {
    const isFirst = idx === 0;
    const isLast = idx === actions.length - 1;
    const kindBadge = item.kind === 'ctrl_c' ? '<span class="badge badge-warning" style="font-size: 10px;">Ctrl+C</span>'
      : (item.kind === 'restart_pty' ? '<span class="badge badge-clean" style="font-size: 10px;">Restart</span>'
      : '<span class="badge" style="background: #1e293b; color: #94a3b8; font-size: 10px;">cmd</span>');

    html += `
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; background: #131d2e; border: 1px solid #1e293b; border-radius: 6px; padding: 6px 10px;">
        <div style="display: flex; align-items: center; gap: 8px; flex: 1; overflow: hidden;">
          <span style="font-weight: 600; font-size: 12px; color: #f1f5f9; white-space: nowrap;">${escapeHtml(item.label)}</span>
          ${kindBadge}
          ${item.command ? `<code style="font-size: 10px; color: #94a3b8; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 200px;">${escapeHtml(item.command)}</code>` : ''}
        </div>
        <div style="display: flex; align-items: center; gap: 4px; flex-shrink: 0;">
          <button type="button" class="btn-ctx-pill" onclick="window.moveBottomAction(${idx}, -1)" ${isFirst ? 'disabled style="opacity:0.3; cursor:not-allowed;"' : ''} title="Przesuń w górę">▲</button>
          <button type="button" class="btn-ctx-pill" onclick="window.moveBottomAction(${idx}, 1)" ${isLast ? 'disabled style="opacity:0.3; cursor:not-allowed;"' : ''} title="Przesuń w dół">▼</button>
          <button type="button" class="btn-ctx-pill" onclick="window.editBottomAction(${idx})" title="Edytuj">✏️</button>
          <button type="button" class="btn-ctx-pill" onclick="window.deleteBottomAction(${idx})" style="color: #f87171;" title="Usuń">🗑️</button>
        </div>
      </div>
    `;
  });
  bbItemsList.innerHTML = html;
}

window.moveBottomAction = function (index, direction) {
  const target = index + direction;
  if (target < 0 || target >= terminalUiConfig.bottom_actions.length) return;
  const temp = terminalUiConfig.bottom_actions[index];
  terminalUiConfig.bottom_actions[index] = terminalUiConfig.bottom_actions[target];
  terminalUiConfig.bottom_actions[target] = temp;
  saveTerminalUiConfigToServer();
  renderModalActionsList();
  renderBottomActions();
  refitTerminal();
};

window.editBottomAction = function (index) {
  const item = terminalUiConfig.bottom_actions[index];
  if (!item) return;
  bbInputEditId.value = item.id || '';
  bbInputLabel.value = item.label || '';
  bbInputKind.value = item.kind || 'command';
  bbInputCommand.value = item.command || '';
  bbInputVariant.value = item.variant || 'default';
  bbInputTitle.value = item.title || '';
  bbInputEnter.checked = item.enter !== false;
  bbFormTitle.textContent = `Edytuj przycisk: ${item.label}`;
  bbBtnCancelEdit.style.display = 'inline-block';
  updateKindFields();
  bbInputLabel.focus();
};

window.deleteBottomAction = function (index) {
  terminalUiConfig.bottom_actions.splice(index, 1);
  saveTerminalUiConfigToServer();
  renderModalActionsList();
  renderBottomActions();
  refitTerminal();
};

function openBottomButtonsModal() {
  if (!bottomButtonsModal) return;
  resetActionForm();
  renderModalActionsList();
  bottomButtonsModal.classList.add('open');
  bottomButtonsModal.classList.add('active');
}

function closeBottomButtonsModal() {
  if (!bottomButtonsModal) return;
  bottomButtonsModal.classList.remove('open');
  bottomButtonsModal.classList.remove('active');
  term.focus();
}

if (btnOpenBottomButtonsModal) btnOpenBottomButtonsModal.addEventListener('click', openBottomButtonsModal);
if (btnCloseBbModal) btnCloseBbModal.addEventListener('click', closeBottomButtonsModal);
if (btnCloseBbModalFooter) btnCloseBbModalFooter.addEventListener('click', closeBottomButtonsModal);
if (bbBtnCancelEdit) bbBtnCancelEdit.addEventListener('click', resetActionForm);

if (btnResetBbDefaults) {
  btnResetBbDefaults.addEventListener('click', function () {
    saveTerminalUiConfigToServer({ reset_defaults: true });
    resetActionForm();
  });
}

if (bbBtnSaveItem) {
  bbBtnSaveItem.addEventListener('click', function () {
    const label = bbInputLabel.value.trim();
    if (!label) {
      alert('Wpisz etykietę przycisku.');
      bbInputLabel.focus();
      return;
    }
    const kind = bbInputKind.value;
    const command = bbInputCommand.value.trim();
    if (kind === 'command' && !command) {
      alert('Wpisz polecenie terminalowe dla typu command.');
      bbInputCommand.focus();
      return;
    }
    const variant = bbInputVariant.value;
    const title = bbInputTitle.value.trim() || label;
    const enter = Boolean(bbInputEnter.checked);
    const editId = bbInputEditId.value.trim();

    if (editId) {
      const idx = terminalUiConfig.bottom_actions.findIndex(a => a.id === editId);
      if (idx !== -1) {
        terminalUiConfig.bottom_actions[idx] = {
          id: editId,
          label,
          kind,
          command: kind === 'command' ? command : '',
          enter: kind === 'command' ? enter : false,
          variant,
          title
        };
      }
    } else {
      const slug = label.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'action';
      let cand = slug;
      let counter = 1;
      const existing = new Set(terminalUiConfig.bottom_actions.map(a => a.id));
      while (existing.has(cand)) {
        cand = `${slug}-${counter++}`;
      }
      terminalUiConfig.bottom_actions.push({
        id: cand,
        label,
        kind,
        command: kind === 'command' ? command : '',
        enter: kind === 'command' ? enter : false,
        variant,
        title
      });
    }

    saveTerminalUiConfigToServer();
    resetActionForm();
    renderModalActionsList();
    renderBottomActions();
    refitTerminal();
  });
}

if (bottomButtonsModal) {
  bottomButtonsModal.addEventListener('click', function (e) {
    if (e.target === bottomButtonsModal) closeBottomButtonsModal();
  });
}
