const statusDot = document.getElementById('status-dot');
const statusLabel = document.getElementById('status-label');
const wsIndicator = document.getElementById('terminal-ws-indicator');
const ptyBadge = document.getElementById('terminal-pty-badge');
const geometryLabel = document.getElementById('status-geometry');
const terminalContainer = document.getElementById('terminal-container');

// 1. Sprawdzenie statusu PTY przez REST API /api/terminal/status
fetch('/api/terminal/status')
  .then(res => res.json())
  .then(data => {
    if (data && data.pty_available) {
      ptyBadge.textContent = 'PTY: Aktywne (Linux)';
      ptyBadge.className = 'badge badge-clean';
    } else {
      ptyBadge.textContent = `PTY: Emulacja (${data.platform || 'host'})`;
      ptyBadge.className = 'badge badge-warning';
    }
  })
  .catch(() => {
    ptyBadge.textContent = 'PTY: Nieznane';
    ptyBadge.className = 'badge badge-warning';
  });

// 2. Natywna sesja xterm.js połączona z Herdr TUI & Herdr Socket API v22
let currentActiveAgentId = 'supervisor';
let ws = null;
let reconnectTimer = null;

const term = new Terminal({
  cursorBlink: true,
  fontSize: 14,
  fontFamily: 'Consolas, "Fira Code", monospace',
  lineHeight: 1.2,
  theme: {
    background: '#0d1117',
    foreground: '#c9d1d9',
    cursor: '#58a6ff',
    selectionBackground: '#1f6feb44',
    black: '#0d1117',
    red: '#ff7b72',
    green: '#3fb950',
    yellow: '#d29922',
    blue: '#58a6ff',
    magenta: '#bc8cff',
    cyan: '#39c5cf',
    white: '#b1bac4',
    brightBlack: '#6e7681',
    brightRed: '#ffa198',
    brightGreen: '#56d364',
    brightYellow: '#e3b341',
    brightBlue: '#79c0ff',
    brightMagenta: '#d2a8ff',
    brightCyan: '#56d4dd',
    brightWhite: '#f0f6fc'
  }
});

const fitAddon = new FitAddon.FitAddon();
term.loadAddon(fitAddon);
term.open(terminalContainer);

// --- Wyłączenie natywnego menu kontekstowego przeglądarki w polu terminala (nie zakrywa menu Herdr) ---
const mainContainer = document.querySelector('.terminal-main-container');
[terminalContainer, mainContainer].forEach(function (el) {
  if (!el) return;
  el.addEventListener('contextmenu', function (e) {
    e.preventDefault();
    e.stopPropagation();
    return false;
  }, true);
});

// --- Obsługa schowka (OSC 52 z Herdr TUI + zaznaczenie xterm.js + skróty Ctrl+C / Ctrl+V) ---
let lastCopiedText = '';
let lastOsc52Time = 0;
let copyConsumedByCtrlC = false;
let clipboardAttemptSeq = 0;
let clipboardRetryButton = null;
let clipboardRetryText = '';
let clipboardHintTimer = null;
let lastPasteTimestamp = 0;

function normalizeCopiedTerminalText(raw) {
  if (!raw) return '';
  const trimmed = raw.trim();
  const lines = trimmed.split(/\r?\n/).map(function (l) { return l.trim(); }).filter(Boolean);
  // Jeśli zaznaczono wieloliniowy zawinięty URL (np. Google OAuth w agy/claude), sklej go w jeden poprawny adres
  if (lines.length > 1 && /^https?:\/\//i.test(lines[0]) && lines.every(function (l) { return !/\s/.test(l); })) {
    return lines.join('');
  }
  return raw;
}

function execCommandCopyFallback(text) {
  if (!text) return false;
  let ok = false;
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.top = '-9999px';
  ta.style.left = '-9999px';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  try {
    ta.focus({ preventScroll: true });
    ta.select();
    ta.setSelectionRange(0, text.length);
    ok = Boolean(document.execCommand('copy'));
  } catch (e) {
    ok = false;
  }
  document.body.removeChild(ta);
  try { term.focus(); } catch (e) {}
  return ok;
}

function showClipboardStatusHint(msg) {
  if (!statusLabel) return;
  if (clipboardHintTimer) {
    clearTimeout(clipboardHintTimer);
    clipboardHintTimer = null;
  }
  statusLabel.textContent = msg;
  clipboardHintTimer = setTimeout(function () {
    clipboardHintTimer = null;
    if (statusLabel.textContent === msg) {
      statusLabel.textContent = 'Połączono z sesją Herdr TUI (Socket API v22 aktywne)';
    }
  }, 2400);
}

function formatClipboardSuccessHint(text) {
  const singleLine = text.replace(/\r\n|\r|\n/g, '⏎');
  const preview = singleLine.length > 40 ? `${singleLine.slice(0, 40)}…` : singleLine;
  return `📋 Skopiowano: ${text.length} zn. «${preview}»`;
}

function removeClipboardRetryButton() {
  clipboardRetryText = '';
  if (clipboardRetryButton && clipboardRetryButton.parentNode) {
    clipboardRetryButton.parentNode.removeChild(clipboardRetryButton);
  }
  clipboardRetryButton = null;
}

function createClipboardRetryButton() {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.id = 'btn-clipboard-retry';
  btn.className = 'btn-quick-action';
  btn.title = 'Kliknij, aby zapisać zaznaczony tekst do schowka systemowego';
  btn.addEventListener('click', function () {
    const pendingText = clipboardRetryText;
    if (pendingText) {
      copyTextToSystemClipboard(pendingText, false);
    }
  });
  return btn;
}

function showClipboardRetryButton(text) {
  if (!statusLabel || !statusLabel.parentNode) return;
  clipboardRetryText = text;
  if (!clipboardRetryButton) {
    clipboardRetryButton = createClipboardRetryButton();
  }
  clipboardRetryButton.textContent = `📋 Kliknij, aby skopiować (${text.length} zn.)`;
  if (clipboardRetryButton.parentNode !== statusLabel.parentNode || clipboardRetryButton.previousElementSibling !== statusLabel) {
    statusLabel.insertAdjacentElement('afterend', clipboardRetryButton);
  }
}

function showClipboardFailureState(text) {
  if (clipboardHintTimer) {
    clearTimeout(clipboardHintTimer);
    clipboardHintTimer = null;
  }
  if (statusLabel) {
    statusLabel.textContent = '⚠️ Nie skopiowano — kliknij przycisk';
  }
  showClipboardRetryButton(text);
}

function canUseAsyncClipboardWrite() {
  return Boolean(navigator.clipboard && typeof navigator.clipboard.writeText === 'function');
}

function invokeClipboardWriteText(text) {
  try {
    const p = navigator.clipboard.writeText(text);
    return p && typeof p.then === 'function' ? p : Promise.resolve(p);
  } catch (err) {
    return Promise.reject(err);
  }
}

function settleClipboardResult(text, attemptId, ok) {
  if (attemptId !== clipboardAttemptSeq) return;
  if (ok) {
    removeClipboardRetryButton();
    showClipboardStatusHint(formatClipboardSuccessHint(text));
  } else {
    showClipboardFailureState(text);
  }
}

function copyFromOsc52(text, attemptId) {
  if (!canUseAsyncClipboardWrite()) {
    settleClipboardResult(text, attemptId, execCommandCopyFallback(text));
    return;
  }
  invokeClipboardWriteText(text)
    .then(function () {
      settleClipboardResult(text, attemptId, true);
    })
    .catch(function () {
      if (attemptId !== clipboardAttemptSeq) return;
      const fallbackOk = execCommandCopyFallback(text);
      settleClipboardResult(text, attemptId, fallbackOk);
    });
}

function copyFromGesture(text, attemptId) {
  if (execCommandCopyFallback(text)) {
    settleClipboardResult(text, attemptId, true);
    return;
  }
  if (!canUseAsyncClipboardWrite() || attemptId !== clipboardAttemptSeq) {
    settleClipboardResult(text, attemptId, false);
    return;
  }
  invokeClipboardWriteText(text)
    .then(function () {
      settleClipboardResult(text, attemptId, true);
    })
    .catch(function () {
      settleClipboardResult(text, attemptId, false);
    });
}

function copyTextToSystemClipboard(rawText, fromOsc52) {
  const text = normalizeCopiedTerminalText(rawText);
  if (!text) return;
  const attemptId = ++clipboardAttemptSeq;
  lastCopiedText = text;
  if (fromOsc52) {
    lastOsc52Time = Date.now();
    copyConsumedByCtrlC = false;
    copyFromOsc52(text, attemptId);
    return;
  }
  copyFromGesture(text, attemptId);
}

function decodeOsc52Payload(payload) {
  if (!payload) return '';
  const semiIdx = payload.indexOf(';');
  const b64 = (semiIdx !== -1 ? payload.slice(semiIdx + 1) : payload).replace(/\s+/g, '');
  if (!b64 || b64 === '?') return '';
  try {
    const binStr = atob(b64);
    const bytes = new Uint8Array(binStr.length);
    for (let i = 0; i < binStr.length; i++) {
      bytes[i] = binStr.charCodeAt(i);
    }
    return new TextDecoder('utf-8').decode(bytes);
  } catch (e) {
    return '';
  }
}

// Rejestracja handlera OSC 52 w parserze xterm.js (odbiera kopiowanie z Herdr TUI: "copied to clipboard")
if (term.parser && typeof term.parser.registerOscHandler === 'function') {
  term.parser.registerOscHandler(52, function (data) {
    const decoded = decodeOsc52Payload(data);
    if (decoded) {
      copyTextToSystemClipboard(decoded, true);
    }
    return true;
  });
}

// Automatyczne kopiowanie przy zaznaczeniu natywnym w xterm.js (np. Shift + przeciągnięcie myszą)
term.onSelectionChange(function () {
  if (term.hasSelection()) {
    const sel = term.getSelection();
    if (sel) {
      copyTextToSystemClipboard(sel, false);
    }
  }
});

function pasteFromSystemClipboard() {
  const now = Date.now();
  if (now - lastPasteTimestamp < 120) return;
  lastPasteTimestamp = now;

  function injectPaste(txt) {
    if (!txt) return;
    const cleanTxt = txt.indexOf('\n') === -1 ? txt.replace(/[\r\n]+$/, '') : txt;
    if (typeof term.paste === 'function') {
      term.paste(cleanTxt);
    } else if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(cleanTxt);
    }
    showClipboardStatusHint('📋 Wklejono zawartość schowka do terminala');
    term.focus();
  }

  if (navigator.clipboard && navigator.clipboard.readText) {
    navigator.clipboard.readText()
      .then(function (clipText) {
        injectPaste(clipText || lastCopiedText);
      })
      .catch(function () {
        injectPaste(lastCopiedText);
      });
  } else {
    injectPaste(lastCopiedText);
  }
}

// Obsługa skrótów klawiaturowych Kopiuj / Wklej bezpośrednio w xterm.js
term.attachCustomKeyEventHandler(function (e) {
  if (e.type !== 'keydown') return true;

  const keyLower = (e.key || '').toLowerCase();
  const isCtrlOnly = e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey;
  const isCtrlShift = e.ctrlKey && e.shiftKey && !e.altKey && !e.metaKey;

  // 1. KOPIOWANIE: Ctrl+Shift+C lub Ctrl+Insert
  if ((isCtrlShift && (keyLower === 'c' || e.code === 'KeyC')) || (isCtrlOnly && e.key === 'Insert')) {
    e.preventDefault();
    e.stopPropagation();
    const sel = (term.hasSelection() && term.getSelection()) || lastCopiedText;
    if (sel) {
      copyTextToSystemClipboard(sel, false);
      if (term.hasSelection()) term.clearSelection();
    }
    return false;
  }

  // 2. KOPIOWANIE lub SIGINT: Ctrl+C
  if (isCtrlOnly && (keyLower === 'c' || e.code === 'KeyC')) {
    if (term.hasSelection()) {
      const sel = term.getSelection();
      if (sel) {
        e.preventDefault();
        e.stopPropagation();
        copyTextToSystemClipboard(sel, false);
        term.clearSelection();
        return false;
      }
    }
    // Jeśli przed chwilą zaznaczono tekst w Herdr (OSC 52), pierwsze Ctrl+C gwarantuje zapis do schowka Windows bez wysyłania ^C
    if (lastCopiedText && !copyConsumedByCtrlC && (Date.now() - lastOsc52Time < 15000)) {
      e.preventDefault();
      e.stopPropagation();
      copyConsumedByCtrlC = true;
      copyTextToSystemClipboard(lastCopiedText, false);
      return false;
    }
    return true;
  }

  // 3. WKLEJANIE: Ctrl+V, Ctrl+Shift+V lub Shift+Insert
  if (
    (isCtrlOnly && (keyLower === 'v' || e.code === 'KeyV')) ||
    (isCtrlShift && (keyLower === 'v' || e.code === 'KeyV')) ||
    (!e.ctrlKey && e.shiftKey && !e.altKey && e.key === 'Insert')
  ) {
    e.preventDefault();
    e.stopPropagation();
    pasteFromSystemClipboard();
    return false;
  }

  return true;
});
