let currentTaskPreviewContent = '';
let currentTaskPreviewRepo = '';
let currentTaskPreviewMode = 'rendered';

function setTaskPreviewMode(mode) {
  currentTaskPreviewMode = mode;
  const renderedEl = document.getElementById('task-preview-rendered');
  const contentEl = document.getElementById('task-preview-content');
  const btnRendered = document.getElementById('btn-task-preview-rendered');
  const btnRaw = document.getElementById('btn-task-preview-raw');

  if (mode === 'raw') {
    if (btnRaw) btnRaw.classList.add('active');
    if (btnRendered) btnRendered.classList.remove('active');
    if (renderedEl) renderedEl.classList.add('hidden');
    if (contentEl) contentEl.classList.remove('hidden');
  } else {
    if (btnRendered) btnRendered.classList.add('active');
    if (btnRaw) btnRaw.classList.remove('active');
    if (contentEl) contentEl.classList.add('hidden');
    if (renderedEl) {
      renderedEl.classList.remove('hidden');
      if (window.renderMarkdownToElement && currentTaskPreviewContent) {
        window.renderMarkdownToElement(renderedEl, currentTaskPreviewContent, {
          repoId: currentTaskPreviewRepo,
          baseDir: 'docs/tasks',
        });
      }
    }
  }
}

async function openTaskPreviewModal(repoName, ticket) {
  const modal = document.getElementById('task-preview-modal');
  if (!modal) return;

  currentTaskPreviewContent = '';
  currentTaskPreviewRepo = repoName;

  setText('task-preview-ticket-badge', ticket);
  setText('task-preview-modal-title', ticket);
  setText('task-preview-repo-badge', repoName);
  setText('task-preview-file-path', `docs/tasks/${ticket}.md`);

  const loadingEl = document.getElementById('task-preview-loading');
  const contentEl = document.getElementById('task-preview-content');
  const renderedEl = document.getElementById('task-preview-rendered');
  if (loadingEl) loadingEl.classList.remove('hidden');
  if (contentEl) {
    contentEl.classList.add('hidden');
    contentEl.textContent = '';
  }
  if (renderedEl) {
    renderedEl.classList.remove('hidden');
    renderedEl.innerHTML = '';
  }

  setTaskPreviewMode('rendered');
  modal.classList.remove('hidden');

  try {
    const res = await fetch(`/api/tasks/${encodeURIComponent(repoName)}/${encodeURIComponent(ticket)}`);
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    }
    const details = await res.json();

    if (details.title) {
      setText('task-preview-modal-title', details.title);
    }
    if (details.file_path) {
      setText('task-preview-file-path', details.file_path);
    }
    currentTaskPreviewContent = details.content || 'Brak treści w pliku zadania.';
    if (contentEl) {
      contentEl.textContent = currentTaskPreviewContent;
    }
    if (renderedEl && window.renderMarkdownToElement) {
      window.renderMarkdownToElement(renderedEl, currentTaskPreviewContent, {
        repoId: repoName,
        baseDir: 'docs/tasks',
      });
    }
    setTaskPreviewMode(currentTaskPreviewMode);
  } catch (err) {
    console.error('Błąd pobierania podglądu zadania:', err);
    currentTaskPreviewContent = `Błąd pobierania pliku zadania: ${err.message}`;
    if (contentEl) {
      contentEl.textContent = currentTaskPreviewContent;
    }
    if (renderedEl) {
      renderedEl.innerHTML = `<div class="empty-state">${escapeHtml(currentTaskPreviewContent)}</div>`;
    }
  } finally {
    if (loadingEl) loadingEl.classList.add('hidden');
  }
}

function closeTaskPreviewModal() {
  const modal = document.getElementById('task-preview-modal');
  if (modal) modal.classList.add('hidden');
}

function handleTaskPreviewBackdropClick(event) {
  if (event && event.target && event.target.id === 'task-preview-modal') {
    closeTaskPreviewModal();
  }
}
