// Trwała konfiguracja UI Web Terminala (AGP-090)
const DEFAULT_BOTTOM_ACTIONS = [
  { id: 'git-graph', label: '🌿 Git Graph', kind: 'command', command: 'tig --all || git log --graph --all --decorate --oneline', enter: true, variant: 'purple', title: '🌿 Git Graph' },
  { id: 'pytest-q', label: '▶ pytest -q', kind: 'command', command: 'pytest -q', enter: true, variant: 'default', title: '▶ pytest -q' },
  { id: 'git-status', label: '🔍 git status', kind: 'command', command: 'git status', enter: true, variant: 'default', title: '🔍 git status' },
  { id: 'git-diff', label: '📝 git diff', kind: 'command', command: 'git diff', enter: true, variant: 'default', title: '📝 git diff' },
  { id: 'ctrl-c', label: '🛑 Przerwij (Ctrl+C)', kind: 'ctrl_c', command: '', enter: false, variant: 'danger', title: '🛑 Przerwij (Ctrl+C)' },
  { id: 'restart-pty', label: '🔄 Restart Sesji', kind: 'restart_pty', command: '', enter: false, variant: 'action', title: '🔄 Restart Sesji' }
];

const TERMINAL_CONFIG_STORAGE_KEY = 'agentpulse_terminal_ui_config';
let terminalUiConfig = {
  hide_spaces_bar: false,
  bottom_actions: DEFAULT_BOTTOM_ACTIONS.slice()
};

try {
  const cached = localStorage.getItem(TERMINAL_CONFIG_STORAGE_KEY);
  if (cached) {
    const parsed = JSON.parse(cached);
    if (parsed && typeof parsed === 'object') {
      if (typeof parsed.hide_spaces_bar === 'boolean') {
        terminalUiConfig.hide_spaces_bar = parsed.hide_spaces_bar;
      }
      if (Array.isArray(parsed.bottom_actions)) {
        terminalUiConfig.bottom_actions = parsed.bottom_actions;
      }
    }
  }
} catch (e) {
  console.warn('Nie udało się odczytać pamięci podręcznej konfiguracji terminala:', e);
}

function cacheTerminalUiConfig() {
  try {
    localStorage.setItem(TERMINAL_CONFIG_STORAGE_KEY, JSON.stringify(terminalUiConfig));
  } catch (e) {
    console.warn('Nie udało się zapisać pamięci podręcznej konfiguracji terminala:', e);
  }
}

const spacesBarContainer = document.getElementById('terminal-spaces-bar');
if (spacesBarContainer && terminalUiConfig.hide_spaces_bar) {
  spacesBarContainer.style.display = 'none';
}
const spacesList = document.getElementById('spaces-list');
const btnTabRebalance = document.getElementById('btn-tab-rebalance');
const btnTabZoom = document.getElementById('btn-tab-zoom');
const btnAddTab = document.getElementById('btn-add-tab');
let isSplitOpenActive = false;
let currentActiveWorkspaceId = null;
let currentWorkspaces = [];
let currentAgents = [];
const splitStatePerSpace = {};

function getSpaceIcon(label) {
  if (!label) return '📁';
  const l = label.toLowerCase();
  if (l === 'supervisor') return '👑';
  if (l.includes('report')) return '📊';
  if (l.includes('brain') || l.includes('second')) return '🧠';
  return '📦';
}

function getCurrentSpaceIsSplit() {
  if (currentActiveWorkspaceId && splitStatePerSpace.hasOwnProperty(currentActiveWorkspaceId)) {
    return Boolean(splitStatePerSpace[currentActiveWorkspaceId]);
  }
  const ws = currentWorkspaces.find(w => w.workspace_id === currentActiveWorkspaceId);
  if (ws) return Boolean(ws.is_split);
  return Boolean(isSplitOpenActive);
}

function updateSplitRestoreButton(isSplit) {
  isSplitOpenActive = Boolean(isSplit);
  if (currentActiveWorkspaceId) {
    splitStatePerSpace[currentActiveWorkspaceId] = isSplitOpenActive;
  }
  if (btnTabRebalance) {
    if (isSplitOpenActive) {
      btnTabRebalance.innerHTML = '↩️ Przywróć';
      btnTabRebalance.title = 'Przywróć podzielone okna z powrotem do osobnych kart';
      btnTabRebalance.style.borderColor = '#f59e0b';
      btnTabRebalance.style.color = '#fde68a';
      btnTabRebalance.style.background = '#451a0366';
    } else {
      btnTabRebalance.innerHTML = '⚖️ Podziel Otwarte';
      btnTabRebalance.title = 'Podziel ekran proporcjonalnie względem aktualnie otwartych okien';
      btnTabRebalance.style.borderColor = '';
      btnTabRebalance.style.color = '';
      btnTabRebalance.style.background = '';
    }
  }
  const dRebalance = document.getElementById('drawer-layout-rebalance');
  if (dRebalance) {
    const icon = dRebalance.querySelector('.btn-icon');
    const label = dRebalance.querySelector('.btn-label');
    if (isSplitOpenActive) {
      if (icon) icon.textContent = '↩️';
      if (label) label.textContent = 'Przywróć Karty (1/N)';
      dRebalance.title = 'Przywróć podzielone okna z powrotem do osobnych kart';
    } else {
      if (icon) icon.textContent = '⚖️';
      if (label) label.textContent = 'Podziel Względem Otwartych (1/N)';
      dRebalance.title = 'Podziel ekran proporcjonalnie (1/N) względem wszystkich aktualnie otwartych okien';
    }
  }
}

// Kontrola siatki i układania otwartych okien w Herdr (AGP-029, AGP-087)
function sendLayout(layout) {
  try { fitAddon.fit(); updateGeometry(); } catch (e) {}
  if (layout === 'disperse-tabs') {
    updateSplitRestoreButton(false);
  } else if (layout !== 'zoom') {
    updateSplitRestoreButton(true);
  }
  fetch('/api/terminal/layout', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      layout: layout,
      cols: term.cols,
      rows: term.rows,
      workspace_id: currentActiveWorkspaceId || undefined
    })
  })
    .then(() => setTimeout(loadActiveAgents, 200))
    .catch(() => {});
  term.focus();
}

window.focusWorkspace = function (wsId) {
  if (!wsId) return;
  currentActiveWorkspaceId = wsId;
  const activeWs = currentWorkspaces.find(w => w.workspace_id === wsId);
  if (activeWs) {
    updateSplitRestoreButton(Boolean(activeWs.is_split));
  } else if (splitStatePerSpace.hasOwnProperty(wsId)) {
    updateSplitRestoreButton(Boolean(splitStatePerSpace[wsId]));
  }
  renderSpacesList();
  renderActiveTabsList();
  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'focus_workspace', workspace_id: wsId })
  })
    .then(() => setTimeout(loadActiveAgents, 150))
    .catch(() => {});
  term.focus();
};
