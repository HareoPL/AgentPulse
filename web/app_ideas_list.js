function renderIdeasList(ideas) {
  const countBadge = document.getElementById('ideas-count-badge');
  const container = document.getElementById('ideas-list-container');
  if (!container) return;

  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : 'AgentPulse';

  const countActive = (ideas || []).filter(i => matchesIdeaFilter(i, 'ACTIVE')).length;
  const countNew = (ideas || []).filter(i => matchesIdeaFilter(i, 'NEW')).length;
  const countPlanned = (ideas || []).filter(i => matchesIdeaFilter(i, 'PLANNED')).length;
  const countDone = (ideas || []).filter(i => matchesIdeaFilter(i, 'DONE')).length;
  const countAll = (ideas || []).length;

  const btnActive = document.getElementById('filter-idea-active');
  const btnNew = document.getElementById('filter-idea-new');
  const btnPlanned = document.getElementById('filter-idea-planned');
  const btnDone = document.getElementById('filter-idea-done');
  const btnAll = document.getElementById('filter-idea-all');

  if (btnActive) btnActive.textContent = `🔥 Aktywne (${countActive})`;
  if (btnNew) btnNew.textContent = `🆕 Nowe (${countNew})`;
  if (btnPlanned) btnPlanned.textContent = `📋 Zaplanowane (${countPlanned})`;
  if (btnDone) btnDone.textContent = `✓ Zrealizowane (${countDone})`;
  if (btnAll) btnAll.textContent = `Wszystkie (${countAll})`;

  if (!ideas || ideas.length === 0) {
    if (countBadge) countBadge.textContent = '0 pomysłów';
    container.innerHTML = `<div class="empty-state">Brak zapisanych pomysłów w skrzynce <code>work/${escapeHtml(repoName)}/inbox</code>.<br>Kliknij <strong>+ Nowy pomysł</strong> powyżej, aby dodać pierwszy szkic.</div>`;
    return;
  }

  const visibleIdeas = ideas.filter(idea => matchesIdeaFilter(idea, currentIdeaFilter));

  if (countBadge) {
    if (currentIdeaFilter === 'ACTIVE' && countActive !== countAll) {
      countBadge.textContent = `${countActive} z ${countAll} pomysłów`;
    } else {
      countBadge.textContent = `${visibleIdeas.length} ${formatIdeaCount(visibleIdeas.length)}`;
    }
  }

  if (visibleIdeas.length === 0) {
    let emptyText = 'Brak aktywnych pomysłów w tym projekcie.';
    if (currentIdeaFilter === 'DONE') emptyText = 'Brak zrealizowanych pomysłów w tym projekcie.';
    else if (currentIdeaFilter === 'PLANNED') emptyText = 'Brak zaplanowanych pomysłów w tym projekcie.';
    else if (currentIdeaFilter === 'NEW') emptyText = 'Brak nowych pomysłów do analizy.';
    container.innerHTML = `<div class="empty-state">${emptyText}</div>`;
    return;
  }

  container.innerHTML = '';
  visibleIdeas.forEach(idea => {
    const rawStatus = idea.status || 'NOWY_DO_ANALIZY';
    const cat = (idea.status_category || 'NEW').toUpperCase();
    let statusClass = 'idea-status-default';
    if (cat === 'DONE') {
      statusClass = 'idea-status-done';
    } else if (cat === 'PLANNED') {
      statusClass = 'idea-status-planned';
    } else if (cat === 'NEW') {
      statusClass = 'idea-status-new';
    }

    const row = document.createElement('div');
    row.className = 'idea-card idea-row';
    row.title = idea.content || '';

    let ticketsHtml = '';
    if (idea.linked_tickets && idea.linked_tickets.length > 0) {
      ticketsHtml = idea.linked_tickets.map(t =>
        `<button type="button" class="ticket-badge-btn" onclick="event.stopPropagation(); openTaskPreviewModal('${escapeHtml(repoName)}', '${escapeHtml(t)}')" title="Podgląd zadania ${escapeHtml(t)}">${escapeHtml(t)}</button>`
      ).join(' ');
    }

    const analysisHtml = idea.has_planner_analysis
      ? `<span class="badge-analysis" title="Pomysł zawiera sekcję '## Analiza Planisty'">🔍 Po analizie</span>`
      : '';

    const isDone = (cat === 'DONE');
    const actionBtnHtml = isDone
      ? `<button type="button" class="btn-action-restore" title="Przywróć do analizy" onclick="event.stopPropagation(); changeIdeaStatus('${escapeHtml(repoName)}', '${escapeHtml(idea.id)}', 'NOWY_DO_ANALIZY')">↩️ Przywróć</button>`
      : `<button type="button" class="btn-action-done" title="Oznacz jako zrealizowany" onclick="event.stopPropagation(); changeIdeaStatus('${escapeHtml(repoName)}', '${escapeHtml(idea.id)}', 'ZREALIZOWANY')">✓ Zrealizuj</button>`;

    const repoBadgeHtml = idea.repo
      ? `<span class="pill idea-repo-badge" title="Repozytorium docelowe: ${escapeHtml(idea.repo)}">📦 ${escapeHtml(idea.repo === 'wszystkie' ? 'Cały projekt' : idea.repo)}</span>`
      : '';

    row.innerHTML = `
      <div class="idea-row-main" onclick="openIdeaDetailView('${escapeHtml(idea.id)}')" title="Kliknij, aby otworzyć podgląd pomysłu">
        <span class="idea-row-date">${escapeHtml(idea.date)}</span>
        ${repoBadgeHtml}
        <span class="idea-status-badge ${statusClass}">${escapeHtml(rawStatus)}</span>
        ${analysisHtml}
        ${ticketsHtml}
        <span class="idea-row-title">${escapeHtml(idea.title)}</span>
      </div>
      <div class="idea-row-actions">
        ${actionBtnHtml}
        <button type="button" class="btn-idea-copy" title="Skopiuj gotowy prompt do czatu Second Brain" onclick="event.stopPropagation(); copyIdeaPrompt('${escapeHtml(idea.id)}')">📋 Kopiuj prompt</button>
        <button type="button" class="btn-idea-edit" title="Edytuj pomysł" onclick="event.stopPropagation(); editIdea('${escapeHtml(idea.id)}')">✏️ Edytuj</button>
        <button type="button" class="btn-idea-delete" title="Usuń pomysł ze skrzynki" onclick="event.stopPropagation(); deleteIdea('${escapeHtml(idea.id)}')">🗑️ Usuń</button>
      </div>
    `;
    row._ideaData = idea;
    container.appendChild(row);
  });
}

async function loadIdeasForSelectedRepo() {
  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : (loadedRepositories && loadedRepositories.length > 0 ? loadedRepositories[0].name : 'AgentPulse');

  syncPlannerSubrepoVisibility(repoName);

  const subrepoSelect = document.getElementById('planner-subrepo-select');
  const subrepoGroup = document.getElementById('planner-subrepo-group');
  const isMultiRepo = subrepoGroup && !subrepoGroup.classList.contains('hidden');
  const subrepoVal = (subrepoSelect && isMultiRepo) ? subrepoSelect.value.trim() : '';

  const labelEl = document.getElementById('ideas-current-repo-label');
  if (labelEl) {
    labelEl.textContent = (isMultiRepo && subrepoVal && subrepoVal !== 'wszystkie')
      ? `${repoName}/${subrepoVal}`
      : repoName;
  }

  const container = document.getElementById('ideas-list-container');
  if (!container) return;

  closeIdeaDetailView();
  container.innerHTML = '<div class="empty-state">Ładowanie pomysłów z Second Brain...</div>';

  try {
    const query = (isMultiRepo && subrepoVal && subrepoVal !== 'wszystkie')
      ? `?target_repo=${encodeURIComponent(subrepoVal)}`
      : '';
    const res = await fetch(`/api/ideas/${encodeURIComponent(repoName)}${query}`);
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    const ideas = data.ideas || [];
    cachedIdeasForCurrentRepo = ideas;
    renderIdeasList(ideas);
  } catch (err) {
    console.error('Błąd pobierania pomysłów:', err);
    container.innerHTML = `<div class="feedback-msg error">Błąd odczytu pomysłów: ${escapeHtml(err.message)}</div>`;
  }
}

async function submitIdeaForm(event) {
  if (event) event.preventDefault();

  const repoSelect = document.getElementById('planner-repo-select');
  const titleInput = document.getElementById('idea-title-input');
  const descEl = document.getElementById('planner-feature-desc');
  const statusSelect = document.getElementById('idea-status-select');
  const ticketsInput = document.getElementById('idea-tickets-input');
  const editIdInput = document.getElementById('idea-edit-id');
  const btn = document.getElementById('btn-submit-planner');
  const feedback = document.getElementById('planner-feedback');

  const repoName = repoSelect ? repoSelect.value.trim() : 'AgentPulse';
  const title = titleInput ? titleInput.value.trim() : '';
  const content = descEl ? descEl.value.trim() : '';
  const ideaId = editIdInput ? editIdInput.value.trim() : '';
  const status = statusSelect ? statusSelect.value : undefined;
  const ticketsRaw = ticketsInput ? ticketsInput.value.trim() : '';
  const tickets = ticketsRaw ? ticketsRaw.split(/[,\s]+/).map(t => t.trim()).filter(Boolean) : undefined;

  const subrepoGroup = document.getElementById('planner-subrepo-group');
  const subrepoSelect = document.getElementById('planner-subrepo-select');
  const targetRepo = (subrepoGroup && !subrepoGroup.classList.contains('hidden') && subrepoSelect)
    ? subrepoSelect.value.trim()
    : 'wszystkie';

  if (!title || !content) {
    if (feedback) {
      feedback.textContent = 'Proszę podać zarówno tytuł, jak i treść pomysłu.';
      feedback.className = 'feedback-msg error';
      feedback.classList.remove('hidden');
    }
    return;
  }

  const originalText = btn ? btn.textContent : '💾 Zapisz w Second Brain';
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Zapisywanie...';
  }

  try {
    const payload = {
      title,
      content,
      idea_id: ideaId || null,
      target_repo: targetRepo,
    };
    if (status) payload.status = status;
    if (tickets) payload.tickets = tickets;

    const res = await fetch(`/api/ideas/${encodeURIComponent(repoName)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify(payload),
    });

    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    if (feedback) {
      feedback.textContent = `✅ Zapisano pomysł '${escapeHtml(title)}' w work/${escapeHtml(repoName)}/inbox! Możesz go teraz skopiować do czatu.`;
      feedback.className = 'feedback-msg alert-success';
      feedback.classList.remove('hidden');
      setTimeout(() => feedback.classList.add('hidden'), 4000);
    }

    cancelIdeaForm();
    await loadIdeasForSelectedRepo();
  } catch (err) {
    console.error('Błąd zapisu pomysłu:', err);
    if (feedback) {
      feedback.textContent = `Błąd: ${err.message}`;
      feedback.className = 'feedback-msg error';
      feedback.classList.remove('hidden');
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = originalText;
    }
  }
}

// Alias dla wstecznej kompatybilności submitPlanner
async function submitPlanner(event) {
  return submitIdeaForm(event);
}

function editIdea(ideaId) {
  const container = document.getElementById('ideas-list-container');
  if (!container) return;
  const cards = container.querySelectorAll('.idea-card, .idea-row');
  let targetIdea = null;
  cards.forEach(c => {
    if (c._ideaData && c._ideaData.id === ideaId) {
      targetIdea = c._ideaData;
    }
  });

  if (!targetIdea && cachedIdeasForCurrentRepo) {
    targetIdea = cachedIdeasForCurrentRepo.find(i => i.id === ideaId);
  }

  if (!targetIdea) return;

  const titleInput = document.getElementById('idea-title-input');
  const descEl = document.getElementById('planner-feature-desc');
  const statusSelect = document.getElementById('idea-status-select');
  const ticketsInput = document.getElementById('idea-tickets-input');
  const editIdInput = document.getElementById('idea-edit-id');
  const formTitle = document.getElementById('idea-form-title');
  const submitBtn = document.getElementById('btn-submit-planner');

  if (titleInput) titleInput.value = targetIdea.title;
  if (descEl) descEl.value = targetIdea.content;
  if (editIdInput) editIdInput.value = targetIdea.id;
  if (statusSelect) {
    statusSelect.value = targetIdea.status_category === 'DONE' ? 'ZREALIZOWANY' : (targetIdea.status_category === 'PLANNED' ? 'ZAPLANOWANY' : 'NOWY_DO_ANALIZY');
  }
  if (ticketsInput) {
    ticketsInput.value = (targetIdea.linked_tickets && targetIdea.linked_tickets.length > 0) ? targetIdea.linked_tickets.join(', ') : '';
  }
  const subrepoSelect = document.getElementById('planner-subrepo-select');
  if (subrepoSelect && targetIdea.repo) {
    subrepoSelect.value = targetIdea.repo;
  }
  if (formTitle) formTitle.textContent = `Edycja pomysłu: ${targetIdea.title}`;
  if (submitBtn) submitBtn.textContent = '💾 Zapisz zmiany';

  closeIdeaDetailView();
  setIdeaDescMode('edit');
  toggleNewIdeaForm(true);
  if (titleInput) titleInput.focus();
}

async function deleteIdea(ideaId) {
  const select = document.getElementById('planner-repo-select');
  const repoName = select ? select.value.trim() : 'AgentPulse';

  if (!confirm(`Czy na pewno chcesz usunąć pomysł "${ideaId}" ze skrzynki Second Brain?`)) {
    return;
  }

  try {
    const res = await fetch(`/api/ideas/${encodeURIComponent(repoName)}/${encodeURIComponent(ideaId)}`, {
      method: 'DELETE',
    });
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.message || `HTTP ${res.status}`);
    }

    const feedback = document.getElementById('planner-feedback');
    if (feedback) {
      feedback.textContent = `🗑️ Usunięto pomysł '${escapeHtml(ideaId)}'.`;
      feedback.className = 'feedback-msg alert-success';
      feedback.classList.remove('hidden');
      setTimeout(() => feedback.classList.add('hidden'), 3000);
    }

    loadIdeasForSelectedRepo();
  } catch (err) {
    console.error('Błąd usuwania pomysłu:', err);
    alert(`Nie udało się usunąć pomysłu: ${err.message}`);
  }
}

async function copyIdeaPrompt(ideaId) {
  const container = document.getElementById('ideas-list-container');
  if (!container) return;
  const cards = container.querySelectorAll('.idea-card');
  let targetIdea = null;
  cards.forEach(c => {
    if (c._ideaData && c._ideaData.id === ideaId) {
      targetIdea = c._ideaData;
    }
  });

  if (!targetIdea || !targetIdea.prompt) return;

  try {
    await navigator.clipboard.writeText(targetIdea.prompt);
    const feedback = document.getElementById('planner-feedback');
    if (feedback) {
      feedback.textContent = `📋 Skopiowano prompt dla Architekta do schowka! Wklej go w czacie Second Brain.`;
      feedback.className = 'feedback-msg alert-success';
      feedback.classList.remove('hidden');
      setTimeout(() => feedback.classList.add('hidden'), 5000);
    } else {
      alert('Skopiowano prompt do schowka! Wklej go w czacie Second Brain.');
    }
  } catch (err) {
    console.error('Błąd kopiowania do schowka:', err);
    prompt('Skopiuj poniższy prompt i wklej w czacie Second Brain:', targetIdea.prompt);
  }
}
