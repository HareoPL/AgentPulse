// AGP-189: kodowanie bez elementu DOM; wynik poprawny w treści i w atrybucie w podwójnym cudzysłowie.
const HTML_ENTITY_BY_CHAR = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

function escapeHtml(text) {
  if (text === null || text === undefined) return '';
  return String(text).replace(/[&<>"']/g, ch => HTML_ENTITY_BY_CHAR[ch]);
}

// AGP-189: treść pytania do akcji pochodzi z ostatniej odpowiedzi serwera, nigdy z atrybutu ani z HTML karty.
let questionActionData = { pending: new Map(), resolved: [] };

function rememberQuestionActionData(pendingGroups, resolvedCards) {
  const pendingById = new Map();
  pendingGroups.forEach(group => {
    Object.keys(group || {}).forEach(ticket => {
      (group[ticket] || []).forEach(q => pendingById.set(String(q.id), { ticket: ticket, q: q }));
    });
  });
  questionActionData = { pending: pendingById, resolved: resolvedCards };
}

// Treść idzie potem przez `send_keys` z Enterem — jedna linia, jak dawniej w napisie JS.
function singleLineQuestion(text) {
  return String(text || '').replace(/\r?\n/g, ' ');
}

// AGP-185: opcje eskalacji Zarządcy „A) …”, „B) …”; klik wysyła tekst opcji bez przedrostka litery.
const ESCALATION_OPTION_PREFIX_RE = /^[A-C]\) /;

function escalationOptionText(option) {
  return String(option || '').replace(ESCALATION_OPTION_PREFIX_RE, '');
}

function escalationOptionsHtml(q) {
  if (!Array.isArray(q.options) || q.options.length === 0) return '';
  return q.options.map((option, index) => {
    const isRecommended = String(option || '').charAt(0) === q.recommended;
    const title = isRecommended ? 'Opcja zalecana przez Zarządcę — wyślij jej tekst do workera' : 'Wyślij tekst tej opcji do workera';
    return `<button class="btn-ctx-pill" data-action="option" data-option-index="${index}" title="${escapeHtml(title)}">${isRecommended ? '⭐ ' : ''}${escapeHtml(option)}</button>`;
  }).join('');
}

// AGP-221: numerowane opcje z listy serwera (`choices`); klik wysyła numer z `questionActionData`.
function optionChoicesHtml(q) {
  if (!Array.isArray(q.choices) || q.choices.length === 0) return '';
  return q.choices.map((choice, index) => {
    const num = choice && choice.number !== undefined && choice.number !== null ? String(choice.number) : '';
    const label = choice && choice.label !== undefined && choice.label !== null ? String(choice.label) : '';
    if (!num) return '';
    return `<button class="btn-ctx-pill" data-action="choice" data-choice-index="${index}" title="${escapeHtml(`Wyślij numer opcji ${num} do workera`)}">${escapeHtml(`${num}. ${label}`)}</button>`;
  }).join('');
}

function yesNoButtonsHtml(q) {
  if (q.yes_no !== true) return '';
  return '<button class="btn-ctx-pill" data-action="yes" title="Szybko zatwierdź (wyślij y)">✓ Tak (y)</button>'
    + '<button class="btn-ctx-pill" data-action="no" title="Szybko odrzuć (wyślij n)">✕ Nie (n)</button>';
}

function pendingQuestionCardHtml(ticket, q) {
  const isSel = activeSelectedQuestion && activeSelectedQuestion.id === q.id ? 'selected' : '';
  return `
                <div class="question-card question-card-pending ${isSel}" data-qid="${escapeHtml(q.id)}" data-ticket="${escapeHtml(ticket)}" data-worker="${escapeHtml(q.worker_name || ticket)}">
                  <div class="question-card-header">
                    <span class="question-ticket">🎫 ${escapeHtml(ticket)} (${escapeHtml(q.worker_name)})</span>
                    <span class="question-click-hint">👆 Kliknij ➔ Wklej do czatu ↵</span>
                  </div>
                  <div class="question-text">${escapeHtml(q.question)}</div>
                  <div class="question-ctx-actions">
                    ${escalationOptionsHtml(q)}
                    ${optionChoicesHtml(q)}
                    <button class="btn-ctx-pill" data-action="chat" title="Wklej pytanie do dużego czatu z nową linią na odpowiedź">✍️ Odpowiedz w czacie</button>
                    ${yesNoButtonsHtml(q)}
                    <button class="btn-ctx-pill" data-action="focus" title="Przełącz fokus na terminal tego workera">🎯 Terminal Workera</button>
                  </div>
                </div>
              `;
}

// AGP-048: grupa „Czeka na Zarządcę” powstaje w skrypcie (terminal.html bez zmian); stary serwer bez pola ⇒ brak grupy.
function ensurePendingSupervisorGroup() {
  const existing = document.getElementById('group-pending-supervisor');
  if (existing || !containerPendingHuman || !containerPendingHuman.parentElement) return existing;
  const group = document.createElement('div');
  group.id = 'group-pending-supervisor';
  group.style.cssText = 'border-top: 1px solid #1e293b; padding-top: 10px;';
  group.innerHTML = `
    <div style="font-size: 10px; font-weight: 700; color: #f59e0b; text-transform: uppercase; margin-bottom: 6px; letter-spacing: 0.5px;">
      👑 Czeka na Zarządcę (zapas Planisty po 5 min): <span id="badge-pending-supervisor-count" class="decision-hub-badge badge-amber">0</span>
    </div>
    <div id="container-pending-supervisor"></div>`;
  containerPendingHuman.parentElement.insertAdjacentElement('afterend', group);
  return group;
}

function renderPendingSupervisor(data) {
  const pendingSup = data.pending_supervisor;
  const total = data.total_pending_supervisor_count || 0;
  if (!pendingSup || total === 0) {
    const stale = document.getElementById('group-pending-supervisor');
    if (stale) stale.remove();
    return;
  }
  ensurePendingSupervisorGroup();
  const badge = document.getElementById('badge-pending-supervisor-count');
  if (badge) badge.textContent = `${total}`;
  const container = document.getElementById('container-pending-supervisor');
  if (!container) return;
  const signature = JSON.stringify({ selected: activeSelectedQuestion ? activeSelectedQuestion.id : null, pending: pendingSup });
  renderIfChanged(container, signature, () => {
    let html = '';
    Object.keys(pendingSup).forEach(ticket => {
      (pendingSup[ticket] || []).forEach(q => { html += pendingQuestionCardHtml(ticket, q); });
    });
    return html;
  });
}

// AGP-185: sekcja „Rozwiązane przez Zarządcę” pod odpowiedziami Planisty; bez danych sekcja znika.
function ensureResolvedSupervisorGroup() {
  const existing = document.getElementById('group-resolved-supervisor');
  const anchor = containerResolvedPlanner ? containerResolvedPlanner.closest('details') : null;
  if (existing || !anchor) return existing;
  const group = document.createElement('div');
  group.id = 'group-resolved-supervisor';
  group.style.cssText = 'border-top: 1px solid #1e293b; padding-top: 8px;';
  group.innerHTML = `
    <div style="font-size: 11px; font-weight: 600; color: #fcd34d; margin-bottom: 6px;">
      👑 Rozwiązane przez Zarządcę (<span id="badge-resolved-supervisor-count">0</span>)
    </div>
    <div id="container-resolved-supervisor"></div>`;
  anchor.insertAdjacentElement('afterend', group);
  return group;
}

function resolvedSupervisorCardHtml(q) {
  return `
              <div class="question-card question-card-supervisor-resolved">
                <div class="question-card-header">
                  <span class="question-ticket">🎫 ${escapeHtml(q.ticket)}</span>
                  <span style="color: #fcd34d; font-size: 10px;">✓ Rozwiązane przez Zarządcę</span>
                </div>
                <div style="font-size: 11px; color: #cbd5e1; margin-bottom: 4px;"><strong>P:</strong> ${escapeHtml(q.question)}</div>
                <div class="planner-answer-text"><strong>Odp:</strong> ${escapeHtml(q.supervisor_answer || '')}</div>
                <div style="font-size: 10px; color: #94a3b8;">Źródło: ${escapeHtml(q.citation || '')}</div>
              </div>
            `;
}

function renderResolvedSupervisor(data) {
  const recent = (data.resolved_by_supervisor || []).slice(-10).reverse();
  if (recent.length === 0) {
    const stale = document.getElementById('group-resolved-supervisor');
    if (stale) stale.remove();
    return;
  }
  ensureResolvedSupervisorGroup();
  const badge = document.getElementById('badge-resolved-supervisor-count');
  if (badge) badge.textContent = `${data.total_resolved_by_supervisor_count || recent.length}`;
  const container = document.getElementById('container-resolved-supervisor');
  if (!container) return;
  renderIfChanged(container, JSON.stringify(recent), () => recent.map(resolvedSupervisorCardHtml).join(''));
}

function setQuestionBadge(badge, text, totalHuman) {
  if (!badge) return;
  badge.textContent = text;
  badge.className = `decision-hub-badge ${totalHuman > 0 ? 'badge-amber' : 'badge-emerald'}`;
}

function updateQuestionCounters(totalHuman, totalPlanner) {
  document.title = totalHuman > 0 ? `(${totalHuman}) ⚠️ Pytanie od workera — AgentPulse` : 'AgentPulse — Web Terminal Zarządcy';
  setQuestionBadge(badgeHumanCount, `${totalHuman} oczekujących`, totalHuman);
  setQuestionBadge(headerHumanBadge, `${totalHuman}`, totalHuman);
  setQuestionBadge(modalBadgeHumanCount, `${totalHuman} oczekujących`, totalHuman);
  if (badgePlannerCount) badgePlannerCount.textContent = `${totalPlanner}`;
  if (modalBadgePlannerCount) modalBadgePlannerCount.textContent = `${totalPlanner}`;
}

function pendingHumanHtml(pending) {
  const tickets = Object.keys(pending);
  if (tickets.length === 0) {
    return '<div style="font-size: 12px; color: #94a3b8; font-style: italic; padding: 6px 0;">Brak pytań wymagających interwencji. Kliknij dowolne szybkie pytanie poniżej lub pisz bezpośrednio w czacie po prawej.</div>';
  }
  let html = '';
  tickets.forEach(ticket => {
    (pending[ticket] || []).forEach(q => { html += pendingQuestionCardHtml(ticket, q); });
  });
  return html;
}

// `resolvedCards` = `resolved.slice(-10).reverse()`; `data-index` wskazuje pozycję w tej liście.
function resolvedPlannerHtml(resolvedCards) {
  if (resolvedCards.length === 0) {
    return '<div style="font-size: 11px; color: #64748b; font-style: italic;">Brak zarejestrowanych odpowiedzi w bieżącej sesji.</div>';
  }
  let html = '';
  resolvedCards.forEach((q, index) => {
    html += `
              <div class="question-card question-card-resolved" data-index="${index}">
                <div class="question-card-header">
                  <span class="question-ticket">🎫 ${escapeHtml(q.ticket)}</span>
                  <span style="color: #a7f3d0; font-size: 10px;">✓ Rozwiązane przez Planistę (Kliknij, aby wkleić)</span>
                </div>
                <div style="font-size: 11px; color: #cbd5e1; margin-bottom: 4px;"><strong>P:</strong> ${escapeHtml(q.question)}</div>
                <div class="planner-answer-text"><strong>Odp:</strong> ${escapeHtml(q.planner_answer || '')}</div>
              </div>
            `;
  });
  return html;
}

function loadHerdrQuestions() {
  return fetch('/api/herdr/questions')
    .then(res => res.json())
    .then(data => {
      if (data.status !== 'ok') return;
      const pending = data.pending_human || {};
      const resolvedRecent = (data.resolved_by_planner || []).slice(-10);
      rememberQuestionActionData([pending, data.pending_supervisor], resolvedRecent.slice().reverse());
      updateQuestionCounters(data.total_pending_human_count || 0, data.total_resolved_count || 0);
      const pendingSignature = JSON.stringify({
        selected: activeSelectedQuestion ? activeSelectedQuestion.id : null,
        pending: pending,
      });
      renderIfChanged(containerPendingHuman, pendingSignature, () => pendingHumanHtml(pending));
      renderPendingSupervisor(data);
      renderResolvedSupervisor(data);
      renderIfChanged(containerResolvedPlanner, JSON.stringify(resolvedRecent), () => resolvedPlannerHtml(questionActionData.resolved));
    })
    .catch(err => console.warn('Nie udało się pobrać pytań Herdr:', err));
}

window.sendQuestionReply = function (ticket, questionId, overrideAnswer) {
  const input = document.getElementById(`reply-input-${questionId}`);
  const answer = overrideAnswer !== undefined ? overrideAnswer : (input ? input.value.trim() : '');
  if (!answer) return;

  fetch('/api/herdr/questions/answer', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ticket: ticket, question_id: questionId, answer: answer })
  })
    .then(res => res.json())
    .then(res => {
      if (res.status === 'ok') {
        loadHerdrQuestions();
        setTimeout(refreshSupervisorPreview, 300);
      } else {
        alert(res.message || 'Błąd wysyłania odpowiedzi');
      }
    })
    .catch(err => alert('Błąd sieci: ' + err));
};

window.quickQuestionReply = function (ticket, questionId, quickAns) {
  window.sendQuestionReply(ticket, questionId, quickAns);
};

window.consultSupervisorWithQuestion = function (ticket, questionText) {
  window.selectTemplateQuestionForChat('supervisor', `[Pytanie od ${ticket}]: ${questionText}`);
};

window.focusWorkerFromModal = function (ticket) {
  closeDecisionModal();
  window.focusAgent(ticket, false);
};

if (btnRefreshQuestions) {
  btnRefreshQuestions.addEventListener('click', () => {
    syncModalTargetPills();
    loadHerdrQuestions();
    refreshSupervisorPreview();
    loadActiveAgents();
  });
}

function selectPendingQuestion(entry) {
  const q = entry.q;
  window.selectQuestionForChat(entry.ticket, q.id, q.worker_name || entry.ticket, singleLineQuestion(q.question));
}

function sendEscalationOption(entry, button) {
  const options = Array.isArray(entry.q.options) ? entry.q.options : [];
  const option = options[Number(button.getAttribute('data-option-index'))];
  if (option) window.quickQuestionReply(entry.ticket, entry.q.id, escalationOptionText(option));
}

function sendChoiceOption(entry, button) {
  const choices = Array.isArray(entry.q.choices) ? entry.q.choices : [];
  const choice = choices[Number(button.getAttribute('data-choice-index'))];
  if (choice && choice.number !== undefined && choice.number !== null && String(choice.number) !== '') {
    window.quickQuestionReply(entry.ticket, entry.q.id, String(choice.number));
  }
}

const QUESTION_BUTTON_ACTIONS = {
  chat: entry => selectPendingQuestion(entry),
  option: (entry, button) => sendEscalationOption(entry, button),
  choice: (entry, button) => sendChoiceOption(entry, button),
  yes: entry => window.quickQuestionReply(entry.ticket, entry.q.id, 'y'),
  no: entry => window.quickQuestionReply(entry.ticket, entry.q.id, 'n'),
  focus: entry => window.focusWorkerFromModal(entry.ticket),
};

// Kliknięcie w obszarze przycisków nigdy nie zaznacza karty (dawniej `stopPropagation`).
function handlePendingCardClick(card, target) {
  const entry = questionActionData.pending.get(card.getAttribute('data-qid'));
  if (!entry) return;
  const actions = target.closest('.question-ctx-actions');
  if (!actions) {
    selectPendingQuestion(entry);
    return;
  }
  const button = target.closest('[data-action]');
  const run = button && actions.contains(button) ? QUESTION_BUTTON_ACTIONS[button.getAttribute('data-action')] : null;
  if (run) run(entry, button);
}

function handleResolvedCardClick(card) {
  const q = questionActionData.resolved[Number(card.getAttribute('data-index'))];
  if (q) window.selectTemplateQuestionForChat(q.ticket || 'supervisor', singleLineQuestion(q.question));
}

function handleQuestionCardClick(event) {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const card = target.closest('.question-card');
  if (!card) return;
  if (card.classList.contains('question-card-resolved')) handleResolvedCardClick(card);
  else if (card.classList.contains('question-card-pending')) handlePendingCardClick(card, target);
}

// Jeden nasłuch na oknie centrum decyzji obejmuje też grupę z `ensurePendingSupervisorGroup`.
if (decisionModal) decisionModal.addEventListener('click', handleQuestionCardClick);
