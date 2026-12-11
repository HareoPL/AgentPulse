/*
 * AGP-212: szkic odbioru w oknie odbioru — „Wstaw szkic”, „Cofnij”, etykiety, wysokość pól i „Edycja / Podgląd”.
 * AGP-180: szkic Zarządcy starszy niż HEAD gałęzi — notka i „Wstaw szkic z faktów” (`facts_draft`) tą samą ścieżką.
 *
 * Reguły (plan wstawienia, dostępność, teksty) leżą w `SignoffDraft` (web/signoff_draft.js); tu są DOM i sieć.
 * Szkic trafia do pól wyłącznie po kliknięciu Właściciela; zapis odbioru (`submitSignoff`) czyta tylko pola.
 */
const SIGNOFF_DRAFT_IDS = {
  bar: 'signoff-draft-bar',
  insert: 'btn-signoff-draft-insert',
  factsInsert: 'btn-signoff-draft-facts',
  status: 'signoff-draft-status',
  staleNote: 'signoff-draft-stale-note',
  warning: 'signoff-draft-overwrite',
  warningText: 'signoff-draft-overwrite-text',
  modeEdit: 'btn-signoff-mode-edit',
  modePreview: 'btn-signoff-mode-preview',
};
const SIGNOFF_CARD_CLASS = 'modal-card-signoff';
const SIGNOFF_FIELD_MAX_HEIGHT_RATIO = 0.6;
const SIGNOFF_INSERT_HINT = 'Wstaw szkic odbioru złożony z faktów gałęzi zadania';
const XHTML_NAMESPACE = 'http://www.w3.org/1999/xhtml';

// Lista dozwolonych podglądu (AGP-212, punkt 7): wszystko poza nią jest rozpakowane do zawartości albo usunięte.
const SIGNOFF_PREVIEW_TAGS = new Set([
  'p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'strong', 'em', 'b', 'i', 'del', 's',
  'code', 'pre', 'blockquote', 'a', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'input',
]);
const SIGNOFF_PREVIEW_DROPPED_TAGS = new Set(['script', 'style']);
const SIGNOFF_PREVIEW_ATTRS = {
  a: ['href', 'title'],
  input: ['type', 'checked'],
  ol: ['start'],
  th: ['align'],
  td: ['align'],
};
const SIGNOFF_PREVIEW_SAFE_SCHEMES = ['http:', 'https:', 'mailto:'];
const SIGNOFF_URL_SCHEME_RE = /^[a-z][a-z0-9+.-]*:/i;
const SIGNOFF_URL_IGNORED_CHARS_RE = /[\u0000- ]/g;

const signoffDraftState = { draft: null, source: '', factsDraft: null, undo: null, mode: 'edit' };

function signoffDraftEl(key) {
  return document.getElementById(SIGNOFF_DRAFT_IDS[key]);
}

function signoffFieldSuffix(fieldId) {
  return fieldId.replace(/^signoff-/, '');
}

function signoffLabelEl(fieldId) {
  return document.getElementById(`signoff-draft-label-${signoffFieldSuffix(fieldId)}`);
}

function signoffPreviewEl(fieldId) {
  return document.getElementById(`signoff-preview-${signoffFieldSuffix(fieldId)}`);
}

function signoffFieldIds() {
  return Object.keys(SIGNOFF_FIELD_KEYS);
}

function signoffFieldNamesByKey() {
  return Object.fromEntries(SIGNOFF_FIELDS.map(([id, label]) => [SIGNOFF_FIELD_KEYS[id], label]));
}

function readSignoffValues() {
  return Object.fromEntries(signoffFieldIds().map(id => [SIGNOFF_FIELD_KEYS[id], getVal(id)]));
}

function setSignoffLabel(fieldId, text) {
  const label = signoffLabelEl(fieldId);
  label.textContent = text;
  label.classList.toggle('hidden', !text);
}

/** Wysokość pola według treści, najwyżej 60% okna przeglądarki; pole ukryte nie dostaje wysokości z `scrollHeight`. */
function fitSignoffField(field) {
  if (field.offsetParent === null) return;
  const maxHeight = Math.floor(window.innerHeight * SIGNOFF_FIELD_MAX_HEIGHT_RATIO);
  field.style.height = 'auto';
  const wanted = field.scrollHeight + (field.offsetHeight - field.clientHeight);
  field.style.height = `${Math.min(wanted, maxHeight)}px`;
  field.style.overflowY = wanted > maxHeight ? 'auto' : 'hidden';
}

function fitSignoffFields() {
  signoffFieldIds().forEach(id => fitSignoffField(document.getElementById(id)));
}

function setSignoffWarning(overwritten) {
  const text = SignoffDraft.overwriteWarning(overwritten, signoffFieldNamesByKey());
  signoffDraftEl('warningText').textContent = text;
  signoffDraftEl('warning').classList.toggle('hidden', !text);
}

/** Wstawia szkic `draft` źródła `source`: puste pola uzupełnia, nadpisane ostrzega i pozwala cofnąć. */
function insertSignoffDraftFrom(draft, source) {
  if (!draft) return;
  const plan = SignoffDraft.planInsert(readSignoffValues(), draft);
  const label = SignoffDraft.labelText(source);
  signoffFieldIds().forEach(id => {
    setVal(id, plan.values[SIGNOFF_FIELD_KEYS[id]]);
    setSignoffLabel(id, label);
  });
  signoffDraftState.undo = plan.overwritten.length > 0 ? { keys: plan.overwritten, previous: plan.previous } : null;
  setSignoffWarning(plan.overwritten);
  refreshSignoffFieldsView();
}

function insertSignoffDraft() {
  insertSignoffDraftFrom(signoffDraftState.draft, signoffDraftState.source);
}

function insertSignoffFactsDraft() {
  insertSignoffDraftFrom(signoffDraftState.factsDraft, SignoffDraft.AGENTPULSE_SOURCE);
}

function undoSignoffDraft() {
  const undo = signoffDraftState.undo;
  if (!undo) return;
  signoffFieldIds().filter(id => undo.keys.includes(SIGNOFF_FIELD_KEYS[id])).forEach(id => {
    setVal(id, undo.previous[SIGNOFF_FIELD_KEYS[id]]);
    setSignoffLabel(id, '');
  });
  signoffDraftState.undo = null;
  setSignoffWarning([]);
  refreshSignoffFieldsView();
}

function refreshSignoffFieldsView() {
  if (signoffDraftState.mode === 'preview') refreshSignoffPreviews();
  fitSignoffFields();
}

function isSafeSignoffHref(href) {
  const value = href.replace(SIGNOFF_URL_IGNORED_CHARS_RE, '');
  if (value.startsWith('#')) return true;
  if (value.startsWith('//') || value.startsWith('\\')) return false;
  const scheme = value.match(SIGNOFF_URL_SCHEME_RE);
  return scheme === null || SIGNOFF_PREVIEW_SAFE_SCHEMES.includes(scheme[0].toLowerCase());
}

function secureSignoffPreviewLink(link) {
  const href = link.getAttribute('href');
  if (href !== null && !isSafeSignoffHref(href)) link.removeAttribute('href');
  link.setAttribute('target', '_blank');
  link.setAttribute('rel', 'noopener noreferrer');
}

function stripSignoffPreviewAttributes(el) {
  const allowed = SIGNOFF_PREVIEW_ATTRS[el.localName] || [];
  Array.from(el.attributes).forEach(attr => {
    if (!allowed.includes(attr.name)) el.removeAttribute(attr.name);
  });
}

function unwrapSignoffPreviewElement(el) {
  el.replaceWith(...Array.from(el.childNodes));
}

function cleanSignoffPreviewCheckbox(input) {
  if ((input.getAttribute('type') || '').toLowerCase() !== 'checkbox') {
    input.remove();
    return;
  }
  stripSignoffPreviewAttributes(input);
  input.setAttribute('type', 'checkbox');
  input.setAttribute('disabled', '');
}

/** Czyści jeden element listą dozwolonych; dzieci są już oczyszczone (przejście od najgłębszych). */
function cleanSignoffPreviewElement(el) {
  if (el.namespaceURI !== XHTML_NAMESPACE) {
    unwrapSignoffPreviewElement(el);
    return;
  }
  const tag = el.localName;
  if (tag === 'img') {
    el.replaceWith(document.createTextNode(el.getAttribute('alt') || ''));
  } else if (SIGNOFF_PREVIEW_DROPPED_TAGS.has(tag)) {
    el.remove();
  } else if (tag === 'input') {
    cleanSignoffPreviewCheckbox(el);
  } else if (!SIGNOFF_PREVIEW_TAGS.has(tag)) {
    unwrapSignoffPreviewElement(el);
  } else {
    stripSignoffPreviewAttributes(el);
    if (tag === 'a') secureSignoffPreviewLink(el);
  }
}

/** Fragment z nieaktywnego `<template>` po oczyszczeniu — HTML nie trafia do żywego dokumentu przez `innerHTML`. */
function signoffPreviewFragment(html) {
  const template = document.createElement('template');
  template.innerHTML = html;
  const fragment = template.content;
  Array.from(fragment.querySelectorAll('*')).reverse().forEach(cleanSignoffPreviewElement);
  return fragment;
}

function renderSignoffPreview(container, text) {
  const html = renderMarkdownHtml(text);
  if (!html.trim()) {
    container.textContent = TaskModalView.EMPTY_ANSWER;
    return;
  }
  container.replaceChildren(signoffPreviewFragment(html));
}

function refreshSignoffPreviews() {
  signoffFieldIds().forEach(id => renderSignoffPreview(signoffPreviewEl(id), getVal(id)));
}

/** Tryb pól odbioru: `edit` — pola tekstu, `preview` — sformatowany Markdown z wartości pól. */
function setSignoffMode(mode) {
  const isPreview = mode === 'preview';
  signoffDraftState.mode = isPreview ? 'preview' : 'edit';
  signoffDraftEl('modeEdit').setAttribute('aria-pressed', String(!isPreview));
  signoffDraftEl('modePreview').setAttribute('aria-pressed', String(isPreview));
  signoffFieldIds().forEach(id => {
    document.getElementById(id).classList.toggle('hidden', isPreview);
    signoffPreviewEl(id).classList.toggle('hidden', !isPreview);
  });
  if (isPreview) refreshSignoffPreviews();
  else fitSignoffFields();
}

/** Stan początkowy okna: bez szkicu, „Cofnij”, etykiet, ostrzeżenia i noty; tryb „Edycja”, pasek ukryty. */
function resetSignoffDraft() {
  signoffDraftState.draft = null;
  signoffDraftState.source = '';
  signoffDraftState.factsDraft = null;
  signoffDraftState.undo = null;
  signoffFieldIds().forEach(id => {
    setSignoffLabel(id, '');
    signoffPreviewEl(id).replaceChildren();
  });
  setSignoffWarning([]);
  signoffDraftEl('staleNote').classList.add('hidden');
  signoffDraftEl('factsInsert').classList.add('hidden');
  signoffDraftEl('bar').classList.add('hidden');
  setSignoffDraftButton(false, SignoffDraft.CHECKING_TEXT);
  setSignoffMode('edit');
  const card = document.querySelector('#task-modal .modal-card');
  if (card) card.classList.remove(SIGNOFF_CARD_CLASS);
}

function setSignoffDraftButton(isEnabled, statusText) {
  const button = signoffDraftEl('insert');
  button.disabled = !isEnabled;
  button.title = isEnabled ? SIGNOFF_INSERT_HINT : statusText;
  signoffDraftEl('status').textContent = isEnabled ? '' : statusText;
}

/** Wywoływane z `applySignoffSectionView`: klasa większego okna, pasek szkicu tylko w `edit`, wysokości pól. */
function applySignoffDraftView(signoff) {
  const card = document.querySelector('#task-modal .modal-card');
  if (card) card.classList.toggle(SIGNOFF_CARD_CLASS, signoff !== 'hidden');
  if (signoff !== 'edit') signoffDraftEl('bar').classList.add('hidden');
  fitSignoffFields();
}

async function fetchSignoffDraft(repoName, ticket) {
  try {
    const res = await fetch(`/api/tasks/${encodeURIComponent(repoName)}/${encodeURIComponent(ticket)}/signoff-draft`);
    let body = null;
    try {
      body = await res.json();
    } catch (err) {
      console.warn('Odpowiedź szkicu odbioru nie jest JSON:', err);
    }
    if (!res.ok) {
      return body && body.message ? { response: { status: 'error', message: body.message } } : { error: `HTTP ${res.status}` };
    }
    return body ? { response: body } : { error: 'odpowiedź bez JSON' };
  } catch (err) {
    console.warn('Nie udało się pobrać szkicu odbioru:', err);
    return { error: err.message || 'błąd sieci' };
  }
}

function applySignoffDraftAvailability(response, error) {
  const availability = SignoffDraft.draftAvailability(response, error);
  signoffDraftState.draft = availability.enabled ? response.draft : null;
  signoffDraftState.source = availability.enabled ? response.source : '';
  setSignoffDraftButton(availability.enabled, availability.reason);
  const supervisor = SignoffDraft.supervisorDraftView(availability.enabled ? response : null);
  signoffDraftState.factsDraft = supervisor.factsDraft;
  signoffDraftEl('factsInsert').classList.toggle('hidden', !supervisor.factsDraft);
  const notes = [availability.stale ? SignoffDraft.STALE_NOTE : '', supervisor.draftStale ? SignoffDraft.SUPERVISOR_STALE_NOTE : ''];
  const note = signoffDraftEl('staleNote');
  note.textContent = notes.filter(Boolean).join(' ');
  note.classList.toggle('hidden', !note.textContent);
}

/** Po `updateModalViewByStatus`: dla zadania do odbioru pasek szkicu i jedno żądanie szkicu, dla innych stanów nic. */
async function loadSignoffDraft(openSeq) {
  if (!currentTask || TaskModalView.taskModalView(currentTask).signoff !== 'edit') return;
  signoffDraftEl('bar').classList.remove('hidden');
  const { response, error } = await fetchSignoffDraft(currentTask.repoName, currentTask.ticket);
  if (!isTaskModalOpenCurrent(openSeq)) return;
  applySignoffDraftAvailability(response, error);
}

function initSignoffDraftFields() {
  signoffFieldIds().forEach(id => {
    const field = document.getElementById(id);
    field.addEventListener('input', () => {
      setSignoffLabel(id, '');
      fitSignoffField(field);
    });
  });
}

initSignoffDraftFields();
