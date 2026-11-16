function openPlannerModal(defaultRepoName) {
  const select = document.getElementById('planner-repo-select');
  if (select) {
    select.innerHTML = '';
    const products = loadedProducts || [];
    const repos = loadedRepositories || [];
    const prodRepoNames = new Set();
    products.forEach(p => (p.repos || []).forEach(r => prodRepoNames.add(r.name)));
    const standaloneRepos = repos.filter(r => !prodRepoNames.has(r.name));

    if (products.length === 0 && standaloneRepos.length === 0) {
      const opt = document.createElement('option');
      opt.value = 'AgentPulse';
      opt.textContent = 'AgentPulse';
      select.appendChild(opt);
    } else {
      products.forEach(p => {
        const opt = document.createElement('option');
        opt.value = p.id;
        opt.textContent = p.title ? `${p.title} (${p.id})` : p.id;
        select.appendChild(opt);
      });
      standaloneRepos.forEach(r => {
        const opt = document.createElement('option');
        opt.value = r.name;
        opt.textContent = r.name;
        select.appendChild(opt);
      });
    }

    if (defaultRepoName) {
      const matchedProd = products.find(p => p.id === defaultRepoName || (p.repos || []).some(r => r.name === defaultRepoName));
      if (matchedProd) {
        select.value = matchedProd.id;
      } else {
        select.value = defaultRepoName;
      }
    }
  }

  const selectedProj = select ? select.value.trim() : 'AgentPulse';
  syncPlannerSubrepoVisibility(selectedProj);
  if (defaultRepoName) {
    const subrepoSelect = document.getElementById('planner-subrepo-select');
    if (subrepoSelect && Array.from(subrepoSelect.options).some(o => o.value === defaultRepoName)) {
      subrepoSelect.value = defaultRepoName;
    }
  }

  // Wypełnienie opcji planera wartościami zapisanego narzędzia (AGP-037: tylko jego modele i tryby)
  const plannerModelSelect = document.getElementById('planner-model-select');
  if (plannerModelSelect) plannerModelSelect.innerHTML = '';
  applyToolCapabilities('planner', plannerTool(), globalConfig.agent_mode, globalConfig.effort);
  populateModelDropdowns();
  if (!modelsByTool[plannerTool()]) fetchAvailableModels(plannerTool(), false);

  // Resetujemy formularz do trybu zwiniętego i wczytujemy listę szkiców
  cancelIdeaForm();
  currentIdeaFilter = 'ACTIVE';
  const ideasBar = document.getElementById('ideas-filter-bar');
  if (ideasBar) {
    ideasBar.querySelectorAll('.filter-pill-sm').forEach(btn => {
      if (btn.getAttribute('data-idea-filter') === 'ACTIVE') {
        btn.classList.add('active');
      } else {
        btn.classList.remove('active');
      }
    });
  }
  loadIdeasForSelectedRepo();

  const feedback = document.getElementById('planner-feedback');
  if (feedback) {
    feedback.classList.add('hidden');
    feedback.textContent = '';
  }

  const modal = document.getElementById('planner-modal');
  if (modal) modal.classList.remove('hidden');
}

function openIdeasModal(defaultRepoName) {
  return openPlannerModal(defaultRepoName);
}

function setIdeaDescMode(mode) {
  const descEl = document.getElementById('planner-feature-desc');
  const previewEl = document.getElementById('idea-desc-preview');
  const btnEdit = document.getElementById('btn-idea-desc-edit');
  const btnPreview = document.getElementById('btn-idea-desc-preview');
  const repoSelect = document.getElementById('planner-repo-select');
  const repoName = repoSelect ? repoSelect.value.trim() : 'AgentPulse';

  if (mode === 'preview') {
    if (btnPreview) btnPreview.classList.add('active');
    if (btnEdit) btnEdit.classList.remove('active');
    if (descEl) descEl.classList.add('hidden');
    if (previewEl) {
      previewEl.classList.remove('hidden');
      const text = descEl ? descEl.value : '';
      if (window.renderMarkdownToElement) {
        window.renderMarkdownToElement(previewEl, text, {
          repoId: repoName,
          baseDir: `work/${repoName}/inbox`,
        });
      }
    }
  } else {
    if (btnEdit) btnEdit.classList.add('active');
    if (btnPreview) btnPreview.classList.remove('active');
    if (previewEl) previewEl.classList.add('hidden');
    if (descEl) descEl.classList.remove('hidden');
  }
}

function toggleNewIdeaForm(show) {
  const formContainer = document.getElementById('idea-form-container');
  const listSection = document.getElementById('ideas-list-section');
  const toggleBtn = document.getElementById('btn-toggle-new-idea');
  if (!formContainer) return;

  const shouldShow = (typeof show === 'boolean') ? show : formContainer.classList.contains('hidden');

  if (shouldShow) {
    closeIdeaDetailView();
    formContainer.classList.remove('hidden');
    if (listSection) listSection.classList.add('hidden');
    if (toggleBtn) toggleBtn.textContent = '📋 Pokaż listę szkiców';
    const titleInput = document.getElementById('idea-title-input');
    if (titleInput && !titleInput.value) titleInput.focus();
  } else {
    formContainer.classList.add('hidden');
    if (listSection) listSection.classList.remove('hidden');
    if (toggleBtn) toggleBtn.textContent = '+ Nowy pomysł';
  }
}

function cancelIdeaForm() {
  clearPlannerDraft();
  const editId = document.getElementById('idea-edit-id');
  if (editId) editId.value = '';
  const formTitle = document.getElementById('idea-form-title');
  if (formTitle) formTitle.textContent = 'Dodaj nowy pomysł';
  const submitBtn = document.getElementById('btn-submit-planner');
  if (submitBtn) submitBtn.textContent = '💾 Zapisz w Second Brain';
  toggleNewIdeaForm(false);
}

function clearPlannerDraft() {
  const title = document.getElementById('idea-title-input');
  if (title) title.value = '';
  const desc = document.getElementById('planner-feature-desc');
  if (desc) desc.value = '';
  const statusSelect = document.getElementById('idea-status-select');
  if (statusSelect) statusSelect.value = 'NOWY_DO_ANALIZY';
  const ticketsInput = document.getElementById('idea-tickets-input');
  if (ticketsInput) ticketsInput.value = '';
  const editId = document.getElementById('idea-edit-id');
  if (editId) editId.value = '';
  setIdeaDescMode('edit');
  try {
    localStorage.removeItem('agentpulse_planner_draft');
  } catch (e) {}
}

function closePlannerModal() {
  const modal = document.getElementById('planner-modal');
  if (modal) modal.classList.add('hidden');
  closeIdeaDetailView();
}

function closeIdeasModal() {
  closePlannerModal();
}

function handlePlannerBackdropClick(event) {
  if (event && event.target && event.target.id === 'planner-modal') {
    closePlannerModal();
  }
}

function handleIdeasBackdropClick(event) {
  handlePlannerBackdropClick(event);
}

async function launchPlannerFromHeader() {
  const defaultRepo = (loadedTasks && loadedTasks.length > 0 && loadedTasks[0].repoName)
    ? loadedTasks[0].repoName
    : (loadedRepositories && loadedRepositories.length > 0 ? loadedRepositories[0].name : 'AgentPulse');
  openPlannerModal(defaultRepo);
}

function formatIdeaCount(count) {
  if (count === 1) return 'pomysł';
  if (count >= 2 && count <= 4) return 'pomysły';
  return 'pomysłów';
}

function matchesIdeaFilter(idea, filter) {
  let cat = idea.status_category;
  if (!cat) {
    const status = (idea.status || '').toUpperCase();
    if (status.includes('ZREALIZOWAN') || status.includes('ZAMKNI') || status.includes('DONE')) {
      cat = 'DONE';
    } else if (status.includes('ZAPLANOWAN') || (idea.linked_tickets && idea.linked_tickets.length > 0)) {
      cat = 'PLANNED';
    } else {
      cat = 'NEW';
    }
  }
  cat = cat.toUpperCase();

  if (filter === 'ACTIVE') {
    return cat !== 'DONE';
  }
  if (filter === 'NEW') {
    return cat === 'NEW';
  }
  if (filter === 'PLANNED') {
    return cat === 'PLANNED';
  }
  if (filter === 'DONE') {
    return cat === 'DONE';
  }
  return true;
}

function setIdeaStatusFilter(filterKey) {
  currentIdeaFilter = filterKey;
  const bar = document.getElementById('ideas-filter-bar');
  if (bar) {
    bar.querySelectorAll('.filter-pill-sm').forEach(btn => {
      if (btn.getAttribute('data-idea-filter') === filterKey) {
        btn.classList.add('active');
      } else {
        btn.classList.remove('active');
      }
    });
  }
  renderIdeasList(cachedIdeasForCurrentRepo || []);
}

let currentViewedIdea = null;

function openIdeaDetailView(ideaOrId) {
  let idea = typeof ideaOrId === 'string'
    ? (cachedIdeasForCurrentRepo || []).find(i => i.id === ideaOrId)
    : ideaOrId;

  if (!idea) return;
  currentViewedIdea = idea;

  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : 'AgentPulse';

  const viewContainer = document.getElementById('idea-view-container');
  const listContainer = document.getElementById('ideas-list-container');
  const filterBar = document.getElementById('ideas-filter-bar');

  if (listContainer) listContainer.classList.add('hidden');
  if (filterBar) filterBar.classList.add('hidden');
  if (viewContainer) viewContainer.classList.remove('hidden');

  setText('idea-view-title', idea.title || 'Pomysł');

  const badgeEl = document.getElementById('idea-view-status-badge');
  if (badgeEl) {
    const rawStatus = idea.status || 'NOWY_DO_ANALIZY';
    badgeEl.textContent = rawStatus;
    const cat = (idea.status_category || 'NEW').toUpperCase();
    let badgeClass = 'pill pill-yellow';
    if (cat === 'DONE') badgeClass = 'pill pill-green';
    else if (cat === 'PLANNED') badgeClass = 'pill pill-purple';
    badgeEl.className = badgeClass;
  }

  const ticketsContainer = document.getElementById('idea-view-tickets-container');
  if (ticketsContainer) {
    if (idea.linked_tickets && idea.linked_tickets.length > 0) {
      ticketsContainer.innerHTML = idea.linked_tickets.map(t =>
        `<button type="button" class="ticket-badge-btn" onclick="openTaskPreviewModal('${escapeHtml(repoName)}', '${escapeHtml(t)}')" title="Podgląd zadania ${escapeHtml(t)}">${escapeHtml(t)}</button>`
      ).join(' ');
      ticketsContainer.classList.remove('hidden');
    } else {
      ticketsContainer.innerHTML = '';
      ticketsContainer.classList.add('hidden');
    }
  }

  const toggleBtn = document.getElementById('btn-idea-view-status-toggle');
  if (toggleBtn) {
    if (idea.status_category === 'DONE') {
      toggleBtn.textContent = '↩️ Przywróć';
      toggleBtn.className = 'btn btn-sm btn-action-restore';
    } else {
      toggleBtn.textContent = '✓ Zrealizuj';
      toggleBtn.className = 'btn btn-sm btn-action-done';
    }
  }

  const rawEl = document.getElementById('idea-view-raw');
  const renderedEl = document.getElementById('idea-view-rendered');
  if (rawEl) rawEl.textContent = idea.content || '';
  if (renderedEl && window.renderMarkdownToElement) {
    window.renderMarkdownToElement(renderedEl, idea.content || '', {
      repoId: repoName,
      baseDir: `work/${repoName}/inbox`,
    });
  }

  setIdeaViewMode('rendered');
}

function closeIdeaDetailView() {
  const viewContainer = document.getElementById('idea-view-container');
  const listContainer = document.getElementById('ideas-list-container');
  const filterBar = document.getElementById('ideas-filter-bar');

  if (viewContainer) viewContainer.classList.add('hidden');
  if (listContainer) listContainer.classList.remove('hidden');
  if (filterBar) filterBar.classList.remove('hidden');
  currentViewedIdea = null;
}

function setIdeaViewMode(mode) {
  const renderedEl = document.getElementById('idea-view-rendered');
  const rawEl = document.getElementById('idea-view-raw');
  const btnRendered = document.getElementById('btn-idea-view-rendered');
  const btnRaw = document.getElementById('btn-idea-view-raw');

  if (mode === 'raw') {
    if (btnRaw) btnRaw.classList.add('active');
    if (btnRendered) btnRendered.classList.remove('active');
    if (renderedEl) renderedEl.classList.add('hidden');
    if (rawEl) rawEl.classList.remove('hidden');
  } else {
    if (btnRendered) btnRendered.classList.add('active');
    if (btnRaw) btnRaw.classList.remove('active');
    if (rawEl) rawEl.classList.add('hidden');
    if (renderedEl) renderedEl.classList.remove('hidden');
  }
}

function toggleCurrentIdeaStatus() {
  if (!currentViewedIdea) return;
  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : 'AgentPulse';
  const newStatus = (currentViewedIdea.status_category === 'DONE') ? 'NOWY_DO_ANALIZY' : 'ZREALIZOWANY';
  changeIdeaStatus(repoName, currentViewedIdea.id, newStatus);
}

function editCurrentIdea() {
  if (!currentViewedIdea) return;
  const id = currentViewedIdea.id;
  closeIdeaDetailView();
  editIdea(id);
}

async function changeIdeaStatus(repoName, ideaId, newStatus, tickets = null) {
  try {
    const payload = { status: newStatus };
    if (tickets) payload.tickets = tickets;

    const res = await fetch(`/api/ideas/${encodeURIComponent(repoName)}/${encodeURIComponent(ideaId)}/status`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify(payload),
    });

    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    showToast(`Zaktualizowano status pomysłu: ${newStatus}`, 'success', 3000);
    await loadIdeasForSelectedRepo();

    if (currentViewedIdea && currentViewedIdea.id === ideaId) {
      if (data.idea) {
        openIdeaDetailView(data.idea);
      } else {
        closeIdeaDetailView();
      }
    }
  } catch (err) {
    console.error('Błąd zmiany statusu pomysłu:', err);
    showToast(`Błąd zmiany statusu: ${err.message}`, 'error', 5000);
  }
}
