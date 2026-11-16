// Funkcja wysyłania akcji kafelków i Herdr
function sendPaneAction(action, extra) {
  const payload = Object.assign({ action: action, target: currentActiveAgentId }, extra || {});
  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  })
    .then(() => setTimeout(loadActiveAgents, 150))
    .catch(() => {});
  term.focus();
}

function sendInputToTerminal(str) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(str);
  }
  term.focus();
}

// Podpięcie przycisków układania otwartych okien w drawerze
const dLayoutRebalance = document.getElementById('drawer-layout-rebalance');
const dLayoutTiled = document.getElementById('drawer-layout-tiled');
const dLayoutMaster = document.getElementById('drawer-layout-master');
const dLayoutHoriz = document.getElementById('drawer-layout-horiz');
const dLayoutVert = document.getElementById('drawer-layout-vert');
const dLayoutGather = document.getElementById('drawer-layout-gather');
const dLayoutDisperse = document.getElementById('drawer-layout-disperse');
const dLayoutZoom = document.getElementById('drawer-layout-zoom');

if (dLayoutRebalance) {
  dLayoutRebalance.addEventListener('click', () => {
    if (getCurrentSpaceIsSplit()) {
      sendLayout('disperse-tabs');
    } else {
      sendLayout('rebalance');
    }
  });
}
if (dLayoutTiled) dLayoutTiled.addEventListener('click', () => sendLayout('tiled'));
if (dLayoutMaster) dLayoutMaster.addEventListener('click', () => sendLayout('main-vertical'));
if (dLayoutHoriz) dLayoutHoriz.addEventListener('click', () => sendLayout('even-horizontal'));
if (dLayoutVert) dLayoutVert.addEventListener('click', () => sendLayout('even-vertical'));
if (dLayoutGather) dLayoutGather.addEventListener('click', () => sendLayout('gather-all'));
if (dLayoutDisperse) dLayoutDisperse.addEventListener('click', () => sendLayout('disperse-tabs'));
if (dLayoutZoom) dLayoutZoom.addEventListener('click', () => sendLayout('zoom'));

// Podpięcie przycisków zarządzania kafelkami
const dPaneSplitH = document.getElementById('drawer-pane-split-h');
const dPaneSplitV = document.getElementById('drawer-pane-split-v');
const dPaneNext = document.getElementById('drawer-pane-next');
const dPaneSwap = document.getElementById('drawer-pane-swap');
const dPaneGrow = document.getElementById('drawer-pane-grow');
const dPaneKill = document.getElementById('drawer-pane-kill');

if (dPaneSplitH) dPaneSplitH.addEventListener('click', () => sendPaneAction('split_h'));
if (dPaneSplitV) dPaneSplitV.addEventListener('click', () => sendPaneAction('split_v'));
if (dPaneNext) dPaneNext.addEventListener('click', () => sendPaneAction('next'));
if (dPaneSwap) dPaneSwap.addEventListener('click', () => sendPaneAction('swap_panes'));
if (dPaneGrow) dPaneGrow.addEventListener('click', () => sendPaneAction('resize_pane', { direction: 'right' }));
if (dPaneKill) dPaneKill.addEventListener('click', () => sendPaneAction('kill'));

// Podpięcie specjalnych funkcji Herdr & Agentów AI
const dStartAgy = document.getElementById('drawer-start-agy');
const dStartClaude = document.getElementById('drawer-start-claude');
const dSyncWorktrees = document.getElementById('drawer-sync-worktrees');
const dHerdrSidebar = document.getElementById('drawer-herdr-sidebar');
const dHerdrReload = document.getElementById('drawer-herdr-reload');
const dDaemonToggle = document.getElementById('drawer-daemon-toggle');
const dDaemonPause = document.getElementById('drawer-daemon-pause');

if (dStartAgy) dStartAgy.addEventListener('click', () => sendPaneAction('start_agent', { agent: 'agy' }));
if (dStartClaude) dStartClaude.addEventListener('click', () => sendPaneAction('start_agent', { agent: 'claude' }));
if (dSyncWorktrees) dSyncWorktrees.addEventListener('click', () => sendPaneAction('sync_worktrees'));
if (dHerdrSidebar) dHerdrSidebar.addEventListener('click', () => sendInputToTerminal('\x02b'));
if (dHerdrReload) dHerdrReload.addEventListener('click', () => sendPaneAction('reload_config'));

if (dDaemonToggle) {
  dDaemonToggle.addEventListener('click', () => {
    fetch('/api/daemon/status').then(r => r.json()).then(st => {
      const nextMode = st.mode === 'auto' ? 'manual' : 'auto';
      return fetch('/api/daemon/control', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: nextMode })
      });
    }).catch(() => {});
  });
}
if (dDaemonPause) {
  dDaemonPause.addEventListener('click', () => {
    fetch('/api/daemon/status').then(r => r.json()).then(st => {
      return fetch('/api/daemon/control', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ global_pause: !st.global_pause })
      });
    }).catch(() => {});
  });
}

// Narzędzia bufora i sesji
const dTmuxScroll = document.getElementById('drawer-tmux-scroll');
const dTermCopy = document.getElementById('drawer-term-copy');
const dTermPaste = document.getElementById('drawer-term-paste');
const dTermSaveLog = document.getElementById('drawer-term-save-log');
const dTermFullscreen = document.getElementById('drawer-term-fullscreen');
const dTermClear = document.getElementById('drawer-term-clear');
const dTermRestart = document.getElementById('drawer-term-restart');

if (dTmuxScroll) dTmuxScroll.addEventListener('click', () => sendPaneAction('copy_mode'));
if (dTermCopy) {
  dTermCopy.addEventListener('click', () => {
    const sel = (term.hasSelection() && term.getSelection()) || lastCopiedText;
    if (sel) {
      copyTextToSystemClipboard(sel, false);
      if (term.hasSelection()) term.clearSelection();
    } else {
      showClipboardStatusHint('ℹ️ Zaznacz tekst myszą w terminalu, aby go skopiować');
    }
    term.focus();
  });
}
if (dTermPaste) {
  dTermPaste.addEventListener('click', () => {
    pasteFromSystemClipboard();
  });
}
if (dTermClear) {
  dTermClear.addEventListener('click', () => {
    sendPaneAction('clear_pane');
    term.clear();
  });
}
if (dTermRestart) {
  dTermRestart.addEventListener('click', () => {
    window.restartPtySession();
  });
}
if (dTermFullscreen) {
  dTermFullscreen.addEventListener('click', () => {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen().catch(() => {});
    } else {
      document.exitFullscreen().catch(() => {});
    }
  });
}
if (dTermSaveLog) {
  dTermSaveLog.addEventListener('click', () => {
    let logText = '';
    const buf = term.buffer.active;
    for (let i = 0; i < buf.length; i++) {
      const line = buf.getLine(i);
      if (line) logText += line.translateToString(true) + '\n';
    }
    const blob = new Blob([logText], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `agentpulse-terminal-${new Date().toISOString().replace(/[:.]/g, '-')}.log`;
    a.click();
  });
}

// Obsługa skrótów klawiszowych Alt+1..4 oraz Alt+Z
terminalContainer.addEventListener('keydown', function (e) {
  if (e.altKey) {
    if (e.key === 'z' || e.key === 'Z') {
      e.preventDefault();
      sendLayout('zoom');
    } else if (e.key === '1') {
      e.preventDefault();
      sendLayout('tiled');
    } else if (e.key === '2') {
      e.preventDefault();
      sendLayout('even-horizontal');
    } else if (e.key === '3') {
      e.preventDefault();
      sendLayout('even-vertical');
    } else if (e.key === '4') {
      e.preventDefault();
      sendLayout('main-vertical');
    }
  }
});

// --- POPUP MODAL: Centrum Decyzji Herdr & Terminal Czat Agenta (styl agy) ---
