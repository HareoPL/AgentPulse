function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text || '';
  return div.innerHTML;
}

function escapeJsSingle(text) {
  return String(text || '')
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/\r?\n/g, ' ');
}

function loadHerdrQuestions() {
  return fetch('/api/herdr/questions')
    .then(res => res.json())
    .then(data => {
      if (data.status !== 'ok') return;

      const pending = data.pending_human || {};
      const resolved = data.resolved_by_planner || [];
      const totalHuman = data.total_pending_human_count || 0;
      const totalPlanner = data.total_resolved_count || 0;

      if (totalHuman > 0) {
        document.title = `(${totalHuman}) ⚠️ Pytanie od workera — AgentPulse`;
      } else {
        document.title = 'AgentPulse — Web Terminal Zarządcy';
      }

      if (badgeHumanCount) {
        badgeHumanCount.textContent = `${totalHuman} oczekujących`;
        badgeHumanCount.className = `decision-hub-badge ${totalHuman > 0 ? 'badge-amber' : 'badge-emerald'}`;
      }
      if (headerHumanBadge) {
        headerHumanBadge.textContent = `${totalHuman}`;
        headerHumanBadge.className = `decision-hub-badge ${totalHuman > 0 ? 'badge-amber' : 'badge-emerald'}`;
      }
      if (modalBadgeHumanCount) {
        modalBadgeHumanCount.textContent = `${totalHuman} oczekujących`;
        modalBadgeHumanCount.className = `decision-hub-badge ${totalHuman > 0 ? 'badge-amber' : 'badge-emerald'}`;
      }
      if (badgePlannerCount) badgePlannerCount.textContent = `${totalPlanner}`;
      if (modalBadgePlannerCount) modalBadgePlannerCount.textContent = `${totalPlanner}`;

      const pendingSignature = JSON.stringify({
        selected: activeSelectedQuestion ? activeSelectedQuestion.id : null,
        pending: pending,
      });
      renderIfChanged(containerPendingHuman, pendingSignature, () => {
        const tickets = Object.keys(pending);
        if (tickets.length === 0) {
          return '<div style="font-size: 12px; color: #94a3b8; font-style: italic; padding: 6px 0;">Brak pytań wymagających interwencji. Kliknij dowolne szybkie pytanie poniżej lub pisz bezpośrednio w czacie po prawej.</div>';
        } else {
          let html = '';
          tickets.forEach(ticket => {
            const questions = pending[ticket] || [];
            questions.forEach(q => {
              const isSel = activeSelectedQuestion && activeSelectedQuestion.id === q.id ? 'selected' : '';
              const safeTicket = escapeJsSingle(ticket);
              const safeQid = escapeJsSingle(q.id);
              const safeWorker = escapeJsSingle(q.worker_name || ticket);
              const safeQuestion = escapeJsSingle(q.question);
              html += `
                <div class="question-card question-card-pending ${isSel}" data-qid="${escapeHtml(q.id)}" data-ticket="${escapeHtml(ticket)}" onclick="window.selectQuestionForChat('${safeTicket}', '${safeQid}', '${safeWorker}', '${safeQuestion}')">
                  <div class="question-card-header">
                    <span class="question-ticket">🎫 ${escapeHtml(ticket)} (${escapeHtml(q.worker_name)})</span>
                    <span class="question-click-hint">👆 Kliknij ➔ Wklej do czatu ↵</span>
                  </div>
                  <div class="question-text">${escapeHtml(q.question)}</div>
                  <div class="question-ctx-actions" onclick="event.stopPropagation();">
                    <button class="btn-ctx-pill" onclick="window.selectQuestionForChat('${safeTicket}', '${safeQid}', '${safeWorker}', '${safeQuestion}')" title="Wklej pytanie do dużego czatu z nową linią na odpowiedź">✍️ Odpowiedz w czacie</button>
                    <button class="btn-ctx-pill" onclick="window.quickQuestionReply('${safeTicket}', '${safeQid}', 'y')" title="Szybko zatwierdź (wyślij y)">✓ Tak (y)</button>
                    <button class="btn-ctx-pill" onclick="window.quickQuestionReply('${safeTicket}', '${safeQid}', 'n')" title="Szybko odrzuć (wyślij n)">✕ Nie (n)</button>
                    <button class="btn-ctx-pill" onclick="window.focusWorkerFromModal('${safeTicket}')" title="Przełącz fokus na terminal tego workera">🎯 Terminal Workera</button>
                  </div>
                </div>
              `;
            });
          });
          return html;
        }
      });

      renderIfChanged(containerResolvedPlanner, JSON.stringify(resolved.slice(-10)), () => {
        if (resolved.length === 0) {
          return '<div style="font-size: 11px; color: #64748b; font-style: italic;">Brak zarejestrowanych odpowiedzi w bieżącej sesji.</div>';
        } else {
          let html = '';
          resolved.slice(-10).reverse().forEach(q => {
            const safeTicket = escapeJsSingle(q.ticket || 'supervisor');
            const safeQuestion = escapeJsSingle(q.question || '');
            html += `
              <div class="question-card question-card-resolved" onclick="window.selectTemplateQuestionForChat('${safeTicket}', '${safeQuestion}')">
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
      });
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
