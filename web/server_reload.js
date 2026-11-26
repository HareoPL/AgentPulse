/*
 * AGP-161: Przeładowanie serwera AgentPulse, podpowiedź src_changed oraz baner restartów i 503 server_down.
 * Klasyczny <script> przed qa_pipeline.js i grupą app; jedyna nazwa globalna: `window.ServerReload`.
 * W Node eksport przez `module.exports`. Cały DOM tworzony przez `document.createElement` i `textContent`.
 */
(function (root) {
  'use strict';

  var RELOAD_ENDPOINT = '/api/server/reload';
  var RESTARTS_ENDPOINT = '/api/server/restarts';
  var RESTARTS_ACK_ENDPOINT = '/api/server/restarts/ack';
  var RELOAD_CONFIRM_TEXT = 'Przeładować serwer AgentPulse? Aktywne karty agentów i Herdr pozostaną nietknięte.';
  var RELOAD_DEFAULT_TITLE = 'Przeładuj sam serwer AgentPulse bez restartu kontenera';
  var RELOAD_NEEDED_TITLE = 'Wykryto zmiany w src/ od startu serwera — kliknij, aby przeładować serwer AgentPulse';
  var RELOAD_POLL_INTERVAL_MS = 400;
  var RELOAD_POLL_TIMEOUT_MS = 30000;
  var RELOAD_TOAST_SUCCESS_MS = 5000;

  var lastRestartsData = null;
  var inflightRestartsPromise = null;
  var reloadInFlight = false;
  var reloadPollTimer = null;

  function pad2(n) { return n < 10 ? '0' + String(n) : String(n); }

  function defaultFormatTime(isoTs) {
    var raw = isoTs ? String(isoTs).trim() : '';
    if (!raw) return '—';
    var date = new Date(raw);
    if (isNaN(date.getTime())) {
      var m = raw.match(/T(\d{2}:\d{2})/);
      return m ? m[1] : raw;
    }
    return pad2(date.getHours()) + ':' + pad2(date.getMinutes());
  }

  function filterUnacknowledgedRestarts(restarts, acknowledgedTs) {
    if (!Array.isArray(restarts)) return [];
    var ack = (typeof acknowledgedTs === 'string' && acknowledgedTs.trim()) ? acknowledgedTs.trim() : null;
    return restarts.filter(function (row) {
      return Boolean(row && typeof row === 'object' && typeof row.ts === 'string' && row.ts.trim()) &&
        (!ack || String(row.ts) > ack);
    });
  }

  function firstNonEmptyError(rows) {
    for (var i = 0; i < rows.length; i += 1) {
      var err = rows[i] && rows[i].error;
      if (typeof err === 'string' && err.trim()) return err.trim();
    }
    return '';
  }

  function formatRestartDetail(row, fmt) {
    var t = fmt(row.ts);
    var err = (typeof row.error === 'string' && row.error.trim()) ? ' — ' + row.error.trim() : '';
    if (row.kind === 'reload') return t + ' · planowe przeładowanie (rc=' + row.rc + ', czas pracy ' + row.ran_s + ' s)';
    if (row.kind === 'exit') return t + ' · wyjście awaryjne (rc=' + row.rc + ', czas pracy ' + row.ran_s + ' s)' + err;
    if (row.kind === 'failed_start') return t + ' · nieudany start #' + row.attempts + ' (rc=' + row.rc + ')' + err;
    if (row.kind === 'fallback') return t + ' · tryb awaryjny po ' + row.attempts + ' próbach' + err;
    return t + ' · ' + String(row.kind || 'zdarzenie') + err;
  }

  function buildFailureHeadline(failCount, failRows, errPart, startedText, reloadCount, fmt) {
    var text = failCount >= 2
      ? 'Serwer padał ' + failCount + ' razy ' + fmt(failRows[failRows.length - 1].ts) + '–' +
        fmt(failRows[0].ts) + errPart + ', działa od ' + startedText
      : 'Serwer zrestartował się po awarii o ' + fmt(failRows[0].ts) + errPart + ', działa od ' + startedText;
    return reloadCount > 0 ? text + ' (oraz przeładowań: ' + reloadCount + ')' : text;
  }

  function summarizeRestartsBanner(data, formatTime) {
    var payload = data && typeof data === 'object' ? data : {};
    var unacked = filterUnacknowledgedRestarts(payload.restarts, payload.acknowledged_ts);
    if (unacked.length === 0) return { visible: false, severity: null, headline: '', details: [], latestTs: null, count: 0 };
    var fmt = typeof formatTime === 'function' ? formatTime : defaultFormatTime;
    var crashRows = unacked.filter(function (r) { return r.kind === 'exit' || r.kind === 'failed_start'; });
    var fallbackRows = unacked.filter(function (r) { return r.kind === 'fallback'; });
    var reloadRows = unacked.filter(function (r) { return r.kind === 'reload'; });
    var hasFallback = fallbackRows.length > 0;
    var failCount = crashRows.length > 0
      ? crashRows.length
      : (hasFallback ? Math.max(1, Number(fallbackRows[0].attempts) || 1) : 0);
    var startedText = fmt(payload.started_at);
    var details = unacked.map(function (row) { return formatRestartDetail(row, fmt); });
    var latestTs = unacked[0].ts;
    if (failCount === 0) {
      var rCount = reloadRows.length > 0 ? reloadRows.length : unacked.length;
      var lastTs = reloadRows.length > 0 ? reloadRows[0].ts : latestTs;
      return {
        visible: true, severity: 'info', details: details, latestTs: latestTs, count: rCount,
        headline: 'Serwer przeładowany (' + rCount + '×, ostatnio ' + fmt(lastTs) + '), działa od ' + startedText,
      };
    }
    var failRows = crashRows.length > 0 ? crashRows : fallbackRows;
    var lastErr = firstNonEmptyError(unacked.filter(function (r) { return r.kind !== 'reload'; }));
    var severity = (failCount >= 2 || hasFallback) ? 'critical' : 'warning';
    var headline = buildFailureHeadline(failCount, failRows, lastErr ? ' (' + lastErr + ')' : '', startedText, reloadRows.length, fmt);
    return { visible: true, severity: severity, headline: headline, details: details, latestTs: latestTs, count: failCount };
  }

  function formatBusyItem(item) {
    if (!item || typeof item !== 'object') return 'operacja w toku';
    if (item.kind === 'signoff') return 'odbiór ' + (item.repo || '?') + '/' + (item.ticket || '?');
    if (item.kind === 'launch') return 'start workera ' + (item.repo || '?') + '/' + (item.ticket || '?');
    if (item.kind === 'qa') return 'weryfikacja QA';
    if (item.kind === 'scan') return 'skan repozytoriów';
    return String(item.kind || 'operacja w toku');
  }

  function formatBusyError(data, httpStatus) {
    var payload = data && typeof data === 'object' ? data : {};
    if (payload.reason === 'reload_pending') return payload.message || 'Trwa przeładowanie serwera — ponów żądanie za kilka sekund.';
    var items = Array.isArray(payload.busy) ? payload.busy.map(formatBusyItem) : [];
    if (payload.reason === 'server_busy' || items.length > 0) {
      if (items.length === 0) return payload.message || 'Nie można przeładować serwera — trwają aktywne operacje.';
      var listText = items.join(', ');
      if (payload.message && items.every(function (p) { return payload.message.indexOf(p) !== -1; })) return payload.message;
      return payload.message ? payload.message + ' (' + listText + ')' : 'Nie można przeładować serwera — w toku: ' + listText + '.';
    }
    return payload.message || ('Błąd sterowania serwerem (HTTP ' + (httpStatus || '?') + ').');
  }

  function formatServerDownBanner(data, formatTime) {
    var payload = data && typeof data === 'object' ? data : {};
    var fmt = typeof formatTime === 'function' ? formatTime : defaultFormatTime;
    var errText = (typeof payload.error === 'string' && payload.error.trim()) ? payload.error.trim() : 'nieznany błąd';
    return {
      visible: true, severity: 'critical',
      headline: 'Serwer AgentPulse nie wstaje (prób: ' + (Number(payload.attempts) || 0) + ', od ' + fmt(payload.since) + '): ' + errText,
      hint: 'Herdr i workerzy działają dalej, start serwera ponawiany co minutę.',
    };
  }

  function getDoc() { return (root && root.document) ? root.document : null; }
  function clearChildren(el) { while (el && el.firstChild) el.removeChild(el.firstChild); }
  function notifyReload(msg, kind, ms) { if (root && typeof root.showToast === 'function') root.showToast(msg, kind || 'info', ms || 0); }
  function postJson(url, payload) {
    return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  }
  async function tryParseJson(res) {
    try { return await res.json(); } catch (err) { console.warn('Nie udało się sparsować JSON:', err); return null; }
  }
  function makeNode(doc, tag, className, text) {
    var el = doc.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function makeBtn(doc, className, text, onClick) {
    var btn = makeNode(doc, 'button', className, text);
    btn.type = 'button';
    btn.addEventListener('click', onClick);
    return btn;
  }
  function clearReloadFeedback() {
    var box = getDoc() && getDoc().getElementById('server-reload-feedback');
    if (!box) return;
    clearChildren(box);
    box.className = 'server-reload-feedback hidden';
  }
  function setReloadBusyState(busy) {
    reloadInFlight = busy;
    var btn = getDoc() && getDoc().getElementById('btn-header-reload');
    if (btn) btn.disabled = busy;
  }

  function reportReloadIssue(message, kind) {
    var level = kind || 'error';
    var doc = getDoc();
    var box = doc && doc.getElementById('server-reload-feedback');
    if (box) {
      clearChildren(box);
      box.className = 'server-reload-feedback server-reload-feedback-' + level;
      var closeBtn = makeBtn(doc, 'server-reload-close', '×', clearReloadFeedback);
      closeBtn.setAttribute('aria-label', 'Zamknij komunikat');
      box.appendChild(makeNode(doc, 'span', 'server-reload-feedback-text', message));
      box.appendChild(closeBtn);
    }
    notifyReload(message, level, 0);
  }

  function renderSrcChangedState(changed) {
    var doc = getDoc();
    if (!doc) return;
    var btn = doc.getElementById('btn-header-reload');
    if (btn) {
      btn.classList.toggle('btn-reload-needed', changed);
      btn.title = changed ? RELOAD_NEEDED_TITLE : RELOAD_DEFAULT_TITLE;
    }
    var banner = doc.getElementById('server-src-changed-banner');
    if (!banner) return;
    clearChildren(banner);
    if (!changed) { banner.className = 'server-src-changed-banner hidden'; return; }
    banner.className = 'server-src-changed-banner';
    banner.appendChild(makeNode(doc, 'span', 'server-banner-text',
      'Kod w src/ zmienił się od startu serwera — przeładuj serwer, aby włączyć zmiany.'));
    banner.appendChild(makeBtn(doc, 'btn btn-sm btn-reload-needed', '🔄 Przeładuj teraz', requestReload));
  }

  function renderRestartsBanner(data) {
    var doc = getDoc();
    var banner = doc && doc.getElementById('server-restarts-banner');
    if (!banner) return;
    var model = summarizeRestartsBanner(data);
    clearChildren(banner);
    if (!model.visible) { banner.className = 'server-restarts-banner hidden'; return; }
    banner.className = 'server-restarts-banner server-restarts-' + model.severity;
    var row = makeNode(doc, 'div', 'server-banner-row');
    var actions = makeNode(doc, 'div', 'server-banner-actions');
    actions.appendChild(makeBtn(doc, 'btn btn-sm btn-ack-restarts', '✓ Potwierdź', acknowledgeRestarts));
    row.appendChild(makeNode(doc, 'span', 'server-banner-text', model.headline));
    row.appendChild(actions);
    banner.appendChild(row);
    if (model.details.length > 0) {
      var detailsEl = makeNode(doc, 'details', 'server-restarts-details');
      detailsEl.appendChild(makeNode(doc, 'summary', '', 'Szczegóły zdarzeń (' + model.details.length + ')'));
      var list = makeNode(doc, 'ul');
      model.details.forEach(function (line) { list.appendChild(makeNode(doc, 'li', '', line)); });
      detailsEl.appendChild(list);
      banner.appendChild(detailsEl);
    }
  }

  function showServerDown(data) {
    var doc = getDoc();
    if (!doc) return;
    var model = formatServerDownBanner(data);
    var banner = doc.getElementById('server-restarts-banner');
    if (banner) {
      clearChildren(banner);
      banner.className = 'server-restarts-banner server-restarts-' + model.severity;
      var row = makeNode(doc, 'div', 'server-banner-row');
      row.appendChild(makeNode(doc, 'strong', 'server-banner-text', model.headline));
      banner.appendChild(row);
      banner.appendChild(makeNode(doc, 'div', 'server-banner-hint', model.hint));
    }
    var badge = doc.getElementById('system-status');
    if (badge) { badge.className = 'badge status-badge error'; badge.textContent = 'SERWER NIE WSTAJE'; }
  }

  function applyRestartsSnapshot(data) {
    lastRestartsData = data;
    renderSrcChangedState(data.src_changed === true);
    renderRestartsBanner(data);
  }

  function handleDownResponse(res, payload) {
    if (res.status !== 503 || !payload || payload.status !== 'server_down') return false;
    showServerDown(payload);
    return true;
  }

  function refreshRestarts() {
    if (inflightRestartsPromise) return inflightRestartsPromise;
    inflightRestartsPromise = (async function () {
      try {
        var res = await fetch(RESTARTS_ENDPOINT);
        if (res.status === 401) return null;
        if (res.status === 503) {
          var downData = await tryParseJson(res);
          if (handleDownResponse(res, downData)) return downData;
        }
        if (!res.ok) { console.warn('Błąd /api/server/restarts: HTTP ' + res.status); return null; }
        var data = await res.json();
        applyRestartsSnapshot(data);
        return data;
      } catch (err) { console.warn('Błąd pobierania /api/server/restarts:', err); return null; }
    })().finally(function () { inflightRestartsPromise = null; });
    return inflightRestartsPromise;
  }

  function hasServerProcessChanged(data, prevPid, prevStartedAt) {
    if (!data) return false;
    if (prevPid !== null && data.pid !== undefined && data.pid !== prevPid) return true;
    if (prevStartedAt !== null && data.started_at && data.started_at !== prevStartedAt) return true;
    return prevPid === null && prevStartedAt === null && Boolean(data.pid || data.started_at);
  }

  async function pollReloadTick(prevPid, prevStartedAt, deadlineMs) {
    reloadPollTimer = null;
    try {
      var res = await fetch(RESTARTS_ENDPOINT);
      if (res.status === 401) { setReloadBusyState(false); return; }
      if (res.status === 503 && handleDownResponse(res, await tryParseJson(res))) { setReloadBusyState(false); return; }
      if (res.ok) {
        var data = await res.json();
        if (hasServerProcessChanged(data, prevPid, prevStartedAt)) {
          setReloadBusyState(false);
          applyRestartsSnapshot(data);
          if (root && typeof root.fetchPulse === 'function') root.fetchPulse();
          refreshRestarts();
          notifyReload('Serwer AgentPulse został przeładowany.', 'success', RELOAD_TOAST_SUCCESS_MS);
          return;
        }
      }
    } catch (err) { console.warn('Oczekiwanie na powrót serwera po przeładowaniu:', err); }
    if (Date.now() >= deadlineMs) {
      setReloadBusyState(false);
      reportReloadIssue('Przekroczono limit 30 s oczekiwania na powrót serwera — odśwież stronę ręcznie.', 'warning');
      return;
    }
    reloadPollTimer = setTimeout(function () { pollReloadTick(prevPid, prevStartedAt, deadlineMs); }, RELOAD_POLL_INTERVAL_MS);
  }

  async function requestReload() {
    if (reloadInFlight || !root || typeof root.confirm !== 'function' || !root.confirm(RELOAD_CONFIRM_TEXT)) return;
    clearReloadFeedback();
    setReloadBusyState(true);
    var prevPid = lastRestartsData && lastRestartsData.pid !== undefined ? lastRestartsData.pid : null;
    var prevStartedAt = lastRestartsData && lastRestartsData.started_at ? lastRestartsData.started_at : null;
    try {
      var res = await postJson(RELOAD_ENDPOINT, {});
      if (res.status === 401) { setReloadBusyState(false); return; }
      if (res.status === 202) {
        notifyReload('Zaplanowano przeładowanie serwera — czekam na powrót…', 'info', 0);
        if (reloadPollTimer !== null) clearTimeout(reloadPollTimer);
        reloadPollTimer = setTimeout(function () { pollReloadTick(prevPid, prevStartedAt, Date.now() + RELOAD_POLL_TIMEOUT_MS); }, RELOAD_POLL_INTERVAL_MS);
        return;
      }
      var errData = await tryParseJson(res);
      var msg = handleDownResponse(res, errData) ? formatServerDownBanner(errData).headline : formatBusyError(errData, res.status);
      reportReloadIssue(msg, 'error');
      setReloadBusyState(false);
    } catch (err) {
      reportReloadIssue('Błąd połączenia podczas przeładowania serwera: ' + (err && err.message ? err.message : String(err)), 'error');
      setReloadBusyState(false);
    }
  }

  async function acknowledgeRestarts() {
    var model = summarizeRestartsBanner(lastRestartsData);
    var ackBtn = getDoc() && getDoc().querySelector('#server-restarts-banner .btn-ack-restarts');
    if (ackBtn) ackBtn.disabled = true;
    try {
      var res = await postJson(RESTARTS_ACK_ENDPOINT, model.latestTs ? { acknowledged_ts: model.latestTs } : {});
      if (res.status === 401) return;
      if (!res.ok) {
        reportReloadIssue(formatBusyError(await tryParseJson(res), res.status), 'error');
        if (ackBtn) ackBtn.disabled = false;
        return;
      }
      var data = await res.json();
      if (lastRestartsData) lastRestartsData = Object.assign({}, lastRestartsData, { acknowledged_ts: data.acknowledged_ts || model.latestTs });
      renderRestartsBanner(lastRestartsData);
    } catch (err) {
      reportReloadIssue('Nie udało się potwierdzić banera restartów: ' + (err && err.message ? err.message : String(err)), 'error');
      if (ackBtn) ackBtn.disabled = false;
    }
  }

  var api = {
    filterUnacknowledgedRestarts: filterUnacknowledgedRestarts, summarizeRestartsBanner: summarizeRestartsBanner,
    formatBusyError: formatBusyError, formatServerDownBanner: formatServerDownBanner,
    refreshRestarts: refreshRestarts, requestReload: requestReload,
    acknowledgeRestarts: acknowledgeRestarts, showServerDown: showServerDown,
  };
  if (root) root.ServerReload = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : null);
