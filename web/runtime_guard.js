/*
 * AGP-134: Strażnik długiej pracy w GUI — pigułka zasobów, baner z akcjami naprawczymi
 * oraz kalkulator szacowanego zużycia pamięci w zakładce Demona.
 *
 * Klasyczny <script> przed qa_pipeline.js i grupą app; jedyna nazwa globalna: `window.RuntimeGuard`.
 * Wszystkie teksty użytkownika/API są uciekane przez `esc()` albo zapisywane przez `textContent`.
 */
(function (root) {
  'use strict';

  var BASELINE_RAM_GIB = 0.35;
  var BASELINE_PIDS = 40;
  var TASK_TYPICAL_RAM_GIB = 0.70;
  var TASK_PEAK_RAM_GIB = 1.40;
  var TASK_PEAK_PIDS = 160;
  var MIB = 1024 * 1024;
  var GIB = 1024 * 1024 * 1024;

  var lastHealth = null;
  var manualExpanded = false;
  var bannerBound = false;

  function esc(val) {
    if (val === null || val === undefined) return '';
    return String(val)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#039;');
  }

  function fmtPl(num, digits) {
    return Number(num || 0).toFixed(digits === undefined ? 2 : digits).replace('.', ',');
  }

  function fmtLimitGib(bytes) {
    var gib = bytes / GIB;
    return Math.abs(gib - Math.round(gib)) < 0.01 ? String(Math.round(gib)) : fmtPl(gib, 2);
  }

  function fmtBytes(bytes) {
    if (bytes === null || bytes === undefined) return 'pomiar w toku…';
    return bytes >= GIB ? fmtPl(bytes / GIB, 2) + ' GiB' : fmtPl(bytes / MIB, 1) + ' MiB';
  }

  function pillText(health) {
    var mem = health && health.memory;
    if (!mem || !mem.available) return 'RAM —';
    var used = fmtPl(mem.working_bytes / GIB, 2);
    return mem.limit_bytes ? 'RAM ' + used + '/' + fmtLimitGib(mem.limit_bytes) + ' GiB' : 'RAM ' + used + ' GiB';
  }

  function renderPill(health, expanded) {
    var pill = document.getElementById('runtime-health-pill');
    if (!pill) return;
    if (!health) { pill.classList.add('hidden'); return; }
    var level = health.level || 'ok';
    pill.className = 'badge runtime-health-pill runtime-health-' + esc(level);
    pill.textContent = pillText(health);
    pill.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    pill.setAttribute('data-level', level);
    pill.classList.remove('hidden');
  }

  function buildApcfgDetails(apcfg) {
    if (!apcfg || apcfg.total_bytes === null || apcfg.total_bytes === undefined) return 'pomiar w toku…';
    var bd = apcfg.breakdown;
    if (!bd) return fmtBytes(apcfg.total_bytes);
    return fmtBytes(apcfg.total_bytes) + ' (conversations: ' + fmtBytes(bd.gemini_conversations_bytes) +
      ', brain: ' + fmtBytes(bd.gemini_brain_bytes) + ', log: ' + fmtBytes(bd.gemini_logs_bytes) +
      ', .claude/projects: ' + fmtBytes(bd.claude_projects_bytes) +
      ', herdr: ' + fmtBytes(bd.herdr_bytes) + ' / log ' + fmtBytes(bd.herdr_server_log_bytes) +
      ' / migawki ' + esc(bd.herdr_snapshots_count) + ')';
  }

  function buildRecommendationHtml(rec) {
    var head = '<div><strong>' + esc(rec.title) + '</strong> — ' + esc(rec.reason) +
      (rec.blocked_reason ? '<div class="guard-action-blocked">Blokada: ' + esc(rec.blocked_reason) + '</div>' : '') + '</div>';
    if (!rec.executable_in_gui) {
      var hasCmd = typeof rec.command === 'string' && rec.command.length > 0;
      var cmdHtml = hasCmd ? '<div class="guard-rec-cmd"><code>' + esc(rec.command) + '</code>' +
        '<button type="button" class="btn btn-sm" data-guard-copy="' + esc(rec.command) + '">Kopiuj polecenie</button></div>' : '';
      return '<div class="guard-rec-item">' + head + cmdHtml + '</div>';
    }
    var dis = rec.available ? '' : ' disabled';
    return '<div class="guard-rec-item">' + head +
      '<button type="button" class="btn btn-sm btn-guard-action" data-guard-action="' + esc(rec.id) +
      '" data-guard-endpoint="' + esc(rec.endpoint || '') + '"' + dis + '>' + esc(rec.title) + '</button></div>';
  }

  function formatMemLine(mem) {
    if (!mem || !mem.available) return 'brak cgroup';
    var lim = mem.limit_bytes ? ' / ' + fmtBytes(mem.limit_bytes) + ' (' + fmtPl(mem.pct, 1) + ' %)' : '';
    return fmtBytes(mem.working_bytes) + lim + ' · cache: ' + fmtBytes(mem.cache_bytes);
  }

  function formatPidsLine(pids, zombies) {
    if (!pids || !pids.available) return 'brak cgroup · Zombie: ' + String(zombies);
    var lim = pids.limit ? ' / ' + String(pids.limit) + ' (' + fmtPl(pids.pct, 1) + ' %)' : '';
    return String(pids.current) + lim + ' · Zombie: ' + String(zombies);
  }

  function buildMetricsHtml(health) {
    var g = health.groups || {};
    var disk = health.disk || {};
    var t = g.tasks || { count: 0, rss_bytes: 0 };
    var s = g.system || { count: 0, rss_bytes: 0, server_rss_bytes: 0 };
    var o = g.orphaned || { count: 0, rss_bytes: 0 };
    return '<div class="runtime-health-grid">' +
      '<div><strong>Pamięć robocza:</strong> ' + esc(formatMemLine(health.memory)) + '</div>' +
      '<div><strong>PID-y i zombie:</strong> ' + esc(formatPidsLine(health.pids, health.zombies_count || 0)) + '</div>' +
      '<div><strong>Grupy procesów:</strong> Zadania ' + esc(t.count) + ' (' + esc(fmtBytes(t.rss_bytes)) + '), ' +
        'System ' + esc(s.count) + ' (' + esc(fmtBytes(s.rss_bytes)) + ', serwer ' + esc(fmtBytes(s.server_rss_bytes)) + '), ' +
        'Porzucone ' + esc(o.count) + ' (' + esc(fmtBytes(o.rss_bytes)) + ')</div>' +
      '<div><strong>Dysk:</strong> /tmp ' + esc(fmtBytes((disk.tmp || {}).bytes)) +
        ' · DB ' + esc(fmtBytes((disk.db || {}).bytes)) +
        ' · .apcfg ' + esc(buildApcfgDetails(disk.apcfg)) + '</div></div>';
  }

  function buildBannerHtml(health) {
    var level = health.level || 'ok';
    var labels = { ok: 'OK', warning: 'OSTRZEŻENIE', critical: 'KRYTYCZNY' };
    var recs = Array.isArray(health.recommendations) ? health.recommendations : [];
    var recsHtml = recs.length ? '<div class="runtime-health-actions">' + recs.map(buildRecommendationHtml).join('') + '</div>' : '';
    var est = health.concurrency_estimate;
    var estHtml = est && est.status && est.status !== 'ok' ? '<div class="runtime-health-est">' + esc(est.message) + '</div>' : '';
    var closeBtn = level === 'ok' ? '<button type="button" class="btn btn-sm" data-guard-close="1">Zwiń</button>' : '';
    return '<div class="runtime-health-header"><span><strong>Strażnik długiej pracy: ' + esc(labels[level] || level) +
      '</strong> <small>(' + esc(health.measured_at || '—') + ')</small></span>' + closeBtn + '</div>' +
      buildMetricsHtml(health) + estHtml + recsHtml;
  }

  function notifyGuard(msg, kind) {
    if (typeof root.showToast === 'function') root.showToast(msg, kind || 'info');
  }

  async function runGuardPost(actionId, endpoint) {
    var prompts = {
      cleanup_orphans: 'Zakończyć porzucone procesy zakończonych zadań?',
      reload_server: 'Przeładować serwer AgentPulse? Aktywne karty agentów pozostaną nietknięte.',
    };
    if (!endpoint || !root.confirm(prompts[actionId] || 'Wykonać akcję strażnika?')) return;
    try {
      var res = await fetch(endpoint, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      var data = await res.json();
      if (!res.ok || data.status !== 'ok') { notifyGuard(data.message || ('Błąd HTTP ' + res.status), 'error'); return; }
      if (data.runtime_health) renderHealth(data.runtime_health);
      var okMsg = actionId === 'cleanup_orphans' ? 'Zakończono porzucone procesy: ' + (data.terminated_count || 0) : 'Zaplanowano przeładowanie serwera.';
      notifyGuard(okMsg, 'success');
    } catch (err) {
      notifyGuard('Błąd akcji strażnika: ' + err.message, 'error');
    }
  }

  function bindBannerEvents(banner) {
    if (bannerBound || !banner) return;
    bannerBound = true;
    banner.addEventListener('click', function (ev) {
      var target = ev.target && ev.target.closest ? ev.target.closest('button') : null;
      if (!target) return;
      if (target.getAttribute('data-guard-close')) { manualExpanded = false; renderHealth(lastHealth); return; }
      var copyCmd = target.getAttribute('data-guard-copy');
      if (copyCmd && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(copyCmd).then(function () { notifyGuard('Skopiowano polecenie do schowka.', 'success'); });
        return;
      }
      var actionId = target.getAttribute('data-guard-action');
      if (actionId) runGuardPost(actionId, target.getAttribute('data-guard-endpoint'));
    });
  }

  function renderHealth(health) {
    lastHealth = health || null;
    var banner = document.getElementById('runtime-health-banner');
    var level = health && health.level ? health.level : 'ok';
    var expanded = Boolean(health) && (level === 'warning' || level === 'critical' || manualExpanded);
    renderPill(health, expanded);
    if (!banner) return;
    bindBannerEvents(banner);
    if (!expanded) { banner.classList.add('hidden'); return; }
    banner.className = 'runtime-health-banner runtime-health-banner-' + esc(level);
    banner.innerHTML = buildBannerHtml(health);
    banner.classList.remove('hidden');
  }

  function toggleBanner() {
    manualExpanded = !manualExpanded;
    renderHealth(lastHealth);
  }

  function parsePosInt(raw, fallback) {
    var trimmed = raw === null || raw === undefined ? '' : String(raw).trim();
    if (!trimmed || trimmed === '—' || trimmed === '-') return fallback;
    var val = parseInt(trimmed, 10);
    return Number.isFinite(val) && val >= 1 ? val : fallback;
  }

  function rowContribution(row, defaultWorktreeLimit) {
    var enabledEl = row.querySelector('.daemon-repo-enabled');
    if (enabledEl && !enabledEl.checked) return 0;
    var modeEl = row.querySelector('.daemon-repo-mode');
    var mode = modeEl ? String(modeEl.value || 'sequential').toLowerCase() : 'sequential';
    if (mode === 'sequential') return 1;
    var limitEl = row.querySelector('.daemon-repo-limit');
    return parsePosInt(limitEl ? limitEl.value : '', defaultWorktreeLimit);
  }

  function computeFormMaxTasks(formRoot) {
    if (!formRoot) return 0;
    var total = 0;
    formRoot.querySelectorAll('.daemon-product-group').forEach(function (group) {
      var en = group.querySelector('.daemon-product-enabled');
      if (en && !en.checked) return;
      var wip = parsePosInt((group.querySelector('.daemon-product-wip') || {}).value, 2);
      var repoSum = 0;
      group.querySelectorAll('.daemon-repo-child').forEach(function (row) { repoSum += rowContribution(row, wip); });
      total += Math.min(wip, repoSum);
    });
    formRoot.querySelectorAll('.daemon-repo-row:not(.daemon-repo-child)').forEach(function (row) {
      total += rowContribution(row, 1);
    });
    return total;
  }

  function extractContainerLimits(health) {
    var ce = health && health.concurrency_estimate;
    var mem = health && health.memory;
    var pids = health && health.pids;
    var limitGib = ce && ce.container_limit_gib ? Number(ce.container_limit_gib) : (mem && mem.limit_bytes ? mem.limit_bytes / GIB : null);
    var pidsLimit = ce && ce.container_pids_limit ? Number(ce.container_pids_limit) : (pids && pids.limit ? Number(pids.limit) : null);
    return { limitGib: limitGib, pidsLimit: pidsLimit };
  }

  function estimateForTasks(nTasks, health) {
    var cfg = root.globalConfig || {};
    var warnPct = Number(cfg.guard_warn_pct) || 80;
    var critPct = Number(cfg.guard_crit_pct) || 95;
    var lim = extractContainerLimits(health);
    var typicalGib = BASELINE_RAM_GIB + nTasks * TASK_TYPICAL_RAM_GIB;
    var peakGib = BASELINE_RAM_GIB + nTasks * TASK_PEAK_RAM_GIB;
    if (!lim.limitGib) {
      return { status: 'ok', text: 'Przy limicie ' + nTasks + ' zadań szczytowe zużycie ok. ' + fmtPl(peakGib, 2) + ' GiB (typowo ok. ' + fmtPl(typicalGib, 2) + ' GiB; brak limitu cgroup).' };
    }
    var worst = Math.max((peakGib / lim.limitGib) * 100, lim.pidsLimit ? ((BASELINE_PIDS + nTasks * TASK_PEAK_PIDS) / lim.pidsLimit) * 100 : 0);
    var status = worst >= critPct ? 'critical' : (worst >= warnPct ? 'warning' : 'ok');
    var safeMax = Math.max(0, Math.floor((lim.limitGib * warnPct / 100 - BASELINE_RAM_GIB - 1e-9) / TASK_PEAK_RAM_GIB));
    if (lim.pidsLimit) safeMax = Math.min(safeMax, Math.max(0, Math.floor((lim.pidsLimit * warnPct / 100 - BASELINE_PIDS - 1e-9) / TASK_PEAK_PIDS)));
    return { status: status, text: 'Przy limicie ' + nTasks + ' zadań szczytowe zużycie ok. ' + fmtPl(peakGib, 2) + ' GiB z ' + fmtPl(lim.limitGib, 2) + ' GiB (typowo ok. ' + fmtPl(typicalGib, 2) + ' GiB; bezpiecznie do ' + safeMax + ' zadań).' };
  }

  function renderConcurrencyEstimate(health, formRoot) {
    var box = document.getElementById('daemon-concurrency-estimate');
    var container = formRoot || document.getElementById('daemon-repos-config-list');
    if (!box || !container) return;
    var est = estimateForTasks(computeFormMaxTasks(container), health || lastHealth);
    box.textContent = est.text;
    box.className = 'daemon-concurrency-estimate feedback-msg' + (est.status === 'critical' ? ' error' : (est.status === 'warning' ? ' alert-warning' : ''));
    box.classList.remove('hidden');
  }

  var api = {
    renderHealth: renderHealth,
    toggleBanner: toggleBanner,
    getLastHealth: function () { return lastHealth; },
    computeFormMaxTasks: computeFormMaxTasks,
    estimateForTasks: estimateForTasks,
    renderConcurrencyEstimate: renderConcurrencyEstimate,
  };

  root.RuntimeGuard = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
