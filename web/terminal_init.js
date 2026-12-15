const DECISION_HUB_POLL_MS = 3000;
const AGENTS_POLL_MS = 2000;

function pollDecisionHub() {
  return Promise.all([loadHerdrQuestions(), loadQaEscalations(), refreshSupervisorPreview()]);
}
loadTerminalUiConfigFromServer();
loadCustomQuickActions();

startVisiblePoll(pollDecisionHub, DECISION_HUB_POLL_MS);
startVisiblePoll(loadActiveAgents, AGENTS_POLL_MS);

connectWebSocket();
