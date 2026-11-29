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
const chatQuickTemplates = document.getElementById('chat-quick-templates');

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
// AGP-199: nazwy kart z ostatniego `GET /api/terminal/agents`; `null` = lista jeszcze niewczytana (karta niedostępna).
let chatTargetNames = null;

const SHELL_TARGET_TITLE = 'Karta bez agenta CLI — czat wyśle tylko Twój tekst, cytat pytania może zostać odrzucony';
const SEND_FAILED_MESSAGE = 'Nie udało się wysłać — błąd połączenia z serwerem. Tekst wrócił do pola.';
const WORKER_TAB_MISSING_NOTE = ' (karta workera niedostępna — cel czatu bez zmian)';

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

// AGP-199: `agent: null` = karta bez agenta CLI (powłoka); brak pola (`tmux`) — ikony jak przed AGP-199.
function buildTargetPill(ag) {
  const name = ag.name || ag.id || 'supervisor';
  const isShellTab = ag.agent === null;
  const icon = isShellTab ? '🐚' : (name === 'supervisor' ? '👑' : (name.startsWith('git-') ? '🟣' : '👷'));
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'btn-ctx-pill';
  btn.classList.toggle('active', name === currentModalChatTarget);
  btn.setAttribute('data-target', name);
  btn.textContent = `${icon} ${name}${isShellTab ? ' · bez agenta' : ''}`;
  if (isShellTab) btn.title = SHELL_TARGET_TITLE;
  return btn;
}

function syncModalTargetPills() {
  if (!modalTargetPills) return;
  fetch('/api/terminal/agents')
    .then(res => res.json())
    .then(data => {
      if (!data || !Array.isArray(data.agents)) return;
      chatTargetNames = data.agents.map(ag => ag.name || ag.id || 'supervisor');
      const pills = data.agents.map(buildTargetPill);
      if (pills.length) modalTargetPills.replaceChildren(...pills);
    })
    .catch(err => console.warn('Nie udało się pobrać listy celów czatu:', err));
}

// AGP-199: nazwa karty tylko w `data-target` — bez nazwy w `onclick` (wzorzec AGP-189).
if (modalTargetPills) {
  modalTargetPills.addEventListener('click', function (e) {
    const btn = e.target instanceof Element ? e.target.closest('[data-target]') : null;
    if (btn && modalTargetPills.contains(btn)) window.switchModalChatTarget(btn.getAttribute('data-target'));
  });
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

function isListedChatTarget(name) {
  return Boolean(name && chatTargetNames && chatTargetNames.includes(name));
}

window.selectQuestionForChat = function (ticket, questionId, workerName, questionText) {
  // AGP-199: cel czatu i podgląd na kartę workera, któremu odpowiadamy — przed wklejeniem pytania do pola.
  const isWorkerTabListed = isListedChatTarget(workerName);
  if (isWorkerTabListed) window.switchModalChatTarget(workerName);
  activeSelectedQuestion = {
    ticket: ticket || 'supervisor',
    id: questionId || '',
    worker: workerName || ticket || 'supervisor',
    question: questionText || ''
  };
  document.querySelectorAll('#decision-hub-modal .question-card').forEach(function (card) {
    card.classList.toggle('selected', card.getAttribute('data-qid') === String(questionId));
  });
  showPendingQuestionBanner(ticket, workerName, isWorkerTabListed ? '' : WORKER_TAB_MISSING_NOTE);
  pasteQuestionIntoChatWithNewline(ticket || 'worker', questionText);
};

function showPendingQuestionBanner(ticket, workerName, note) {
  if (!chatSelectedQuestionBanner || !chatSelectedQuestionLabel) return;
  chatSelectedQuestionLabel.textContent = `🎯 Odpowiadasz na pytanie z [${ticket}] (${workerName || ticket}) — dopisz ręcznie odpowiedź w nowej linii i naciśnij Enter ↵${note}`;
  chatSelectedQuestionBanner.classList.add('active');
}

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

if (chatQuickTemplates) {
  chatQuickTemplates.addEventListener('click', function (e) {
    const btn = e.target instanceof Element ? e.target.closest('[data-template]') : null;
    if (btn) window.selectTemplateQuestionForChat('supervisor', btn.getAttribute('data-template'));
  });
}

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

// AGP-199: cytat pytania w dowolnej linii — nagłówek to pierwsza linia z `>`, odpowiedź to pozostałe linie.
function extractQuestionAndManualReply(rawText) {
  const lines = (rawText || '').split(/\r?\n/);
  const headerIndex = lines.findIndex(line => line.trim().startsWith('>'));
  if (headerIndex === -1) return { hasQuotedQuestion: false, header: '', manualReply: (rawText || '').trim() };
  const header = lines[headerIndex].trim().replace(/^>\s*/, '');
  const reply = lines.filter((line, idx) => idx !== headerIndex).join('\n').trim();
  return { hasQuotedQuestion: true, header: header, manualReply: reply };
}

function composeChatMessage(rawVal, parsed, selQ) {
  if (!parsed.hasQuotedQuestion) return rawVal.trim();
  if (parsed.manualReply && selQ && selQ.question) return `${selQ.question}\nOdpowiedź / Decyzja: ${parsed.manualReply}`;
  if (parsed.manualReply) return `${parsed.header}\n${parsed.manualReply}`;
  if (selQ && selQ.question) return selQ.question;
  return rawVal.trim();
}

function appendToChatPreview(line) {
  if (!supervisorLiveOutput) return;
  supervisorLiveOutput.textContent += `\n\n❯ ${line}\n`;
  supervisorLiveOutput.scrollTop = supervisorLiveOutput.scrollHeight;
}

// AGP-196: stan zaznaczenia sprzed wysyłki — po odmowie serwera (karta bez agenta) wraca w całości,
// więc ponowna wysyłka składa ten sam tekst, a Właściciel widzi, na które pytanie odpowiada.
function captureChatSelection(rawVal) {
  const selectedCards = document.querySelectorAll('#decision-hub-modal .question-card.selected');
  return {
    rawVal: rawVal,
    question: activeSelectedQuestion,
    bannerLabel: chatSelectedQuestionLabel ? chatSelectedQuestionLabel.textContent : '',
    isBannerActive: Boolean(chatSelectedQuestionBanner && chatSelectedQuestionBanner.classList.contains('active')),
    selectedQids: Array.from(selectedCards).map(card => card.getAttribute('data-qid'))
  };
}

function restoreChatSelection(saved) {
  activeSelectedQuestion = saved.question;
  if (supervisorChatInput) supervisorChatInput.value = saved.rawVal;
  if (chatSelectedQuestionLabel) chatSelectedQuestionLabel.textContent = saved.bannerLabel;
  if (chatSelectedQuestionBanner) chatSelectedQuestionBanner.classList.toggle('active', saved.isBannerActive);
  document.querySelectorAll('#decision-hub-modal .question-card').forEach(function (card) {
    card.classList.toggle('selected', saved.selectedQids.includes(card.getAttribute('data-qid')));
  });
}

function answerPendingQuestion(selQ, parsed, rawVal) {
  const finalAnswer = parsed.manualReply || rawVal.trim();
  appendToChatPreview(`[Odpowiedź dla ${selQ.ticket}]: ${finalAnswer}`);
  window.sendQuestionReply(selQ.ticket, selQ.id, finalAnswer);
}

// AGP-199: sukces = `res.ok` bez `target_not_agent`; linia `❯` w podglądzie dopiero po sukcesie, porażka przywraca pole.
function sendKeysToChatTarget(targetPane, messageToSend, isQuotedQuestion, saved) {
  const payload = { action: 'send_keys', keys: messageToSend, target: targetPane };
  if (isQuotedQuestion) payload.quoted_question = true;
  const refuse = function (message) {
    restoreChatSelection(saved);
    refreshSupervisorPreview();
    alert(message);
  };
  fetch('/api/terminal/pane/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  })
    .then(res => res.json().catch(() => ({})).then(data => ({ isOk: res.ok, data: data || {} })))
    .then(({ isOk, data }) => {
      if (data.reason === 'target_not_agent') {
        refuse(data.message || `Karta ${targetPane} nie ma uruchomionego agenta — nic nie wysłano.`);
        return;
      }
      if (!isOk) {
        refuse(SEND_FAILED_MESSAGE);
        return;
      }
      appendToChatPreview(messageToSend);
      setTimeout(refreshSupervisorPreview, 350);
    })
    .catch(err => {
      console.warn('Nie udało się wysłać tekstu czatu:', err);
      refuse(SEND_FAILED_MESSAGE);
    });
}

// AGP-199: flaga także przy zaznaczonym pytaniu z karty lub szablonu, gdy Właściciel usunął z pola linię `>`.
function isQuotedChatSend(parsed, selQ) {
  return parsed.hasQuotedQuestion || Boolean(selQ && selQ.question);
}

function sendChatToSupervisor(forceSupervisorTarget) {
  if (!supervisorChatInput) return;
  const rawVal = supervisorChatInput.value;
  if (!rawVal || !rawVal.trim()) return;

  const parsed = extractQuestionAndManualReply(rawVal);
  const selQ = activeSelectedQuestion;
  const saved = captureChatSelection(rawVal);
  supervisorChatInput.value = '';
  window.clearSelectedQuestionForChat();

  // 1. Oczekujące pytanie workera (z question_id w buforze), bez wymuszenia wysyłki wyłącznie do Zarządcy.
  if (selQ && selQ.id && !forceSupervisorTarget) {
    answerPendingQuestion(selQ, parsed, rawVal);
    return;
  }

  // 2. Wysyłka do terminala docelowego (supervisor lub wybrany worker); cytat pytania tylko do karty z agentem (AGP-196).
  const targetPane = forceSupervisorTarget ? 'supervisor' : (currentModalChatTarget || 'supervisor');
  const messageToSend = composeChatMessage(rawVal, parsed, selQ);
  sendKeysToChatTarget(targetPane, messageToSend, isQuotedChatSend(parsed, selQ), saved);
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
