function updateGeometry() {
  if (geometryLabel && term) {
    geometryLabel.textContent = `${term.cols}x${term.rows}`;
  }
}

function refitTerminal() {
  if (!term || !fitAddon || !terminalContainer) return;
  const rect = terminalContainer.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return;
  try {
    fitAddon.fit();
    updateGeometry();
  } catch (e) {}
}

let resizeRafId = null;
function scheduleRefit() {
  if (resizeRafId) cancelAnimationFrame(resizeRafId);
  resizeRafId = requestAnimationFrame(function () {
    resizeRafId = null;
    refitTerminal();
  });
}

if (window.ResizeObserver) {
  const ro = new ResizeObserver(function () {
    scheduleRefit();
  });
  const mainContainer = document.querySelector('.terminal-main-container');
  if (mainContainer) ro.observe(mainContainer);
  if (terminalContainer) ro.observe(terminalContainer);
}

refitTerminal();

function connectWebSocket() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (ws) {
    try {
      ws.onclose = null;
      ws.onerror = null;
      ws.close();
    } catch (e) {}
  }
  statusDot.textContent = '🟡';
  statusLabel.textContent = 'Łączenie z sesją Herdr PTY...';
  wsIndicator.textContent = '🟡 Łączenie';
  wsIndicator.className = 'badge status-badge badge-warning';

  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsUrl = `${protocol}//${window.location.host}/ws/terminal?cols=${term.cols || 100}&rows=${term.rows || 30}`;
  const socket = new WebSocket(wsUrl);
  socket.binaryType = 'arraybuffer';
  ws = socket;

  socket.onopen = function () {
    if (ws !== socket) return;
    refitTerminal();
    statusDot.textContent = '🟢';
    statusLabel.textContent = 'Połączono z sesją Herdr TUI (Socket API v22 aktywne)';
    wsIndicator.textContent = '🟢 Połączono';
    wsIndicator.className = 'badge status-badge badge-clean';
    socket.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows }));
    term.focus();
    setTimeout(loadActiveAgents, 400);
  };

  socket.onmessage = function (event) {
    if (ws !== socket) return;
    if (typeof event.data === 'string') {
      inspectChunkForOsc52(event.data);
      term.write(event.data);
    } else if (event.data instanceof ArrayBuffer) {
      const bytes = new Uint8Array(event.data);
      try { inspectChunkForOsc52(new TextDecoder('utf-8').decode(bytes)); } catch (e) {}
      term.write(bytes);
    } else if (event.data instanceof Blob) {
      const reader = new FileReader();
      reader.onload = function () {
        const bytes = new Uint8Array(reader.result);
        try { inspectChunkForOsc52(new TextDecoder('utf-8').decode(bytes)); } catch (e) {}
        term.write(bytes);
      };
      reader.readAsArrayBuffer(event.data);
    }
  };

  socket.onclose = function () {
    if (ws !== socket) return;
    statusDot.textContent = '🔴';
    statusLabel.textContent = 'Rozłączono sesję PTY. Ponowne łączenie...';
    wsIndicator.textContent = '🔴 Rozłączono';
    wsIndicator.className = 'badge status-badge badge-error';
    reconnectTimer = setTimeout(connectWebSocket, 1500);
  };

  socket.onerror = function () {
    if (ws !== socket) return;
    statusDot.textContent = '🔴';
    statusLabel.textContent = 'Błąd połączenia WebSocket z mostkiem PTY.';
    wsIndicator.textContent = '🔴 Błąd';
    wsIndicator.className = 'badge status-badge badge-error';
  };
}

term.onData(function (data) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(data);
  }
});

term.onResize(function (size) {
  updateGeometry();
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'resize', cols: size.cols, rows: size.rows }));
  }
});

window.addEventListener('resize', scheduleRefit);

window.restartPtySession = function () {
  statusDot.textContent = '🟡';
  statusLabel.textContent = 'Restartowanie sesji Herdr PTY...';
  wsIndicator.textContent = '🟡 Restart...';
  wsIndicator.className = 'badge status-badge badge-warning';
  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'reload_config' })
  }).catch(err => console.warn('Nie udało się przeładować konfiguracji Herdr:', err));
  try {
    term.reset();
  } catch (e) {
    console.warn('Nie udało się zresetować terminala:', e);
  }
  connectWebSocket();
  term.focus();
};
