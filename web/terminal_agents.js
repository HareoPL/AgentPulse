// Moduł Aktywnych Agentów & Zakładek Herdr (Herdr Socket API v22 Tab Switcher)
const agentTabsList = document.getElementById('agent-tabs-list');
const drawerAgentsList = document.getElementById('drawer-agents-list');
const drawerAgentsCount = document.getElementById('drawer-agents-count');

window.focusAgent = function (agentId, closeDrawerAfter) {
  if (!agentId) return;
  currentActiveAgentId = agentId;
  const ag = currentAgents.find(a => a.id === agentId);
  if (ag && ag.workspace_id && ag.workspace_id !== currentActiveWorkspaceId) {
    currentActiveWorkspaceId = ag.workspace_id;
    const activeWs = currentWorkspaces.find(w => w.workspace_id === ag.workspace_id);
    if (activeWs) {
      updateSplitRestoreButton(Boolean(activeWs.is_split));
    } else if (splitStatePerSpace.hasOwnProperty(ag.workspace_id)) {
      updateSplitRestoreButton(Boolean(splitStatePerSpace[ag.workspace_id]));
    }
    renderSpacesList();
    renderActiveTabsList();
  }

  document.querySelectorAll('.agent-tab').forEach(t => {
    if (t.getAttribute('data-agent-id') === agentId) {
      t.classList.add('active');
    } else {
      t.classList.remove('active');
    }
  });

  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'focus', target: agentId })
  })
    .then(() => setTimeout(loadActiveAgents, 150))
    .catch(() => {});

  if (closeDrawerAfter) closeDrawer();
  term.focus();
};

window.createNewTab = function () {
  const name = prompt('Podaj opcjonalną nazwę nowej karty w Herdr (np. worker-2 lub Enter dla automatycznej):', '');
  if (name === null) return;
  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      action: 'new_tab',
      name: (name || '').trim(),
      workspace_id: currentActiveWorkspaceId || undefined
    })
  })
    .then(res => res.json())
    .then(data => {
      if (data.status === 'ok') {
        currentActiveAgentId = data.id || (name || '').trim() || 'worker';
        setTimeout(loadActiveAgents, 150);
        term.focus();
      } else {
        alert(data.message || 'Nie udało się utworzyć nowej karty w Herdr');
      }
    })
    .catch(err => alert('Błąd sieci: ' + err));
};

window.closeTab = function (agentId, e) {
  if (e) e.stopPropagation();
  if (!confirm(`Czy na pewno chcesz zamknąć kartę w Herdr: ${agentId}?`)) return;

  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'close_tab', target: agentId })
  })
    .then(res => res.json())
    .then(() => {
      if (currentActiveAgentId === agentId) {
        currentActiveAgentId = 'supervisor';
      }
      setTimeout(loadActiveAgents, 200);
      term.focus();
    })
    .catch(err => alert('Błąd zamykania karty: ' + err));
};

window.killAgentWorker = function (agentId, e) {
  window.closeTab(agentId, e);
};

// AGP-060: odpytywanie wyłącznie przy widocznej karcie, bez nakładania się żądań.
function startVisiblePoll(fn, intervalMs) {
  let timerId = null;
  let isInFlight = false;
  const tick = () => {
    if (document.hidden || isInFlight) return;
    isInFlight = true;
    Promise.resolve()
      .then(fn)
      .catch(err => console.warn('Cykliczne odpytywanie nie powiodło się:', err))
      .finally(() => { isInFlight = false; });
  };
  const resume = () => {
    if (timerId === null) timerId = setInterval(tick, intervalMs);
  };
  const pause = () => {
    if (timerId !== null) {
      clearInterval(timerId);
      timerId = null;
    }
  };
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') {
      pause();
      return;
    }
    tick();
    resume();
  });
  tick();
  if (document.visibilityState !== 'hidden') resume();
}

// AGP-060: przebudowa DOM tylko przy zmianie sygnatury danych; zachowanie przewinięcia i fokusu.
const renderedSignatures = new WeakMap();

function scrollableAncestors(el) {
  const nodes = [];
  for (let node = el; node && node !== document.body; node = node.parentElement) {
    if (node.scrollHeight > node.clientHeight || node.scrollWidth > node.clientWidth) nodes.push(node);
  }
  return nodes;
}

function focusedChildPath(el) {
  const path = [];
  let node = document.activeElement;
  if (!node || node === el || !el.contains(node)) return null;
  while (node && node !== el) {
    path.unshift(Array.prototype.indexOf.call(node.parentElement.children, node));
    node = node.parentElement;
  }
  return path;
}

function restoreFocusedChild(el, path) {
  if (!path) return;
  let node = el;
  for (const index of path) {
    node = node && node.children[index];
  }
  if (node && typeof node.focus === 'function') node.focus({ preventScroll: true });
}

function renderIfChanged(el, signature, buildHtml) {
  if (!el) return false;
  if (renderedSignatures.get(el) === signature) return false;
  const focusPath = focusedChildPath(el);
  const scrolls = scrollableAncestors(el).map(node => [node, node.scrollTop, node.scrollLeft]);
  el.innerHTML = buildHtml();
  renderedSignatures.set(el, signature);
  scrolls.forEach(([node, top, left]) => {
    node.scrollTop = top;
    node.scrollLeft = left;
  });
  restoreFocusedChild(el, focusPath);
  return true;
}

function agentsSignature(agents, extra) {
  return JSON.stringify({
    extra: extra,
    agents: (agents || []).map(ag => [ag.id, ag.name, ag.title, ag.role, ag.status, ag.active, ag.pending_questions_count, ag.workspace_id, ag.space]),
  });
}

function renderSpacesList() {
  if (!spacesList) return;
  if (terminalUiConfig.hide_spaces_bar) {
    if (spacesBarContainer) spacesBarContainer.style.display = 'none';
  } else if (!currentWorkspaces || currentWorkspaces.length <= 1) {
    if (spacesBarContainer) spacesBarContainer.style.display = currentWorkspaces && currentWorkspaces.length === 1 ? 'flex' : 'none';
  } else {
    if (spacesBarContainer) spacesBarContainer.style.display = 'flex';
  }
  renderIfChanged(spacesList, JSON.stringify([currentWorkspaces, currentActiveWorkspaceId]), () => {
    return currentWorkspaces.map(ws => {
      const isActive = ws.workspace_id === currentActiveWorkspaceId;
      const icon = getSpaceIcon(ws.label);
      const splitIndicator = ws.is_split ? '<span class="space-split-indicator" title="Przestrzeń podzielona na kafelki">⚖️</span>' : '';
      return `
        <button class="space-pill ${isActive ? 'active' : ''}" data-workspace-id="${escapeHtml(ws.workspace_id)}" onclick="window.focusWorkspace('${escapeHtml(ws.workspace_id)}')" title="Przełącz do przestrzeni ${escapeHtml(ws.label)}">
          <span class="space-icon">${icon}</span>
          <span class="space-name">${escapeHtml(ws.label)}</span>
          ${splitIndicator}
          <span class="space-badge">${ws.agent_count || ws.pane_count || 1}</span>
        </button>
      `;
    }).join('');
  });
}

function renderActiveTabsList() {
  if (!agentTabsList) return;
  const visibleAgents = (currentWorkspaces.length > 1 && currentActiveWorkspaceId)
    ? currentAgents.filter(a => !a.workspace_id || a.workspace_id === currentActiveWorkspaceId)
    : currentAgents;

  renderIfChanged(agentTabsList, agentsSignature(visibleAgents, currentActiveAgentId + ':' + currentActiveWorkspaceId), () => {
    let tabsHtml = '';
    visibleAgents.forEach(ag => {
      const isSelected = Boolean(ag.active) || ag.id === currentActiveAgentId;
      const dotClass = ag.status === 'blocked' ? 'dot-blocked' : (ag.status === 'working' ? 'dot-working' : 'dot-idle');
      const pendingBadge = ag.pending_questions_count > 0 ? `<span class="tab-badge">${ag.pending_questions_count}</span>` : '';
      const roleIcon = ag.role === 'supervisor' ? '👑' : '🤖';
      const closeBtn = ag.role !== 'supervisor'
        ? `<button class="btn-tab-close" title="Zamknij kartę ${escapeHtml(ag.name || ag.id)}" onclick="window.closeTab('${escapeHtml(ag.id)}', event)">✕</button>`
        : '';

      tabsHtml += `
        <button class="agent-tab ${isSelected ? 'active' : ''} ${ag.status === 'blocked' ? 'has-pending' : ''}" data-agent-id="${escapeHtml(ag.id)}" onclick="window.focusAgent('${escapeHtml(ag.id)}', false)">
          <span class="tab-dot ${dotClass}"></span>
          <span class="tab-label">${roleIcon} ${escapeHtml(ag.name || ag.id)}</span>
          ${pendingBadge}
          ${closeBtn}
        </button>
      `;
    });
    return tabsHtml;
  });
}

function loadActiveAgents() {
  return fetch('/api/terminal/agents')
    .then(res => res.json())
    .then(data => {
      if (data.status !== 'ok' || !Array.isArray(data.agents)) return;
      const agents = data.agents;
      currentAgents = agents;

      if (Array.isArray(data.workspaces)) {
        currentWorkspaces = data.workspaces;
        data.workspaces.forEach(ws => {
          if (ws && ws.workspace_id) {
            splitStatePerSpace[ws.workspace_id] = Boolean(ws.is_split);
          }
        });
      }

      if (data.active_workspace_id && (!currentActiveWorkspaceId || !currentWorkspaces.some(w => w.workspace_id === currentActiveWorkspaceId))) {
        currentActiveWorkspaceId = data.active_workspace_id;
      } else if (!currentActiveWorkspaceId && currentWorkspaces.length > 0) {
        currentActiveWorkspaceId = currentWorkspaces[0].workspace_id;
      }

      const activeWs = currentWorkspaces.find(w => w.workspace_id === currentActiveWorkspaceId);
      const isCurrentSpaceSplit = activeWs ? Boolean(activeWs.is_split) : (
        splitStatePerSpace[currentActiveWorkspaceId] !== undefined
          ? splitStatePerSpace[currentActiveWorkspaceId]
          : agents.filter(a => !a.workspace_id || a.workspace_id === currentActiveWorkspaceId).some(a => (a.pane_count || 1) > 1)
      );
      updateSplitRestoreButton(isCurrentSpaceSplit);

      renderSpacesList();

      const activeFromHerdr = agents.find(a => a.active);
      if (activeFromHerdr && activeFromHerdr.id) {
        currentActiveAgentId = activeFromHerdr.id;
        if (activeFromHerdr.workspace_id && !currentActiveWorkspaceId) {
          currentActiveWorkspaceId = activeFromHerdr.workspace_id;
        }
      }

      if (drawerAgentsCount) {
        drawerAgentsCount.textContent = `${agents.length}`;
      }

      renderActiveTabsList();

      renderIfChanged(drawerAgentsList, agentsSignature(agents, null), () => {
        let drawerHtml = '';
        agents.forEach(ag => {
          const dotClass = ag.status === 'blocked' ? 'dot-blocked' : (ag.status === 'working' ? 'dot-working' : 'dot-idle');
          const roleIcon = ag.role === 'supervisor' ? '👑' : '🤖';
          const statusLabel = ag.status === 'blocked' ? 'Oczekuje na decyzję' : (ag.status === 'working' ? 'Aktywny' : 'Czeka');
          const spaceBadge = ag.space ? `<span style="font-size: 9px; padding: 1px 4px; background: #1e3a8a44; color: #7dd3fc; border-radius: 4px; margin-left: 4px;">${escapeHtml(ag.space)}</span>` : '';

          drawerHtml += `
            <div class="agent-card-item">
              <div class="agent-card-info" style="cursor: pointer;" onclick="window.focusAgent('${escapeHtml(ag.id)}', true)">
                <span class="tab-dot ${dotClass}"></span>
                <div style="min-width: 0;">
                  <div class="agent-card-title">${roleIcon} ${escapeHtml(ag.title || ag.name || ag.id)} ${spaceBadge}</div>
                  <div style="font-size: 10px; color: ${ag.status === 'blocked' ? '#fde68a' : '#94a3b8'};">${statusLabel} (${escapeHtml(ag.id)})</div>
                </div>
              </div>
              <div class="agent-card-btns">
                <button class="btn-agent-mini" title="Przełącz fokus na tę kartę i schowaj panel" onclick="window.focusAgent('${escapeHtml(ag.id)}', true)">🎯</button>
                <button class="btn-agent-mini" title="Powiększ na cały ekran (Zoom)" onclick="window.focusAgent('${escapeHtml(ag.id)}', true); sendLayout('zoom');">🔍</button>
                ${ag.role !== 'supervisor' ? `<button class="btn-agent-mini btn-agent-mini-danger" title="Zamknij tę kartę" onclick="window.closeTab('${escapeHtml(ag.id)}', event)">✕</button>` : ''}
              </div>
            </div>
          `;
        });
        return drawerHtml;
      });
    })
    .catch(err => console.warn('Nie udało się pobrać listy agentów:', err));
}
