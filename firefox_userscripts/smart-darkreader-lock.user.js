// ==UserScript==
// @name         Smart Dark Reader Auto-Lock (Умное автоотключение)
// @namespace    ncodex.firefox
// @version      1.0
// @description  Сам определяет сайты с родной тёмной темой и ставит официальный <meta name="darkreader-lock">, чтобы Dark Reader не тормозил их. Alt+Shift+D - переключить для текущего сайта.
// @match        *://*/*
// @grant        GM_getValue
// @grant        GM_setValue
// @run-at       document-start
// ==/UserScript==

(function () {
  'use strict';

  const HOST = location.hostname.replace(/^www\./, '');
  const BUILTIN_NATIVE_DARK = new Set([
    'youtube.com', 'music.youtube.com', 'github.com', 'gist.github.com',
    'gemini.google.com', 'chatgpt.com', 'claude.ai', 'discord.com',
    'twitch.tv', 'reddit.com', 'store.steampowered.com', 'steamcommunity.com',
    'notion.so', 'figma.com', 'x.com', 'twitter.com', 'vk.com', 'telegram.org', 'web.telegram.org'
  ]);

  const learned = GM_getValue('learned_dark_hosts', {});
  const forceAllow = GM_getValue('force_allow_hosts', {});

  function injectLock() {
    if (document.querySelector('meta[name="darkreader-lock"]')) return;
    const meta = document.createElement('meta');
    meta.name = 'darkreader-lock';
    (document.head || document.documentElement).appendChild(meta);
  }

  function removeLock() {
    document.querySelectorAll('meta[name="darkreader-lock"]').forEach((m) => m.remove());
  }

  function showToast(msg) {
    const t = document.createElement('div');
    t.textContent = msg;
    Object.assign(t.style, {
      position: 'fixed', bottom: '18px', right: '18px', zIndex: 2147483647,
      background: '#18181b', color: '#e4e4e7', border: '1px solid #38bdf8',
      padding: '8px 14px', borderRadius: '8px', font: '13px sans-serif',
      boxShadow: '0 4px 14px rgba(0,0,0,0.45)'
    });
    document.body && document.body.appendChild(t);
    setTimeout(() => t.remove(), 2400);
  }

  // 1. Мгновенная блокировка на document-start для известных и уже изученных тёмных сайтов
  const shouldLock = !forceAllow[HOST] && (BUILTIN_NATIVE_DARK.has(HOST) || learned[HOST]);
  if (shouldLock) {
    injectLock();
  }

  // 2. Авто-обучение: если сайт сам объявил тёмную тему (color-scheme: dark или тёмный фон без Dark Reader)
  function parseRgb(str) {
    const m = String(str || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
    if (!m) return null;
    const a = m[4] !== undefined ? parseFloat(m[4]) : 1;
    if (a < 0.5) return null;
    return [Number(m[1]), Number(m[2]), Number(m[3])];
  }

  function luminance(rgb) {
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
  }

  function detectNativeDark() {
    if (forceAllow[HOST] || shouldLock) return;
    // Если Dark Reader уже активен на этой странице, проверяем только явный CSS color-scheme
    const drActive = document.documentElement.hasAttribute('data-darkreader-mode');
    const csHtml = getComputedStyle(document.documentElement).colorScheme || '';
    const csBody = document.body ? (getComputedStyle(document.body).colorScheme || '') : '';
    const hasMetaDark = !!document.querySelector('meta[name="color-scheme"][content*="dark"]');

    let isNativeDark = hasMetaDark || /\bdark\b/.test(csHtml) || /\bdark\b/.test(csBody);

    if (!isNativeDark && !drActive && document.body) {
      const bg = parseRgb(getComputedStyle(document.body).backgroundColor)
        || parseRgb(getComputedStyle(document.documentElement).backgroundColor);
      if (bg && luminance(bg) < 55) {
        isNativeDark = true;
      }
    }

    if (isNativeDark) {
      learned[HOST] = true;
      GM_setValue('learned_dark_hosts', learned);
      injectLock();
    }
  }

  window.addEventListener('DOMContentLoaded', () => setTimeout(detectNativeDark, 400));

  // 3. Горячая клавиша Alt+Shift+D: вручную включить/выключить Dark Reader на текущем домене
  window.addEventListener('keydown', (e) => {
    if (!(e.altKey && e.shiftKey && e.code === 'KeyD')) return;
    e.preventDefault();
    if (document.querySelector('meta[name="darkreader-lock"]')) {
      delete learned[HOST];
      forceAllow[HOST] = true;
      GM_setValue('learned_dark_hosts', learned);
      GM_setValue('force_allow_hosts', forceAllow);
      removeLock();
      showToast(`Dark Reader разрешён на ${HOST} (обнови страницу)`);
    } else {
      delete forceAllow[HOST];
      learned[HOST] = true;
      GM_setValue('learned_dark_hosts', learned);
      GM_setValue('force_allow_hosts', forceAllow);
      injectLock();
      showToast(`Dark Reader отключён на ${HOST} (родная тёмная тема)`);
    }
  });
})();
