/**
 * scrum_board.js — Tablica Agile Scrum dla produktów i aktywnego Sprintu (AGP-069, D-11).
 *
 * Wyświetla aktywne Sprinty produktów w 5 kolumnach:
 * - BACKLOG: Do zaplanowania
 * - READY: Gotowe (płot)
 * - IN_PROGRESS: W realizacji
 * - REVIEW: Do odbioru
 * - DONE: Zamknięte
 *
 * Zgodność ze Standardem 1.8.5:
 * - Kolumny wyłącznie z pola `column` zwróconego przez backend (brak mapowania w JS).
 * - Kliknięcie karty otwiera istniejący modal zadania (openTaskModal) bez duplikacji.
 * - Odpytywanie wyłącznie przez startVisiblePoll przy aktywnej zakładce.
 * - Sygnatura danych przed przypisaniem innerHTML.
 * - localStorage w try/catch.
 * - Wykres Mermaid generowany lokalnie przez web/vendor/mermaid (brak CDN).
 */

(function () {
  'use strict';

  const SCRUM_POLL_MS = 3000;

  const SCRUM_COLUMNS = [
    { key: 'BACKLOG', label: 'Do zaplanowania' },
    { key: 'READY', label: 'Gotowe (płot)' },
    { key: 'IN_PROGRESS', label: 'W realizacji' },
    { key: 'REVIEW', label: 'Do odbioru' },
    { key: 'DONE', label: 'Zamknięte' },
  ];

  let products = [];
  let selectedProductId = null;
  let selectedSprintId = null;
  let productDetail = null;

  let filters = {
    selectedRepos: new Set(),
    selectedEpic: 'ALL',
    onlyMaintenance: false,
    showDependencyMap: false,
    outsideSprintExpanded: false,
  };

  let productsEtag = null;
  let detailEtags = {};
  let detailCache = {};
  const renderedSignatures = new WeakMap();

  function safeStorageGet(key) {
    try {
      return localStorage.getItem(key);
    } catch (e) {
      return null;
    }
  }

  function safeStorageSet(key, value) {
    try {
      localStorage.setItem(key, value);
    } catch (e) {
      // ignorujemy błędy localStorage (np. private browsing / quota)
    }
  }

  function isScrumTabActive() {
    const viewScrum = document.getElementById('tab-view-scrum');
    return Boolean(viewScrum && !viewScrum.classList.contains('hidden'));
  }

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function renderIfChanged(el, signature, buildHtml) {
    if (!el) return false;
    if (renderedSignatures.get(el) === signature) return false;
    el.innerHTML = buildHtml();
    renderedSignatures.set(el, signature);
    return true;
  }

  async function fetchProductsList() {
    try {
      const headers = {};
      if (productsEtag) {
        headers['If-None-Match'] = productsEtag;
      }
      const response = await fetch('/api/products', { headers });
      if (response.status === 304) {
        return false;
      }
      if (!response.ok) {
        return false;
      }
      productsEtag = response.headers.get('ETag');
      const data = await response.json();
      products = data.products || [];

      if (window.onScrumProductsUpdated && typeof window.onScrumProductsUpdated === 'function') {
        window.onScrumProductsUpdated(products);
      }

      if (!selectedProductId && products.length > 0) {
        const savedProd = safeStorageGet('scrum_selected_product');
        if (savedProd && products.some(p => p.id === savedProd)) {
          selectedProductId = savedProd;
        } else {
          selectedProductId = products[0].id;
        }
      }
      return true;
    } catch (err) {
      console.warn('ScrumBoard: błąd pobierania /api/products:', err);
      return false;
    }
  }

  function applyProductDetail(productId, product) {
    productDetail = product;
    const sprints = (product && product.sprints) || [];
    if (sprints.length === 0) {
      selectedSprintId = null;
      return;
    }
    const savedSprint = safeStorageGet(`scrum_sprint_${productId}`);
    const activeSprint = sprints.find(s => s.state === 'active');
    if (savedSprint && sprints.some(s => s.id === savedSprint)) {
      selectedSprintId = savedSprint;
    } else if (activeSprint) {
      selectedSprintId = activeSprint.id;
    } else {
      selectedSprintId = sprints[0].id;
    }
  }

  async function fetchProductDetail(productId) {
    if (!productId) return false;
    try {
      const headers = {};
      if (detailEtags[productId] && detailCache[productId]) {
        headers['If-None-Match'] = detailEtags[productId];
      }
      const response = await fetch(`/api/products/${encodeURIComponent(productId)}`, { headers });
      let product = detailCache[productId];
      if (response.status !== 304) {
        if (!response.ok) return false;
        const data = await response.json();
        product = data.product || null;
        detailEtags[productId] = response.headers.get('ETag');
        detailCache[productId] = product;
      }
      // Odpowiedź spóźniona po przełączeniu produktu nie może nadpisać tablicy bieżącego produktu.
      if (productId !== selectedProductId || productDetail === product) return false;
      applyProductDetail(productId, product);
      return true;
    } catch (err) {
      console.warn(`ScrumBoard: błąd pobierania /api/products/${productId}:`, err);
      return false;
    }
  }

  async function pollScrumBoard() {
    if (!isScrumTabActive()) return;

    const listChanged = await fetchProductsList();
    if (selectedProductId) {
      const detailChanged = await fetchProductDetail(selectedProductId);
      if (listChanged || detailChanged) {
        renderScrumBoard();
      }
    } else {
      renderScrumBoard();
    }
  }

  function getActiveSprint() {
    if (!productDetail || !productDetail.sprints) return null;
    if (selectedSprintId) {
      const match = productDetail.sprints.find(s => s.id === selectedSprintId);
      if (match) return match;
    }
    return productDetail.sprints.find(s => s.state === 'active') || productDetail.sprints[0] || null;
  }

  function computeBoardSignature() {
    const currentSprint = getActiveSprint();
    return JSON.stringify({
      productId: selectedProductId,
      sprintId: selectedSprintId,
      filters: {
        repos: Array.from(filters.selectedRepos).sort(),
        epic: filters.selectedEpic,
        onlyMaintenance: filters.onlyMaintenance,
        showDependencyMap: filters.showDependencyMap,
        outsideSprintExpanded: filters.outsideSprintExpanded,
      },
      productsCount: products.length,
      detail: productDetail ? {
        id: productDetail.id,
        valid: productDetail.valid,
        warnings: productDetail.warnings || [],
        contracts: (productDetail.contracts || []).map(c => [
          c.name,
          c.status,
          (c.consumers || []).map(co => [co.repo, co.status]),
        ]),
        sprint: currentSprint ? [
          currentSprint.id,
          currentSprint.goal,
          currentSprint.done,
          currentSprint.total,
          (currentSprint.items || []).map(it => [
            it.ticket,
            it.status,
            it.column,
            it.is_blocked,
            it.blocked_by || [],
            it.blocked_by_repo || {},
            it.dependency_warnings || [],
          ]),
        ] : null,
        outsideCount: (productDetail.outside_sprint || []).length,
      } : null,
    });
  }

  function buildEmptyStateHtml() {
    return `
      <div class="scrum-board-empty">
        <div class="empty-state">
          <h3>Brak produktów wielorepo</h3>
          <p>Zdefiniuj manifest <code>01_Projects/&lt;produkt&gt;/product.json</code> w Second Brain, aby aktywować tablicę Agile Scrum.</p>
        </div>
      </div>
    `;
  }

  function buildBannerHtml(currentSprint) {
    if (!productDetail) return '';

    const sprintSelectorOptions = (productDetail.sprints || []).map(s => {
      const isSelected = s.id === (currentSprint ? currentSprint.id : null);
      const isAct = s.state === 'active' ? ' · aktywny' : '';
      return `<option value="${escapeHtml(s.id)}" ${isSelected ? 'selected' : ''}>${escapeHtml(s.id)}${isAct}</option>`;
    }).join('');

    const productSelectorOptions = products.map(p => {
      const isSelected = p.id === selectedProductId;
      return `<option value="${escapeHtml(p.id)}" ${isSelected ? 'selected' : ''}>${escapeHtml(p.title || p.id)}</option>`;
    }).join('');

    let bannerBody = '';
    if (currentSprint) {
      const total = currentSprint.total || 0;
      const done = currentSprint.done || 0;
      const pct = total > 0 ? Math.round((done / total) * 100) : 0;
      const dates = `${currentSprint.start || '—'} → ${currentSprint.end || '—'}`;

      let contractsHtml = '';
      const contracts = productDetail.contracts || [];
      if (contracts.length > 0) {
        const badges = contracts.map(c => {
          if (c.status === 'CLEAN') {
            return `<span class="contract-pill contract-clean">✅ ${escapeHtml(c.name)}</span>`;
          }
          if (c.status === 'DRIFT') {
            const driftRepos = (c.consumers || []).filter(co => co.status === 'DRIFT').map(co => co.repo);
            const driftNote = driftRepos.length > 0 ? `kopia w ${driftRepos.join(', ')} ≠ producent` : 'rozjazd z producentem';
            return `<span class="contract-pill contract-drift" title="${escapeHtml(driftNote)}">⚠ ${escapeHtml(c.name)} (${escapeHtml(driftNote)})</span>`;
          }
          const missingRepos = (c.consumers || []).filter(co => co.status === 'MISSING').map(co => co.repo);
          const missNote = missingRepos.length > 0 ? `brak kopii w ${missingRepos.join(', ')}` : 'brak pliku';
          return `<span class="contract-pill contract-missing" title="${escapeHtml(missNote)}">⚠ ${escapeHtml(c.name)} (${escapeHtml(missNote)})</span>`;
        }).join(' ');
        contractsHtml = `<div class="sprint-banner-contracts"><strong>Kontrakty:</strong> ${badges}</div>`;
      }

      let warningsHtml = '';
      const warnings = productDetail.warnings || [];
      if (warnings.length > 0) {
        warningsHtml = warnings.map(w => `<div class="sprint-banner-warning">⚠ ${escapeHtml(w)}</div>`).join('');
      }

      bannerBody = `
        <div class="sprint-banner-header">
          <span class="sprint-banner-id">${escapeHtml(currentSprint.id)}</span>
          <span class="sprint-banner-goal">„${escapeHtml(currentSprint.goal || 'Brak zdefiniowanego celu Sprintu')}”</span>
        </div>
        <div class="sprint-banner-meta">
          <span class="sprint-banner-dates">${escapeHtml(dates)}</span>
          <span class="sprint-banner-progress-text">${done}/${total} zamkniętych (${pct}%)</span>
          <div class="sprint-banner-progress-track">
            <div class="sprint-banner-progress-fill" style="width: ${pct}%;"></div>
          </div>
        </div>
        ${contractsHtml}
        ${warningsHtml}
      `;
    } else {
      bannerBody = `<div class="sprint-banner-empty">Brak aktywnego Sprintu dla produktu ${escapeHtml(productDetail.title || productDetail.id)}.</div>`;
    }

    return `
      <div class="scrum-top-bar">
        <div class="scrum-selectors">
          <label class="scrum-selector-label">Produkt:
            <select id="scrum-product-select" class="scrum-select" onchange="ScrumBoard.onProductChange(this.value)">
              ${productSelectorOptions}
            </select>
          </label>
          <label class="scrum-selector-label">Sprint:
            <select id="scrum-sprint-select" class="scrum-select" onchange="ScrumBoard.onSprintChange(this.value)">
              ${sprintSelectorOptions || '<option value="">brak</option>'}
            </select>
          </label>
        </div>
        <div class="scrum-actions">
          <button type="button" id="btn-copy-sprint-prompt" class="btn btn-secondary btn-sm" onclick="ScrumBoard.copyPlanningPrompt()">
            📋 Prompt planowania Sprintu
          </button>
        </div>
      </div>
      <div class="sprint-banner-box">
        ${bannerBody}
      </div>
    `;
  }

  function buildFiltersHtml(currentSprint) {
    if (!productDetail) return '';

    const repos = productDetail.repos || [];
    const repoButtonsHtml = repos.map(r => {
      const isSelected = filters.selectedRepos.has(r.name);
      return `
        <button type="button" class="scrum-filter-badge ${isSelected ? 'active' : ''}" onclick="ScrumBoard.toggleRepoFilter('${escapeHtml(r.name)}')">
          <span class="scrum-repo-domain">${escapeHtml(r.domain || r.key || '')}</span>
          <span class="scrum-repo-name">${escapeHtml(r.name)}</span>
        </button>
      `;
    }).join('');

    const epics = productDetail.epics || [];
    const epicOptionsHtml = epics.map(ep => {
      const isSel = filters.selectedEpic === ep.id;
      return `<option value="${escapeHtml(ep.id)}" ${isSel ? 'selected' : ''}>${escapeHtml(ep.id)} · ${escapeHtml(ep.title)}</option>`;
    }).join('');

    return `
      <div class="scrum-filters-bar">
        <div class="scrum-filters-repos">
          <span class="scrum-filter-label">Repo:</span>
          ${repoButtonsHtml}
        </div>
        <div class="scrum-filters-controls">
          <label class="scrum-filter-label">Epik:
            <select id="scrum-epic-filter" class="scrum-select" onchange="ScrumBoard.onEpicFilterChange(this.value)">
              <option value="ALL" ${filters.selectedEpic === 'ALL' ? 'selected' : ''}>wszystkie</option>
              ${epicOptionsHtml}
            </select>
          </label>
          <label class="scrum-filter-checkbox-label">
            <input type="checkbox" id="scrum-filter-maintenance" ${filters.onlyMaintenance ? 'checked' : ''} onchange="ScrumBoard.toggleMaintenanceFilter(this.checked)">
            dług techniczny
          </label>
          <label class="scrum-filter-checkbox-label">
            <input type="checkbox" id="scrum-filter-depmap" ${filters.showDependencyMap ? 'checked' : ''} onchange="ScrumBoard.toggleDependencyMap(this.checked)">
            mapa zależności
          </label>
        </div>
      </div>
    `;
  }

  function filterSprintItems(items) {
    if (!items) return [];
    return items.filter(item => {
      if (filters.selectedRepos.size > 0 && !filters.selectedRepos.has(item.repo)) {
        return false;
      }
      if (filters.selectedEpic !== 'ALL' && item.epic !== filters.selectedEpic) {
        return false;
      }
      if (filters.onlyMaintenance) {
        const ep = (productDetail.epics || []).find(e => e.id === item.epic);
        const isMaint = ep && (ep.kind === 'maintenance' || ep.kind === 'debt');
        if (!isMaint) return false;
      }
      return true;
    });
  }

  function renderCardHtml(item) {
    const repos = (productDetail && productDetail.repos) || [];
    const repoInfo = repos.find(r => r.name === item.repo);
    const domainTag = repoInfo ? (repoInfo.domain || repoInfo.key) : '';

    let lockHtml = '';
    if (item.is_blocked || (item.blocked_by && item.blocked_by.length > 0)) {
      const locks = (item.blocked_by || []).join(', ');
      lockHtml = `<span class="scrum-card-lock" title="Zablokowane przez: ${escapeHtml(locks)}">🔒 ${escapeHtml(locks)}</span>`;
    }

    let crossRepoHtml = '';
    const crossRepoMap = item.blocked_by_repo || {};
    const crossKeys = Object.keys(crossRepoMap);
    if (crossKeys.length > 0) {
      crossRepoHtml = crossKeys.map(k => {
        const remoteRepo = crossRepoMap[k];
        return `<span class="scrum-cross-repo-badge" title="Zależność od zadania ${escapeHtml(k)} z repozytorium ${escapeHtml(remoteRepo)}">↗ ${escapeHtml(remoteRepo)}</span>`;
      }).join(' ');
    }

    let warnHtml = '';
    const warnings = item.dependency_warnings || [];
    if (warnings.length > 0) {
      warnHtml = `<span class="scrum-dep-warning" title="${escapeHtml(warnings.join('; '))}">⚠</span>`;
    }

    return `
      <div class="scrum-card" onclick="ScrumBoard.openCardTask('${escapeHtml(item.repo)}', '${escapeHtml(item.ticket)}')">
        <div class="scrum-card-header">
          <span class="scrum-card-domain-badge">[${escapeHtml(domainTag || item.repo)}]</span>
          <span class="scrum-card-ticket">${escapeHtml(item.ticket)}</span>
          ${item.epic ? `<span class="scrum-card-epic" title="Epik ${escapeHtml(item.epic)}">${escapeHtml(item.epic)}</span>` : ''}
        </div>
        <div class="scrum-card-title">${escapeHtml(item.title || item.ticket)}</div>
        <div class="scrum-card-role">👤 ${escapeHtml(item.role || '—')}</div>
        <div class="scrum-card-footer">
          ${lockHtml}
          ${crossRepoHtml}
          ${warnHtml}
        </div>
      </div>
    `;
  }

  function buildColumnsHtml(currentSprint) {
    const rawItems = (currentSprint && currentSprint.items) || [];
    const filtered = filterSprintItems(rawItems);

    const columnsMap = {
      BACKLOG: [],
      READY: [],
      IN_PROGRESS: [],
      REVIEW: [],
      DONE: [],
    };

    filtered.forEach(item => {
      const colKey = item.column;
      if (columnsMap[colKey]) {
        columnsMap[colKey].push(item);
      } else {
        columnsMap.BACKLOG.push(item);
      }
    });

    const columnsHtml = SCRUM_COLUMNS.map(col => {
      const colItems = columnsMap[col.key] || [];
      const cardsHtml = colItems.length > 0
        ? colItems.map(renderCardHtml).join('')
        : '<div class="scrum-column-empty">Brak zadań</div>';

      return `
        <div class="scrum-column" data-column="${escapeHtml(col.key)}">
          <div class="scrum-column-header">
            <span class="scrum-column-title">${escapeHtml(col.label)}</span>
            <span class="scrum-column-count">${colItems.length}</span>
          </div>
          <div class="scrum-column-cards">
            ${cardsHtml}
          </div>
        </div>
      `;
    }).join('');

    return `<div class="scrum-board-columns">${columnsHtml}</div>`;
  }

  function buildEpicsAndOutsideHtml() {
    if (!productDetail) return '';

    const epics = productDetail.epics || [];
    const epicsHtml = epics.map(ep => {
      const pct = ep.total > 0 ? Math.round((ep.done / ep.total) * 100) : 0;
      return `
        <span class="scrum-epic-chip" title="${escapeHtml(ep.title)} (${escapeHtml(ep.kind)})">
          <strong class="scrum-epic-id">${escapeHtml(ep.id)}</strong> ${escapeHtml(ep.title)}
          <span class="scrum-epic-ratio">${ep.done}/${ep.total}</span>
          <span class="scrum-epic-bar-track"><span class="scrum-epic-bar-fill" style="width: ${pct}%;"></span></span>
        </span>
      `;
    }).join('');

    const outsideItems = productDetail.outside_sprint || [];
    const outsideCount = outsideItems.length;
    const isExpanded = filters.outsideSprintExpanded;
    const chevron = isExpanded ? '▼' : '▶';

    let outsideContentHtml = '';
    if (isExpanded) {
      if (outsideItems.length === 0) {
        outsideContentHtml = '<div class="scrum-outside-empty">Brak otwartych zadań poza Sprintem.</div>';
      } else {
        const rows = outsideItems.map(item => {
          const repos = productDetail.repos || [];
          const repoInfo = repos.find(r => r.name === item.repo);
          const domainTag = repoInfo ? (repoInfo.domain || repoInfo.key) : '';

          let crossRepoHtml = '';
          const crossRepoMap = item.blocked_by_repo || {};
          const crossKeys = Object.keys(crossRepoMap);
          if (crossKeys.length > 0) {
            crossRepoHtml = crossKeys.map(k => `↗ ${crossRepoMap[k]}`).join(' ');
          }

          return `
            <div class="scrum-outside-item" onclick="ScrumBoard.openCardTask('${escapeHtml(item.repo)}', '${escapeHtml(item.ticket)}')">
              <span class="scrum-outside-badge">[${escapeHtml(domainTag || item.repo)}]</span>
              <span class="scrum-outside-ticket">${escapeHtml(item.ticket)}</span>
              <span class="scrum-outside-title">${escapeHtml(item.title || item.ticket)}</span>
              <span class="scrum-outside-role">${escapeHtml(item.role || '—')}</span>
              <span class="scrum-outside-status pill pill-need-fence">${escapeHtml(item.status)}</span>
              ${crossRepoHtml ? `<span class="scrum-cross-repo-badge">${escapeHtml(crossRepoHtml)}</span>` : ''}
            </div>
          `;
        }).join('');
        outsideContentHtml = `<div class="scrum-outside-list">${rows}</div>`;
      }
    }

    return `
      <div class="scrum-footer-bar">
        <div class="scrum-epics-summary">
          <span class="scrum-epics-title">Epiki:</span>
          ${epicsHtml || '<span class="empty-hint">Brak epików</span>'}
        </div>
        <div class="scrum-outside-summary">
          <button type="button" class="scrum-outside-toggle" onclick="ScrumBoard.toggleOutsideSprint()">
            <span class="scrum-chevron">${chevron}</span> Poza Sprintem: ${outsideCount}
          </button>
        </div>
      </div>
      ${isExpanded ? `<div class="scrum-outside-drawer">${outsideContentHtml}</div>` : ''}
    `;
  }

  function buildDependencyMapHtml() {
    if (!filters.showDependencyMap) return '';
    return `
      <div class="scrum-depmap-container">
        <div class="scrum-depmap-header">
          <h4>🗺️ Mapa zależności Sprintu (Mermaid)</h4>
        </div>
        <div id="scrum-mermaid-diagram-target" class="scrum-depmap-content">
          <div class="scrum-depmap-loading">Generowanie diagramu Mermaid...</div>
        </div>
      </div>
    `;
  }

  async function renderDependencyMapMermaid(currentSprint) {
    if (!filters.showDependencyMap) return;
    const target = document.getElementById('scrum-mermaid-diagram-target');
    if (!target) return;

    if (typeof mermaid === 'undefined') {
      target.innerHTML = '<div class="scrum-depmap-error">Biblioteka Mermaid nie została załadowana.</div>';
      return;
    }

    const items = (currentSprint && currentSprint.items) || [];
    if (items.length === 0) {
      target.innerHTML = '<div class="scrum-depmap-empty">Brak zadań w Sprincie do narysowania grafu.</div>';
      return;
    }

    const lines = [
      'graph LR',
      'classDef closed fill:#10b98122,stroke:#10b981,stroke-width:2px,color:#f0f4f8;',
      'classDef inprogress fill:#3b82f622,stroke:#3b82f6,stroke-width:2px,color:#f0f4f8;',
      'classDef review fill:#f59e0b22,stroke:#f59e0b,stroke-width:2px,color:#f0f4f8;',
      'classDef ready fill:#8b5cf622,stroke:#8b5cf6,stroke-width:1px,color:#f0f4f8;',
      'classDef backlog fill:#47556922,stroke:#475569,stroke-width:1px,color:#94a3b8;',
    ];

    const sanitizeId = (t) => 'T_' + String(t).replace(/[^a-zA-Z0-9_]/g, '_');

    items.forEach(it => {
      const nid = sanitizeId(it.ticket);
      const shortTitle = (it.title || it.ticket).slice(0, 26);
      const safeLabel = `${it.ticket}<br/>${shortTitle.replace(/"/g, "'")}`;

      let cls = 'backlog';
      if (it.column === 'DONE') cls = 'closed';
      else if (it.column === 'REVIEW') cls = 'review';
      else if (it.column === 'IN_PROGRESS') cls = 'inprogress';
      else if (it.column === 'READY') cls = 'ready';

      lines.push(`  ${nid}["${safeLabel}"]:::${cls}`);
    });

    items.forEach(it => {
      const nid = sanitizeId(it.ticket);
      const blocks = it.blocked_by || [];
      blocks.forEach(bt => {
        const bid = sanitizeId(bt);
        lines.push(`  ${bid} --> ${nid}`);
      });
    });

    const graphCode = lines.join('\n');
    try {
      const renderId = 'mermaid_scrum_' + Math.random().toString(36).substring(2, 9);
      const result = await mermaid.render(renderId, graphCode);
      target.innerHTML = result.svg;
    } catch (err) {
      console.warn('ScrumBoard: błąd renderowania diagramu Mermaid:', err);
      target.innerHTML = `<div class="scrum-depmap-error">Nie udało się wyrenderować grafu Mermaid: ${escapeHtml(err.message || String(err))}</div>`;
    }
  }

  function renderScrumBoard() {
    const root = document.getElementById('scrum-board-root');
    if (!root) return;

    if (!products || products.length === 0) {
      const signature = 'empty';
      renderIfChanged(root, signature, buildEmptyStateHtml);
      return;
    }

    const currentSprint = getActiveSprint();
    const signature = computeBoardSignature();

    const changed = renderIfChanged(root, signature, () => {
      return `
        ${buildBannerHtml(currentSprint)}
        ${buildFiltersHtml(currentSprint)}
        ${buildDependencyMapHtml()}
        ${buildColumnsHtml(currentSprint)}
        ${buildEpicsAndOutsideHtml()}
      `;
    });

    if (changed && filters.showDependencyMap) {
      renderDependencyMapMermaid(currentSprint);
    }
  }

  const ScrumBoard = {
    async init() {
      await fetchProductsList();
      if (selectedProductId) {
        await fetchProductDetail(selectedProductId);
      }
      renderScrumBoard();
      window.startVisiblePoll(pollScrumBoard, SCRUM_POLL_MS);
    },

    setProducts(newProducts) {
      products = newProducts || [];
      if (!selectedProductId && products.length > 0) {
        selectedProductId = products[0].id;
      }
      renderScrumBoard();
    },

    getLoadedProducts() {
      return products;
    },

    async onTabActivated() {
      await fetchProductsList();
      if (selectedProductId) {
        await fetchProductDetail(selectedProductId);
      }
      renderScrumBoard();
    },

    async onProductChange(productId) {
      selectedProductId = productId;
      safeStorageSet('scrum_selected_product', productId);
      filters.selectedRepos.clear();
      filters.selectedEpic = 'ALL';
      await fetchProductDetail(productId);
      renderScrumBoard();
    },

    onSprintChange(sprintId) {
      selectedSprintId = sprintId;
      if (selectedProductId) {
        safeStorageSet(`scrum_sprint_${selectedProductId}`, sprintId);
      }
      renderScrumBoard();
    },

    toggleRepoFilter(repoName) {
      if (filters.selectedRepos.has(repoName)) {
        filters.selectedRepos.delete(repoName);
      } else {
        filters.selectedRepos.add(repoName);
      }
      renderScrumBoard();
    },

    onEpicFilterChange(epicId) {
      filters.selectedEpic = epicId || 'ALL';
      renderScrumBoard();
    },

    toggleMaintenanceFilter(checked) {
      filters.onlyMaintenance = Boolean(checked);
      renderScrumBoard();
    },

    toggleDependencyMap(checked) {
      filters.showDependencyMap = Boolean(checked);
      renderScrumBoard();
      if (filters.showDependencyMap) {
        renderDependencyMapMermaid(getActiveSprint());
      }
    },

    toggleOutsideSprint() {
      filters.outsideSprintExpanded = !filters.outsideSprintExpanded;
      renderScrumBoard();
    },

    openCardTask(repo, ticket) {
      openCardTask(repo, ticket);
    },

    copyPlanningPrompt() {
      return copyPlanningPrompt();
    },
  };

  async function copyPlanningPrompt() {
    if (!selectedProductId) return;
    try {
      const res = await fetch(`/api/products/${encodeURIComponent(selectedProductId)}/planning-prompt`);
      if (!res.ok) {
        throw new Error(`Błąd HTTP ${res.status}`);
      }
      const data = await res.json();
      if (!data || !data.prompt) {
        throw new Error('Brak treści promptu w odpowiedzi');
      }
      try {
        await navigator.clipboard.writeText(data.prompt);
        const feedback = document.getElementById('planner-feedback');
        if (feedback) {
          feedback.textContent = '📋 Skopiowano prompt planowania Sprintu do schowka! Wklej go w czacie Second Brain.';
          feedback.className = 'feedback-msg alert-success';
          feedback.classList.remove('hidden');
          setTimeout(() => feedback.classList.add('hidden'), 5000);
        } else {
          alert('📋 Skopiowano prompt planowania Sprintu do schowka! Wklej go w czacie Second Brain.');
        }
      } catch (clipErr) {
        prompt('Skopiuj poniższy prompt i wklej w czacie Second Brain:', data.prompt);
      }
    } catch (err) {
      console.error('Błąd pobierania promptu planowania:', err);
      alert(`Nie udało się pobrać promptu planowania: ${err.message}`);
    }
  }

  function openCardTask(repo, ticket) {
    if (typeof window.openTaskModal === 'function') {
      window.openTaskModal(repo, ticket);
    } else if (typeof openTaskModal === 'function') {
      openTaskModal(repo, ticket);
    } else {
      console.warn('ScrumBoard: openTaskModal nie jest dostępne:', repo, ticket);
    }
  }

  window.ScrumBoard = ScrumBoard;
  window.isScrumTabActive = isScrumTabActive;
})();
