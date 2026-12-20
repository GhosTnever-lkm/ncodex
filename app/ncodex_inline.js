/* ncodex: live action cards in the Notion chat. Runs in Qt's ApplicationWorld.
   The displayed content is in Notion's DOM, not a private local document. */
(() => {
  'use strict';
  if (window.__ncodexInline) return;
  const chats = new Map();
  const owners = new Map();
  let lastHref = location.href;
  let retry = 0;
  function current() {
    const url = location.href;
    if (url !== lastHref) { lastHref = url; retry = 0; }
    if (!chats.has(url)) {
      chats.set(url, new Map());
      while (chats.size > 20) chats.delete(chats.keys().next().value);
    }
    return chats.get(url);
  }
  function safe(v, n) { return String(v == null ? '' : v).slice(0, n); }
  function scroller() {
    const input = document.querySelector('[data-notion-chat-input-container]');
    const root = input && input.parentElement && input.parentElement.parentElement;
    return root && root.querySelector('.notion-scroller.vertical');
  }
  function latestAnchor() {
    const sc = scroller();
    if (!sc) return null;
    const rows = sc.querySelectorAll('[data-agent-service-find-row][data-agent-service-scroll-anchor]');
    const row = rows[rows.length - 1];
    return row ? row.getAttribute('data-agent-service-scroll-anchor') : null;
  }
  function findAnchor(id) {
    const sc = scroller();
    if (!sc || !id) return null;
    for (const row of sc.querySelectorAll('[data-agent-service-find-row][data-agent-service-scroll-anchor]')) {
      if (row.getAttribute('data-agent-service-scroll-anchor') === id) return row;
    }
    return null;
  }
  function node(tag, text, cls) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  const css = `:host{display:block;width:100%;min-width:0;color-scheme:light dark;font:13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#37352f}
  *{box-sizing:border-box}.wrap{margin:7px 0 12px;border:1px solid #dededb;border-radius:10px;background:#fafaf9;overflow:hidden}
  .heading{display:flex;align-items:center;gap:8px;padding:9px 12px;font-weight:600;font-size:12px;border-bottom:1px solid #e9e9e7}
  .label{color:#787774;font-weight:400;margin-left:auto;font-size:11px}.card{border-top:1px solid #ededeb}.card:first-of-type{border-top:0}
  summary{list-style:none;display:flex;gap:8px;align-items:baseline;padding:8px 12px;cursor:pointer;min-width:0}summary::-webkit-details-marker{display:none}
  summary:focus-visible{outline:2px solid #2783de;outline-offset:-2px}.ico{flex:none}.title{font-weight:600;flex:none}.arg{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#787774;min-width:0}
  .status{margin-left:auto;white-space:nowrap;flex:none;color:#6a6a68}.body{padding:0 12px 12px}.cap{margin:8px 0 4px;color:#787774;font-size:11px;font-weight:600}
  pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:260px;overflow:auto;margin:0;padding:9px;background:#efefed;border-radius:6px;font:12px/1.5 ui-monospace,monospace}
  @media(prefers-color-scheme:dark){:host{color:#eee}.wrap{background:#252525;border-color:#444}.heading{border-color:#3a3a3a}.card{border-color:#383838}.label,.arg,.status,.cap{color:#aaa}pre{background:#191919}}
  :host-context(.notion-dark-theme){color:#eee}:host-context(.notion-dark-theme) .wrap{background:#252525;border-color:#444}:host-context(.notion-dark-theme) .heading,:host-context(.notion-dark-theme) .card{border-color:#3a3a3a}:host-context(.notion-dark-theme) .label,:host-context(.notion-dark-theme) .arg,:host-context(.notion-dark-theme) .status,:host-context(.notion-dark-theme) .cap{color:#aaa}:host-context(.notion-dark-theme) pre{background:#191919}`;
  function card(c) {
    const d = node('details', null, 'card');
    const s = node('summary');
    s.append(node('span', c.icon || '•', 'ico'), node('span', c.title || 'Действие', 'title'));
    if (c.arg) s.append(node('span', c.arg, 'arg'));
    const status = c.ok === true ? '✓ готово' : c.ok === false ? '✕ ошибка' : '◌ выполняется';
    s.append(node('span', status + (c.ms != null ? ' · ' + (c.ms < 1000 ? c.ms + ' мс' : (c.ms / 1000).toFixed(1) + ' с') : ''), 'status'));
    d.append(s);
    const body = node('div', null, 'body');
    if (c.detail) body.append(node('div','Параметры','cap'),node('pre',c.detail));
    if (c.result) body.append(node('div', c.ok === false ? 'Ошибка' : 'Результат','cap'),node('pre',c.result));
    if (!c.detail && !c.result) body.append(node('div', c.ok == null ? 'Выполняется…' : 'Подробностей нет.', 'cap'));
    d.append(body); return d;
  }
  function draw() {
    const state = current();
    const scroll = scroller();
    const stick = scroll && scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 80;
    let changed = false;
    const grouped = new Map();
    for (const c of state.values()) {
      if (!c.anchor) c.anchor = latestAnchor();
      if (!c.anchor) continue;
      if (!grouped.has(c.anchor)) grouped.set(c.anchor, []);
      grouped.get(c.anchor).push(c);
    }
    let missing = false;
    for (const [anchor, calls] of grouped) {
      const row = findAnchor(anchor);
      if (!row || !row.parentElement) { missing = true; continue; }
      const box = row.parentElement;
      let host = Array.from(box.children).find(e => e.hasAttribute('data-ncodex-inline'));
      if (!host) {
        host = node('div'); host.setAttribute('data-ncodex-inline', '');
        box.append(host); changed = true;
        const shadow = host.attachShadow({mode:'closed'});
        host._ncodex = {shadow, stamp: ''};
      }
      // A page-created node is never trusted as our host.
      if (!host._ncodex) { missing = true; continue; }
      const stamp = JSON.stringify(calls);
      if (host._ncodex.stamp === stamp) continue;
      const open = new Set(Array.from(host._ncodex.shadow.querySelectorAll('details[open]')).map(x => x.dataset.id));
      const style = node('style', css), wrap = node('div', null, 'wrap'), head = node('div', null, 'heading');
      head.append(node('span','Действия ncodex'),node('span','привязка к чату приблизительная','label')); wrap.append(head);
      for (const c of calls) { const d = card(c); d.dataset.id = c.id; if (open.has(c.id)) d.open = true; wrap.append(d); }
      host._ncodex.shadow.replaceChildren(style, wrap); host._ncodex.stamp = stamp; changed = true;
    }
    if (changed && stick && scroll) scroll.scrollTop = scroll.scrollHeight;
    if (state.size && !grouped.size) {
      if (++retry === 12) console.log('ncodex-inline-unavailable');
    } else retry = 0;
  }
  function receive(event) {
    if (!event || typeof event.id !== 'string' || event.id.length > 100) return;
    const now = location.href;
    const owner = owners.get(event.id) || now;
    if (!owners.has(event.id)) owners.set(event.id, owner);
    while (owners.size > 800) owners.delete(owners.keys().next().value);
    if (!chats.has(owner)) chats.set(owner, new Map());
    const state = chats.get(owner), previous = state.get(event.id);
    const c = {id:event.id, anchor:previous ? previous.anchor : (owner === now ? latestAnchor() : null),
      icon:safe(event.icon, 12), title:safe(event.title, 120), arg:safe(event.arg, 400),
      detail:safe(event.detail, 4000), result:safe(event.result, 6000),
      ok:event.ok === true ? true : event.ok === false ? false : null,
      ms:Number.isFinite(event.ms) && event.ms >= 0 ? Math.min(event.ms, 86400000) : null};
    state.set(c.id,c); while (state.size > 200) state.delete(state.keys().next().value);
    if (owner === now) draw();
  }
  function clear() {
    chats.clear(); owners.clear(); retry = 0;
    for (const e of document.querySelectorAll('[data-ncodex-inline]')) if (e._ncodex) e.remove();
  }
  window.__ncodexInline = {receive, clear};
  setInterval(draw, 1000);
})();
