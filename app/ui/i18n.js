'use strict';

// Ncodex shared frontend i18n loader (12 languages, zero external deps).
// Reads /ui/locales/<lang>.json with English fallback and applies live DOM translations.
(function () {
  const SUPPORTED = ['en', 'ru', 'uk', 'de', 'fr', 'es', 'pt-BR', 'pl', 'tr', 'zh-CN', 'ja', 'ko'];
  const LANG_META = {
    'auto':  {native: 'Auto (System)', code: 'AUTO', locale: ''},
    'en':    {native: 'English', code: 'EN', locale: 'en-US'},
    'ru':    {native: 'Русский', code: 'RU', locale: 'ru-RU'},
    'uk':    {native: 'Українська', code: 'UK', locale: 'uk-UA'},
    'de':    {native: 'Deutsch', code: 'DE', locale: 'de-DE'},
    'fr':    {native: 'Français', code: 'FR', locale: 'fr-FR'},
    'es':    {native: 'Español', code: 'ES', locale: 'es-ES'},
    'pt-BR': {native: 'Português (BR)', code: 'PT-BR', locale: 'pt-BR'},
    'pl':    {native: 'Polski', code: 'PL', locale: 'pl-PL'},
    'tr':    {native: 'Türkçe', code: 'TR', locale: 'tr-TR'},
    'zh-CN': {native: '简体中文', code: 'ZH', locale: 'zh-CN'},
    'ja':    {native: '日本語', code: 'JA', locale: 'ja-JP'},
    'ko':    {native: '한국어', code: 'KO', locale: 'ko-KR'},
  };

  function normalize(raw) {
    if (!raw) return null;
    const s = String(raw).trim().replace(/_/g, '-');
    if (!s) return null;
    const low = s.toLowerCase();
    if (low === 'auto') return 'auto';
    for (const c of SUPPORTED) if (low === c.toLowerCase()) return c;
    if (low.startsWith('pt')) return 'pt-BR';
    if (low.startsWith('zh')) return 'zh-CN';
    if (low.startsWith('ua')) return 'uk';
    const base = low.split('-')[0];
    for (const c of SUPPORTED) if (base === c.toLowerCase()) return c;
    return null;
  }

  function detectBrowserLang() {
    const cands = [];
    if (Array.isArray(navigator.languages)) cands.push(...navigator.languages);
    if (navigator.language) cands.push(navigator.language);
    for (const c of cands) {
      const n = normalize(c);
      if (n && n !== 'auto') return n;
    }
    return 'en';
  }

  function resolve(choice) {
    const n = normalize(choice);
    if (n && n !== 'auto') return n;
    return detectBrowserLang();
  }

  const cache = {};
  function fetchSync(code) {
    if (cache[code]) return cache[code];
    try {
      const xhr = new XMLHttpRequest();
      xhr.open('GET', '/ui/locales/' + encodeURIComponent(code) + '.json', false);
      xhr.setRequestHeader('Cache-Control', 'no-cache');
      xhr.send(null);
      if (xhr.status >= 200 && xhr.status < 300) {
        const parsed = JSON.parse(xhr.responseText);
        if (parsed && typeof parsed === 'object') {
          cache[code] = parsed;
          return parsed;
        }
      }
    } catch (e) { /* fallback below */ }
    cache[code] = {};
    return cache[code];
  }

  let pref = 'auto';
  try {
    const saved = localStorage.getItem('ncodex-lang');
    if (saved) pref = normalize(saved) || 'auto';
  } catch (e) { /* ignore storage errors */ }

  let activeLang = resolve(pref);
  const enDict = fetchSync('en');
  let dict = activeLang === 'en' ? enDict : fetchSync(activeLang);

  function fmt(str, vars) {
    if (!vars || typeof vars !== 'object') return str;
    return str.replace(/\{([A-Za-z0-9_]+)\}/g, (_, k) =>
      Object.prototype.hasOwnProperty.call(vars, k) && vars[k] != null ? String(vars[k]) : '{' + k + '}'
    );
  }

  function t(key, vars, fallback) {
    let val = dict[key];
    if (val === undefined) val = enDict[key];
    if (val === undefined) val = fallback !== undefined ? fallback : key;
    return fmt(String(val), vars);
  }

  // Automatic text fallback for runtime-generated Russian strings (covers legacy/secondary messages smoothly).
  const byRu = {};
  function rebuildReverseMap() {
    const ru = cache.ru || fetchSync('ru');
    for (const k of Object.keys(ru)) {
      const rv = ru[k];
      if (typeof rv === 'string' && rv.length >= 2) {
        if (byRu[rv] === undefined) byRu[rv] = k;
      }
    }
  }
  let ruReady = false;
  function trText(str) {
    if (typeof str !== 'string' || !str || activeLang === 'ru') return str;
    if (!ruReady) { rebuildReverseMap(); ruReady = true; }
    const direct = byRu[str];
    if (direct) return t(direct, null, str);
    const trim = str.trim();
    const trimmedKey = byRu[trim];
    if (trimmedKey) return str.replace(trim, t(trimmedKey, null, trim));
    return str;
  }

  function applyDom(root) {
    const scope = root || document;
    if (scope === document) {
      document.documentElement.lang = activeLang;
    }
    scope.querySelectorAll('[data-i18n]').forEach(el => {
      const key = el.getAttribute('data-i18n');
      if (key) el.textContent = t(key, null, el.textContent);
    });
    scope.querySelectorAll('[data-i18n-title]').forEach(el => {
      const key = el.getAttribute('data-i18n-title');
      if (key) el.setAttribute('title', t(key, null, el.getAttribute('title') || ''));
    });
    scope.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
      const key = el.getAttribute('data-i18n-placeholder');
      if (key) el.setAttribute('placeholder', t(key, null, el.getAttribute('placeholder') || ''));
    });
    scope.querySelectorAll('[data-i18n-aria]').forEach(el => {
      const key = el.getAttribute('data-i18n-aria');
      if (key) el.setAttribute('aria-label', t(key, null, el.getAttribute('aria-label') || ''));
    });
  }

  function setLang(choice, rerender) {
    pref = normalize(choice) || 'auto';
    activeLang = resolve(pref);
    dict = activeLang === 'en' ? enDict : fetchSync(activeLang);
    try { localStorage.setItem('ncodex-lang', pref); } catch (e) { /* ignore */ }
    applyDom(document);
    if (rerender && typeof window.ncodexOnLangChange === 'function') {
      window.ncodexOnLangChange(activeLang, pref);
    }
    return activeLang;
  }

  function syncFromConfig(cfgLang) {
    const norm = normalize(cfgLang) || 'auto';
    const nextResolved = resolve(norm);
    if (norm !== pref || nextResolved !== activeLang) {
      return setLang(norm, true);
    }
    return activeLang;
  }

  function plural(n, one, few, many) {
    if (activeLang === 'ru' || activeLang === 'uk') {
      const a = n % 10, b = n % 100;
      return a === 1 && b !== 11 ? one : (a >= 2 && a <= 4 && (b < 10 || b >= 20) ? few : many);
    }
    return n === 1 ? one : (many || few || one);
  }

  const I18N = {
    SUPPORTED,
    LANG_META,
    get pref() { return pref; },
    get lang() { return activeLang; },
    get localeTag() { return (LANG_META[activeLang] && LANG_META[activeLang].locale) || 'en-US'; },
    normalize,
    resolve,
    t,
    trText,
    applyDom,
    setLang,
    syncFromConfig,
    plural,
    options() {
      return ['auto', ...SUPPORTED].map(code => {
        const m = LANG_META[code];
        const label = code === 'auto' ? `${m.code} · ${t('lang.auto', null, 'Auto (System)')}` : `${m.code} · ${m.native}`;
        return [code, label];
      });
    },
  };

  window.I18N = I18N;
  window.t = t;
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => applyDom(document));
  } else {
    applyDom(document);
  }
})();
