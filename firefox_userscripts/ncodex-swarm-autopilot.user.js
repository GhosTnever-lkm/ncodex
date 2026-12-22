// ==UserScript==
// @name         Ncodex Swarm Autopilot (Always-Ready Keep-Alive)
// @namespace    https://ncodex.local/swarm-autopilot
// @version      2.1.0
// @description  Opt-in keep-alive assistant for Ncodex Swarm tabs (Gemini, ChatGPT, Claude). Gently wakes an idle tab ONLY when enabled, Swarm is active, and Ncodex requests a nudge.
// @author       Ncodex
// @match        https://gemini.google.com/*
// @match        https://chatgpt.com/*
// @match        https://claude.ai/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @connect      127.0.0.1
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const DEFAULT_PORT = 8766;
  const POLL_MS = 5000;
  const MIN_IDLE_DOM_MS = 4000;
  const MIN_COOLDOWN_MS = 12000;
  const MAX_CONSECUTIVE_NUDGES = 6;

  // Per-tab state (strictly opt-in: always starts OFF in each new tab!)
  let enabled = false;
  let agentId = sessionStorage.getItem('ncodex_ap_agent') || '';
  let lastBusyAt = Date.now();
  let lastNudgeAt = 0;
  let lastStateVer = 0;
  let consecutiveNudges = 0;
  let lastAgents = [];
  let statusText = 'ВЫКЛ';

  function getKey() {
    try { return String(GM_getValue('ncodex_ui_key', '') || '').trim(); } catch (_) { return ''; }
  }
  function setKey(k) {
    try { GM_setValue('ncodex_ui_key', String(k || '').trim()); } catch (_) {}
  }
  function getPort() {
    try { return Number(GM_getValue('ncodex_ui_port', DEFAULT_PORT)) || DEFAULT_PORT; } catch (_) { return DEFAULT_PORT; }
  }

  function detectSite() {
    const h = location.hostname;
    if (h.includes('gemini.google.com')) return 'gemini';
    if (h.includes('chatgpt.com')) return 'chatgpt';
    if (h.includes('claude.ai')) return 'claude';
    return 'unknown';
  }

  function isVisible(el) {
    if (!el) return false;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function isGenerating() {
    const site = detectSite();
    if (site === 'chatgpt') {
      const stopBtn = document.querySelector('button[data-testid="stop-button"], button[aria-label*="Stop"], button[aria-label*="Остановить"]');
      return isVisible(stopBtn);
    }
    if (site === 'gemini') {
      const stopBtn = document.querySelector(
        'button[aria-label*="Stop"], button[aria-label*="Остановить"], button.stop-button, mat-icon[data-mat-icon-name="stop_circle"]'
      );
      return isVisible(stopBtn);
    }
    if (site === 'claude') {
      const stopBtn = document.querySelector('button[aria-label*="Stop"], button[aria-label*="Остановить"]');
      return isVisible(stopBtn);
    }
    return false;
  }

  function findInputBox() {
    const site = detectSite();
    if (site === 'chatgpt') {
      return document.querySelector('#prompt-textarea, div[contenteditable="true"][id*="prompt"], textarea[name="prompt-textarea"]');
    }
    if (site === 'gemini') {
      return document.querySelector('rich-textarea div.ql-editor[contenteditable="true"], div[contenteditable="true"][role="textbox"]');
    }
    if (site === 'claude') {
      return document.querySelector('div.ProseMirror[contenteditable="true"], div[contenteditable="true"][role="textbox"]');
    }
    return null;
  }

  function findSendButton() {
    const site = detectSite();
    if (site === 'chatgpt') {
      return document.querySelector('button[data-testid="send-button"], button[aria-label*="Send"], button[aria-label*="Отправить"]');
    }
    if (site === 'gemini') {
      return document.querySelector('button.send-button, button[aria-label*="Send"], button[aria-label*="Отправить"]');
    }
    if (site === 'claude') {
      return document.querySelector('button[aria-label*="Send"], button[aria-label*="Отправить"]');
    }
    return null;
  }

  function readInputText(el) {
    if (!el) return '';
    return (el.tagName === 'TEXTAREA' ? el.value : (el.innerText || el.textContent || '')).trim();
  }

  function sendPrompt(text) {
    const box = findInputBox();
    if (!box || !isVisible(box)) return false;
    // Never clobber text the user is currently typing!
    if (readInputText(box).length > 0) return false;

    box.focus();
    if (box.tagName === 'TEXTAREA') {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')?.set;
      if (setter) setter.call(box, text);
      else box.value = text;
      box.dispatchEvent(new Event('input', { bubbles: true }));
    } else {
      try {
        document.execCommand('selectAll', false, null);
        document.execCommand('insertText', false, text);
      } catch (_) {
        box.textContent = text;
        box.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
      }
    }

    setTimeout(() => {
      const btn = findSendButton();
      if (btn && isVisible(btn) && !btn.disabled && btn.getAttribute('aria-disabled') !== 'true') {
        btn.click();
      } else {
        box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
      }
    }, 280);
    return true;
  }

  function fetchAutopilotStatus() {
    return new Promise((resolve) => {
      const key = getKey();
      if (!key) {
        resolve({ ok: false, reason: 'no_key' });
        return;
      }
      const url = `http://127.0.0.1:${getPort()}/api/swarm/autopilot?agent_id=${encodeURIComponent(agentId)}`;
      GM_xmlhttpRequest({
        method: 'GET',
        url,
        headers: { 'X-Ncodex-Key': key },
        timeout: 4000,
        onload: (resp) => {
          if (resp.status === 401 || resp.status === 403) {
            resolve({ ok: false, reason: 'bad_key' });
            return;
          }
          try {
            resolve(JSON.parse(resp.responseText));
          } catch (_) {
            resolve({ ok: false, reason: 'bad_json' });
          }
        },
        onerror: () => resolve({ ok: false, reason: 'offline' }),
        ontimeout: () => resolve({ ok: false, reason: 'timeout' }),
      });
    });
  }

  // ── Floating Compact Pill UI ──
  const root = document.createElement('div');
  root.id = 'ncodex-swarm-ap-pill';
  root.style.cssText = [
    'position:fixed', 'right:16px', 'bottom:16px', 'z-index:2147483640',
    'display:flex', 'align-items:center', 'gap:6px', 'padding:6px 10px',
    'background:rgba(16,18,24,0.92)', 'color:#e6e8ef',
    'border:1px solid rgba(255,255,255,0.12)', 'border-radius:999px',
    'font:12px/1.2 system-ui,-apple-system,Segoe UI,sans-serif',
    'box-shadow:0 8px 24px rgba(0,0,0,0.45)', 'backdrop-filter:blur(10px)',
    'user-select:none',
  ].join(';');

  const dot = document.createElement('span');
  dot.style.cssText = 'width:8px;height:8px;border-radius:50%;background:#6b7280;flex:none;';

  const title = document.createElement('span');
  title.textContent = '🐝 Рой:';
  title.style.cssText = 'font-weight:600;color:#cbd5e1;';

  const pickerWrap = document.createElement('div');
  pickerWrap.style.cssText = 'position:relative;display:inline-flex;align-items:center;';

  const selectBtn = document.createElement('button');
  selectBtn.type = 'button';
  selectBtn.title = 'Выбери agent_id для этой вкладки';
  selectBtn.style.cssText = 'cursor:pointer;display:inline-flex;align-items:center;justify-content:space-between;gap:6px;background:#1e222d;color:#e6e8ef;border:1px solid rgba(255,255,255,0.16);border-radius:7px;padding:3px 8px;font-size:11px;min-width:128px;max-width:190px;white-space:nowrap;';

  const selectLabel = document.createElement('span');
  selectLabel.style.cssText = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;text-align:left;';
  const selectCaret = document.createElement('span');
  selectCaret.textContent = '▾';
  selectCaret.style.cssText = 'font-size:10px;opacity:0.75;flex:none;';
  selectBtn.append(selectLabel, selectCaret);

  const selectMenu = document.createElement('div');
  selectMenu.style.cssText = [
    'display:none', 'position:absolute', 'left:0', 'bottom:calc(100% + 8px)',
    'min-width:230px', 'max-width:300px', 'max-height:260px', 'overflow-y:auto',
    'background:rgba(18,21,29,0.97)', 'color:#e6e8ef',
    'border:1px solid rgba(255,255,255,0.18)', 'border-radius:10px', 'padding:5px',
    'box-shadow:0 12px 30px rgba(0,0,0,0.58)', 'z-index:2147483645',
    'flex-direction:column', 'gap:2px',
  ].join(';');
  pickerWrap.append(selectBtn, selectMenu);

  const toggleBtn = document.createElement('button');
  toggleBtn.style.cssText = 'cursor:pointer;border:1px solid rgba(255,255,255,0.14);border-radius:999px;padding:3px 9px;font-size:11px;font-weight:600;background:#1e222d;color:#cbd5e1;white-space:nowrap;';

  const keyBtn = document.createElement('button');
  keyBtn.textContent = '🔑';
  keyBtn.title = 'Вставить ключ Автопилота (кнопка «Ключ Автопилота» в Ncodex -> Рой)';
  keyBtn.style.cssText = 'cursor:pointer;border:none;background:transparent;color:#94a3b8;font-size:13px;padding:0 2px;flex:none;';

  const infoSpan = document.createElement('span');
  infoSpan.style.cssText = 'font-size:11px;color:#94a3b8;max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';

  root.append(dot, title, pickerWrap, toggleBtn, keyBtn, infoSpan);
  document.body.appendChild(root);

  let menuOpen = false;
  function closeMenu() {
    menuOpen = false;
    selectMenu.style.display = 'none';
  }

  function renderSelect() {
    const curObj = lastAgents.find((a) => a.id === agentId);
    if (curObj) {
      selectLabel.textContent = `${curObj.is_leader ? '👑 ' : ''}${curObj.name} (${curObj.id})`;
    } else if (agentId) {
      selectLabel.textContent = agentId;
    } else {
      selectLabel.textContent = lastAgents.length ? 'выбрать агента…' : 'нет агентов…';
    }

    selectMenu.innerHTML = '';
    const mkItem = (val, text, sub, active) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.style.cssText = [
        'cursor:pointer', 'display:flex', 'align-items:center', 'justify-content:space-between', 'gap:8px',
        'width:100%', 'text-align:left', 'border:none', 'border-radius:7px', 'padding:6px 8px',
        'font:11.5px/1.25 system-ui,-apple-system,Segoe UI,sans-serif',
        `background:${active ? 'rgba(59,130,246,0.28)' : 'transparent'}`,
        `color:${active ? '#bfdbfe' : '#e6e8ef'}`,
      ].join(';');
      const left = document.createElement('span');
      left.textContent = text;
      left.style.cssText = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;';
      btn.appendChild(left);
      if (sub) {
        const right = document.createElement('span');
        right.textContent = sub;
        right.style.cssText = 'font-size:10px;color:#94a3b8;flex:none;';
        btn.appendChild(right);
      }
      btn.addEventListener('mouseenter', () => { if (!active) btn.style.background = 'rgba(255,255,255,0.08)'; });
      btn.addEventListener('mouseleave', () => { if (!active) btn.style.background = 'transparent'; });
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        agentId = val;
        sessionStorage.setItem('ncodex_ap_agent', agentId);
        consecutiveNudges = 0;
        closeMenu();
        renderSelect();
        tick();
      });
      return btn;
    };

    if (!lastAgents.length) {
      const empty = document.createElement('div');
      empty.textContent = 'Активных агентов нет. Проверь ключ 🔑 и что Рой включён в Ncodex.';
      empty.style.cssText = 'padding:8px;font-size:11px;color:#94a3b8;line-height:1.35;white-space:normal;';
      selectMenu.appendChild(empty);
      return;
    }

    selectMenu.appendChild(mkItem('', '— не выбран —', '', !agentId));
    for (const a of lastAgents) {
      const icon = a.is_leader ? '👑 ' : (a.role === 'subagent' ? '🧩 ' : '');
      selectMenu.appendChild(mkItem(a.id, `${icon}${a.name}`, a.id, agentId === a.id));
    }
  }

  function renderPill() {
    toggleBtn.textContent = enabled ? 'Автопилот: ВКЛ' : 'Автопилот: ВЫКЛ';
    toggleBtn.style.background = enabled ? 'rgba(59,130,246,0.28)' : '#1e222d';
    toggleBtn.style.borderColor = enabled ? 'rgba(96,165,250,0.6)' : 'rgba(255,255,255,0.14)';
    toggleBtn.style.color = enabled ? '#93c5fd' : '#cbd5e1';
    dot.style.background = !enabled ? '#6b7280' : (statusText === 'ошибка ключа' || statusText === 'офлайн' ? '#ef4444' : '#22c55e');
    infoSpan.textContent = statusText;
  }

  selectBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    menuOpen = !menuOpen;
    selectMenu.style.display = menuOpen ? 'flex' : 'none';
    if (menuOpen) {
      renderSelect();
      if (getKey()) tick();
    }
  });
  document.addEventListener('click', (e) => {
    if (menuOpen && !pickerWrap.contains(e.target)) closeMenu();
  });
  document.addEventListener('keydown', (e) => {
    if (menuOpen && e.key === 'Escape') closeMenu();
  });

  toggleBtn.addEventListener('click', () => {
    if (!enabled && !getKey()) {
      const k = prompt('Вставь ключ Автопилота (скопируй в Ncodex -> Рой -> «Ключ Автопилота»):', '');
      if (!k || !k.trim()) return;
      setKey(k.trim());
    }
    enabled = !enabled;
    consecutiveNudges = 0;
    statusText = enabled ? 'дежурю…' : 'ВЫКЛ';
    renderPill();
    if (enabled) tick();
  });

  keyBtn.addEventListener('click', () => {
    const k = prompt('Ключ Ncodex UI (X-Ncodex-Key из Ncodex -> Рой -> «Ключ Автопилота»):', getKey());
    if (k !== null) {
      setKey(k.trim());
      tick();
    }
  });

  renderSelect();
  renderPill();

  async function tick() {
    const now = Date.now();
    const res = await fetchAutopilotStatus();
    if (Array.isArray(res.agents)) {
      const sigOld = lastAgents.map((a) => `${a.id}:${a.name}`).join('|');
      const sigNew = res.agents.map((a) => `${a.id}:${a.name}`).join('|');
      if (sigOld !== sigNew) {
        lastAgents = res.agents;
        renderSelect();
      }
    }

    if (isGenerating()) {
      lastBusyAt = now;
      if (enabled) {
        statusText = 'пишет…';
        renderPill();
      }
      return;
    }

    if (!enabled) {
      statusText = 'ВЫКЛ';
      renderPill();
      return;
    }

    if (!res.ok) {
      statusText = res.reason === 'bad_key' || res.reason === 'no_key' ? 'ошибка ключа' : 'офлайн';
      renderPill();
      return;
    }

    if (res.state_ver && res.state_ver !== lastStateVer) {
      lastStateVer = res.state_ver;
      consecutiveNudges = 0;
    }

    if (res.paused) { statusText = 'ПАУЗА'; renderPill(); return; }
    if (res.shutdown) { statusText = 'завершён'; enabled = false; renderPill(); return; }
    if (!res.enabled) { statusText = 'рой выкл'; renderPill(); return; }
    if (!res.autopilot) { statusText = 'выкл в UI'; renderPill(); return; }
    if (!agentId) { statusText = 'выбери агента'; renderPill(); return; }

    if (!res.should_nudge) {
      statusText = 'активен';
      renderPill();
      return;
    }

    const domIdleMs = now - lastBusyAt;
    const cooldownMs = Math.max(MIN_COOLDOWN_MS, (Number(res.cooldown_sec) || 15) * 1000);
    if (domIdleMs < MIN_IDLE_DOM_MS) {
      statusText = 'ждёт тишины…';
      renderPill();
      return;
    }
    if (now - lastNudgeAt < cooldownMs) {
      const rem = Math.ceil((cooldownMs - (now - lastNudgeAt)) / 1000);
      statusText = `кулдаун ${rem}с`;
      renderPill();
      return;
    }
    if (consecutiveNudges >= MAX_CONSECUTIVE_NUDGES) {
      statusText = 'лимит пингов';
      renderPill();
      return;
    }

    const promptText = String(res.suggested_prompt || '').trim();
    if (promptText && sendPrompt(promptText)) {
      lastNudgeAt = now;
      lastBusyAt = now;
      consecutiveNudges += 1;
      statusText = `пинг #${consecutiveNudges}`;
      renderPill();
    } else {
      statusText = 'поле занято';
      renderPill();
    }
  }

  setInterval(tick, POLL_MS);
  setTimeout(tick, 1200);
})();
