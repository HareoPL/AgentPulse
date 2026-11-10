/**
 * conflict_resolver.js — Wizualne narzędzie do rozwiązywania konfliktów scalania Git (AGP-085).
 * Standard 1.8.5 zero-dependency (Vanilla JS, brak zewnętrznych CDN, D-01).
 */

(function () {
  'use strict';

  const ConflictResolver = {
    repoId: null,
    ticket: null,
    conflictedFiles: [],
    activeFileIndex: 0,
    currentContent: '',
    isDirty: false,
    markersCount: 0,

    init() {
      this.modal = document.getElementById('conflict-resolver-modal');
      this.titleEl = document.getElementById('conflict-modal-title');
      this.filesCountEl = document.getElementById('conflict-files-count');
      this.tabsNav = document.getElementById('conflict-file-tabs');
      this.textarea = document.getElementById('conflict-editor-textarea');
      this.filenameEl = document.getElementById('conflict-current-filename');
      this.saveStatusEl = document.getElementById('conflict-save-status');
      this.markersBadge = document.getElementById('conflict-markers-badge');
      this.prevBtn = document.getElementById('btn-conflict-prev');
      this.nextBtn = document.getElementById('btn-conflict-next');
      this.saveBtn = document.getElementById('btn-conflict-save');
      this.continueBtn = document.getElementById('btn-conflict-continue');
      this.closeBtn = document.getElementById('btn-conflict-close');
      this.abortBtn = document.getElementById('btn-conflict-abort');
      this.acceptHeadBtn = document.getElementById('btn-accept-all-head');
      this.acceptIncomingBtn = document.getElementById('btn-accept-all-incoming');

      if (!this.modal) return;

      this.bindEvents();
    },

    bindEvents() {
      if (this.prevBtn) this.prevBtn.addEventListener('click', () => this.navigate(-1));
      if (this.nextBtn) this.nextBtn.addEventListener('click', () => this.navigate(1));
      if (this.saveBtn) this.saveBtn.addEventListener('click', () => this.saveCurrentFile());
      if (this.continueBtn) this.continueBtn.addEventListener('click', () => this.continueRebase());
      if (this.closeBtn) this.closeBtn.addEventListener('click', () => this.close());
      if (this.abortBtn) this.abortBtn.addEventListener('click', () => this.abortRebase());

      if (this.acceptHeadBtn) this.acceptHeadBtn.addEventListener('click', () => this.acceptAllHead());
      if (this.acceptIncomingBtn) this.acceptIncomingBtn.addEventListener('click', () => this.acceptAllIncoming());

      if (this.textarea) {
        this.textarea.addEventListener('input', () => {
          this.isDirty = true;
          this.updateSaveStatus(false);
          this.updateMarkersCount(this.textarea.value);
        });
      }

      // Skrót klawiszowy Ctrl+S / Cmd+S
      window.addEventListener('keydown', (e) => {
        if (!this.modal || this.modal.classList.contains('hidden')) return;
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
          e.preventDefault();
          this.saveCurrentFile();
        }
      });
    },

    async open(repoId, ticket) {
      this.repoId = repoId;
      this.ticket = ticket;
      this.activeFileIndex = 0;
      this.isDirty = false;

      if (this.titleEl) {
        this.titleEl.textContent = `⚔️ Rozwiązywanie konfliktów: ${ticket} (${repoId})`;
      }

      try {
        const res = await fetch(`/api/tasks/${encodeURIComponent(repoId)}/${encodeURIComponent(ticket)}/conflicts/prepare`, {
          method: 'POST',
        });
        const data = await res.json();
        if (!res.ok) {
          throw new Error(data.message || 'Błąd inicjowania rebase.');
        }

        this.conflictedFiles = Array.isArray(data.conflicted_files) ? data.conflicted_files : [];
        if (this.conflictedFiles.length === 0) {
          alert('Gałąź nie posiada żadnych nierozwiązanych konfliktów.');
          this.notifyResolved();
          return;
        }

        this.renderTabs();
        this.modal.classList.remove('hidden');
        await this.loadActiveFile();
      } catch (err) {
        alert(`Błąd otwierania edytora konfliktów: ${err.message}`);
      }
    },

    close() {
      if (this.modal) {
        this.modal.classList.add('hidden');
      }
    },

    renderTabs() {
      if (!this.tabsNav) return;
      this.tabsNav.innerHTML = '';
      if (this.filesCountEl) {
        this.filesCountEl.textContent = `${this.conflictedFiles.length} pliki`;
      }

      this.conflictedFiles.forEach((file, index) => {
        const tab = document.createElement('button');
        tab.type = 'button';
        tab.className = `conflict-tab ${index === this.activeFileIndex ? 'active' : ''}`;
        tab.dataset.index = index;
        tab.innerHTML = `<span class="tab-status-icon">🔴</span> <span class="tab-filename">${file}</span>`;
        tab.addEventListener('click', () => {
          if (this.isDirty) {
            if (!confirm('Masz niezapisane zmiany w bieżącym pliku. Czy chcesz przejść do innego bez zapisywania?')) {
              return;
            }
          }
          this.activeFileIndex = index;
          this.updateTabsActive();
          this.loadActiveFile();
        });
        this.tabsNav.appendChild(tab);
      });
    },

    updateTabsActive() {
      if (!this.tabsNav) return;
      const tabs = this.tabsNav.querySelectorAll('.conflict-tab');
      tabs.forEach((tab, idx) => {
        if (idx === this.activeFileIndex) {
          tab.classList.add('active');
        } else {
          tab.classList.remove('active');
        }
      });
    },

    async loadActiveFile() {
      const file = this.conflictedFiles[this.activeFileIndex];
      if (!file) return;

      if (this.filenameEl) this.filenameEl.textContent = file;
      this.updateSaveStatus(true);

      try {
        const res = await fetch(`/api/tasks/${encodeURIComponent(this.repoId)}/${encodeURIComponent(this.ticket)}/conflicts/file?path=${encodeURIComponent(file)}`);
        const data = await res.json();
        if (!res.ok) {
          throw new Error(data.message || 'Nie udało się wczytać pliku.');
        }

        this.currentContent = data.content || '';
        if (this.textarea) {
          this.textarea.value = this.currentContent;
        }
        this.isDirty = false;
        this.updateSaveStatus(true);
        this.updateMarkersCount(this.currentContent);
      } catch (err) {
        alert(`Błąd wczytywania pliku ${file}: ${err.message}`);
      }
    },

    updateSaveStatus(saved) {
      if (!this.saveStatusEl) return;
      if (saved) {
        this.saveStatusEl.textContent = 'Zapisano';
        this.saveStatusEl.className = 'conflict-save-status text-muted';
      } else {
        this.saveStatusEl.textContent = '● Niezapisane zmiany';
        this.saveStatusEl.className = 'conflict-save-status text-warning';
      }
    },

    updateMarkersCount(text) {
      const matches = text.match(/^<{7}/gm);
      this.markersCount = matches ? matches.length : 0;
      if (this.markersBadge) {
        if (this.markersCount > 0) {
          this.markersBadge.textContent = `${this.markersCount} markerów`;
          this.markersBadge.className = 'badge badge-warning';
        } else {
          this.markersBadge.textContent = '🟢 Brak markerów (rozwiązany)';
          this.markersBadge.className = 'badge badge-success';
        }
      }

      // Aktualizuj ikonę w zakładce
      if (this.tabsNav) {
        const activeTab = this.tabsNav.querySelector(`.conflict-tab[data-index="${this.activeFileIndex}"]`);
        if (activeTab) {
          const icon = activeTab.querySelector('.tab-status-icon');
          if (icon) {
            icon.textContent = this.markersCount === 0 ? '🟢' : '🔴';
          }
        }
      }
    },

    async saveCurrentFile() {
      const file = this.conflictedFiles[this.activeFileIndex];
      if (!file || !this.textarea) return;

      const content = this.textarea.value;
      try {
        const res = await fetch(`/api/tasks/${encodeURIComponent(this.repoId)}/${encodeURIComponent(this.ticket)}/conflicts/file`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: file, content }),
        });
        const data = await res.json();
        if (!res.ok) {
          throw new Error(data.message || 'Błąd zapisu pliku.');
        }

        this.isDirty = false;
        this.updateSaveStatus(true);
        this.updateMarkersCount(content);

        // Sprawdź czy wszystkie pliki są rozwiązane
        this.checkAllResolved();

        // Jeśli ten plik jest rozwiązany i są kolejne pliki z konfliktami, przejdź automatycznie
        if (data.remaining_markers_count === 0 && this.conflictedFiles.length > 1) {
          const nextUnresolved = this.findNextUnresolved();
          if (nextUnresolved !== -1 && nextUnresolved !== this.activeFileIndex) {
            this.activeFileIndex = nextUnresolved;
            this.updateTabsActive();
            await this.loadActiveFile();
          }
        }
      } catch (err) {
        alert(`Błąd zapisu: ${err.message}`);
      }
    },

    findNextUnresolved() {
      if (!this.tabsNav) return -1;
      const tabs = this.tabsNav.querySelectorAll('.conflict-tab');
      for (let i = 0; i < tabs.length; i++) {
        const icon = tabs[i].querySelector('.tab-status-icon');
        if (icon && icon.textContent === '🔴') {
          return i;
        }
      }
      return -1;
    },

    checkAllResolved() {
      if (!this.tabsNav) return false;
      const tabs = this.tabsNav.querySelectorAll('.conflict-tab');
      let allGreen = true;
      tabs.forEach((tab) => {
        const icon = tab.querySelector('.tab-status-icon');
        if (!icon || icon.textContent !== '🟢') {
          allGreen = false;
        }
      });

      if (this.continueBtn) {
        this.continueBtn.disabled = !allGreen;
      }
      return allGreen;
    },

    navigate(direction) {
      if (this.isDirty) {
        if (!confirm('Masz niezapisane zmiany. Przejść do innego pliku bez zapisywania?')) return;
      }
      const count = this.conflictedFiles.length;
      if (count <= 1) return;
      this.activeFileIndex = (this.activeFileIndex + direction + count) % count;
      this.updateTabsActive();
      this.loadActiveFile();
    },

    acceptAllHead() {
      if (!this.textarea) return;
      let text = this.textarea.value;
      text = text.replace(/<{7}[^\n]*\n([\s\S]*?)={7}\s*\n[\s\S]*?>{7}[^\n]*\n?/g, '$1');
      this.textarea.value = text;
      this.isDirty = true;
      this.updateSaveStatus(false);
      this.updateMarkersCount(text);
    },

    acceptAllIncoming() {
      if (!this.textarea) return;
      let text = this.textarea.value;
      text = text.replace(/<{7}[^\n]*\n[\s\S]*?={7}\s*\n([\s\S]*?)>{7}[^\n]*\n?/g, '$1');
      this.textarea.value = text;
      this.isDirty = true;
      this.updateSaveStatus(false);
      this.updateMarkersCount(text);
    },

    async continueRebase() {
      if (!this.repoId || !this.ticket) return;
      if (this.continueBtn) {
        this.continueBtn.disabled = true;
        this.continueBtn.textContent = 'Zatwierdzanie...';
      }

      try {
        const res = await fetch(`/api/tasks/${encodeURIComponent(this.repoId)}/${encodeURIComponent(this.ticket)}/conflicts/continue`, {
          method: 'POST',
        });
        const data = await res.json();
        if (!res.ok) {
          throw new Error(data.message || 'Błąd zatwierdzania rebase --continue.');
        }

        if (data.rebased) {
          this.close();
          this.notifyResolved();
        } else if (data.status === 'conflict') {
          alert('Kolejny commit w rebase wymaga rozwiązania konfliktów. Wczytuję nową listę plików.');
          this.conflictedFiles = Array.isArray(data.conflicted_files) ? data.conflicted_files : [];
          this.activeFileIndex = 0;
          this.renderTabs();
          await this.loadActiveFile();
        }
      } catch (err) {
        alert(`Błąd continue: ${err.message}`);
      } finally {
        if (this.continueBtn) {
          this.continueBtn.disabled = false;
          this.continueBtn.textContent = '✅ Zatwierdź i kontynuuj';
        }
      }
    },

    async abortRebase() {
      if (!confirm('Czy na pewno chcesz przerwać rebase i przywrócić gałąź do pierwotnego stanu?')) return;
      try {
        await fetch(`/api/tasks/${encodeURIComponent(this.repoId)}/${encodeURIComponent(this.ticket)}/conflicts/abort`, {
          method: 'POST',
        });
        this.close();
      } catch (err) {
        alert(`Błąd abort: ${err.message}`);
      }
    },

    notifyResolved() {
      const conflictBox = document.getElementById('signoff-conflict-box');
      if (conflictBox) {
        conflictBox.innerHTML = `
          <div class="feedback-msg success" style="margin: 0; padding: 12px; display: flex; align-items: center; gap: 8px;">
            <span>✅</span>
            <div><strong>Konflikty zostały pomyślnie rozwiązane!</strong> Gałąź zadania została zsynchronizowana z gałęzią główną (fast-forward). Możesz zatwierdzić odbiór.</div>
          </div>
        `;
      }
      const submitBtn = document.getElementById('btn-submit-signoff');
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.className = 'btn btn-primary';
        submitBtn.textContent = 'Zatwierdź odbiór zadania';
      }
    },
  };

  window.ConflictResolver = ConflictResolver;

  document.addEventListener('DOMContentLoaded', () => {
    ConflictResolver.init();
  });
})();
