// ==UserScript==
// @name         AI Page Snapshot (Alt+Shift+M -> Markdown)
// @namespace    ncodex.firefox
// @version      1.0
// @description  По Alt+Shift+M копирует чистый Markdown-снимок текущей страницы (заголовок, URL, текст, ссылки) для ИИ
// @match        *://*/*
// @grant        GM_setClipboard
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';
  window.addEventListener('keydown', (e) => {
    if (!(e.altKey && e.shiftKey && e.code === 'KeyM')) return;
    e.preventDefault();
    const title = document.title || '';
    const url = location.href;
    const sel = window.getSelection()?.toString()?.trim();
    const bodyText = (sel || document.body?.innerText || '').replace(/\n{3,}/g, '\n\n').slice(0, 12000);
    const links = Array.from(document.querySelectorAll('a[href]'))
      .map((a) => ({ t: (a.innerText || '').trim().replace(/\s+/g, ' '), h: a.href }))
      .filter((x) => x.t && /^https?:/.test(x.h))
      .slice(0, 25)
      .map((x) => `- [${x.t.slice(0, 80)}](${x.h})`)
      .join('\n');
    const md = `# ${title}\nURL: ${url}\n\n${bodyText}\n\n## Top Links\n${links}\n`;
    if (typeof GM_setClipboard === 'function') {
      GM_setClipboard(md, 'text');
    } else if (navigator.clipboard) {
      navigator.clipboard.writeText(md);
    }
    const toast = document.createElement('div');
    toast.textContent = 'Markdown-снимок скопирован для ИИ';
    Object.assign(toast.style, {
      position: 'fixed', bottom: '18px', right: '18px', zIndex: 999999,
      background: '#18181b', color: '#38bdf8', border: '1px solid #38bdf8',
      padding: '8px 14px', borderRadius: '8px', font: '13px sans-serif', boxShadow: '0 4px 14px rgba(0,0,0,0.4)'
    });
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 2200);
  });
})();
