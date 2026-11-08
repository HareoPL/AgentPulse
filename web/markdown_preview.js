/**
 * Markdown Preview Engine for AgentPulse (AGP-065).
 * Offline-first rendering using marked, DOMPurify, and Mermaid.
 */

(function (window) {
  'use strict';

  function escapeHtml(text) {
    if (!text) return '';
    return String(text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function rewriteAssetUrl(src, repoId, baseDir) {
    if (!src) return '';
    const trimmed = src.trim();
    if (/^(https?:|data:|\/\/|\/api\/)/i.test(trimmed)) {
      return trimmed;
    }
    const cleanBase = (baseDir || 'docs/tasks').replace(/\\/g, '/').replace(/\/+$/, '');
    const combined = cleanBase ? `${cleanBase}/${trimmed.replace(/\\/g, '/')}` : trimmed.replace(/\\/g, '/');
    const segments = combined.split('/');
    const stack = [];
    for (const seg of segments) {
      if (!seg || seg === '.') continue;
      if (seg === '..') {
        if (stack.length > 0) stack.pop();
      } else {
        stack.push(seg);
      }
    }
    const normalizedPath = stack.join('/');
    return `/api/tasks/${encodeURIComponent(repoId || 'AgentPulse')}/assets?path=${encodeURIComponent(normalizedPath)}`;
  }

  function processAlerts(container) {
    const blockquotes = container.querySelectorAll('blockquote');
    const alertIcons = {
      NOTE: 'ℹ️ Informacja',
      TIP: '💡 Wskazówka',
      IMPORTANT: '📌 Ważne',
      WARNING: '⚠️ Ostrzeżenie',
      CAUTION: '🛑 Uwaga',
    };

    blockquotes.forEach(bq => {
      const text = bq.textContent.trim();
      const match = text.match(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]/i);
      if (match) {
        const alertType = match[1].toUpperCase();
        bq.classList.add('markdown-alert', `markdown-alert-${alertType.toLowerCase()}`);
        const firstP = bq.querySelector('p');
        if (firstP) {
          firstP.innerHTML = firstP.innerHTML.replace(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(<br\s*\/?>)?/i, '');
        }
        const titleDiv = document.createElement('div');
        titleDiv.className = 'markdown-alert-title';
        titleDiv.textContent = alertIcons[alertType] || alertType;
        bq.insertBefore(titleDiv, bq.firstChild);
      }
    });
  }

  async function renderMermaidDiagrams(container) {
    if (typeof mermaid === 'undefined') return;

    const mermaidCodes = container.querySelectorAll('pre code.language-mermaid, pre code.mermaid');
    const blocks = Array.from(mermaidCodes);

    for (let i = 0; i < blocks.length; i++) {
      const codeEl = blocks[i];
      const preEl = codeEl.closest('pre');
      if (!preEl) continue;

      const rawCode = codeEl.textContent.trim();
      if (!rawCode) continue;

      const wrapper = document.createElement('div');
      wrapper.className = 'mermaid-diagram';
      wrapper.dataset.mermaidCode = rawCode;
      preEl.parentNode.insertBefore(wrapper, preEl);
      preEl.remove();

      const diagramId = 'mermaid-' + Math.random().toString(36).substring(2, 11) + '-' + i;
      try {
        const renderResult = await mermaid.render(diagramId, rawCode);
        const svg = typeof renderResult === 'string' ? renderResult : renderResult.svg;
        wrapper.innerHTML = svg;
      } catch (err) {
        console.warn('Błąd parsowania diagramu Mermaid:', err);
        const stray = document.getElementById('d' + diagramId) || document.getElementById(diagramId);
        if (stray) stray.remove();

        wrapper.innerHTML = `
          <div class="mermaid-error">
            <div class="mermaid-error-title">⚠️ Błąd składni diagramu Mermaid</div>
            <pre class="mermaid-raw-code"><code>${escapeHtml(rawCode)}</code></pre>
          </div>
        `;
      }
    }
  }

  function renderMarkdownHtml(markdownText, options = {}) {
    const rawText = markdownText || '';
    if (!rawText.trim()) return '';

    let html = '';
    if (typeof marked !== 'undefined' && typeof marked.parse === 'function') {
      html = marked.parse(rawText, { gfm: true, breaks: true });
    } else {
      html = `<pre>${escapeHtml(rawText)}</pre>`;
    }

    if (typeof DOMPurify !== 'undefined' && typeof DOMPurify.sanitize === 'function') {
      html = DOMPurify.sanitize(html, {
        ADD_TAGS: ['svg', 'path', 'g', 'circle', 'rect', 'line', 'polygon', 'text', 'defs', 'marker'],
        ADD_ATTR: ['target', 'rel', 'viewBox', 'd', 'fill', 'stroke', 'stroke-width', 'transform', 'class', 'id', 'data-mermaid-code', 'checked', 'disabled', 'type'],
      });
    }

    return html;
  }

  async function renderMarkdownToElement(container, markdownText, options = {}) {
    if (!container) return;
    const rawText = markdownText || '';
    if (!rawText.trim()) {
      container.innerHTML = '<div class="empty-state">Brak treści dokumentu Markdown.</div>';
      return;
    }

    const html = renderMarkdownHtml(rawText, options);
    container.innerHTML = html;

    const repoId = options.repoId || 'AgentPulse';
    const baseDir = options.baseDir || 'docs/tasks';
    const images = container.querySelectorAll('img');
    images.forEach(img => {
      const src = img.getAttribute('src');
      if (src) {
        img.src = rewriteAssetUrl(src, repoId, baseDir);
        img.loading = 'lazy';
        img.alt = img.alt || 'Obraz dokumentu';
      }
    });

    const links = container.querySelectorAll('a[href]');
    links.forEach(a => {
      const href = a.getAttribute('href');
      if (/^(https?:|\/\/)/i.test(href)) {
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
      }
    });

    const tables = container.querySelectorAll('table');
    tables.forEach(table => {
      if (!table.parentElement.classList.contains('table-responsive')) {
        const wrapper = document.createElement('div');
        wrapper.className = 'table-responsive';
        table.parentNode.insertBefore(wrapper, table);
        wrapper.appendChild(table);
      }
    });

    processAlerts(container);
    await renderMermaidDiagrams(container);
  }

  function initMarkdownPreview() {
    if (typeof mermaid !== 'undefined') {
      try {
        mermaid.initialize({
          startOnLoad: false,
          theme: 'dark',
          securityLevel: 'strict',
        });
      } catch (e) {
        console.warn('Inicjalizacja mermaid:', e);
      }
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initMarkdownPreview);
  } else {
    initMarkdownPreview();
  }

  window.renderMarkdownHtml = renderMarkdownHtml;
  window.renderMarkdownToElement = renderMarkdownToElement;
  window.rewriteAssetUrl = rewriteAssetUrl;
  window.initMarkdownPreview = initMarkdownPreview;

})(typeof window !== 'undefined' ? window : this);
