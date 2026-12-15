// AGP-222: sekcja eskalacji QA w Centrum Decyzji (wyłącznie textContent, bez innerHTML z danymi).
let lastQaEscalationsSignature = null;
const qaEscalationNotes = new Map();

function formatEscalationWait(seconds) {
  const s = Math.max(0, Number(seconds) || 0);
  if (s < 60) return `${s} s`;
  const mins = Math.floor(s / 60);
  return mins < 60 ? `${mins} min` : `${Math.floor(mins / 60)} h ${mins % 60} min`;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function renderDiagnosisBlock(card, esc, options) {
  const diag = esc.diagnosis;
  if (!diag) {
    card.appendChild(el('div', 'qa-escalation-pending', 'Zarządca przygotowuje diagnozę (poziom Z2) — w Z1 diagnozy nie będzie.'));
    return;
  }
  const causeRow = el('div', 'qa-escalation-cause');
  causeRow.appendChild(el('strong', '', 'Przyczyna: '));
  causeRow.appendChild(document.createTextNode(String(diag.cause || '')));
  card.appendChild(causeRow);

  const list = el('ul', 'qa-escalation-options');
  (Array.isArray(options) ? options : []).forEach(opt => {
    const li = el('li', opt.key === diag.option ? 'qa-option-recommended' : 'qa-option-item');
    const suffix = opt.key === diag.option ? ' (rekomendacja Zarządcy)' : '';
    li.textContent = `${opt.key}: ${opt.text}${suffix}`;
    list.appendChild(li);
  });
  card.appendChild(list);

  const ratRow = el('div', 'qa-escalation-rationale');
  ratRow.appendChild(el('strong', '', 'Uzasadnienie: '));
  ratRow.appendChild(document.createTextNode(String(diag.rationale || '')));
  card.appendChild(ratRow);
}

function createActionArea(esc) {
  const box = el('div', 'qa-escalation-actions');
  const note = el('div', 'qa-escalation-note', qaEscalationNotes.get(esc.id) || '');
  if (esc.diagnosis && esc.head_stale === true) {
    note.textContent = 'Na gałęzi są nowe commity po eskalacji — diagnoza może być nieaktualna.';
    box.appendChild(note);
    return box;
  }
  if (esc.diagnosis && !esc.fix_sent && !qaEscalationNotes.get(esc.id)) {
    const btn = el('button', 'btn-ctx-pill qa-escalation-fix-btn', 'A: Nowa runda wykonawcy z diagnozą');
    btn.type = 'button';
    btn.setAttribute('data-escalation-id', String(esc.id));
    btn.addEventListener('click', () => triggerEscalationFix(esc, btn, note));
    box.appendChild(btn);
  }
  box.appendChild(note);
  return box;
}

function triggerEscalationFix(esc, btn, note) {
  const prompt = `Wysłać wykonawcy ${esc.ticket} zlecenie nowej rundy z diagnozą Zarządcy?`;
  if (!window.confirm(prompt)) return;
  btn.disabled = true;
  fetch(`/api/supervisor/escalations/${encodeURIComponent(esc.id)}/fix`, { method: 'POST' })
    .then(res => res.json().then(data => ({ ok: res.ok, data: data })))
    .then(({ ok, data }) => {
      if (ok && data && data.status === 'ok') {
        const msg = `Zlecenie wysłane: ${data.prompt_path}`;
        qaEscalationNotes.set(esc.id, msg);
        note.textContent = msg;
        btn.hidden = true;
        return;
      }
      btn.disabled = false;
      note.textContent = (data && data.message) ? String(data.message) : 'Nie udało się wysłać zlecenia.';
    })
    .catch(err => {
      btn.disabled = false;
      note.textContent = `Błąd sieci: ${err}`;
    });
}

function buildEscalationCard(esc, options) {
  const card = el('div', 'question-card qa-escalation-card');
  card.setAttribute('data-escalation-id', String(esc.id));
  const header = el('div', 'question-card-header');
  const title = `${esc.repo}/${esc.ticket} · runda ${esc.round} · czeka ${formatEscalationWait(esc.waiting_s)}`;
  header.appendChild(el('span', 'question-ticket qa-escalation-title', title));
  card.appendChild(header);
  renderDiagnosisBlock(card, esc, options);
  card.appendChild(createActionArea(esc));
  return card;
}

function renderQaEscalations(container, options, escalations) {
  container.textContent = '';
  if (!escalations.length) {
    container.appendChild(el('div', 'qa-escalation-empty', 'Brak eskalacji QA.'));
    return;
  }
  escalations.forEach(esc => container.appendChild(buildEscalationCard(esc, options)));
}

function updateEscalationsBadge(count) {
  const badge = document.getElementById('badge-qa-escalations');
  if (!badge) return;
  badge.textContent = String(count);
  badge.className = `decision-hub-badge ${count > 0 ? 'badge-amber' : 'badge-emerald'}`;
}

window.loadQaEscalations = function () {
  const container = document.getElementById('container-qa-escalations');
  if (!container) return Promise.resolve();
  return fetch('/api/supervisor/escalations')
    .then(res => res.json())
    .then(data => {
      if (!data || data.status !== 'ok') return;
      const escalations = Array.isArray(data.escalations) ? data.escalations : [];
      const options = Array.isArray(data.options) ? data.options : [];
      updateEscalationsBadge(escalations.length);
      const notesObj = Object.fromEntries(qaEscalationNotes.entries());
      const signature = JSON.stringify({ options: options, escalations: escalations, notes: notesObj });
      if (signature === lastQaEscalationsSignature) return;
      lastQaEscalationsSignature = signature;
      renderQaEscalations(container, options, escalations);
    })
    .catch(err => console.warn('Nie udało się pobrać eskalacji QA:', err));
};
