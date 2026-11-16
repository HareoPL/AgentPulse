const decisionModal = document.getElementById('decision-hub-modal');
const btnOpenDecisionModal = document.getElementById('btn-open-decision-modal');
const btnDrawerOpenDecisionModal = document.getElementById('btn-drawer-open-decision-modal');
const btnCloseDecisionModal = document.getElementById('btn-close-decision-modal');
const supervisorLiveOutput = document.getElementById('supervisor-live-output');
const supervisorChatInput = document.getElementById('supervisor-chat-input');
const btnSendSupervisorChat = document.getElementById('btn-send-supervisor-chat');
const chatSelectedQuestionBanner = document.getElementById('chat-selected-question-banner');
const chatSelectedQuestionLabel = document.getElementById('chat-selected-question-label');
const modalActiveTargetBadge = document.getElementById('modal-active-target-badge');
const modalTargetPills = document.getElementById('modal-target-pills');

const containerPendingHuman = document.getElementById('container-pending-human');
const containerResolvedPlanner = document.getElementById('container-resolved-planner');
const badgeHumanCount = document.getElementById('badge-human-count');
const badgePlannerCount = document.getElementById('badge-planner-count');
const headerHumanBadge = document.getElementById('header-human-badge');
const modalBadgeHumanCount = document.getElementById('modal-badge-human-count');
const modalBadgePlannerCount = document.getElementById('modal-badge-planner-count');
const btnRefreshQuestions = document.getElementById('btn-refresh-questions');

let currentModalChatTarget = 'supervisor';
let activeSelectedQuestion = null;

window.switchModalChatTarget = function (targetName) {
  currentModalChatTarget = targetName || 'supervisor';
  if (modalActiveTargetBadge) {
    modalActiveTargetBadge.textContent = `Aktywny cel: ${currentModalChatTarget}`;
  }
  if (modalTargetPills) {
    modalTargetPills.querySelectorAll('.btn-ctx-pill').forEach(function (btn) {
      btn.classList.toggle('active', btn.getAttribute('data-target') === currentModalChatTarget);
    });
  }
  refreshSupervisorPreview({ forceBottom: true });
  if (supervisorChatInput) supervisorChatInput.focus();
};

function syncModalTargetPills() {
  if (!modalTargetPills) return;
  fetch('/api/terminal/agents')
    .then(res => res.json())
    .then(data => {
      if (!data || !Array.isArray(data.agents)) return;
      let html = '';
      data.agents.forEach(function (ag) {
        const name = ag.name || ag.id || 'supervisor';
        const icon = name === 'supervisor' ? '👑' : (name.startsWith('git-') ? '🟣' : '👷');
        const isAct = name === currentModalChatTarget ? 'active' : '';
        html += `<button class="btn-ctx-pill ${isAct}" data-target="${escapeHtml(name)}" onclick="window.switchModalChatTarget('${escapeHtml(name)}')">${icon} ${escapeHtml(name)}</button>`;
      });
      if (html) modalTargetPills.innerHTML = html;
    })
    .catch(() => {});
}

// AGP-060: podgląd „przyklejony” do dołu tylko, gdy użytkownik był przy dole przed zmianą tekstu;
// forceBottom (otwarcie okna, zmiana celu) — inny lub zaległy terminal zawsze ląduje na dole.
const PREVIEW_STICK_TO_BOTTOM_PX = 24;

function refreshSupervisorPreview(options) {
  const forceBottom = Boolean(options && options.forceBottom === true);
  if (!decisionModal || !decisionModal.classList.contains('open')) return Promise.resolve();
  return fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'supervisor_output', target: currentModalChatTarget || 'supervisor' })
  })
    .then(res => res.json())
    .then(data => {
      if (!supervisorLiveOutput || typeof data.output !== 'string') return;
      const nextText = data.output.trim() || `(Terminal [${currentModalChatTarget}] jest gotowy. Kliknij pytanie po lewej stronie lub napisz wiadomość w polu poniżej.)`;
      const isUnchanged = supervisorLiveOutput.textContent === nextText;
      if (isUnchanged && !forceBottom) return;
      const distanceFromBottom = supervisorLiveOutput.scrollHeight - supervisorLiveOutput.scrollTop - supervisorLiveOutput.clientHeight;
      const isAtBottom = distanceFromBottom < PREVIEW_STICK_TO_BOTTOM_PX;
      if (!isUnchanged) supervisorLiveOutput.textContent = nextText;
      if (forceBottom || isAtBottom) supervisorLiveOutput.scrollTop = supervisorLiveOutput.scrollHeight;
    })
    .catch(err => console.warn('Nie udało się pobrać podglądu Zarządcy:', err));
}

function pasteQuestionIntoChatWithNewline(prefixLabel, questionText) {
  if (!supervisorChatInput) return;
  const cleanQ = (questionText || '').trim().replace(/\s+/g, ' ');
  const pasted = `> [${prefixLabel}] Pytanie: ${cleanQ}\n`;
  supervisorChatInput.value = pasted;
  supervisorChatInput.focus();
  supervisorChatInput.setSelectionRange(pasted.length, pasted.length);
  supervisorChatInput.scrollTop = supervisorChatInput.scrollHeight;
}

window.selectQuestionForChat = function (ticket, questionId, workerName, questionText) {
  activeSelectedQuestion = {
    ticket: ticket || 'supervisor',
    id: questionId || '',
    worker: workerName || ticket || 'supervisor',
    question: questionText || ''
  };
  document.querySelectorAll('#decision-hub-modal .question-card').forEach(function (card) {
    card.classList.toggle('selected', card.getAttribute('data-qid') === String(questionId));
  });
  if (chatSelectedQuestionBanner && chatSelectedQuestionLabel) {
    chatSelectedQuestionLabel.textContent = `🎯 Odpowiadasz na pytanie z [${ticket}] (${workerName || ticket}) — dopisz ręcznie odpowiedź w nowej linii i naciśnij Enter ↵`;
    chatSelectedQuestionBanner.classList.add('active');
  }
  pasteQuestionIntoChatWithNewline(ticket || 'worker', questionText);
};

window.selectTemplateQuestionForChat = function (target, questionText) {
  activeSelectedQuestion = {
    ticket: target || currentModalChatTarget || 'supervisor',
    id: '',
    worker: target || currentModalChatTarget || 'supervisor',
    question: questionText || ''
  };
  document.querySelectorAll('#decision-hub-modal .question-card').forEach(function (card) {
    card.classList.remove('selected');
  });
  if (chatSelectedQuestionBanner && chatSelectedQuestionLabel) {
    chatSelectedQuestionLabel.textContent = `💬 Wklejono pytanie do [${activeSelectedQuestion.ticket}] — dopisz swoją uwagę/odpowiedź w nowej linii poniżej i naciśnij Enter ↵`;
    chatSelectedQuestionBanner.classList.add('active');
  }
  pasteQuestionIntoChatWithNewline(activeSelectedQuestion.ticket, questionText);
};

window.clearSelectedQuestionForChat = function () {
  activeSelectedQuestion = null;
  if (chatSelectedQuestionBanner) chatSelectedQuestionBanner.classList.remove('active');
  document.querySelectorAll('#decision-hub-modal .question-card').forEach(function (card) {
    card.classList.remove('selected');
  });
  if (supervisorChatInput) supervisorChatInput.focus();
};

function openDecisionModal() {
  closeDrawer();
  if (decisionModal) decisionModal.classList.add('open');
  syncModalTargetPills();
  loadHerdrQuestions();
  refreshSupervisorPreview({ forceBottom: true });
  if (supervisorChatInput) setTimeout(() => supervisorChatInput.focus(), 80);
}

function closeDecisionModal() {
  if (decisionModal) decisionModal.classList.remove('open');
  term.focus();
}

if (btnOpenDecisionModal) btnOpenDecisionModal.addEventListener('click', openDecisionModal);
if (btnDrawerOpenDecisionModal) btnDrawerOpenDecisionModal.addEventListener('click', openDecisionModal);
if (btnCloseDecisionModal) btnCloseDecisionModal.addEventListener('click', closeDecisionModal);
if (decisionModal) {
  decisionModal.addEventListener('click', function (e) {
    if (e.target === decisionModal) closeDecisionModal();
  });
}

function extractQuestionAndManualReply(rawText) {
  const lines = (rawText || '').split(/\r?\n/);
  if (lines.length > 0 && lines[0].trim().startsWith('>')) {
    const header = lines[0].trim().replace(/^>\s*/, '');
    const reply = lines.slice(1).join('\n').trim();
    return { hasQuotedQuestion: true, header: header, manualReply: reply };
  }
  return { hasQuotedQuestion: false, header: '', manualReply: (rawText || '').trim() };
}

function sendChatToSupervisor(forceSupervisorTarget) {
  if (!supervisorChatInput) return;
  const rawVal = supervisorChatInput.value;
  if (!rawVal || !rawVal.trim()) return;

  const parsed = extractQuestionAndManualReply(rawVal);
  const selQ = activeSelectedQuestion;
  supervisorChatInput.value = '';
  window.clearSelectedQuestionForChat();

  // 1. Jeśli kliknięto oczekujące pytanie od workera (posiada question_id w buforze) i nie wymuszono wysyłki wyłącznie do Zarządcy:
  if (selQ && selQ.id && !forceSupervisorTarget) {
    const finalAnswer = parsed.manualReply || rawVal.trim();
    if (supervisorLiveOutput) {
      supervisorLiveOutput.textContent += `\n\n❯ [Odpowiedź dla ${selQ.ticket}]: ${finalAnswer}\n`;
      supervisorLiveOutput.scrollTop = supervisorLiveOutput.scrollHeight;
    }
    window.sendQuestionReply(selQ.ticket, selQ.id, finalAnswer);
    return;
  }

  // 2. Wysyłka do terminala docelowego (supervisor lub wybrany worker)
  const targetPane = forceSupervisorTarget ? 'supervisor' : (currentModalChatTarget || 'supervisor');
  let messageToSend = rawVal.trim();
  if (parsed.hasQuotedQuestion) {
    if (parsed.manualReply && selQ && selQ.question) {
      messageToSend = `${selQ.question}\nOdpowiedź / Decyzja: ${parsed.manualReply}`;
    } else if (parsed.manualReply) {
      messageToSend = `${parsed.header}\n${parsed.manualReply}`;
    } else if (selQ && selQ.question) {
      messageToSend = selQ.question;
    }
  }

  if (supervisorLiveOutput) {
    supervisorLiveOutput.textContent += `\n\n❯ ${messageToSend}\n`;
    supervisorLiveOutput.scrollTop = supervisorLiveOutput.scrollHeight;
  }

  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'send_keys', keys: messageToSend, target: targetPane })
  })
    .then(() => setTimeout(refreshSupervisorPreview, 350))
    .catch(() => {});
}

window.sendChatExplicitlyToSupervisor = function () {
  sendChatToSupervisor(true);
};

if (btnSendSupervisorChat) {
  btnSendSupervisorChat.addEventListener('click', function () {
    sendChatToSupervisor(false);
  });
}
if (supervisorChatInput) {
  supervisorChatInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendChatToSupervisor(false);
    }
  });
}

window.runSupervisorCtx = function (cmdType) {
  const tgt = currentModalChatTarget || 'supervisor';
  if (cmdType === 'start_agy') {
    sendPaneAction('start_agent', { target: tgt, agent: 'agy' });
    setTimeout(refreshSupervisorPreview, 400);
  } else if (cmdType === 'start_claude') {
    sendPaneAction('start_agent', { target: tgt, agent: 'claude' });
    setTimeout(refreshSupervisorPreview, 400);
  } else if (cmdType === 'start_git_bash') {
    sendPaneAction('start_agent', { target: tgt, agent: 'git-bash' });
    setTimeout(refreshSupervisorPreview, 400);
  } else if (cmdType === 'git_status') {
    sendPaneAction('send_keys', { target: tgt, keys: 'git status -sb && git worktree list' });
    setTimeout(refreshSupervisorPreview, 350);
  } else if (cmdType === 'start_herder') {
    sendPaneAction('start_agent', { target: tgt, agent: 'herder' });
    setTimeout(refreshSupervisorPreview, 400);
  } else if (cmdType === 'sync_worktrees') {
    sendPaneAction('sync_worktrees');
    setTimeout(loadActiveAgents, 300);
  } else if (cmdType === 'master_detail') {
    closeDecisionModal();
    sendLayout('main-vertical');
  } else if (cmdType === 'focus_supervisor') {
    closeDecisionModal();
    window.focusAgent(tgt, false);
  }
};

window.addEventListener('keydown', function (e) {
  if (e.key === 'F2' || (e.altKey && (e.key === 'm' || e.key === 'M'))) {
    e.preventDefault();
    toggleDrawer();
  } else if (e.key === 'Escape') {
    if (qaModal && qaModal.classList.contains('open')) {
      e.preventDefault();
      closeQaModal();
    } else if (decisionModal && decisionModal.classList.contains('open')) {
      e.preventDefault();
      closeDecisionModal();
    } else if (drawer && drawer.classList.contains('open')) {
      e.preventDefault();
      closeDrawer();
    }
  }
});
