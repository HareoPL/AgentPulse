// Logika wysuwanego bocznego panelu narzędzi (Right Drawer) — automatyczne chowanie po kliknięciu akcji
const drawer = document.getElementById('terminal-drawer');
const drawerOverlay = document.getElementById('terminal-drawer-overlay');
const btnToggleDrawer = document.getElementById('btn-toggle-drawer');
const drawerEdgeTab = document.getElementById('drawer-edge-tab');
const btnCloseDrawer = document.getElementById('btn-close-drawer');

function openDrawer() {
  if (drawer) drawer.classList.add('open');
  if (drawerOverlay) drawerOverlay.classList.add('active');
}

function closeDrawer() {
  if (drawer) drawer.classList.remove('open');
  if (drawerOverlay) drawerOverlay.classList.remove('active');
  term.focus();
}

function toggleDrawer() {
  if (drawer && drawer.classList.contains('open')) {
    closeDrawer();
  } else {
    openDrawer();
  }
}

if (btnToggleDrawer) btnToggleDrawer.addEventListener('click', toggleDrawer);
if (drawerEdgeTab) drawerEdgeTab.addEventListener('click', toggleDrawer);
if (btnCloseDrawer) btnCloseDrawer.addEventListener('click', closeDrawer);
if (drawerOverlay) drawerOverlay.addEventListener('click', closeDrawer);

// Automatyczne chowanie panelu po kliknięciu dowolnego przycisku funkcyjnego z data-autoclose="1"
document.querySelectorAll('[data-autoclose="1"]').forEach(btn => {
  btn.addEventListener('click', function () {
    setTimeout(closeDrawer, 80);
  });
});

if (btnTabRebalance) {
  btnTabRebalance.addEventListener('click', function () {
    if (getCurrentSpaceIsSplit()) {
      sendLayout('disperse-tabs');
    } else {
      sendLayout('rebalance');
    }
  });
}
if (btnTabZoom) btnTabZoom.addEventListener('click', () => sendLayout('zoom'));
if (btnAddTab) btnAddTab.addEventListener('click', () => window.createNewTab());

// Obsługa przycisków szybkich poleceń i dolnych stałych przycisków:
// target: '' powoduje użycie focused_pane_id w Herdr (dokładnie tego podzielonego okna/kafelka, gdzie ostatnio był aktywny kursor)
window.executeTerminalQuickCommand = function (cmd, autoEnter) {
  if (!cmd) return;
  const shouldEnter = autoEnter !== false;
  const keysToSend = cmd === ' ' ? 'C-c' : cmd;
  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'send_keys', keys: keysToSend, target: '', enter: shouldEnter })
  })
    .then(res => res.json())
    .then(data => {
      if (!data || !data.applied) {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(keysToSend === 'C-c' ? '\x03' : (keysToSend + (shouldEnter ? '\r' : '')));
        }
      }
    })
    .catch(() => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(keysToSend === 'C-c' ? '\x03' : (keysToSend + (shouldEnter ? '\r' : '')));
      }
    });
  term.focus();
};

const bottomActionsListEl = document.getElementById('bottom-actions-list');
if (bottomActionsListEl) {
  bottomActionsListEl.addEventListener('click', function (e) {
    const btn = e.target.closest('button');
    if (!btn || !bottomActionsListEl.contains(btn)) return;

    const kind = btn.getAttribute('data-kind');
    if (kind === 'restart_pty') {
      window.restartPtySession();
      return;
    }
    if (kind === 'ctrl_c') {
      window.executeTerminalQuickCommand('C-c', false);
      return;
    }
    const cmd = btn.getAttribute('data-cmd');
    const enterAttr = btn.getAttribute('data-enter');
    const shouldEnter = enterAttr !== 'false';
    if (cmd) {
      window.executeTerminalQuickCommand(cmd, shouldEnter);
    }
  });
}

function renderBottomActions() {
  if (!bottomActionsListEl) return;
  const actions = Array.isArray(terminalUiConfig.bottom_actions)
    ? terminalUiConfig.bottom_actions
    : DEFAULT_BOTTOM_ACTIONS;

  const buttons = actions.map(item => {
    const kind = item.kind || 'command';
    const variant = item.variant || 'default';
    const label = item.label || '';

    const btn = document.createElement('button');
    btn.className = 'btn-quick-action';
    if (variant === 'purple') {
      btn.style.borderColor = '#a855f788';
      btn.style.color = '#e9d5ff';
    } else if (variant === 'danger' || kind === 'ctrl_c') {
      btn.classList.add('btn-quick-action-danger');
    } else if (variant === 'action' || kind === 'restart_pty') {
      btn.className = 'btn btn-sm btn-terminal-action';
    }

    btn.dataset.actionId = item.id || '';
    btn.dataset.kind = kind;
    btn.dataset.cmd = item.command || '';
    btn.dataset.enter = item.enter !== false ? 'true' : 'false';
    btn.title = item.title || label;
    btn.textContent = label;
    return btn;
  });

  bottomActionsListEl.replaceChildren(...buttons);
}
