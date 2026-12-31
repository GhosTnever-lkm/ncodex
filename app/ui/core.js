'use strict';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const PROPS = new Set(['value', 'checked', 'disabled', 'selected', 'readOnly']);
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  if (props) for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k === 'style') el.style.cssText = v;
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    else if (PROPS.has(k)) el[k] = v;
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

const ICONS = {send: 'M12 19V5M5.5 11.5L12 5l6.5 6.5', x: 'M6 6l12 12M18 6L6 18', check: 'M5 12.5l4.5 4.5L19 7',
  undo: 'M9 14L4 9l5-5M4 9h10.5a5.5 5.5 0 0 1 0 11H11'};
function icon(name, size) {
  const NS = 'http://www.w3.org/2000/svg', s = document.createElementNS(NS, 'svg'), p = document.createElementNS(NS, 'path');
  const at = {viewBox: '0 0 24 24', width: size || 16, height: size || 16, fill: 'none', stroke: 'currentColor',
    'stroke-width': 2.2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true', class: 'ic'};
  for (const [k, v] of Object.entries(at)) s.setAttribute(k, String(v));
  p.setAttribute('d', ICONS[name] || ''); s.append(p);
  return s;
}

const S = {st: null, boot: '', seq: 0, calls: new Map(), msgs: new Map(), sess: new Map(), logs: [], jobs: new Map(),
  open: new Set(), openGroups: new Set(), filter: null, feedQuery: '', feedCat: 'all',
  tab: 'swarm', drawerTab: null, drawerDock: 'bottom',
  es: null, retry: null, stick: true, lastFeedT: 0, form: null, base: null,
  secrets: {}, errors: {}, showSecret: false, net: null, doctor: null, settingsStale: false, unseen: 0, chatUnseen: 0};

// ── сервер ──
async function api(path, body) {
  const opt = {credentials: 'same-origin', cache: 'no-store'};
  if (body !== undefined) Object.assign(opt, {method: 'POST', body: JSON.stringify(body),
    headers: {'Content-Type': 'application/json', 'X-Ncodex-UI': '1'}});
  const r = await fetch(path, opt);
  let d = {};
  try { d = await r.json(); } catch (e) { /* пусто */ }
  if (!r.ok) { const err = new Error(d.error || ('HTTP ' + r.status)); err.status = r.status; err.data = d; throw err; }
  return d;
}

// ── мелочи ──
const pad2 = n => String(n).padStart(2, '0');
const hm = ts => { const d = new Date(ts * 1000); return pad2(d.getHours()) + ':' + pad2(d.getMinutes()); };
const hms = ts => { const d = new Date(ts * 1000); return hm(ts) + ':' + pad2(d.getSeconds()); };
const isoTs = iso => { const t = Date.parse(iso || ''); return isNaN(t) ? 0 : t / 1000; };
const now = () => Date.now() / 1000;
const clone = o => JSON.parse(JSON.stringify(o));
function plural(n, one, few, many) {
  const a = n % 10, b = n % 100;
  return a === 1 && b !== 11 ? one : (a >= 2 && a <= 4 && (b < 10 || b >= 20) ? few : many);
}
function when(ts) {
  const s = now() - ts;
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  const loc = window.I18N ? window.I18N.localeTag : 'en-US';
  if (s < 45) return _t('common.just_now');
  if (s < 3600) return _t('common.min_ago', {n: Math.max(1, Math.round(s / 60))});
  const d = new Date(ts * 1000);
  if (d.toDateString() === new Date().toDateString()) return _t('common.at_time', {t: hm(ts)});
  return d.toLocaleDateString(loc, {day: 'numeric', month: 'short'}) + ', ' + hm(ts);
}
function dayTime(ts) {
  const d = new Date(ts * 1000);
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  const loc = window.I18N ? window.I18N.localeTag : 'en-US';
  if (d.toDateString() === new Date().toDateString()) return _t('common.today_at', {t: hm(ts)});
  return d.toLocaleDateString(loc, {day: 'numeric', month: 'long'}) + ', ' + hm(ts);
}
function dur(ms) {
  if (ms == null) return '';
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  if (ms < 1000) return ms + ' ' + _t('common.ms');
  const s = ms / 1000;
  if (s < 60) return (s < 10 ? s.toFixed(1) : Math.round(s)).toString() + ' ' + _t('common.sec');
  return Math.floor(s / 60) + ' ' + _t('common.min') + ' ' + Math.round(s % 60) + ' ' + _t('common.sec');
}
const tryJson = s => { try { return JSON.parse(s); } catch (e) { return null; } };
function toast(text, bad, ms) {
  const t = h('div', {class: 'toast' + (bad ? ' bad' : ''), text});
  $('#toasts').append(t);
  setTimeout(() => t.remove(), ms || (bad ? 6000 : 3500));
}
function modal(title, body, buttons) {
  $('#m-title').textContent = title;
  $('#m-body').replaceChildren(...[].concat(body).filter(Boolean));
  $('#m-foot').replaceChildren(...(buttons || []));
  $('#m-foot').classList.toggle('hidden', !(buttons && buttons.length));
  $('#modal').classList.remove('hidden');
}
function closeModal() {
  $('#modal').classList.add('hidden');
  if (S.onModalClose) { const f = S.onModalClose; S.onModalClose = null; f(); }
}
function confirmBox(title, text, okText, danger) {
  return new Promise(res => {
    let done = false;
    const fin = v => { if (!done) { done = true; res(v); } };
    S.onModalClose = () => fin(false);
    modal(title, [h('div', {text})], [
      h('button', {class: 'btn sm', text: 'Отмена', onclick: () => closeModal()}),
      h('button', {class: 'btn sm ' + (danger ? 'danger' : 'primary'), text: okText || 'OK',
        onclick: () => { fin(true); S.onModalClose = null; closeModal(); }})]);
  });
}

// ── мост с окном ncodex (Qt) ──
const guiWait = new Map();
let guiSeq = 0;
window.ncodexGuiReply = (id, res) => { const f = guiWait.get(id); if (f) { guiWait.delete(id); f(res); } };
function guiCall(cmd, data, timeout) {
  return new Promise(res => {
    const id = ++guiSeq;
    guiWait.set(id, res);
    console.log('ncodex-gui:' + JSON.stringify(Object.assign({}, data || {}, {cmd, id})));
    setTimeout(() => { if (guiWait.has(id)) { guiWait.delete(id); res(null); } }, timeout || 600000);
  });
}
async function copyText(text, done) {
  if (!text) return;
  let ok = false;
  if (window.NCODEX_GUI) ok = !!(await guiCall('copy', {text}, 1500));
  if (!ok && navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); ok = true; } catch (e) { /* дальше */ }
  }
  if (!ok) { try { ok = !!(await api('/api/copy', {text})).ok; } catch (e) { /* дальше */ } }
  if (ok) toast(done || 'Скопировано');
  else modal('Скопируй вручную', [h('pre', {text})]);
}
const copyLink = () => S.st && S.st.secret_url &&
  copyText(S.st.secret_url, window.I18N ? window.I18N.t('nav.mcp_copied') : 'MCP link copied');
async function pickFolder() {
  const start = (S.form && S.form.roots && S.form.roots[0]) || '~';
  if (window.NCODEX_GUI) { const r = await guiCall('pick-folder', {start}); return r && r.path; }
  try { return (await api('/api/pick-folder', {start})).path; } catch (e) { toast(e.message, true); return null; }
}

// ── инструменты по-человечески ──
const TOOL = {
  workspace_info: ['screen', 'Знакомится с компьютером'],
  ncodex_help: ['info', 'Справка Ncodex', a => a.topic || 'all'],
  list_dir: ['folder', 'Смотрит папку', a => a.path || 'корневая папка'],
  read_file: ['file', 'Читает файл', a => (a.path || '') + (a.offset > 1 ? ' · с ' + a.offset + ' строки' : '')],
  find_files: ['search', 'Ищет файлы', a => (a.pattern || '') + (a.path ? ' · ' + a.path : '')],
  search_text: ['search', 'Ищет в тексте', a => '«' + (a.pattern || '') + '»' + (a.path ? ' · ' + a.path : '')],
  write_file: ['file-plus', 'Пишет файл', a => a.path],
  edit_file: ['file-edit', 'Правит файл', a => a.path],
  apply_patch: ['layers', 'Применяет патч', (a, c) => c.summary],
  smart_context: ['map', 'Ищет контекст в проекте', a => a.query],
  file_outline: ['map', 'Карта кода', a => a.path],
  move_path: ['move', 'Перемещает', a => (a.source || '') + ' → ' + (a.destination || '')],
  delete_path: ['trash', 'Удаляет', a => a.path],
  make_dir: ['folder-plus', 'Создаёт папку', a => a.path],
  list_changes: ['changes', 'Смотрит историю изменений'],
  undo_change: ['undo', 'Откатывает изменение', a => a.change_id || 'последнее'],
  run_command: ['terminal', 'Выполняет команду', a => (a.background ? '[в фоне] ' : '') + (a.command || ''), true],
  job_output: ['log', 'Смотрит вывод задачи', a => a.job_id || 'список задач'],
  job_kill: ['stop', 'Останавливает задачу', a => a.job_id],
  message_user: ['message', 'Пишет тебе', a => a.text],
  check_user_messages: ['mail', 'Проверяет твои сообщения', a => a.wait_sec ? 'ждёт до ' + a.wait_sec + ' с' : ''],
  screen_look: ['eye', 'Смотрит на экран агента', a => a.find ? 'ищет «' + a.find + '»' : (a.region ? 'часть экрана' : '')],
  screen_act: ['mouse', 'Действует на экране агента', a => actionsText(a)],
  screen_open: ['window', 'Открывает на экране агента', a => a.url || a.command || ''],
  batch_run: ['bolt', 'Параллельный запуск', a => Array.isArray(a.calls) ? a.calls.length + ' задач(и) сразу' : ''],
  mcp_hub: ['plug', 'MCP Hub плагин', a => [a.server, a.tool || a.action].filter(Boolean).join(' · ')],
  sculta: ['cube', 'Sculta 3D', a => [a.action || 'status', a.name || a.profile || a.view || a.part].filter(Boolean).join(' · ')],
  get_ai_email_account: ['mail', 'Почта для ИИ'],
  system_manager: ['cpu', 'System Manager', a => a.action || 'overview'],
  software_manager: ['box', 'Software Manager', a => [a.action, a.query || a.package_id].filter(Boolean).join(' · ')],
  network_manager: ['globe', 'Network Manager', a => a.action || 'diagnose'],
  developer_manager: ['wrench', 'Developer Manager', a => [a.action, a.path].filter(Boolean).join(' · ')],
  workspace_manager: ['layers', 'Workspace Manager', a => a.action || 'list'],
  task_automation: ['settings', 'Task Automation', a => a.action || 'list'],
  swarm_read: ['swarm', 'Рой (чтение)', a => [a.action || 'status', a.since_ver ? 'v' + a.since_ver : ''].filter(Boolean).join(' · ')],
  swarm: ['swarm', 'Рой агентов', a => [a.action || 'status', a.op, a.task_id || a.target || a.title || a.role].filter(Boolean).join(' · ')],
};
const FILE_TOOLS = new Set(['read_file', 'write_file', 'edit_file', 'file_outline', 'smart_context', 'delete_path', 'list_dir', 'make_dir']);
const READ_GROUP_TOOLS = new Set(['read_file', 'search_text', 'find_files', 'list_dir', 'file_outline', 'smart_context', 'swarm_read']);
const CAT_FILES_TOOLS = new Set(['list_dir', 'read_file', 'find_files', 'search_text', 'file_outline', 'smart_context', 'write_file', 'edit_file', 'apply_patch', 'move_path', 'delete_path', 'make_dir', 'list_changes', 'undo_change', 'undo_all']);
const CAT_CMD_TOOLS = new Set(['run_command', 'batch_run', 'job_output', 'job_kill', 'command_history']);
const CAT_SWARM_TOOLS = new Set(['swarm', 'swarm_read']);
function actList(a) {
  let acts = a.actions;
  if (typeof acts === 'string') acts = tryJson(acts);
  if (acts && !Array.isArray(acts)) acts = [acts];
  if (!Array.isArray(acts)) acts = a.action ? [a] : [];
  return acts.filter(x => x && typeof x === 'object');
}
function actText(x) {
  const k = String(x.action || x.type || '');
  const at = x.x != null && x.y != null ? ' ' + x.x + ',' + x.y : '';
  const q = v => '«' + String(v || '').slice(0, 40) + (String(v || '').length > 40 ? '…' : '') + '»';
  switch (k) {
    case 'click': case 'left_click': return 'клик' + at;
    case 'double_click': return 'двойной клик' + at;
    case 'triple_click': return 'тройной клик' + at;
    case 'right_click': return 'правый клик' + at;
    case 'middle_click': return 'клик колёсиком' + at;
    case 'move': case 'mouse_move': case 'hover': return 'мышь' + at;
    case 'drag': return 'перетаскивает' + at + ' → ' + x.to_x + ',' + x.to_y;
    case 'scroll': return 'прокрутка ' + ({up: '↑', down: '↓', left: '←', right: '→'}[x.direction] || '↓');
    case 'type': case 'type_text': return 'печатает ' + q(x.text);
    case 'key': case 'keys': case 'press': case 'hotkey': return 'клавиши ' + (Array.isArray(x.keys) ? x.keys.join(' ') : (x.keys || x.key || x.text || ''));
    case 'click_text': return 'клик по ' + q(x.text);
    case 'wait': return 'ждёт ' + (x.seconds || 1) + ' с';
    case 'wait_text': return 'ждёт ' + q(x.text);
    case 'focus_window': return 'окно ' + (x.window || '') + ' — вперёд';
    case 'close_window': return 'закрывает окно ' + (x.window || '');
    case 'maximize_window': return 'разворачивает окно ' + (x.window || '');
    case 'read_clipboard': return 'читает буфер обмена';
    default: return k;
  }
}
function actionsText(a) {
  const acts = actList(a);
  const parts = acts.slice(0, 4).map(actText);
  return parts.join(' · ') + (acts.length > 4 ? ' · ещё ' + (acts.length - 4) : '');
}
const KIND_ICON = {question: '', warning: '', success: ''};
function toolInfo(c) {
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  let t = TOOL[c.tool] || ['wrench', (S.st && S.st.tool_titles && S.st.tool_titles[c.tool]) || c.tool];
  const label = _t('tool.' + c.tool, null, t[1]);
  t = [t[0], label, t[2], t[3]];
  if (c.tool === 'write_file' && c.is_new_file === false) t = ['file-edit', _t('tool.edit_file', null, 'Edit file'), t[2]];
  let arg = '';
  try { arg = t[2] ? (t[2](c.args || {}, c) || '') : ''; } catch (e) { arg = ''; }
  return {icon: t[0], title: t[1], arg: String(arg).replace(/\s+/g, ' ').slice(0, 400), mono: !!t[3]};
}
const toolTitle = name => {
  const fb = (TOOL[name] || [0, name])[1];
  return window.I18N ? window.I18N.t('tool.' + name, null, fb) : fb;
};

// ── подключённые чаты ──
function mcpLabelText(key, vars, fallback) {
  if (window.I18N) return window.I18N.t(key, vars, fallback);
  return fallback.replace(/\{(\w+)\}/g, (m,k) => (vars && vars[k] != null) ? String(vars[k]) : m);
}
const sessList = () => [...S.sess.values()].sort((a, b) => a.created - b.created);
function sessLabel(id) {
  if (!id || id === 'history') return (window.I18N && window.I18N.lang === 'ru') ? 'раньше' : 'earlier';
  const i = sessList().findIndex(s => s.id === id);
  return i >= 0 ? mcpLabelText('act.mcp_group_name', {n:i+1}, 'MCP group {n}')
                : mcpLabelText('act.mcp_group_unknown', null, 'MCP group');
}
const sessActive = s => !s.closed && (!!s.busy || (s.calls > 0 && now() - s.last < 150));
// сессии без единого действия (клиент только проверил список инструментов) не показываем
const visibleSess = () => sessList().filter(s => now() - s.last < 2 * 86400 && (s.calls > 0 || !!s.busy));
const gapMin = () => Math.round(((S.st && S.st.chat_gap) || 900) / 60);
function sessTitle(s) {
  return [sessLabel(s.id), (s.client || 'MCP') + (s.client_version ? ' ' + s.client_version : ''),
    s.protocol ? mcpLabelText('act.mcp_protocol_version', {version:s.protocol}, 'MCP protocol version: {version}') : null,
    mcpLabelText('act.mcp_group_created', {time:when(s.created)}, 'Group created: {time}'),
    mcpLabelText('act.mcp_group_last', {time:when(s.last)}, 'Last activity: {time}'),
    s.calls + ' ' + plural(s.calls, 'действие', 'действия', 'действий'),
    s.errors ? s.errors + ' ' + plural(s.errors, 'ошибка', 'ошибки', 'ошибок') : null,
    s.busy ? 'сейчас: ' + toolTitle(s.busy).toLowerCase() : null,
    Number.isInteger(s.active_calls) ? mcpLabelText('act.active_calls', {n:s.active_calls}, 'Active operations: {n}') : null,
    s.connections > 0 ? mcpLabelText('act.mcp_connections_observed', {n:s.connections}, 'Observed MCP connections: {n}') : null,
    s.ip ? 'IP ' + s.ip : null].filter(Boolean).join(' · ');
}
function renderSessions() {
  const list = visibleSess().reverse();
  const box = $('#chips');
  const active = list.filter(sessActive).length;
  const cap = $('#sess-caption');
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  const isRu = !window.I18N || window.I18N.lang === 'ru';
  cap.textContent = !list.length
    ? mcpLabelText('act.mcp_groups_empty', null, 'No MCP activity groups yet')
    : mcpLabelText('act.mcp_groups_active', {n:active}, 'Active MCP groups: {n}');
  const stats = S.st && S.st.activity_stats;
  if (stats && Number.isInteger(stats.active_external_calls)) {
    cap.textContent += ' · ' + mcpLabelText('act.active_calls', {n:stats.active_external_calls}, 'Active operations: {n}');
  }
  cap.title = mcpLabelText('act.mcp_groups_help', {gap:gapMin()}, 'Calls from the same client within {gap} min can share one group. This is not the number of agents or chats. Active = busy or recent activity within 150 s.');
  const kids = [];
  if (list.length > 1) kids.push(h('button', {type:'button', class: 'chip' + (S.filter ? '' : ' sel'), 'aria-pressed':String(!S.filter), onclick: () => setFilter(null)}, _t('common.all')));
  // Keep the compact chip rail but let the user select any MCP group, including older ones.
  const groupList = list.length <= 12 ? list : list.filter((entry,index) => index < 12 || entry.id === S.filter);
  for (const s of groupList) {
    const dot = s.busy ? 'busy' : sessActive(s) ? 'on' : '';
    const sub = (s.client || 'MCP') + ' · ' + (s.busy ? toolTitle(s.busy).toLowerCase() : when(s.last)) +
      ' · ' + s.calls + (isRu ? ' ' + plural(s.calls, 'действие', 'действия', 'действий') : ' calls');
    kids.push(h('button', {type:'button', class: 'chip' + (S.filter === s.id ? ' sel' : ''), 'aria-pressed':String(S.filter === s.id), title: sessTitle(s),
      onclick: () => setFilter(S.filter === s.id ? null : s.id)},
      h('span', {class: 'dot ' + dot}), h('b', {text: sessLabel(s.id)}), h('span', {class: 'sub', text: sub})));
  }
  // Stable native selector lives outside the chip rail, so SSE updates don't close it.
  let groupSelect = document.getElementById('activity-group-select');
  if (!groupSelect && list.length > 12) {
    groupSelect = h('select', {id:'activity-group-select', 'aria-label':_t('act.groups_select'), title:_t('act.groups_select'), onchange:ev=>setFilter(ev.target.value || null)});
    box.insertAdjacentElement('afterend',groupSelect);
  }
  if (groupSelect) {
    groupSelect.classList.toggle('hidden', list.length <= 12);
    const all = _t('common.all');
    const names = [['',all], ...list.map(s=>[String(s.id),sessLabel(s.id)])];
    const sig = JSON.stringify(names);
    if (groupSelect.dataset.signature !== sig) {
      groupSelect.replaceChildren(...names.map(([id,label])=>h('option',{value:id,text:label})));
      groupSelect.dataset.signature = sig;
    }
    groupSelect.value = S.filter || '';
  }
  box.replaceChildren(...kids);
  box.classList.toggle('hidden', !kids.length);
  const det = $('#sess-detail');
  const cur = S.filter && S.sess.get(S.filter);
  det.classList.toggle('hidden', !cur);
  if (cur) det.textContent = sessTitle(cur);
  renderTargets();
  renderHint();
}
let sessTimer = null;
const renderSessionsSoon = () => { if (!sessTimer) sessTimer = setTimeout(() => { sessTimer = null; renderSessions(); }, 120); };
function setFilter(id) {
  S.filter = id;
  const sel = $('#msg-target');
  if (sel) sel.value = id || '';
  renderSessions();
  renderFeed();
}

// ── лента ──
function passes(it) {
  if (S.filter) {
    if (it.c && it.c.sid !== S.filter) return false;
    if (it.m) {
      const owner = it.m.sid || it.m.target;
      if (owner && owner !== S.filter) return false;
    }
  }
  const cat = S.feedCat || 'all';
  if (cat !== 'all') {
    if (it.m) return false;
    const c = it.c;
    if (cat === 'err' && c.ok !== false) return false;
    if (cat === 'files' && !CAT_FILES_TOOLS.has(c.tool)) return false;
    if (cat === 'cmd' && !CAT_CMD_TOOLS.has(c.tool)) return false;
    if (cat === 'swarm' && !CAT_SWARM_TOOLS.has(c.tool)) return false;
  }
  const q = (S.feedQuery || '').trim().toLowerCase();
  if (q) {
    if (it.m) return String(it.m.text || '').toLowerCase().includes(q);
    const ti = toolInfo(it.c);
    const hay = `${it.c.tool} ${ti.title} ${ti.arg} ${it.c.summary || ''}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}
function feedItems() {
  const items = [];
  for (const c of S.calls.values()) {
    if (c.tool === 'message_user' && !c.history) continue;
    items.push({k: 'c' + c.id, t: c.start, c});
  }
  for (const m of S.msgs.values()) items.push({k: 'm' + m.id, t: m.time, m});
  return items.filter(passes).sort((a, b) => a.t - b.t);
}
const FEED_LIMIT = 300;
const MAP_MAX_ITEMS = 1500;
function _trimMap(map, max, keep = () => false) {
  if (map.size <= max) return;
  let drop = map.size - max;
  for (const [k, v] of map) {
    if (keep(v)) continue;
    map.delete(k);
    if (--drop <= 0) break;
  }
}
function isGroupableRead(it) {
  return !!(it && it.c && READ_GROUP_TOOLS.has(it.c.tool) && it.c.ok !== false && !it.c.shot && !S.open.has(it.c.id));
}
function renderReadGroup(batch, multi) {
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  const gid = 'grp:' + batch[0].c.id + ':' + batch.length;
  const expanded = S.openGroups.has(gid);
  const totalMs = batch.reduce((acc, it) => acc + (Number(it.c.ms) || 0), 0);
  const swarmOnly = batch.every(it => it.c.tool === 'swarm_read');
  const label = swarmOnly
    ? _t('act.group_swarm', {n: batch.length}, `Swarm polls (${batch.length})`)
    : _t('act.group_read', {n: batch.length}, `Read / search (${batch.length} calls)`);
  const wrap = h('div', {class: 'call-group'},
    h('div', {class: 'call-group-hd', onclick: () => {
      if (S.openGroups.has(gid)) S.openGroups.delete(gid); else S.openGroups.add(gid);
      renderFeed();
    }},
      window.IC ? window.IC(expanded ? 'chevron-down' : 'chevron-right', 13) : h('span', {text: expanded ? '▾' : '▸'}),
      window.IC ? window.IC(swarmOnly ? 'swarm' : 'search', 13) : null,
      h('span', {style: 'font-weight:540', text: label}),
      h('span', {class: 'spacer'}),
      h('span', {class: 'small faint num', text: dur(totalMs) || hm(batch[batch.length - 1].t)})),
    expanded ? h('div', {class: 'call-group-body'}, ...batch.map(it => renderCall(it.c, multi))) : null);
  return wrap;
}
function renderFeed() {
  if (S.tab !== 'chat' || document.hidden) { S.feedDirty = true; return; }
  S.feedDirty = false;
  const feed = $('#feed');
  const allItems = feedItems();
  const cap = S.feedCap || FEED_LIMIT;
  const hiddenCount = Math.max(0, allItems.length - cap);
  const items = hiddenCount ? allItems.slice(-cap) : allItems;
  const multi = visibleSess().length > 1;
  const out = [];
  if (hiddenCount > 0) {
    out.push(h('div', {class: 'sep'},
      h('button', {class: 'btn xs ghost', text: `Показать ещё (${hiddenCount} скрыто)`, onclick: () => { S.feedCap = cap + FEED_LIMIT; renderFeed(); }})));
  }
  if (!allItems.length && (S.feedQuery || S.feedCat !== 'all')) {
    out.push(h('div', {class: 'empty'}, h('h3', {text: 'Ничего не найдено'}),
      h('div', {class: 'muted', text: 'Попробуй сбросить фильтр или изменить поисковый запрос.'})));
  } else if (!allItems.some(it => !(it.c && it.c.history)) && !S.feedQuery && S.feedCat === 'all') {
    out.push(emptyState());
  }
  let lastT = 0, hist = false, histDone = false;
  let i = 0;
  const canGroup = !S.feedQuery && S.feedCat !== 'err';
  while (i < items.length) {
    const it = items[i];
    const isHist = !!(it.c && it.c.history);
    if (isHist) hist = true;
    if (!isHist && hist && !histDone) { out.push(h('div', {class: 'sep', text: 'ncodex перезапущен'})); histDone = true; lastT = it.t; }
    if (it.t - lastT > 600) out.push(h('div', {class: 'sep', text: dayTime(it.t)}));
    lastT = it.t;
    if (canGroup && isGroupableRead(it)) {
      let j = i + 1;
      while (j < items.length && isGroupableRead(items[j]) && (items[j].t - items[j - 1].t) <= 120 && (!!items[j].c.history === isHist)) j++;
      if (j - i >= 3) {
        out.push(renderReadGroup(items.slice(i, j), multi));
        lastT = items[j - 1].t;
        i = j;
        continue;
      }
    }
    out.push(it.c ? renderCall(it.c, multi) : renderMsg(it.m));
    i++;
  }
  S.lastFeedT = lastT;
  feed.replaceChildren(...out);
  if (S.stick) scrollFeed();
}
function upsert(it, isNew = true) {
  _trimMap(S.calls, MAP_MAX_ITEMS, c => c.ok == null && !c.history);
  if (S.msgs.size > MAP_MAX_ITEMS) {
    // Preserve live pending broadcasts and tombstones in the server's recent 400-message window.
    const recentIds = new Set([...S.msgs.keys()].slice(-400));
    _trimMap(S.msgs, MAP_MAX_ITEMS, m => m.from === 'user' &&
      (m.status === 'queued' || (recentIds.has(m.id) &&
      (m.status === 'revoked' || (m.status === 'delivered' && !m.target)))));
  }
  for (const id of S.open) if (!S.calls.has(id)) S.open.delete(id);
  if (S.openGroups.size > MAP_MAX_ITEMS) S.openGroups.clear();
  if (S.tab !== 'chat' || document.hidden) {
    S.feedDirty = true;
    if (isNew && S.tab !== 'chat' && passes(it)) {
      S.chatUnseen++;
      const bc = $('#b-chat');
      if (bc) { bc.textContent = S.chatUnseen > 99 ? '99+' : String(S.chatUnseen); bc.classList.add('hot'); }
    }
    return;
  }
  if (S.feedDirty) { S.feedDirty = false; renderFeed(); return; }
  const feed = $('#feed');
  const old = feed.querySelector('[data-key="' + it.k + '"]');
  if (old) { old.replaceWith(renderItem(it)); if (S.stick) scrollFeed(); return; }
  if (!passes(it)) return;
  if ($('.empty', feed) || it.t < S.lastFeedT - 2) return renderFeed();
  if (it.t - S.lastFeedT > 600) feed.append(h('div', {class: 'sep', text: dayTime(it.t)}));
  feed.append(renderItem(it));
  const cap = S.feedCap || FEED_LIMIT;
  while (feed.childElementCount > cap + 40) feed.firstElementChild.remove();
  S.lastFeedT = Math.max(S.lastFeedT, it.t);
  if (S.stick) scrollFeed(); else $('#newpill').classList.remove('hidden');
  if (S.tab !== 'chat') {
    S.chatUnseen++;
    const bc = $('#b-chat');
    if (bc) { bc.textContent = S.chatUnseen > 99 ? '99+' : String(S.chatUnseen); bc.classList.add('hot'); }
  }
}
function scrollFeed() { const f = $('#feed'); f.scrollTop = f.scrollHeight; $('#newpill').classList.add('hidden'); }
const renderItem = it => it.c ? renderCall(it.c) : renderMsg(it.m);

function splitFileDisplay(raw) {
  const s = String(raw || '').trim();
  const suffixIdx = s.indexOf(' · ');
  const pathPart = suffixIdx >= 0 ? s.slice(0, suffixIdx) : s;
  const suffix = suffixIdx >= 0 ? s.slice(suffixIdx) : '';
  const rel = shortPath(pathPart.replace(/\\/g, '/'));
  const norm = rel.replace(/\\/g, '/');
  const slash = norm.lastIndexOf('/');
  if (slash < 0) return {fn: norm, dir: '', suffix, full: pathPart};
  const fn = norm.slice(slash + 1);
  let dir = norm.slice(0, slash);
  if (dir.length > 44) dir = '…/' + dir.split('/').slice(-2).join('/');
  return {fn, dir, suffix, full: pathPart};
}

function renderCall(c, multiCached) {
  const ti = toolInfo(c);
  const st = c.ok === true ? 'ok' : c.ok === false ? 'err' : (c.history ? 'ok' : 'run');
  const open = S.open.has(c.id);
  const multi = multiCached != null ? multiCached : visibleSess().length > 1;
  let argNodes = null;
  let argTitle = hms(c.start);
  if (ti.arg) {
    if (FILE_TOOLS.has(c.tool) && (c.args && c.args.path)) {
      const sp = splitFileDisplay(ti.arg);
      argTitle = `${hms(c.start)} · ${sp.full}`;
      argNodes = [
        h('span', {class: 'fn', text: sp.fn}),
        sp.dir ? h('span', {class: 'dir', text: sp.dir}) : null,
        sp.suffix ? h('span', {class: 'a', text: sp.suffix}) : null,
      ];
    } else {
      argTitle = `${hms(c.start)} · ${ti.arg}`;
      argNodes = [h('span', {class: 'a' + (ti.mono ? ' mono' : ''), text: ti.arg})];
    }
  }
  const el = h('div', {class: 'item call ' + st + (c.history ? ' hist' : '') + (open ? ' open' : ''), dataset: {key: 'c' + c.id}},
    h('div', {class: 'row', title: argTitle, onclick: () => {
      if (S.open.has(c.id)) S.open.delete(c.id); else S.open.add(c.id);
      el.replaceWith(renderCall(S.calls.get(c.id) || c));
    }},
      h('span', {class: 'ico'}, window.IC ? window.IC(ti.icon, 14) : ''),
      h('span', {class: 'what'}, h('span', {class: 't', text: ti.title}), argNodes),
      h('span', {class: 'meta'},
        multi && !c.history ? h('span', {class: 'stag', text: sessLabel(c.sid)}) : null,
        c.msgs && c.msgs.length ? h('span', {title: 'с этим результатом агенту ушло твоё сообщение'}, window.IC ? window.IC('mail', 12) : '') : null,
        st === 'run' ? h('span', {class: 'spin'}) : h('span', {text: dur(c.ms)}),
        st === 'ok' && !c.history ? h('span', {class: 'st'}, window.IC ? window.IC('check', 13) : icon('check', 13)) : st === 'err' ? h('span', {class: 'st', title: 'ошибка'}, window.IC ? window.IC('x', 13) : icon('x', 13)) : null)),
    c.shot && !open && !c.history ? shotImg(c.shot, 'shot') : null,
    open ? renderDetails(c) : null);
  return el;
}
const shotUrl = id => '/api/screen/shot?id=' + id + '&b=' + encodeURIComponent(S.boot);
function shotImg(id, cls) {
  return h('img', {class: cls, src: shotUrl(id), alt: 'снимок экрана агента', loading: 'lazy', title: 'снимок экрана агента — нажми, чтобы увеличить',
    onerror: e => e.target.remove(), onclick: e => { e.stopPropagation(); showShot(id); }});
}
function showShot(id) {
  modal('Экран агента — снимок', [h('img', {class: 'shot-full', src: shotUrl(id), alt: ''})],
    [h('button', {class: 'btn sm', text: 'Живой экран', onclick: () => { closeModal(); showTab('screen'); }}),
     h('button', {class: 'btn sm', text: 'Закрыть', onclick: closeModal})]);
}
function linesPre(text, cls) {
  const pre = h('pre', {class: 'diff ' + (cls || '')});
  for (const line of String(text).split('\n')) {
    let k = '';
    if (/^\+(?!\+\+ )/.test(line)) k = 'add';
    else if (/^-(?!-- )/.test(line)) k = 'del';
    else if (/^(@@|\*\*\* )/.test(line)) k = 'hunk';
    pre.append(h('span', {class: k, style: 'display:block;min-height:1.45em', text: line}));
  }
  return pre;
}
const asDiff = (o, n) => [...String(o).split('\n').map(l => '-' + l), ...String(n).split('\n').map(l => '+' + l)].join('\n');
function renderDetails(c) {
  const a = c.args || {};
  const out = [];
  const lbl = t => h('div', {class: 'lbl', text: t});
  if (c.tool === 'run_command') {
    out.push(lbl('команда'), h('pre', {text: a.command || ''}));
    if (a.cwd) out.push(h('div', {class: 'small muted', text: 'папка: ' + a.cwd}));
  } else if (c.tool === 'screen_act') {
    const acts = actList(a);
    out.push(lbl('действия'), h('pre', {text: acts.map((x, i) => (i + 1) + '. ' + actText(x)).join('\n') || '—'}));
  } else if (c.tool === 'apply_patch') {
    out.push(lbl('патч'), linesPre(a.patch || ''));
  } else if (c.tool === 'write_file') {
    out.push(lbl('содержимое'), h('pre', {text: a.content || ''}));
  } else if (c.tool === 'edit_file') {
    let edits = Array.isArray(a.edits) ? a.edits : (typeof a.edits === 'string' ? tryJson(a.edits) : null);
    if (!Array.isArray(edits)) edits = a.old_text != null ? [{old_text: a.old_text, new_text: a.new_text}] : null;
    if (edits) edits.slice(0, 20).forEach((e, i) => out.push(lbl('правка ' + (i + 1)), linesPre(asDiff(e.old_text || '', e.new_text || ''))));
    else if (a.edits) out.push(lbl('правки'), h('pre', {text: String(a.edits)}));
  } else {
    const keys = Object.keys(a);
    if (keys.length) out.push(lbl('параметры'), h('pre', {text: keys.map(k => k + ': ' +
      (typeof a[k] === 'string' ? a[k] : JSON.stringify(a[k]))).join('\n')}));
  }
  if (c.shot) out.push(lbl(c.tool === 'screen_look' ? 'снимок' : 'экран после'), shotImg(c.shot, 'shot-big'));
  if (c.result) out.push(lbl(c.ok === false ? 'ошибка' : 'результат'), h('pre', {class: c.ok === false ? 'res-err' : '', text: c.result}));
  else if (c.ok == null && !c.history) out.push(h('div', {class: 'small muted', style: 'margin-top:6px', text: 'выполняется…'}));
  out.push(h('div', {class: 'small faint', style: 'margin-top:6px', text: [dayTime(c.start).replace('сегодня, ', '') + ':' + pad2(new Date(c.start * 1000).getSeconds()),
    c.ms != null ? dur(c.ms) : '', c.history ? 'до перезапуска' : sessLabel(c.sid)].filter(Boolean).join(' · ')}));
  return h('div', {class: 'details'}, out);
}
function fmtAttSize(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + ' Б';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' КБ';
  return (n / (1024 * 1024)).toFixed(1) + ' МБ';
}
function attKindIcon(kind) {
  if (kind === 'image') return 'image';
  if (kind === 'video') return 'video';
  if (kind === 'audio') return 'music';
  return 'paperclip';
}
function renderAttachments(atts, hasText) {
  if (!Array.isArray(atts) || !atts.length) return null;
  const nodes = atts.map(a => {
    const url = a.url || ('/api/chat/file?id=' + encodeURIComponent(a.id || ''));
    const dlUrl = url + (url.includes('?') ? '&' : '?') + 'dl=1';
    if (a.kind === 'image') {
      return h('img', {
        class: 'msg-att-img',
        src: url,
        alt: a.name || 'image',
        loading: 'lazy',
        onclick: () => modal(a.name || 'Изображение', [
          h('img', {class: 'att-modal-img', src: url, alt: a.name || ''})
        ], [
          h('a', {class: 'btn sm primary', href: dlUrl, download: a.name || 'image', text: 'Скачать'}),
          h('button', {class: 'btn sm', text: 'Закрыть', onclick: closeModal})
        ])
      });
    }
    if (a.kind === 'video') {
      return h('video', {class: 'msg-att-vid', src: url, controls: true, preload: 'metadata', playsinline: true});
    }
    if (a.kind === 'audio') {
      return h('audio', {class: 'msg-att-aud', src: url, controls: true, preload: 'metadata'});
    }
    return h('a', {class: 'msg-att-file', href: dlUrl, download: a.name || 'file', title: a.path || a.name || ''},
      window.IC ? window.IC(attKindIcon(a.kind), 14) : null,
      h('span', {class: 'att-meta'},
        h('span', {class: 'att-fn', text: a.name || a.id || 'файл'}),
        h('span', {class: 'att-fs', text: fmtAttSize(a.size)})
      )
    );
  });
  return h('div', {class: 'msg-atts' + (hasText ? '' : ' only')}, nodes);
}
function renderMsg(m) {
  if (m.from === 'user') {
    const tr = (key, fallback) => {
      const v = window.I18N && typeof window.I18N.t === 'function' ? window.I18N.t(key) : null;
      return v && v !== key ? v : fallback;
    };
    if (m.status === 'revoked') {
      return h('div', {class: 'item msg user revoked', dataset: {key: 'm' + m.id}},
        h('div', {class: 'mstat', text: m.was_delivered ?
          tr('act.revoke_delivered', 'Сообщение отозвано. Уже полученный контекст ИИ не стирается.') :
          tr('act.revoke_queued', 'Сообщение удалено до доставки.')}));
    }
    const revoke = () => {
      const delivered = m.status === 'delivered' || (m.delivered_to || []).length > 0;
      const prompt = delivered ?
        tr('act.revoke_confirm_delivered', 'Отозвать сообщение? Новые получатели его не увидят, но уже полученный контекст ИИ не стирается.') :
        tr('act.revoke_confirm', 'Удалить сообщение и отменить доставку?');
      modal(tr('act.revoke_title', 'Отозвать сообщение'), [h('p', {text: prompt})], [
        h('button', {class: 'btn sm primary', text: tr('act.revoke_action', 'Отозвать'), onclick: async () => {
          try { const r = await api('/api/message/revoke', {id: m.id, boot: S.boot}); onMsg(r.message); closeModal(); }
          catch(e) { toast(e.message, true); }
        }}),
        h('button', {class: 'btn sm', text: tr('act.revoke_cancel', 'Отмена'), onclick: closeModal})
      ]);
    };
    const isBroadcast = !m.target;
    const dt = Array.isArray(m.delivered_to) ? m.delivered_to : [];
    let stat = null;
    if (m.status === 'queued') stat = h('div', {class: 'mstat'}, '⏳ ждёт следующего действия ИИ-агента');
    else if (m.status === 'delivered') {
      if (isBroadcast && dt.length) {
        const names = dt.map(id => sessLabel(id)).join(', ');
        stat = h('div', {class: 'mstat'}, '✓ доставлено (' + dt.length + '): ' + names);
      } else {
        const c = m.call && S.calls.get(m.call);
        stat = h('div', {class: 'mstat', text: '✓ доставлено в ' + hm(m.delivered || m.time) + (c ? ' — вместе с «' + toolTitle(c.tool).toLowerCase() + '»' : '')});
      }
    } else if (m.status === 'cancelled') stat = h('div', {class: 'mstat', text: dt.length ? 'рассылка остановлена (получили: ' + dt.map(id => sessLabel(id)).join(', ') + ')' : 'отменено'});
    else if (m.status === 'expired') stat = h('div', {class: 'mstat', text: 'не доставлено: ИИ-агент так и не обратился к компьютеру'});
    const multi = visibleSess().length > 1;
    const whoLabel = m.target ? ('для: ' + sessLabel(m.target)) : (multi ? 'для: всем чатам' : null);
    const hasText = Boolean(m.text);
    const bubbleParts = [];
    if (hasText) bubbleParts.push(h('div', {text: m.text}));
    const attNode = renderAttachments(m.attachments, hasText);
    if (attNode) bubbleParts.push(attNode);
    return h('div', {class: 'item msg user ' + m.status, dataset: {key: 'm' + m.id}},
      whoLabel ? h('div', {class: 'who', text: whoLabel}) : null,
      h('div', {class: 'bubble'}, bubbleParts), stat,
      h('button', {class: 'btn xs ghost', text: tr('act.revoke_action', 'Отозвать'), onclick: revoke}));
  }
  const multi = visibleSess().length > 1;
  return h('div', {class: 'item msg agent k-' + (m.kind || 'info'), dataset: {key: 'm' + m.id}},
    h('div', {class: 'who', text: 'ИИ-агент' + (multi && m.sid ? ' · ' + sessLabel(m.sid) : '') + ' · ' + hm(m.time)}),
    h('div', {class: 'bubble', text: (KIND_ICON[m.kind] || '') + m.text}),
    m.kind === 'question' ? h('div', {class: 'mstat'}, h('a', {text: 'ответить', onclick: () => {
      if (m.sid && S.sess.has(m.sid)) $('#msg-target').value = m.sid; $('#msg-text').focus(); }})) : null);
}
function emptyState() {
  const st = S.st || {};
  if (S.sess.size) return h('div', {class: 'empty'}, h('h3', {text: 'Пока тихо'}),
    h('div', {class: 'muted', text: 'Как только любой ИИ-клиент начнёт работать с компьютером, его действия появятся здесь.'}));
  return h('div', {class: 'empty'}, h('h3', {text: 'Подключи ncodex к любому ИИ (Custom MCP)'}),
    st.local_only ? h('div', {class: 'note warn small', text: 'Сейчас туннель выключен — облачные ИИ не достучатся. Включи его во вкладке «Настройки».'}) : null,
    h('ol', null,
      h('li', null, 'Скопируй ссылку: ', h('button', {class: 'btn xs primary', text: 'скопировать', disabled: !st.secret_url, onclick: copyLink}),
        st.secret_url ? null : h('span', {class: 'muted', text: ' (туннель ещё подключается…)'})),
      h('li', {text: 'В своём ИИ-клиенте (Claude, ChatGPT, Gemini, Cursor и др.): открой настройки Custom MCP / Connectors и добавь новый сервер.'}),
      h('li', {text: 'Вставь ссылку целиком и выбери, какие инструменты ИИ-агент может запускать сам.'}),
      h('li', {text: 'Попроси в чате, например: «через ncodex посмотри, что лежит в ~/Projects».'})),
    h('div', {class: 'small muted', text: 'Здесь будет видно всё, что агент делает на компьютере, а снизу можно написать ему прямо во время работы.'}));
}

// ── сообщения ──
function renderTargets() {
  const sel = $('#msg-target');
  const list = sessList().filter(sessActive);
  const cur = sel.value;
  sel.replaceChildren(h('option', {value: '', text: 'всем чатам'}), ...list.map(s => h('option', {value: s.id, text: sessLabel(s.id)})));
  sel.classList.toggle('hidden', list.length < 2);
  if (S.filter && list.some(s => s.id === S.filter)) sel.value = S.filter;
  else if (!S.filter) sel.value = '';
  else sel.value = [...sel.options].some(o => o.value === cur) ? cur : '';
}
function renderHint() {
  const list = sessList();
  const working = list.some(sessActive);
  const queued = [...S.msgs.values()].filter(m => m.from === 'user' && m.status === 'queued').length;
  const ttl = Math.round(((S.st && S.st.msg_ttl) || 1200) / 60);
  let t;
  if (!list.length) t = 'ИИ-агент ещё не подключался — сообщение дойдёт, когда он начнёт работать с компьютером.';
  else if (working) t = 'ИИ-агент сейчас работает — сообщение придёт ему вместе с результатом следующего действия.';
  else t = 'Агент сейчас ничего не делает: сообщение дойдёт при следующем действии (ждёт до ' + ttl + ' мин). Если он уже ответил — пиши напрямую в чат своего ИИ.';
  $('#msg-hint').textContent = (queued ? 'в очереди: ' + queued + ' · ' : '') + t;
}
let pendingAtts = [];
let uploadingAtts = 0;
function renderPendingAtts() {
  const bar = $('#attach-bar');
  if (!bar) return;
  if (!pendingAtts.length && !uploadingAtts) {
    bar.replaceChildren();
    bar.classList.add('hidden');
    return;
  }
  bar.classList.remove('hidden');
  const chips = pendingAtts.map((a, idx) => h('div', {class: 'att-chip'},
    a.kind === 'image'
      ? h('img', {src: a.url, alt: a.name || ''})
      : h('span', {class: 'att-ic'}, window.IC ? window.IC(attKindIcon(a.kind), 14) : null),
    h('span', {class: 'att-meta'},
      h('span', {class: 'att-name', text: a.name || a.id}),
      h('span', {class: 'att-sz', text: fmtAttSize(a.size)})
    ),
    h('button', {class: 'att-rm', type: 'button', title: 'Убрать', text: '×', onclick: () => {
      pendingAtts.splice(idx, 1);
      renderPendingAtts();
    }})
  ));
  if (uploadingAtts > 0) {
    chips.push(h('div', {class: 'att-chip'},
      h('span', {class: 'att-ic'}, h('span', {class: 'spin'})),
      h('span', {class: 'att-meta'},
        h('span', {class: 'att-name', text: 'Загрузка (' + uploadingAtts + ')…'})
      )
    ));
  }
  bar.replaceChildren(...chips);
}
async function uploadChatFiles(fileList) {
  const files = [...(fileList || [])].filter(Boolean);
  if (!files.length) return;
  const maxBytes = 100 * 1024 * 1024;
  uploadingAtts += files.length;
  renderPendingAtts();
  try {
    for (const f of files) {
      try {
        if (f.size > maxBytes) {
          toast('Файл слишком большой (>100 МБ): ' + (f.name || 'файл'), true);
          continue;
        }
        let fname = f.name || '';
        if (!fname) {
          const ext = (f.type || '').split('/')[1] || 'bin';
          fname = 'clipboard_' + Date.now() + '.' + ext.replace(/[^a-z0-9]/gi, '');
        }
        const resp = await fetch('/api/chat/upload', {
          method: 'POST',
          headers: {
            'X-Ncodex-UI': '1',
            'X-Filename': encodeURIComponent(fname),
            'X-Mime-Type': f.type || ''
          },
          body: f
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok || !data.attachment) {
          throw new Error(data.error || ('HTTP ' + resp.status));
        }
        pendingAtts.push(data.attachment);
      } catch (e) {
        toast('Не удалось загрузить ' + (f.name || 'файл') + ': ' + e.message, true);
      } finally {
        uploadingAtts = Math.max(0, uploadingAtts - 1);
        renderPendingAtts();
      }
    }
  } finally {
    renderPendingAtts();
  }
}
async function sendMsg() {
  const ta = $('#msg-text');
  const text = ta.value.trim();
  if (uploadingAtts > 0) { toast('Подожди, файлы ещё загружаются…', true); return; }
  if (!text && !pendingAtts.length) return;
  $('#send').disabled = true;
  try {
    const atts = pendingAtts.slice();
    const r = await api('/api/message', {text, target: $('#msg-target').value || null, attachments: atts});
    onMsg(r.message);
    ta.value = '';
    pendingAtts = [];
    renderPendingAtts();
    autosize();
    S.stick = true;
    scrollFeed();
  } catch (e) { toast('Не отправилось: ' + e.message, true); }
  finally { $('#send').disabled = false; ta.focus(); }
}
function autosize() { const ta = $('#msg-text'); ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, 160) + 'px'; }

// ── события ──
function sendInline(c) {
  if (!window.NCODEX_GUI || c.history || c.tool === 'message_user') return;
  const t = toolInfo(c);
  let detail = '';
  try { detail = Object.entries(c.args || {}).map(([k,v]) => k + ': ' + (typeof v === 'string' ? v : JSON.stringify(v))).join('\n').slice(0,4000); } catch (_) {}
  console.log('ncodex-gui:' + JSON.stringify({cmd:'inline-call', call:{id: String(S.boot) + ':' + String(c.id),
    icon:t.icon, title:t.title, arg:t.arg, detail, result:String(c.result || '').slice(0,6000), ok:c.ok, ms:c.ms}}));
}
function onCall(c) { const isNew = !S.calls.has(c.id); S.calls.set(c.id, c); upsert({k: 'c' + c.id, t: c.start, c}, isNew); renderSessionsSoon(); sendInline(c); if (window._w3d) window._w3d.onCall(c); }
function onMsg(m) {
  if (!m) return;
  const old = S.msgs.get(m.id);
  if (old && ((old.rev || 0) > (m.rev || 0) || (old.status === 'revoked' && m.status !== 'revoked'))) return;
  const isNew = !old;
  S.msgs.set(m.id, m);
  upsert({k: 'm' + m.id, t: m.time, m}, isNew);
  if (m.call && S.calls.has(m.call)) { const c = S.calls.get(m.call); upsert({k: 'c' + c.id, t: c.start, c}, false); }
  renderHint();
  if (m.from === 'agent' && window.NCODEX_GUI) console.log('ncodex-gui:' + JSON.stringify({cmd:'inline-call', call:{id:String(S.boot) + ':m' + String(m.id), icon:'💬', title:'Сообщение агента', arg:String(m.text || '').slice(0,400), detail:String(m.text || '').slice(0,4000), ok:true}}));
  if (m.from === 'agent' && S.tab !== 'chat') toast('ИИ-агент: ' + m.text.slice(0, 140));
}
function onSession(s) {
  S.sess.set(s.id, s);
  _trimMap(S.sess, MAP_MAX_ITEMS, v => v.busy || v.active_calls || v.id === S.filter);
  renderSessionsSoon();
  if (window._w3d && S.tab === 'web3d' && !document.hidden) window._w3d.sync();
}
function onLog(l) {
  S.logs.push(l);
  if (S.logs.length > 800) S.logs.splice(0, S.logs.length - 800);
  if (S.drawerTab !== 'log' || document.hidden) { S.renderedLogCount = 0; return; }
  if (!S.renderedLogCount) { renderLogs(); return; }
  S.renderedLogCount = S.logs.length;
  const box = $('#logbox');
  box.append(logLine(l));
  while (box.childElementCount > 800) box.firstElementChild.remove();
  if (S.drawerTab === 'log' && $('#log-follow') && $('#log-follow').checked) {
    const pane = $('#dr-log');
    if (pane) pane.scrollTop = 1e9;
  }
}
function onJob(j) { S.jobs.set(j.id, j); renderJobs(); }
function onChange() {
  if (S.drawerTab !== 'changes') {
    S.unseen++;
    S.changesStale = true;
    $('#b-changes').textContent = S.unseen;
    $('#b-changes').classList.add('hot');
    return;
  }
  refreshSoon();
}
function onFeedClear() {
  if (window.NCODEX_GUI) console.log('ncodex-gui:' + JSON.stringify({cmd:'inline-clear'}));
  S.calls.clear();
  for (const [id, m] of S.msgs) if (!(m.from === 'user' && m.status === 'queued')) S.msgs.delete(id);
  S.open.clear();
  renderFeed();
}
let refreshTimer = null;
function refreshSoon() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => loadState(false).catch(() => {}), 600);
}
function setConn(ok, text, canStart) {
  const b = $('#conn-banner');
  b.classList.toggle('hidden', ok);
  if (ok) { S.lostAt = 0; return; }
  if (!S.lostAt) S.lostAt = Date.now();
  b.replaceChildren(text || 'Нет связи с ncodex — переподключаюсь…');
  if (window.NCODEX_GUI && (canStart || Date.now() - S.lostAt > 8000))
    b.append(' ', h('button', {class: 'btn xs primary', text: 'Запустить ncodex', onclick: e => {
      e.target.disabled = true; e.target.textContent = 'запускаю…'; guiCall('start-server', {}, 3000); }}));
}
function connect() {
  if (S.es) S.es.close();
  clearTimeout(S.retry);
  const es = new EventSource('/api/events?since=' + encodeURIComponent(S.boot + '-' + S.seq));
  S.es = es;
  const seqOf = e => { const p = String(e.lastEventId || '').split('-'); return p[0] === S.boot ? Number(p[1]) || 0 : 0; };
  const on = (name, fn) => es.addEventListener(name, e => {
    if (es !== S.es) return;
    const n = seqOf(e);
    if (n && n <= S.seq) return;
    if (n) S.seq = n;
    const d = tryJson(e.data);
    if (d !== null) fn(d);
  });
  es.addEventListener('hello', e => {
    if (es !== S.es) return;
    const d = tryJson(e.data) || {};
    setConn(true);
    if (d.boot && d.boot !== S.boot) loadState(true).catch(scheduleRetry);
  });
  on('activity_stats', d => {
    if (S.st && (!S.st.activity_stats || d.rev > S.st.activity_stats.rev)) {
      S.st.activity_stats = d; renderSessionsSoon();
    }
  });
  on('log', onLog); on('call', onCall); on('session', onSession); on('message', onMsg); on('job', onJob);
  on('change', onChange); on('status', refreshSoon); on('config', refreshSoon); on('feed', onFeedClear); on('screen', onScreen);
  on('pause', d => { if (S.st) { S.st.paused = !!d.paused; renderHeader(); } });
  on('swarm', d => { if (S.st) S.st.swarm = d; if (window._swarm) window._swarm.sync(d); });
  es.addEventListener('resync', () => { if (es === S.es) loadState(true).catch(scheduleRetry); });
  es.addEventListener('bye', e => {
    if (es !== S.es) return;
    const d = tryJson(e.data) || {};
    const stopped = !['restart', 'handover'].includes(d.action);
    setConn(false, d.action === 'restart' ? 'ncodex перезапускается…' : d.action === 'handover'
      ? 'ncodex переезжает в фоновую службу…' : window.NCODEX_GUI ? 'ncodex остановлен.'
      : 'ncodex остановлен. Запусти его снова (ncodex gui) — панель подключится сама.', stopped);
  });
  es.onerror = () => {
    if (es !== S.es) return;
    if (!$('#conn-banner').textContent || $('#conn-banner').classList.contains('hidden')) setConn(false);
    if (es.readyState === EventSource.CLOSED) scheduleRetry();
  };
}
function scheduleRetry() {
  clearTimeout(S.retry);
  S.retry = setTimeout(() => loadState(true).catch(e => {
    if (e.status === 401) setConn(false, 'Нет доступа к панели — открой её заново через ncodex gui.');
    else if (!$('#conn-banner').classList.contains('hidden')) setConn(false, $('#conn-banner').firstChild && $('#conn-banner').firstChild.textContent);
    scheduleRetry();
  }), 3000);
}
async function loadState(full) {
  const requestedBoot = S.boot;
  const st = await api('/api/state');
  const sameBoot = st.boot === S.boot;
  // A pending HTTP snapshot may be older than events already applied, or
  // may belong to a boot superseded by another completed state request.
  if ((sameBoot && Number(st.seq) < Number(S.seq)) ||
      (!sameBoot && requestedBoot !== S.boot)) {
    if (full || !sameBoot) scheduleRetry(); else refreshSoon();
    return S.st;
  }
  // Also protect messages whose direct mutation response arrived before its
  // SSE event. The sequence alone cannot establish a particular revision.
  if (sameBoot && Array.isArray(st.messages)) {
    st.messages = st.messages.map(m => {
      const old = S.msgs.get(m.id);
      return old && ((old.rev || 0) > (m.rev || 0) ||
        (old.status === 'revoked' && m.status !== 'revoked')) ? old : m;
    });
  }
  const fresh = full || !sameBoot;
  if (!fresh && S.st && S.st.activity_stats && st.activity_stats &&
      S.st.activity_stats.rev > st.activity_stats.rev) st.activity_stats = S.st.activity_stats;
  S.st = st;
  if (window.I18N && st.config && st.config.ui_lang) {
    window.I18N.syncFromConfig(st.config.ui_lang);
  }
  if (fresh) {
    S.boot = st.boot;
    S.seq = st.seq;
    S.calls = new Map(st.calls.map(c => [c.id, c]));
    S.msgs = new Map(st.messages.map(m => [m.id, m]));
    S.sess = new Map(st.sessions.map(s => [s.id, s]));
    S.logs = st.logs.slice();
    S.renderedLogCount = 0;
    if (S.filter && !S.sess.has(S.filter)) S.filter = null;
    renderFeed();
    renderLogs();
  } else {
    for (const s of st.sessions) S.sess.set(s.id, s);
  }
  S.jobs = new Map(st.jobs.map(j => [j.id, j]));
  renderHeader();
  renderSessions();
  if (S.drawerTab === 'changes' || fresh) { renderChanges(); S.changesStale = false; }
  if (S.drawerTab === 'jobs' || fresh) renderJobs();
  if (S.tab === 'screen' || fresh) { renderScreen(); scrLoop(); }
  if (!isDirty()) S.form = null;
  maybeRenderSettings();
  if (window._w3d && (S.tab === 'web3d' || fresh)) window._w3d.sync();
  if (window._swarm && st.swarm) window._swarm.sync(st.swarm);
  if (fresh) { setConn(true); connect(); }
  return st;
}

// ── шапка ──
function renderHeader() {
  const st = S.st;
  if (!st) return;
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  const tnames = {cloudflared: 'Cloudflare', ngrok: 'ngrok', relay: _t('conn.own_server'), 'cloudflared-token': 'Cloudflare Tunnel', none: _t('conn.no_tunnel_short')};
  let cls = 'wait', text;
  if (st.local_only) { cls = 'local'; text = _t('conn.no_tunnel'); }
  else if (st.status === 'online' && st.public_url) { cls = 'on'; text = _t('common.online') + ' · ' + st.public_url.replace(/^https?:\/\//, ''); }
  else if (st.status === 'tunnel down') { cls = 'bad'; text = _t('conn.tunnel_reconnecting'); }
  else {
    const tLabel = tnames[st.tunnel] || st.tunnel || 'MCP';
    text = _t('conn.tunnel_connecting', {name: tLabel});
  }
  $('#st-dot').className = 'dot ' + cls;
  $('#st-text').textContent = st.paused ? _t('conn.paused_prefix') + text : text;
  $('#st-text').title = st.public_url || '';
  $('#copy-link').disabled = !st.secret_url;
  const pb = $('#btn-pause');
  if (pb) {
    const lbl = $('#btn-pause-lbl');
    const ic = $('#btn-pause-ic');
    const txt = st.paused ? _t('nav.resume') : _t('nav.pause');
    if (lbl) lbl.textContent = txt; else pb.textContent = txt;
    if (ic && window.IC) ic.replaceChildren(window.IC(st.paused ? 'play' : 'pause', 13));
    pb.classList.toggle('danger', !!st.paused);
  }
  const psel = $('#profile-select');
  if (psel && Array.isArray(st.tool_profiles) && st.tool_profiles.length) {
    const curProf = (st.config && st.config.tool_profile) || 'all';
    const langTag = window.I18N ? window.I18N.lang : 'en';
    const sig = langTag + '|' + st.tool_profiles.map(p => p.id + ':' + p.count).join(',');
    if (psel.dataset.sig !== sig) {
      psel.replaceChildren(...st.tool_profiles.map(p => {
        const lbl = _t('settings.prof_' + p.id + '_label', null, p.label);
        const shortLbl = p.id === 'all' ? _t('common.all') : lbl.split(' (')[0];
        return h('option', {
          value: p.id,
          text: `${shortLbl} (${p.count})` + (p.saved_pct > 0 ? ` −${p.saved_pct}%` : ''),
          title: `${_t('settings.prof_' + p.id + '_desc', null, p.desc)} (~${p.est_tokens} tok.)`
        });
      }));
      psel.dataset.sig = sig;
    }
    if (psel.value !== curProf) psel.value = curProf;
  }
  const wp = $('#w3d-pause');
  if (wp) {
    const wlbl = $('#w3d-pause-lbl');
    const wic = $('#w3d-pause-ic');
    const txt = st.paused ? _t('nav.resume') : _t('nav.pause_short');
    if (wlbl) wlbl.textContent = txt; else wp.textContent = txt;
    if (wic && window.IC) wic.replaceChildren(window.IC(st.paused ? 'play' : 'pause', 12));
    wp.style.borderColor = st.paused ? 'rgba(229,103,103,.7)' : '';
    wp.style.color = st.paused ? 'var(--red)' : '';
    wp.style.background = st.paused ? 'var(--red-bg)' : '';
  }
  document.title = (st.paused ? '[PAUSED] ' : '') + 'ncodex — ' + text.split(' · ')[0];
  $('#b-settings').textContent = st.restart_pending ? '!' : '';
}
window.ncodexOnLangChange = () => {
  if (!S.st) return;
  renderHeader();
  renderSessions();
  renderFeed();
  renderChanges();
  renderJobs();
  renderScreen();
  if (typeof renderSettings === 'function' && S.tab === 'settings') renderSettings();
  if (window._w3d) window._w3d.sync();
  if (window._swarm && S.st.swarm) window._swarm.sync(S.st.swarm);
};
async function togglePause() {
  const next = !(S.st && S.st.paused);
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  try {
    const r = await api('/api/pause', {paused: next, kill_jobs: next});
    if (S.st) S.st.paused = !!r.paused;
    renderHeader();
    if (r.paused) {
      const k = (r.killed && r.killed.length) ? _t('conn.paused_killed', {n: r.killed.length}) : '';
      toast(_t('conn.paused_toast') + k);
    } else {
      toast(_t('conn.resumed_toast'));
    }
  } catch (e) { toast(e.message, true); }
}
function openScultaGallery() {
  if (window.SCULTA3D && typeof window.SCULTA3D.open === 'function') {
    return window.SCULTA3D.open();
  }
  toast('Sculta 3D viewer not loaded', true);
}
// ── изменения ──
function renderChanges() {
  const list = (S.st && S.st.changes) || [];
  const box = $('#changes-list');
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  if (!list.length) { box.replaceChildren(h('div', {class: 'muted', text: _t('drawer.changes_empty')})); return; }
  box.replaceChildren(...list.map(e => {
    let t = TOOL[e.tool] || ['wrench', e.tool];
    let label = _t('tool.' + e.tool, null, t[1]);
    const wItems = (e.items || []).filter(i => i.op === 'write');
    if (e.tool === 'write_file' && wItems.length) {
      const allNew = wItems.every(i => i.new || i.new_file);
      t = allNew ? ['file-plus', ''] : ['file-edit', ''];
      label = _t(allNew ? 'tool.write_file' : 'tool.edit_file');
    }
    const n = (e.items || []).filter(i => i.op !== 'mkdir').length;
    return h('div', {class: 'list-item' + (e.undone ? ' undone' : '')},
      h('div', {style: 'width:18px;display:flex;justify-content:center;color:var(--muted);padding-top:2px'}, window.IC ? window.IC(t[0], 14) : null),
      h('div', {class: 'grow'},
        h('div', {class: 'title', text: changeTitle(e), title: e.summary || ''}),
        h('div', {class: 'sub', text: when(isoTs(e.time)) + ' · ' + label.toLowerCase() +
          (n > 1 ? ' · ' + n + (window.I18N && window.I18N.lang === 'ru' ? ' ' + plural(n, 'файл', 'файла', 'файлов') : ' files') : '')})),
      h('div', {class: 'btns'},
        e.undone ? h('span', {class: 'pill', text: _t('drawer.undone')}) : null,
        h('button', {class: 'btn xs', text: _t('drawer.view_diff'), onclick: () => showChange(e.id)}),
        e.undone ? null : h('button', {class: 'btn xs', onclick: () => undoChange(e)}, icon('undo', 13), _t('drawer.undo_btn'))));
  }));
}
const OPS = {write: 'изменён', delete: 'удалён (лежит в корзине ncodex)', move: 'перемещён', mkdir: 'создана папка',
  created: 'создано командой (при откате уйдёт в корзину ncodex)', gone: 'удалено командой (вернуть нельзя)',
  package: 'установлен пакет (при откате удалится)'};
function shortPath(p) {
  if (!p) return '';
  for (const r of (S.st && S.st.roots) || []) {
    const rr = r.replace(/\/+$/, '');
    if (p.startsWith(rr + '/')) return p.slice(rr.length + 1);
  }
  const home = S.st && S.st.home;
  return home && p.startsWith(home + '/') ? '~/' + p.slice(home.length + 1) : p;
}
function changeTitle(e) {
  const isRu = !window.I18N || window.I18N.lang === 'ru';
  if (e.tool === 'run_command') {
    const its = e.items || [], c = its.filter(i => i.op === 'created').length, p = its.filter(i => i.op === 'package').length;
    const cmd = (e.summary || '').replace(/^.*?\$ /, '').slice(0, 70);
    if (isRu) {
      return 'Команда ' + cmd + ' — ' + ([c ? 'создано: ' + c : '', p ? p + ' ' + plural(p, 'пакет', 'пакета', 'пакетов') : '']
        .filter(Boolean).join(', ') || 'изменения');
    }
    return 'Command ' + cmd + ' — ' + ([c ? 'created: ' + c : '', p ? p + ' pkg' : ''].filter(Boolean).join(', ') || 'changes');
  }
  const its = (e.items || []).filter(i => i.op !== 'mkdir');
  if (!its.length) return e.summary || e.id;
  if (its.length === 1) {
    const i = its[0];
    if (i.op === 'write') return (i.new || i.new_file ? (isRu ? 'Новый файл ' : 'New file ') : (isRu ? 'Изменён ' : 'Edited ')) + shortPath(i.path);
    if (i.op === 'delete') return (isRu ? 'Удалён ' : 'Deleted ') + shortPath(i.path);
    if (i.op === 'move') return (isRu ? 'Перемещён ' : 'Moved ') + shortPath(i.src) + ' → ' + shortPath(i.path);
  }
  const names = its.slice(0, 3).map(i => shortPath(i.path).split('/').pop()).join(', ');
  return its.length + ' ' + plural(its.length, 'файл', 'файла', 'файлов') + ': ' + names + (its.length > 3 ? '…' : '');
}
async function showChange(id) {
  try {
    const d = await api('/api/change?id=' + encodeURIComponent(id));
    const body = [];
    for (const it of d.items) {
      body.push(h('div', {style: 'margin:10px 0 4px;font-weight:550'}, (it.op === 'write' && it.new_file ? 'новый файл' : OPS[it.op] || it.op) + ': ',
        h('code', {text: it.op === 'move' ? it.src + ' → ' + it.path : it.path || ''})));
      if (it.diff) body.push(linesPre(it.diff));
    }
    modal((d.undone ? '[откачено] ' : '') + changeTitle(d), body.length ? body : [h('div', {class: 'muted', text: 'Нет деталей.'})],
      d.undone ? [] : [h('button', {class: 'btn sm', onclick: () => { closeModal(); undoChange(d); }}, icon('undo', 14), 'Откатить')]);
  } catch (e) { toast(e.message, true); }
}
async function undoChange(e, force) {
  if (!force && !(await confirmBox('Откатить изменение?', changeTitle(e) + '\n\nФайлы вернутся к состоянию до этого изменения.', 'Откатить'))) return;
  try {
    const r = await api('/api/undo', {id: e.id, force: !!force});
    if (r.ok === false) {
      modal(window.I18N ? I18N.t('undo.partial', null, 'Undo incomplete') : 'Undo incomplete',
        [h('pre', {text: r.text, style: 'max-height:55vh;overflow:auto;white-space:pre-wrap'})],
        [h('button', {class: 'btn sm', text: 'OK', onclick: closeModal})]);
      refreshSoon();
      return;
    }
    toast('Откачено: ' + (r.text.split('\n')[0] || 'готово'));
    refreshSoon();
  } catch (err) {
    if (err.data && err.data.conflict) {
      modal('Файлы уже поменялись после этого', [h('pre', {text: err.message}),
        h('div', {class: 'small muted', text: 'Если откатить всё равно, более новые версии ncodex сохранит у себя в истории изменений.'})],
        [h('button', {class: 'btn sm', text: 'Отмена', onclick: closeModal}),
         h('button', {class: 'btn sm danger', text: 'Откатить всё равно', onclick: () => { closeModal(); undoChange(e, true); }})]);
    } else toast(err.message, true);
  }
}
async function undoAll(force) {
  try {
    const p = await api('/api/undo_all', {preview: true});
    if (!p.count && !(p.jobs || []).length) { toast('Откатывать нечего'); return; }
    if (!force) {
      const list = p.lines.slice(0, 14).join('\n') + (p.count > 14 ? '\n… и ещё ' + (p.count - 14) : '');
      const ok = await confirmBox('Откатить всю работу агента?', list +
        ((p.jobs || []).length ? '\n\nОстановятся фоновые задачи: ' + p.jobs.join(', ') : '') +
        '\n\nФайлы вернутся к прежним версиям, созданное командами уйдёт в корзину ncodex, пакеты удалятся.', 'Откатить всё');
      if (!ok) return;
    }
    const r = await api('/api/undo_all', {force: !!force});
    const btns = [h('button', {class: 'btn sm', text: 'Готово', onclick: closeModal})];
    if (r.skipped) btns.unshift(h('button', {class: 'btn sm danger', text: 'Откатить и пропущенное', onclick: () => { closeModal(); undoAll(true); }}));
    modal(r.ok === false ? (window.I18N ? I18N.t('undo.partial', null, 'Undo incomplete') : 'Undo incomplete') : 'Откат выполнен', [h('pre', {text: r.text, style: 'max-height:55vh;overflow:auto;white-space:pre-wrap'})], btns);
    refreshSoon();
  } catch (err) { toast(err.message, true); }
}
document.addEventListener('click', ev => { if (ev.target && ev.target.closest && ev.target.closest('#undo-all')) undoAll(); });

// ── задачи ──
function renderJobs() {
  let running = 0;
  for (const j of S.jobs.values()) if (j.running) running++;
  $('#b-jobs').textContent = running || '';
  $('#b-jobs').classList.toggle('hot', running > 0);
  if (S.drawerTab !== 'jobs' || document.hidden) return;
  const jobs = [...S.jobs.values()].sort((a, b) => b.started - a.started);
  const box = $('#jobs-list');
  if (!jobs.length) { box.replaceChildren(h('div', {class: 'muted', text: 'Фоновых задач нет.'})); return; }
  box.replaceChildren(...jobs.map(j => h('div', {class: 'list-item'},
    h('div', {style: 'width:18px;display:flex;justify-content:center;padding-top:2px;color:' + (j.running ? 'var(--accent)' : (j.rc === 0 ? 'var(--green)' : 'var(--red)'))},
      j.running ? h('span', {class: 'spin'}) : (window.IC ? window.IC(j.rc === 0 ? 'check' : 'x', 14) : null)),
    h('div', {class: 'grow'}, h('div', {class: 'title mono', text: '$ ' + j.command, title: j.command}),
      h('div', {class: 'sub', text: j.id + (j.kind === 'screen' ? ' · screen' : '') + ' · ' + (j.running ? 'running' : 'exit ' + j.rc) + ' · ' +
        dur(Math.round(((j.ended || now()) - j.started) * 1000)) + ' · ' + j.cwd})),
    h('div', {class: 'btns'}, h('button', {class: 'btn xs', text: 'Вывод', onclick: () => showJob(j.id)}),
      j.running ? h('button', {class: 'btn xs danger', text: 'Остановить', onclick: () => killJob(j.id)}) : null))));
}
async function killJob(id) {
  try { await api('/api/job/kill', {id}); toast('Задача ' + id + ' остановлена'); } catch (e) { toast(e.message, true); }
}
function showJob(id) {
  const pre = h('pre', {text: 'загружаю…'});
  let offset = 0, alive = true, first = true;
  S.onModalClose = () => { alive = false; };
  modal('Вывод ' + id, [pre], [h('button', {class: 'btn sm', text: 'Закрыть', onclick: closeModal})]);
  const tick = async () => {
    if (!alive) return;
    try {
      const d = await api('/api/job?id=' + encodeURIComponent(id) + '&offset=' + offset);
      if (first) { pre.textContent = ''; first = false; }
      if (d.text) {
        const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
        pre.textContent = (pre.textContent + d.text).slice(-400000);
        if (atEnd) pre.scrollTop = pre.scrollHeight;
      }
      if (!pre.textContent) pre.textContent = '(пока пусто)';
      offset = d.next;
      $('#m-title').textContent = 'Вывод ' + id + (d.job.running ? ' — работает' : ' — завершилась, код ' + d.job.rc);
      if (d.job.running) setTimeout(tick, 1500);
    } catch (e) { pre.textContent = e.message; }
  };
  tick();
}

// ── экран агента ──
const SCR = {wins: [], fid: '', url: null, timer: null, winTimer: null, ctl: false, lastMove: 0, moveTimer: null, wheel: 0, pasteWait: null};
const scrSt = () => (S.st && S.st.screen) || {};
function onScreen(d) {
  if (S.st) S.st.screen = d;
  if (SCR.ctl && !d.user) { SCR.ctl = false; if (d.running) toast('Управление экраном вернулось к ИИ-агенту'); }
  if (!d.running) SCR.wins = [];
  renderScreen();
  scrLoop();
}
function renderScreen() {
  const st = scrSt(), deps = st.deps || {}, run = !!st.running;
  const cmdsOff = S.st && S.st.command_mode === 'off';
  const state = $('#scr-state');
  state.className = 'scr-state' + (run && st.user ? ' user' : run ? ' on' : '');
  state.textContent = !st.enabled ? '· выключен' : run ? '· работает' + (st.size ? ', ' + st.size[0] + '×' + st.size[1] : '') +
    (st.user ? ' · управление у тебя' : '') : '· не запущен';
  const btns = [];
  if (run) {
    btns.push(SCR.ctl ? h('button', {class: 'btn sm primary', text: 'Вернуть агенту', onclick: () => setCtl(false)})
      : h('button', {class: 'btn sm', text: 'Взять управление', title: 'Мышь и клавиатура пойдут на экран агента, ИИ-агент подождёт', onclick: () => setCtl(true)}));
    btns.push(h('button', {class: 'btn sm', text: 'Перезапустить', onclick: scrRestart}),
      h('button', {class: 'btn sm danger', text: 'Остановить', onclick: scrStop}));
  } else if (st.enabled && !cmdsOff) {
    btns.push(h('button', {class: 'btn sm', text: 'Запустить', disabled: !deps.xvfb, onclick: scrStart}));
  }
  $('#scr-btns').replaceChildren(...btns);
  const img = $('#scr-img'), empty = $('#scr-empty');
  if (!run) {
    img.classList.add('hidden');
    empty.classList.remove('hidden');
    empty.textContent = !st.enabled ? 'Экран агента выключен (Настройки → Экран агента): программы с окнами из команд будут открываться у тебя на экране.'
      : cmdsOff ? 'Экрану агента нужны команды терминала — сейчас они выключены в настройках.'
      : !deps.xvfb ? 'Для экрана агента нужен Xvfb — установи пакеты командой ниже.'
      : st.error ? 'Не запустился: ' + st.error
      : 'Экран пока не запущен — он включится сам, как только ИИ-агент откроет программу или страницу.';
    SCR.fid = '';
  } else if (img.classList.contains('hidden')) empty.textContent = 'загружаю картинку…';
  $('#scr-view').classList.toggle('ctl', SCR.ctl);
  $('#scr-hint').classList.toggle('hidden', !SCR.ctl);
  const miss = [];
  if (!deps.xvfb) miss.push('Xvfb (сам экран)');
  if (!deps.wm) miss.push('оконный менеджер openbox');
  if (!deps.ocr) miss.push('tesseract (чтение текста с экрана)');
  else if (deps.ocr_langs && !deps.ocr_langs.includes('rus')) miss.push('русский язык для tesseract');
  const note = $('#scr-note');
  if (st.enabled && !cmdsOff && miss.length) {
    const cmd = 'sudo pacman -S --needed ' + ((S.st && S.st.screen_pkgs) || 'xorg-server-xvfb openbox tesseract tesseract-data-eng tesseract-data-rus');
    note.replaceChildren(h('div', {class: 'note ' + (deps.xvfb ? 'warn' : 'bad') + ' small', style: 'margin-top:10px'},
      'Не хватает: ' + miss.join(', ') + '. Установи в терминале: ', h('code', {text: cmd}), ' ',
      h('button', {class: 'btn xs', text: 'Копировать', onclick: () => copyText(cmd, 'Команда скопирована')})));
  } else if (st.enabled && !cmdsOff && !deps.browser) {
    note.replaceChildren(h('div', {class: 'note warn small', style: 'margin-top:10px', text: 'Браузер не найден — страницы на экране агента не откроются (sudo pacman -S firefox).'}));
  } else note.replaceChildren();
  $('#scr-open').disabled = !st.enabled || !deps.xvfb || cmdsOff;
  renderWins();
}
function renderWins() {
  const box = $('#scr-wins');
  if (!scrSt().running) { box.replaceChildren(h('div', {class: 'muted small', text: 'Экран не запущен.'})); return; }
  if (!SCR.wins.length) { box.replaceChildren(h('div', {class: 'muted small', text: 'Окон нет.'})); return; }
  box.replaceChildren(...SCR.wins.map(w => h('div', {class: 'win-row' + (w.active ? ' act' : '')},
    h('span', {class: 'grow', title: (w.title || '') + (w.class ? ' · ' + w.class : ''), text: (w.title || w.class || w.id) + (w.minimized ? ' (свёрнуто)' : '')}),
    h('span', {class: 'faint small mono', text: w.w + '×' + w.h}),
    h('div', {class: 'btns'},
      w.active ? null : h('button', {class: 'btn xs', text: 'Вперёд', onclick: () => winOp(w.id, 'focus')}),
      w.maximized || w.type !== 'normal' ? null : h('button', {class: 'btn xs', text: 'Развернуть', onclick: () => winOp(w.id, 'maximize')}),
      h('button', {class: 'btn xs danger', text: 'Закрыть', onclick: () => winOp(w.id, 'close')})))));
}
async function winOp(id, op) {
  try { const d = await api('/api/screen/window', {id, op}); SCR.wins = d.windows || []; renderWins(); scrKick(); }
  catch (e) { toast(e.message, true); }
}
async function scrInfo() {
  try { const d = await api('/api/screen'); if (S.st) S.st.screen = d.screen; SCR.wins = d.windows || []; renderScreen(); }
  catch (e) { /* связь пропала — панель переподключится сама */ }
}
async function scrStart(restart) {
  try {
    const d = await api('/api/screen/start', restart === true ? {restart: true} : {});
    S.st.screen = d.screen; SCR.wins = d.windows || []; SCR.fid = ''; renderScreen(); scrLoop();
  } catch (e) { toast(e.message, true); scrInfo(); }
}
async function scrRestart() {
  if (await confirmBox('Перезапустить экран агента?', 'Все программы на нём закроются.', 'Перезапустить')) scrStart(true);
}
async function scrStop() {
  if (!(await confirmBox('Остановить экран агента?', 'Все программы на нём закроются. Когда экран снова понадобится ИИ-агенту, он запустится сам.', 'Остановить', true))) return;
  try { const d = await api('/api/screen/stop', {}); S.st.screen = d.screen; SCR.wins = []; SCR.ctl = false; renderScreen(); }
  catch (e) { toast(e.message, true); }
}
async function scrOpen() {
  const inp = $('#scr-url'), url = inp.value.trim();
  if (!url) { inp.focus(); return; }
  $('#scr-open').disabled = true;
  try { await api('/api/screen/open', {url}); inp.value = ''; toast('Открываю на экране агента…'); setTimeout(scrInfo, 2500); setTimeout(scrInfo, 6000); }
  catch (e) { toast(e.message, true); }
  finally { $('#scr-open').disabled = false; }
}
async function setCtl(on) {
  try { const d = await api('/api/screen/control', {on}); if (S.st) S.st.screen = d.screen; }
  catch (e) { toast(e.message, true); return; }
  SCR.ctl = on;
  if (on) { $('#scr-view').focus(); toast('Управление у тебя — ИИ-агент подождёт. Через 3 минуты без действий экран вернётся к нему сам.', false, 5000); }
  renderScreen();
  scrLoop();
}
// живая картинка: кадры идут, только пока вкладка открыта; 204 — ничего не изменилось
const scrVisible = () => S.tab === 'screen' && document.visibilityState === 'visible' && !!scrSt().running;
function scrKick() {
  if (!scrVisible()) return;
  if (SCR.inflight) { SCR.kickPending = true; return; }
  clearTimeout(SCR.timer); SCR.timer = setTimeout(scrFrame, 60);
}
function scrReleaseFrame() {
  const img = $('#scr-img');
  if (img) {
    img.onload = img.onerror = null;
    img.removeAttribute('src');
    img.classList.add('hidden');
  }
  if (SCR.url) URL.revokeObjectURL(SCR.url);
  SCR.url = null; SCR.fid = '';
}
function scrLoop() {
  if (!scrVisible()) {
    clearTimeout(SCR.timer); SCR.timer = null;
    clearInterval(SCR.winTimer); SCR.winTimer = null;
    if (SCR.inflight) SCR.inflight.abort();
    SCR.inflight = null; SCR.kickPending = false;
    scrReleaseFrame();
    return;
  }
  if (!SCR.timer && !SCR.inflight) scrKick();
  if (!SCR.winTimer) SCR.winTimer = setInterval(() => { if (scrVisible()) scrInfo(); else scrLoop(); }, 3000);
}
async function scrFrame() {
  SCR.timer = null;
  if (!scrVisible()) { scrLoop(); return; }
  if (SCR.inflight) { SCR.kickPending = true; return; }
  const request = new AbortController();
  SCR.inflight = request;
  let wait = SCR.ctl ? 200 : 700;
  try {
    const r = await fetch('/api/screen/frame?since=' + encodeURIComponent(SCR.fid), {credentials: 'same-origin', cache: 'no-store', signal: request.signal});
    if (SCR.inflight !== request || !scrVisible()) return;
    if (r.status === 200) {
      const blob = await r.blob();
      if (SCR.inflight !== request || !scrVisible()) return;
      const url = URL.createObjectURL(blob), img = $('#scr-img'), oldUrl = SCR.url;
      SCR.fid = r.headers.get('X-Frame-Id') || '';
      SCR.url = url;
      img.onload = null;
      img.onerror = () => { if (SCR.url === url) scrReleaseFrame(); };
      img.src = url;
      if (oldUrl) URL.revokeObjectURL(oldUrl);
      img.classList.remove('hidden');
      $('#scr-empty').classList.add('hidden');
    } else if (r.headers.get('X-Screen') === 'off') { scrInfo(); wait = 2000; }
    else if (r.status !== 204) wait = 2000;
  } catch (e) { wait = 2000; }
  finally {
    if (SCR.inflight === request) {
      SCR.inflight = null;
      if (SCR.kickPending) { wait = 60; SCR.kickPending = false; }
      if (!SCR.timer && scrVisible()) SCR.timer = setTimeout(scrFrame, wait);
    }
  }
}
document.addEventListener('visibilitychange', () => {
  scrLoop();
  if (!document.hidden) {
    if (S.tab === 'chat' && S.feedDirty) renderFeed();
    if (S.drawerTab === 'log') renderLogs();
    if (S.drawerTab === 'jobs') renderJobs();
  }
});
// ввод, когда управление у пользователя
function scrPos(e) {
  const img = $('#scr-img'), r = img.getBoundingClientRect(), size = scrSt().size || [1280, 800];
  const W = img.naturalWidth || size[0], H = img.naturalHeight || size[1];
  return {x: Math.max(0, Math.min(W - 1, Math.round((e.clientX - r.left) / r.width * W))),
    y: Math.max(0, Math.min(H - 1, Math.round((e.clientY - r.top) / r.height * H)))};
}
function scrSend(ev) {
  return api('/api/screen/input', ev).then(() => scrKick()).catch(e => {
    if (e.status === 409) { SCR.ctl = false; renderScreen(); toast('Управление уже у ИИ-агента', true); }
    else toast(e.message, true);
  });
}
const KEYMAP = {Enter: 'Return', Backspace: 'BackSpace', Escape: 'Escape', Tab: 'Tab', Delete: 'Delete', Insert: 'Insert', Home: 'Home',
  End: 'End', PageUp: 'Page_Up', PageDown: 'Page_Down', ArrowLeft: 'Left', ArrowRight: 'Right', ArrowUp: 'Up', ArrowDown: 'Down',
  ' ': 'space', ContextMenu: 'Menu', PrintScreen: 'Print', Pause: 'Pause'};
const CODEKEYS = {Minus: 'minus', Equal: 'equal', BracketLeft: 'bracketleft', BracketRight: 'bracketright', Semicolon: 'semicolon',
  Quote: 'apostrophe', Comma: 'comma', Period: 'period', Slash: 'slash', Backslash: 'backslash', Backquote: 'grave', Space: 'space'};
function keyCombo(e) {
  const mod = e.ctrlKey || e.altKey || e.metaKey;
  let k = KEYMAP[e.key] || (/^F\d{1,2}$/.test(e.key) ? e.key : '');
  if (!k && mod) {      // с Ctrl/Alt — по физической клавише, чтобы Ctrl+C работал и в русской раскладке
    const m = /^Key([A-Z])$/.exec(e.code) || /^Digit(\d)$/.exec(e.code);
    k = m ? m[1].toLowerCase() : CODEKEYS[e.code] || (e.key.length === 1 ? e.key.toLowerCase() : '');
  }
  if (!k) return '';
  return [e.ctrlKey && 'ctrl', e.altKey && 'alt', e.shiftKey && (k.length > 1 || mod) && 'shift', e.metaKey && 'super', k].filter(Boolean).join('+');
}
(() => {
  const view = $('#scr-view'), img = $('#scr-img');
  let down = 0;
  const btn = e => ({0: 1, 1: 2, 2: 3, 3: 8, 4: 9}[e.button] || 1);
  img.addEventListener('mousedown', e => {
    if (!SCR.ctl) return;
    e.preventDefault(); view.focus();
    down |= 1 << e.button;
    scrSend({type: 'down', button: btn(e), ...scrPos(e)});
  });
  window.addEventListener('mouseup', e => {
    if (!SCR.ctl || !(down & (1 << e.button))) return;
    down &= ~(1 << e.button);
    scrSend({type: 'up', button: btn(e), ...scrPos(e)});
  });
  img.addEventListener('mousemove', e => {
    if (!SCR.ctl) return;
    const p = scrPos(e), wait = 50 - (Date.now() - SCR.lastMove);
    clearTimeout(SCR.moveTimer);
    const go = () => { SCR.lastMove = Date.now(); scrSend({type: 'move', ...p}); };
    if (wait <= 0) go(); else SCR.moveTimer = setTimeout(go, wait);
  });
  img.addEventListener('wheel', e => {
    if (!SCR.ctl) return;
    e.preventDefault();
    const px = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
    SCR.wheel += e.deltaY * px;
    const steps = Math.trunc(SCR.wheel / 80);
    if (!steps) return;
    SCR.wheel -= steps * 80;
    scrSend({type: 'wheel', ...scrPos(e), dy: steps});
  }, {passive: false});
  img.addEventListener('contextmenu', e => { if (SCR.ctl) e.preventDefault(); });
  img.addEventListener('dragstart', e => e.preventDefault());
  view.addEventListener('keydown', e => {
    if (!SCR.ctl || ['Shift', 'Control', 'Alt', 'Meta', 'AltGraph', 'OS', 'Super', 'Hyper', 'CapsLock', 'NumLock'].includes(e.key)) return;
    if (e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey && e.code === 'KeyV') {
      // Ctrl+V: вставить текст из твоего буфера обмена; не вышло — обычный Ctrl+V на экране агента
      clearTimeout(SCR.pasteWait);
      SCR.pasteWait = setTimeout(() => scrSend({type: 'key', combo: 'ctrl+v'}), 150);
      return;
    }
    e.preventDefault(); e.stopPropagation();
    if (e.key.length === 1 && e.key !== ' ' && !e.ctrlKey && !e.altKey && !e.metaKey) scrSend({type: 'text', text: e.key});
    else { const c = keyCombo(e); if (c) scrSend({type: 'key', combo: c}); }
  });
  view.addEventListener('paste', e => {
    if (!SCR.ctl) return;
    const t = (e.clipboardData && e.clipboardData.getData('text')) || '';
    if (!t) return;
    e.preventDefault();
    clearTimeout(SCR.pasteWait);
    scrSend({type: 'text', text: t.slice(0, 2000)});
  });
  $('#scr-open').addEventListener('click', scrOpen);
  $('#scr-url').addEventListener('keydown', e => { if (e.key === 'Enter') scrOpen(); });
})();


// ── журнал ──
const logLine = l => h('div', null, h('span', {class: 't', text: hms(l.t)}), l.msg);
function renderLogs() {
  if (S.drawerTab !== 'log' || document.hidden) { S.renderedLogCount = 0; return; }
  const box = $('#logbox');
  if (!box) return;
  const prev = S.renderedLogCount || 0;
  if (prev === 0 || box.childElementCount === 0 || prev > S.logs.length) {
    const frag = document.createDocumentFragment();
    for (const l of S.logs) frag.appendChild(logLine(l));
    box.replaceChildren(frag);
  } else if (S.logs.length > prev) {
    const frag = document.createDocumentFragment();
    for (let i = prev; i < S.logs.length; i++) frag.appendChild(logLine(S.logs[i]));
    box.appendChild(frag);
    while (box.childElementCount > 800) box.firstElementChild.remove();
  }
  S.renderedLogCount = S.logs.length;
  if (S.drawerTab === 'log' && $('#log-follow') && $('#log-follow').checked) {
    const pane = $('#dr-log');
    if (pane) pane.scrollTop = 1e9;
  }
}

// ── вкладки, выдвижной Drawer, тема, старт ──
function applyTheme() {
  const t = localStorage.getItem('ncodex-theme') || 'dark';
  const pRaw = localStorage.getItem('ncodex-preset') || 'antigravity';
  const p = (pRaw === 'codex' || pRaw === 'claude') ? pRaw : 'antigravity';
  const root = document.documentElement;
  if (t === 'auto') delete root.dataset.theme;
  else root.dataset.theme = t;
  root.dataset.preset = p;

  const isLight = t === 'light' || (t === 'auto' && window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches);
  const resolved = isLight ? 'light' : 'dark';
  const bg2 = getComputedStyle(root).getPropertyValue('--bg2').trim() || (isLight ? '#ffffff' : '#151619');
  if (window.ipc && typeof window.ipc.postMessage === 'function' && /^#[0-9a-f]{6}$/i.test(bg2)) {
    try { window.ipc.postMessage('theme:' + resolved + ':' + bg2); } catch (_) {}
  }
  window.dispatchEvent(new CustomEvent('ncodex-theme-change', {detail: {theme: resolved, preset: p, bg: bg2}}));
}
if (window.matchMedia) {
  try {
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
      if ((localStorage.getItem('ncodex-theme') || 'dark') === 'auto') applyTheme();
    });
  } catch (_) {}
}

function openDrawer(paneName) {
  S.drawerTab = paneName;
  const dr = $('#drawer');
  if (dr) dr.classList.remove('hidden');
  const drRes = $('#drawer-resizer');
  if (drRes) drRes.classList.remove('hidden');
  for (const b of $$('.dr-tab')) b.classList.toggle('active', b.dataset.drtab === paneName);
  for (const p of $$('.dr-pane')) p.classList.toggle('active', p.id === 'dr-' + paneName);
  for (const b of $$('[data-drawer]')) b.classList.toggle('active', b.dataset.drawer === paneName);
  if (paneName === 'changes') {
    S.unseen = 0;
    $('#b-changes').textContent = '';
    $('#b-changes').classList.remove('hot');
    if (S.changesStale) { S.changesStale = false; loadState(false).catch(() => {}); } else renderChanges();
  }
  if (paneName === 'jobs') renderJobs();
  if (paneName === 'log') renderLogs();
  if (paneName === 'log' && $('#log-follow') && $('#log-follow').checked) {
    const pane = $('#dr-log');
    if (pane) pane.scrollTop = 1e9;
  }
}

function closeDrawer() {
  S.drawerTab = null;
  const dr = $('#drawer');
  if (dr) dr.classList.add('hidden');
  const drRes = $('#drawer-resizer');
  if (drRes) drRes.classList.add('hidden');
  for (const b of $$('[data-drawer]')) b.classList.remove('active');
}

function toggleDrawer(paneName) {
  if (S.drawerTab === paneName) closeDrawer();
  else openDrawer(paneName);
}

function setDrawerDock(dock) {
  S.drawerDock = dock === 'right' ? 'right' : 'bottom';
  localStorage.setItem('ncodex-drawer-dock', S.drawerDock);
  const sw = $('#stage-wrap');
  if (sw) sw.classList.toggle('dock-right', S.drawerDock === 'right');
  const lbl = $('#drawer-dock-lbl');
  const ic = $('#drawer-dock-ic');
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  const txt = S.drawerDock === 'right' ? _t('drawer.dock_bottom', null, 'Bottom') : _t('drawer.dock_right', null, 'Right');
  if (lbl) lbl.textContent = txt;
  if (ic && window.IC) ic.replaceChildren(window.IC(S.drawerDock === 'right' ? 'dock-bottom' : 'dock-right', 13));
}

function showTab(name) {
  if (name === 'changes' || name === 'jobs' || name === 'log') {
    openDrawer(name);
    return;
  }
  S.tab = name;
  localStorage.setItem('ncodex-tab', name);
  for (const b of $$('#tabs button')) {
    const selected = b.dataset.tab === name;
    b.classList.toggle('active', selected);
    if (selected) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  }
  for (const s of $$('.tab')) s.classList.toggle('active', s.id === 'tab-' + name);
  if (name === 'settings' && (S.settingsStale || !$('#settings').childElementCount)) renderSettings();
  if (name === 'chat') {
    S.chatUnseen = 0;
    const bc = $('#b-chat');
    if (bc) { bc.textContent = ''; bc.classList.remove('hot'); }
    if (S.feedDirty) renderFeed();
    if (S.stick) scrollFeed();
  }
  if (name === 'screen') { renderScreen(); SCR.fid = ''; scrInfo(); }
  if (name === 'web3d' && window._w3d) window._w3d.sync();
  if (window._w3d) WEB3D.setVisible(name === 'web3d');
  if (window._swarm) SWARM_UI.setVisible(name === 'swarm');
  scrLoop();
}

function initSplitResizers() {
  const root = document.documentElement;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, Math.round(v)));

  const applySwSide = px => {
    const ws = document.querySelector('.swarm-workspace');
    if (!ws) return;
    const total = ws.clientWidth;
    if (total > 520) {
      const clamped = clamp(px, 260, total - 240);
      root.style.setProperty('--sw-side-w', clamped + 'px');
      return clamped;
    }
    root.style.setProperty('--sw-side-w', clamp(px, 260, 1200) + 'px');
    return px;
  };
  const savedSw = parseInt(localStorage.getItem('ncodex-sw-side-w') || '', 10);
  if (savedSw >= 260) applySwSide(savedSw);

  const savedSb = parseInt(localStorage.getItem('ncodex-sb-w') || '', 10);
  if (savedSb >= 160 && savedSb <= 360) root.style.setProperty('--sb-w', savedSb + 'px');

  const savedDrW = parseInt(localStorage.getItem('ncodex-dr-w') || '', 10);
  if (savedDrW >= 260) root.style.setProperty('--dr-w', savedDrW + 'px');

  const savedDrH = parseInt(localStorage.getItem('ncodex-dr-h') || '', 10);
  if (savedDrH >= 140) root.style.setProperty('--dr-h', savedDrH + 'px');

  function bindHandle(el, opts) {
    if (!el) return;
    el.addEventListener('dblclick', () => {
      opts.onReset();
    });
    el.addEventListener('pointerdown', e => {
      if (e.button !== 0) return;
      e.preventDefault();
      const axis = opts.getAxis ? opts.getAxis() : 'x';
      el.classList.add('dragging');
      document.body.classList.add('is-resizing', axis === 'y' ? 'is-resizing-y' : 'is-resizing-x');
      el.setPointerCapture(e.pointerId);
      const startPos = axis === 'y' ? e.clientY : e.clientX;
      const startVal = opts.getStart(axis);
      let lastVal = startVal;

      const onMove = ev => {
        const curPos = axis === 'y' ? ev.clientY : ev.clientX;
        const delta = curPos - startPos;
        lastVal = opts.onDrag(startVal, delta, axis);
      };
      const onUp = () => {
        el.classList.remove('dragging');
        document.body.classList.remove('is-resizing', 'is-resizing-x', 'is-resizing-y');
        el.removeEventListener('pointermove', onMove);
        el.removeEventListener('pointerup', onUp);
        el.removeEventListener('pointercancel', onUp);
        if (opts.onEnd) opts.onEnd(lastVal, axis);
      };
      el.addEventListener('pointermove', onMove);
      el.addEventListener('pointerup', onUp);
      el.addEventListener('pointercancel', onUp);
    });
  }

  // 1. Swarm 3D Graph <-> Chat/Tasks/Team/Decisions
  bindHandle($('#sw-resizer'), {
    getStart: () => {
      const side = document.querySelector('.sw-side');
      return side ? side.getBoundingClientRect().width : 420;
    },
    onDrag: (startW, dx) => applySwSide(startW - dx),
    onEnd: v => { if (v >= 260) localStorage.setItem('ncodex-sw-side-w', String(Math.round(v))); },
    onReset: () => {
      root.style.removeProperty('--sw-side-w');
      localStorage.removeItem('ncodex-sw-side-w');
    },
  });

  // 2. Left Sidebar
  bindHandle($('#sb-resizer'), {
    getStart: () => {
      const sb = $('#sidebar');
      return sb ? sb.getBoundingClientRect().width : 212;
    },
    onDrag: (startW, dx) => {
      const w = clamp(startW + dx, 160, 360);
      root.style.setProperty('--sb-w', w + 'px');
      return w;
    },
    onEnd: v => { if (v >= 160) localStorage.setItem('ncodex-sb-w', String(Math.round(v))); },
    onReset: () => {
      root.style.removeProperty('--sb-w');
      localStorage.removeItem('ncodex-sb-w');
    },
  });

  // 3. Inspector Drawer (bottom or right)
  bindHandle($('#drawer-resizer'), {
    getAxis: () => (S.drawerDock === 'right' ? 'x' : 'y'),
    getStart: axis => {
      const dr = $('#drawer');
      if (!dr) return axis === 'x' ? 430 : 260;
      const r = dr.getBoundingClientRect();
      return axis === 'x' ? r.width : r.height;
    },
    onDrag: (startV, d, axis) => {
      const sw = $('#stage-wrap');
      if (axis === 'x') {
        const maxW = sw ? Math.max(320, Math.round(sw.clientWidth * 0.78)) : 900;
        const w = clamp(startV - d, 260, maxW);
        root.style.setProperty('--dr-w', w + 'px');
        return w;
      }
      const maxH = sw ? Math.max(220, Math.round(sw.clientHeight * 0.82)) : 600;
      const h = clamp(startV - d, 140, maxH);
      root.style.setProperty('--dr-h', h + 'px');
      return h;
    },
    onEnd: (v, axis) => {
      if (axis === 'x' && v >= 260) localStorage.setItem('ncodex-dr-w', String(Math.round(v)));
      if (axis === 'y' && v >= 140) localStorage.setItem('ncodex-dr-h', String(Math.round(v)));
    },
    onReset: () => {
      if (S.drawerDock === 'right') {
        root.style.removeProperty('--dr-w');
        localStorage.removeItem('ncodex-dr-w');
      } else {
        root.style.removeProperty('--dr-h');
        localStorage.removeItem('ncodex-dr-h');
      }
    },
  });

  window.addEventListener('resize', () => {
    const cur = parseInt(localStorage.getItem('ncodex-sw-side-w') || '', 10);
    if (cur >= 260) applySwSide(cur);
  });
}

document.addEventListener('DOMContentLoaded', () => {
  applyTheme();
  if (localStorage.getItem('ncodex-sb-mini') === '1') $('#shell').classList.add('sb-mini');
  setDrawerDock(localStorage.getItem('ncodex-drawer-dock') || 'bottom');
  initSplitResizers();

  const sbBtn = $('#sb-collapse');
  if (sbBtn) sbBtn.addEventListener('click', () => {
    const mini = $('#shell').classList.toggle('sb-mini');
    localStorage.setItem('ncodex-sb-mini', mini ? '1' : '0');
  });

  for (const b of $$('#tabs button')) b.addEventListener('click', () => showTab(b.dataset.tab));
  for (const b of $$('[data-drawer]')) b.addEventListener('click', () => toggleDrawer(b.dataset.drawer));
  for (const b of $$('.dr-tab')) b.addEventListener('click', () => openDrawer(b.dataset.drtab));
  const drClose = $('#drawer-close');
  if (drClose) drClose.addEventListener('click', closeDrawer);
  const drDock = $('#drawer-dock');
  if (drDock) drDock.addEventListener('click', () => setDrawerDock(S.drawerDock === 'right' ? 'bottom' : 'right'));

  // Поиск и быстрые фильтры в Активности
  const fSearch = $('#feed-search');
  if (fSearch) {
    let fTimer = null;
    fSearch.addEventListener('input', () => {
      clearTimeout(fTimer);
      fTimer = setTimeout(() => { S.feedQuery = fSearch.value; renderFeed(); }, 100);
    });
  }
  for (const fp of $$('#feed-filters .fpill')) {
    fp.setAttribute('aria-pressed', String(fp.classList.contains('active')));
    fp.addEventListener('click', () => {
      S.feedCat = fp.dataset.fcat || 'all';
      for (const b of $$('#feed-filters .fpill')) { b.classList.toggle('active', b === fp); b.setAttribute('aria-pressed', String(b === fp)); }
      renderFeed();
    });
  }

  // внешние ссылки (github.com, render.com…): в окне ncodex — в системном браузере, сама панель их не откроет
  document.addEventListener('click', e => {
    const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
    if (!a || !window.NCODEX_GUI || !/^https?:\/\//i.test(a.getAttribute('href') || '')) return;
    e.preventDefault();
    guiCall('open-external', {url: a.href}, 3000);
  });
  const cmdkBtn = $('#cmdk-open');
  if (cmdkBtn) cmdkBtn.addEventListener('click', () => { if (window.CMDK) window.CMDK.open(); });
  $('#copy-link').addEventListener('click', copyLink);
  $('#btn-pause').addEventListener('click', togglePause);
  const psel = $('#profile-select');
  if (psel) {
    psel.addEventListener('change', async () => {
      const val = psel.value;
      try {
        await api('/api/config', {changes: {tool_profile: val}});
        await loadState(false);
        const meta = (S.st && S.st.tool_profiles || []).find(p => p.id === val);
        toast(meta ? `Профиль «${meta.label}»: ${meta.count} инстр. (~${meta.est_tokens} ток.)` : `Профиль: ${val}`);
      } catch (e) { toast(e.message, true); }
    });
  }
  $('#send').addEventListener('click', sendMsg);
  $('#attach-btn').addEventListener('click', () => $('#msg-file').click());
  $('#msg-file').addEventListener('change', e => {
    if (e.target.files && e.target.files.length) uploadChatFiles(e.target.files);
    e.target.value = '';
  });
  $('#msg-text').addEventListener('paste', e => {
    const dt = e.clipboardData;
    if (!dt) return;
    const files = dt.files && dt.files.length ? [...dt.files] : [];
    if (files.length) {
      e.preventDefault();
      uploadChatFiles(files);
    }
  });
  (() => {
    const tab = $('#tab-chat');
    const comp = $('#composer');
    let dragDepth = 0;
    tab.addEventListener('dragenter', e => {
      if (e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files')) {
        e.preventDefault();
        dragDepth++;
        comp.classList.add('dragover');
      }
    });
    tab.addEventListener('dragover', e => {
      if (e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files')) {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'copy';
      }
    });
    tab.addEventListener('dragleave', () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth) comp.classList.remove('dragover');
    });
    tab.addEventListener('drop', e => {
      dragDepth = 0;
      comp.classList.remove('dragover');
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
        e.preventDefault();
        uploadChatFiles(e.dataTransfer.files);
      }
    });
  })();
  $('#msg-text').addEventListener('input', autosize);
  $('#msg-text').addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendMsg(); }
  });
  $('#feed').addEventListener('scroll', () => {
    const f = $('#feed');
    S.stick = f.scrollHeight - f.scrollTop - f.clientHeight < 60;
    if (S.stick) $('#newpill').classList.add('hidden');
  });
  $('#newpill').addEventListener('click', () => { S.stick = true; scrollFeed(); });
  $('#feed-clear').addEventListener('click', async () => {
    const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
    if (await confirmBox(_t('act.clear_confirm_title'), _t('act.clear_confirm_body'), _t('common.clear')))
      api('/api/feed/clear', {}).catch(e => toast(e.message, true));
  });
  $('#m-x').addEventListener('click', closeModal);
  $('#modal').addEventListener('mousedown', e => { if (e.target.id === 'modal') closeModal(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !$('#modal').classList.contains('hidden')) closeModal(); });
  $('#settings').addEventListener('focusout', () => setTimeout(() => {
    if (S.settingsStale && S.tab === 'settings' && !$('#settings').contains(document.activeElement)) renderSettings();
  }, 200));
  $('#log-copy').addEventListener('click', () => copyText(S.logs.map(l => hms(l.t) + '  ' + l.msg).join('\n'), window.I18N ? window.I18N.t('drawer.log_copied') : 'Log copied'));
  setInterval(() => {
    if (document.hidden) return;
    renderSessions();
    if (window._w3d && S.tab === 'web3d') window._w3d.sync();
  }, 30000);

  const savedTab = localStorage.getItem('ncodex-tab');
  const initTab = ['swarm', 'chat', 'web3d', 'screen', 'settings'].includes(savedTab) ? savedTab : 'swarm';
  showTab(initTab);

  loadState(true).catch(e => {
    setConn(false, e.status === 401 ? 'Нет доступа к панели — открой её через ncodex gui.' : 'Нет связи с ncodex — переподключаюсь…');
    scheduleRetry();
  });
  window.ncodexUI = {S, loadState, showTab, openDrawer, closeDrawer, guiCall};
});
