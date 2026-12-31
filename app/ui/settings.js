'use strict';

// ── настройки ──
const FORM_KEYS = ['ui_lang', 'relay_url', 'roots', 'readonly_paths', 'read_only', 'confirm_delete', 'commands', 'shell', 'tool_profile', 'command_timeout', 'command_max_timeout', 'max_output_chars', 'compact_cmd_output',
  'blocked_paths', 'sandbox_writable', 'sandbox_readable', 'commands_use_proxy', 'tunnel', 'cloudflared_protocol', 'ngrok_domain',
  'public_url', 'proxy', 'notify', 'keep_changes_days', 'port', 'ui_port', 'notion_url', 'gui_proxy', 'gui_close',
  'screen', 'screen_size', 'screen_sound', 'screen_images', 'screen_browser',
  'win_overlay', 'win_control_mode', 'win_mouse_speed', 'win_takeover_guard', 'win_overlay_idle_sec',
  'ai_email', 'ai_email_enabled'];
const _tr = s => (window.I18N && typeof s === 'string') ? window.I18N.trText(s) : s;
const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
const _L = (ru, en) => (window.I18N && window.I18N.lang === 'ru') ? ru : en;
const SETTINGS_TABS_IDS = [
  ['connect', 'settings.tab_connect'],
  ['access', 'settings.tab_access'],
  ['plugins', 'settings.tab_plugins'],
  ['system', 'settings.tab_system'],
];
const getSettingsTabs = () => SETTINGS_TABS_IDS.map(([id, k]) => [id, _t(k)]);
function settingsMatches(text, query) {
  const tokens = String(query || '').normalize('NFKC').toLocaleLowerCase().trim().split(/\s+/u).filter(Boolean);
  const hay = String(text || '').normalize('NFKC').toLocaleLowerCase();
  return tokens.every(token => hay.includes(token));
}
function settingsCardId(tab, id) { return 'set-' + tab + '-' + id; }
const SETTINGS_DIRECTORY = {
  connect: [['language', 'lang.title'], ['connection', 'settings.conn_title'], ['profiles', 'settings.profile_title'], ['tunnel', 'settings.tunnel_title']],
  access: [['folders', 'settings.files_title'], ['commands', 'settings.cmd_title']],
  plugins: [['subagents', 'settings.api_subagents_title'], ['mcp-hub', 'settings.plugins_title']],
  system: [['overlay', 'settings.overlay_title'], ['screen', 'screen.title'], ['email', 'settings.email_title'], ['window', 'settings.win_title'], ['advanced', 'settings.adv_title'], ['maintenance', 'settings.svc_title']],
};
function changedKeys() {
  const out = {};
  if (!S.form || !S.base) return out;
  for (const k of FORM_KEYS) if (JSON.stringify(S.form[k]) !== JSON.stringify(S.base[k])) out[k] = S.form[k];
  for (const [k, v] of Object.entries(S.secrets)) if (v) out[k] = v;
  return out;
}
const isDirty = () => Object.keys(changedKeys()).length > 0;
function maybeRenderSettings() {
  const box = $('#settings');
  const focused = document.activeElement && box.contains(document.activeElement);
  if (S.tab !== 'settings' || focused) { S.settingsStale = true; return; }
  renderSettings();
}
function updateSaveBar() { const b = $('#savebar'); if (b) b.classList.toggle('hidden', !isDirty()); }
function bindInput(el, key, conv) {
  el.dataset.key = key;
  el.addEventListener('input', () => { S.form[key] = conv ? conv(el.value) : el.value; updateSaveBar(); });
  return el;
}
const textIn = (key, ph, w) => bindInput(h('input', {type: 'text', value: S.form[key] || '', placeholder: ph || '', style: 'width:' + (w || 240) + 'px'}), key, v => v.trim());
const numIn = (key, lo, hi) => bindInput(h('input', {type: 'number', value: S.form[key] ?? '', min: lo, max: hi}), key, v => v === '' ? '' : Number(v));
function toggle(key, invert, after) {
  const inp = h('input', {type: 'checkbox', checked: invert ? !S.form[key] : !!S.form[key]});
  inp.addEventListener('change', () => { S.form[key] = invert ? !inp.checked : inp.checked; updateSaveBar(); if (after) after(); });
  return h('label', {class: 'switch', dataset: {key}}, inp, h('span'));
}
function selectIn(key, opts, rerender) {
  const s = h('select', {dataset: {key}}, opts.map(([v, t]) => h('option', {value: v, text: t, selected: S.form[key] === v})));
  s.addEventListener('change', () => { S.form[key] = s.value; if (rerender) renderSettings(); else updateSaveBar(); });
  return s;
}
function radio(key, opts) {
  return h('div', {class: 'radio', dataset: {key}}, opts.map(([v, title, hint]) => {
    const inp = h('input', {type: 'radio', name: 'r-' + key, value: v, checked: S.form[key] === v});
    inp.addEventListener('change', () => { S.form[key] = v; renderSettings(); });
    return h('label', {class: S.form[key] === v ? 'sel' : ''}, inp, h('div', null, h('div', {text: title}), hint ? h('div', {class: 'h', text: hint}) : null));
  }));
}
const errOf = key => S.errors[key] ? h('div', {class: 'err-text', text: S.errors[key]}) : null;
function row(label, hint, ...ctl) {
  const keys = ctl.filter(c => c && c.dataset && c.dataset.key).map(c => c.dataset.key);
  // Name controls from their visible row label; do not read input values or secrets.
  for (const root of ctl) {
    if (!root || !root.querySelectorAll) continue;
    const controls = [...(root.matches('input,select,textarea') ? [root] : []), ...root.querySelectorAll('input,select,textarea')];
    for (const input of controls) {
      if (!input.hasAttribute('aria-label') && !input.hasAttribute('aria-labelledby') && input.type !== 'radio')
        input.setAttribute('aria-label', _tr(label));
    }
  }
  return h('div', {class: 'set-row'}, h('div', {class: 'lab'}, h('div', {text: _tr(label)}), hint ? h('div', {class: 'hint', text: _tr(hint)}) : null,
    keys.map(errOf)), h('div', {class: 'ctl'}, ctl));
}
function secretRow(key, label, hint) {
  const has = S.form['has_' + key] || (key === 'ngrok_authtoken' && S.form.ngrok_authtoken_found);
  const inp = h('input', {type: 'password', autocomplete: 'off', value: S.secrets[key] || '', style: 'width:240px',
    placeholder: has ? _t('common.secret_set') : _t('common.secret_ph')});
  inp.dataset.key = key;
  inp.addEventListener('input', () => { S.secrets[key] = inp.value.trim(); updateSaveBar(); });
  return row(label, hint, inp);
}
function cardLanguage() {
  const cur = (S.form && S.form.ui_lang) || (window.I18N ? window.I18N.pref : 'auto');
  const opts = window.I18N ? window.I18N.options() : [['auto', 'Auto']];
  const sel = h('select', {dataset: {key: 'ui_lang'}, style: 'min-width:210px'},
    opts.map(([v, label]) => h('option', {value: v, text: label, selected: cur === v})));
  sel.addEventListener('change', async () => {
    const val = sel.value;
    if (S.form) S.form.ui_lang = val;
    if (window.I18N) window.I18N.setLang(val, true);
    try {
      await api('/api/config', {changes: {ui_lang: val}});
      if (S.base) S.base.ui_lang = val;
      if (S.st && S.st.config) S.st.config.ui_lang = val;
      updateSaveBar();
      const chosen = opts.find(([v]) => v === val);
      toast(_t('lang.switched', {lang: chosen ? chosen[1] : val}));
    } catch (e) {
      toast(e.message, true);
    }
  });
  return h('div', {class: 'card'},
    h('h3', null, window.IC ? window.IC('globe', 15) : null, _t('lang.title')),
    h('div', {class: 'desc', text: _t('lang.desc')}),
    row(_t('lang.label'), _t('lang.hint'), sel));
}
function renderSettings() {
  const st = S.st;
  if (!st) return;
  S.settingsStale = false;
  if (!S.form) { S.base = clone(st.config); S.form = clone(st.config); S.secrets = {}; }
  const tabs = getSettingsTabs();
  if (!S.settingsTab) S.settingsTab = localStorage.getItem('ncodex-set-tab') || 'connect';
  if (!tabs.some(([id]) => id === S.settingsTab)) S.settingsTab = 'connect';
  const box = $('#settings');
  const top = $('#tab-settings').scrollTop;
  const subNav = h('div', {class: 'set-tabs-bar'},
    h('div', {class: 'set-tabs-inner'}, ...tabs.map(([id, lbl]) =>
      h('button', {
        class: 'set-tab-btn' + (S.settingsTab === id ? ' active' : ''),
        type: 'button',
        dataset: {stab: id},
        'aria-pressed': String(S.settingsTab === id),
        text: lbl,
        onclick: () => {
          S.settingsTab = id;
          localStorage.setItem('ncodex-set-tab', id);
          $('#tab-settings').scrollTop = 0;
          renderSettings();
        }
      }))));
  let cards = [];
  if (S.settingsTab === 'connect') cards = [cardLanguage(), cardNotion(st), cardToolProfile(st), cardTunnel(st)];
  else if (S.settingsTab === 'access') cards = [cardFiles(st), cardCommands(st)];
  else if (S.settingsTab === 'plugins') cards = [cardApiSubagents(st), cardMcpHub(st)];
  else cards = [cardWinOverlay(st), cardScreen(st), cardAiEmail(st), cardWindow(st), cardAdvanced(st), cardService(st)];

  const directory = SETTINGS_DIRECTORY[S.settingsTab];
  cards.forEach((card, idx) => {
    card.id = settingsCardId(S.settingsTab, directory[idx][0]);
    card.dataset.key = directory[idx][0];
    card.tabIndex = -1;
  });
  const search = h('input', {
    id: 'settings-card-search', type: 'search', value: S.settingsQuery || '',
    placeholder: _t('settings.search_label'), 'aria-label': _t('settings.search_label'), autocomplete: 'off'
  });
  const clear = h('button', {class: 'btn xs ghost', type: 'button', text: _t('settings.search_clear'),
    onclick: () => { search.value = ''; updateSearch(); search.focus(); }});
  const jumps = h('div', {class: 'settings-jump', 'aria-label': _t('settings.quick_jump')});
  const empty = h('div', {class: 'note hidden', text: _t('settings.search_empty'), role: 'status'});
  function jumpTo(tab, id) {
    S.settingsQuery = '';
    if (S.settingsTab !== tab) {
      S.settingsTab = tab;
      localStorage.setItem('ncodex-set-tab', tab);
      renderSettings();
    } else {
      search.value = '';
      updateSearch();
    }
    const target = document.getElementById(settingsCardId(tab, id));
    if (target) {
      target.scrollIntoView({block:'start',behavior:'auto'});
      target.focus({preventScroll:true});
    }
  }
  function updateSearch() {
    S.settingsQuery = search.value;
    const q = S.settingsQuery.trim();
    let matches = 0;
    const buttons = [];
    // Search visible card titles/labels only, never control values, credentials or output.
    cards.forEach((card, idx) => {
      const [id, key] = directory[idx];
      const labels = [...card.querySelectorAll('h3,.set-row > .lab > div:first-child,.set-col > .lab > div:first-child,summary')].map(el => el.textContent).join(' ');
      const on = settingsMatches(_t(key) + ' ' + labels, q);
      card.classList.toggle('hidden', !on);
      if (on) {
        matches++;
        buttons.push(h('button', {class:'btn xs ghost-b', type:'button', text:_t(key), onclick:()=>jumpTo(S.settingsTab,id)}));
      }
    });
    // Lightweight cross-tab directory, no instantiation of hidden cards or background API calls.
    if (q) for (const [tab, entries] of Object.entries(SETTINGS_DIRECTORY)) {
      if (tab === S.settingsTab) continue;
      const tabLabel = tabs.find(([id]) => id === tab)[1];
      for (const [id,key] of entries) {
        if (!settingsMatches(tabLabel + ' ' + _t(key), q)) continue;
        matches++;
        buttons.push(h('button',{class:'btn xs ghost-b',type:'button',text:tabLabel+' · '+_t(key),onclick:()=>jumpTo(tab,id)}));
      }
    }
    jumps.replaceChildren(...buttons);
    empty.classList.toggle('hidden', matches > 0);
    clear.disabled = !q;
  }
  search.addEventListener('input', updateSearch);
  search.addEventListener('keydown', ev => {
    if (ev.key === 'Escape') { ev.preventDefault(); search.value = ''; updateSearch(); }
  });
  box.replaceChildren(
    subNav,
    h('div', {class: 'pad'}, h('div',{class:'settings-find'},search,clear), jumps, empty, ...cards),
    h('div', {id: 'savebar', class: isDirty() ? '' : 'hidden'}, h('span', {class: 'small', text: _t('common.unsaved')}),
      h('div', {class: 'btns'}, h('button', {class: 'btn sm', text: _t('common.cancel'), onclick: () => { S.form = null; S.errors = {}; renderSettings(); }}),
        h('button', {class: 'btn sm primary', text: _t('common.save'), onclick: saveSettings}))));
  updateSearch();
  $('#tab-settings').scrollTop = top;
}
function cardToolProfile(st) {
  const profs = st.tool_profiles || [
    {id: 'all', count: 38, est_tokens: 12000, saved_pct: 0},
    {id: 'code', count: 20, est_tokens: 4400, saved_pct: 65},
    {id: 'swarm', count: 22, est_tokens: 6100, saved_pct: 52},
    {id: 'desktop', count: 17, est_tokens: 6000, saved_pct: 53},
    {id: 'cad', count: 12, est_tokens: 4100, saved_pct: 68},
  ];
  return h('div', {class: 'card'}, h('h3', null, _t('settings.profile_title')),
    h('div', {class: 'desc', text: _t('settings.profile_desc')}),
    radio('tool_profile', profs.map(p => [
      p.id,
      _t('settings.profile_item', {label: _t('settings.prof_' + p.id + '_label', null, p.label), count: p.count}),
      _t('settings.profile_item_desc', {
        desc: _t('settings.prof_' + p.id + '_desc', null, p.desc),
        tokens: p.est_tokens,
        saved: p.saved_pct > 0 ? _t('settings.profile_saved', {pct: p.saved_pct}) : ''
      })
    ])));
}
function cardAiEmail(st) {
  const on = !!S.form.ai_email_enabled;
  const hasPass = !!S.form.has_ai_email_password;
  return h('div', {class: 'card'}, h('h3', null, _t('settings.email_title')),
    h('div', {class: 'desc', text: 'Отдельный аккаунт, который ИИ сможет брать через инструмент get_ai_email_account (например, для регистраций, когда ты попросишь). Пока тумблер выключен, данные ИИ не передаются.'}),
    row('Введите email адрес', 'Отдельный почтовый ящик, которым можно делиться с ИИ.', textIn('ai_email', 'example@mail.com', 260)),
    secretRow('ai_email_password', 'Введите пароль от mail адреса', hasPass ? 'Пароль сохранён (оставь пустым, чтобы не менять).' : 'Пароль скрывается звёздочками и не возвращается в интерфейс в открытом виде.'),
    row('Разрешить ИИ пользоваться почтой', on ? 'Доступ включён: ИИ может запросить этот аккаунт при необходимости.' : 'Доступ выключен: ИИ не получит логин и пароль.', toggle('ai_email_enabled', false, renderSettings)));
}
function _apiSubLoad(force) {
  if (S._apiSubLoading && !force) return;
  S._apiSubLoading = true;
  fetch('/api/subagents/config', {headers: {'X-Ncodex-Key': (window.NCODEX_KEY || '')}})
    .then(r => r.json())
    .then(d => {
      S._apiSub = d;
      S._apiSubLoading = false;
      if (S.tab === 'settings' && S.settingsTab === 'plugins') renderSettings();
    })
    .catch(() => { S._apiSubLoading = false; });
}
function cardApiSubagents(st) {
  if (!S._apiSub) { _apiSubLoad(false); }
  const data = S._apiSub || {enabled: false, pool_size: 2, max_steps: 15, request_timeout_sec: 60, keys: [], workers: [], usable_keys: 0};
  const keys = data.keys || [];
  const busyCount = (data.workers || []).filter(w => w.busy).length;

  const enSw = h('input', {type: 'checkbox', checked: !!data.enabled});
  enSw.addEventListener('change', async () => {
    try {
      S._apiSub = await api('/api/subagents/config', {enabled: enSw.checked});
      toast(enSw.checked ? 'API-субагенты включены' : 'API-субагенты выключены');
      renderSettings();
    } catch (e) { enSw.checked = !enSw.checked; toast(e.message || 'Ошибка', true); }
  });

  const poolInp = h('input', {type: 'number', min: 1, max: 6, value: data.pool_size || 2, style: 'width:70px'});
  const stepsInp = h('input', {type: 'number', min: 3, max: 40, value: data.max_steps || 15, style: 'width:70px'});
  const toInp = h('input', {type: 'number', min: 15, max: 180, value: data.request_timeout_sec || 60, style: 'width:70px'});
  const saveCfgBtn = h('button', {class: 'btn sm', text: 'Применить', onclick: async () => {
    try {
      S._apiSub = await api('/api/subagents/config', {
        pool_size: Number(poolInp.value || 2),
        max_steps: Number(stepsInp.value || 15),
        request_timeout_sec: Number(toInp.value || 60),
      });
      toast('Настройки пула API-субагентов сохранены');
      renderSettings();
    } catch (e) { toast(e.message || 'Ошибка', true); }
  }});

  if (!S._apiDraft) S._apiDraft = {provider: 'openai_compat', label: '', base_url: '', model: '', keys: ''};
  const dr = S._apiDraft;
  const provSel = h('select', {style: 'min-width:210px'},
    h('option', {value: 'openai_compat', text: 'OpenAI-совместимый (любой сайт)', selected: dr.provider === 'openai_compat'}),
    h('option', {value: 'gemini', text: 'Google Gemini API', selected: dr.provider === 'gemini'}),
    h('option', {value: 'anthropic', text: 'Anthropic Claude API', selected: dr.provider === 'anthropic'}),
  );
  provSel.addEventListener('change', () => { dr.provider = provSel.value; });
  const lblIn = h('input', {type: 'text', value: dr.label, placeholder: 'Метка (напр. TokenRouter)', style: 'width:180px'});
  lblIn.addEventListener('input', () => { dr.label = lblIn.value; });
  const urlIn = h('input', {type: 'text', value: dr.base_url, placeholder: 'Base URL (напр. https://.../v1)', style: 'width:260px'});
  urlIn.addEventListener('input', () => { dr.base_url = urlIn.value; });
  const mdlIn = h('input', {type: 'text', value: dr.model, placeholder: 'Модель (напр. deepseek/deepseek-v3.2)', style: 'width:230px'});
  mdlIn.addEventListener('input', () => { dr.model = mdlIn.value; });
  const keysTa = h('textarea', {
    rows: 3,
    value: dr.keys,
    placeholder: 'Вставь 1 или несколько API-ключей (по одному на строку)',
    style: 'width:100%;font-family:var(--mono);font-size:12px',
    spellcheck: 'false',
  });
  keysTa.addEventListener('input', () => { dr.keys = keysTa.value; });

  const fetchModelsBtn = h('button', {class: 'btn sm', text: 'Модели', onclick: async () => {
    const firstKey = (dr.keys || '').split(/[\r\n,;]+/).map(s => s.trim()).find(Boolean) || '';
    try {
      const r = await api('/api/subagents/models', {provider: dr.provider, base_url: dr.base_url.trim(), api_key: firstKey});
      const list = r.models || [];
      if (!list.length) return toast('Список моделей пуст', true);
      dr.model = dr.model || list[0];
      S._apiModels = list;
      toast('Найдено моделей: ' + list.length);
      renderSettings();
    } catch (e) { toast(e.message || 'Ошибка получения моделей', true); }
  }});

  const modelPick = (Array.isArray(S._apiModels) && S._apiModels.length)
    ? h('select', {style: 'max-width:260px', onchange: e => { dr.model = e.target.value; mdlIn.value = dr.model; }},
        h('option', {value: '', text: '— выбери модель (' + S._apiModels.length + ') —'}),
        ...S._apiModels.map(m => h('option', {value: m, text: m, selected: m === dr.model})))
    : null;

  const addBtn = h('button', {class: 'btn sm primary', text: 'Добавить ключи', onclick: async () => {
    try {
      const r = await api('/api/subagents/keys/add', {
        provider: dr.provider,
        label: dr.label.trim(),
        base_url: dr.base_url.trim(),
        model: dr.model.trim(),
        keys: dr.keys,
      });
      S._apiSub = r;
      dr.keys = '';
      toast('Добавлено: ' + (r.added || 0) + (r.skipped ? ', пропущено дублей: ' + r.skipped : ''));
      renderSettings();
    } catch (e) { toast(e.message || 'Ошибка добавления', true); }
  }});

  const resetAllBtn = h('button', {class: 'btn sm', text: 'Сбросить кулдауны', onclick: async () => {
    try {
      S._apiSub = await api('/api/subagents/keys/reset_cooldown', {});
      toast('Кулдауны всех ключей сброшены');
      renderSettings();
    } catch (e) { toast(e.message || 'Ошибка', true); }
  }});

  const keyRows = keys.map(k => {
    let badgeTxt = 'OK';
    let badgeColor = '#22c55e';
    if (k.status === 'disabled') { badgeTxt = 'ВЫКЛ'; badgeColor = '#94a3b8'; }
    else if (k.status === 'invalid') { badgeTxt = 'ОШИБКА'; badgeColor = '#ef4444'; }
    else if (k.status === 'cooldown') { badgeTxt = 'CD ' + k.cooldown_sec + 'с'; badgeColor = '#f59e0b'; }

    const testBtn = h('button', {class: 'btn sm', text: 'Тест', onclick: async () => {
      testBtn.disabled = true;
      testBtn.textContent = '…';
      try {
        const r = await api('/api/subagents/keys/test', {id: k.id});
        S._apiSub = r.state || S._apiSub;
        toast(r.ok ? (k.label + ': OK (' + r.latency_ms + ' мс)') : (k.label + ': ' + r.error), !r.ok, 6000);
      } catch (e) { toast(e.message || 'Ошибка теста', true); }
      renderSettings();
    }});
    const tglBtn = h('button', {class: 'btn sm', text: k.enabled ? 'Выкл' : 'Вкл', onclick: async () => {
      try {
        S._apiSub = await api('/api/subagents/keys/update', {id: k.id, enabled: !k.enabled});
        renderSettings();
      } catch (e) { toast(e.message || 'Ошибка', true); }
    }});
    const delBtn = h('button', {class: 'btn sm danger', text: '✕', title: 'Удалить ключ', onclick: async () => {
      try {
        S._apiSub = await api('/api/subagents/keys/delete', {id: k.id});
        toast('Ключ удалён');
        renderSettings();
      } catch (e) { toast(e.message || 'Ошибка', true); }
    }});

    return h('div', {class: 'set-row', style: 'align-items:flex-start'},
      h('div', {class: 'lab'},
        h('div', null,
          h('strong', {text: k.label + ' '}),
          h('span', {style: 'font-size:11px;padding:1px 6px;border-radius:8px;background:' + badgeColor + '22;color:' + badgeColor + ';margin-left:4px', text: badgeTxt}),
        ),
        h('div', {class: 'hint', text: k.provider + ' · ' + (k.model || '—') + ' · ' + k.key_masked + ' · запр:' + k.requests + ' ош:' + k.err_count + ' смен:' + k.switches}),
        k.last_error ? h('div', {class: 'hint', style: 'color:#f59e0b', text: k.last_error}) : null,
      ),
      h('div', {class: 'ctl'}, testBtn, tglBtn, delBtn));
  });

  return h('div', {class: 'card'},
    h('h3', {text: _t('settings.api_subagents_title')}),
    h('div', {class: 'desc', text: 'Пул ключей от любых провайдеров с быстрой автозаменой при 429/лимитах/сбоях сети. Субагенты всегда видны в правом столбике Роя, спят без запросов в простое и работают строго в режиме Read-Only. Обычные браузерные субагенты остаются без изменений.'}),
    row('Включить API-субагентов', 'Активных ключей: ' + (data.usable_keys || 0) + ' · в пуле: ' + (data.workers || []).length + ' (занято: ' + busyCount + ')', h('label', {class: 'switch'}, enSw, h('span'))),
    row('Пул / лимит шагов / таймаут (сек)', 'Размер пула в столбике (1-6), шагов на задачу (3-40), таймаут запроса (15-180 с).', poolInp, stepsInp, toInp, saveCfgBtn),
    h('div', {class: 'set-col', style: 'margin-top:8px;gap:6px'},
      h('div', {style: 'display:flex;flex-wrap:wrap;gap:6px;align-items:center'}, provSel, lblIn, urlIn, mdlIn, fetchModelsBtn, modelPick),
      keysTa,
      h('div', {class: 'btns'}, addBtn, resetAllBtn, h('button', {class: 'btn sm', text: 'Обновить', onclick: () => _apiSubLoad(true)})),
    ),
    keyRows.length ? h('div', {style: 'margin-top:10px'}, ...keyRows) : h('div', {class: 'small muted', style: 'margin-top:8px', text: 'Ключи ещё не добавлены.'}),
    data.config_path ? h('div', {class: 'small muted', style: 'margin-top:8px'}, 'Хранилище: ', h('code', {text: data.config_path})) : null,
  );
}
function cardMcpHub(st) {
  const hub = st.mcp_hub || {config_path: '', servers: []};
  const servers = hub.servers || [];
  const items = servers.map(srv => {
    const sw = h('input', {type: 'checkbox', checked: !!srv.enabled});
    sw.addEventListener('change', async () => {
      try {
        await api('/api/hub/toggle', {id: srv.id, enabled: sw.checked});
        toast((srv.name || srv.id) + (sw.checked ? ': включён' : ': выключен'));
        await loadState(false);
      } catch (e) {
        sw.checked = !sw.checked;
        toast(e.message || 'Ошибка переключения плагина', 'err');
      }
    });
    const restartBtn = h('button', {class: 'btn sm', text: 'Перезапуск', onclick: async () => {
      try {
        await api('/api/hub/restart', {id: srv.id});
        toast((srv.name || srv.id) + ': перезапущен');
        await loadState(false);
      } catch (e) { toast(e.message || 'Ошибка перезапуска', 'err'); }
    }});
    const statusParts = [];
    statusParts.push(srv.installed ? 'установлен' : 'не найден');
    if (srv.enabled) statusParts.push(srv.alive ? 'работает' : 'запустится по запросу');
    else statusParts.push('выключен');
    const hint = (srv.description ? srv.description + ' · ' : '') + statusParts.join(', ');
    const rows = [row(srv.name || srv.id, hint, restartBtn, h('label', {class: 'switch'}, sw, h('span')))];
    if (Array.isArray(srv.warnings) && srv.warnings.length) {
      srv.warnings.forEach(w => rows.push(h('div', {class: 'note warn small'}, window.IC ? window.IC('alert', 13) : null, h('span', {text: w}))));
    }
    const env = srv.env || {};
    Object.entries(env).forEach(([k, meta]) => {
      if (!meta || !meta.secret) return;
      const inp = h('input', {type: 'password', autocomplete: 'off', style: 'width:220px',
        placeholder: meta.has_value ? 'задан — введи новый чтобы заменить' : 'вставь токен'});
      const saveBtn = h('button', {class: 'btn sm', text: 'Сохранить', onclick: async () => {
        try {
          await api('/api/hub/env', {id: srv.id, key: k, value: inp.value.trim()});
          inp.value = '';
          toast(k + ' сохранён');
          await loadState(false);
        } catch (e) { toast(e.message || 'Ошибка сохранения токена', 'err'); }
      }});
      rows.push(row(k, meta.has_value ? 'Токен задан в mcp_servers.json (скрыт).' : 'Нужен для работы плагина ' + (srv.name || srv.id) + '.', inp, saveBtn));
    });
    return rows;
  }).flat();
  return h('div', {class: 'card'}, h('h3', null, _t('settings.plugins_title')),
    h('div', {class: 'desc', text: 'Внешние MCP-серверы, доступные ИИ через единый инструмент mcp_hub. Включай и выключай нужные плагины тумблерами без перезапуска ncodex.'}),
    ...items,
    hub.config_path ? h('div', {class: 'small muted', style: 'margin-top:8px'}, 'Конфиг: ', h('code', {text: hub.config_path})) : null);
}
function cardNotion(st) {
  const show = S.showSecret;
  const masked = st.secret_url ? st.secret_url.replace(/\/mcp\/.+$/, '/mcp/' + '•'.repeat(14)) : '';
  return h('div', {class: 'card'}, h('h3', null, _t('settings.conn_title')),
    st.local_only ? h('div', {class: 'note warn', text: _t('settings.conn_no_tunnel')}) : null,
    h('div', {class: 'small muted', text: _t('settings.conn_opt1')}),
    h('div', {class: 'secret'}, h('input', {type: 'text', readOnly: true, value: st.secret_url ? (show ? st.secret_url : masked) : _t('settings.conn_connecting')}),
      h('button', {class: 'btn sm', text: show ? _t('common.hide') : _t('common.show'), disabled: !st.secret_url, onclick: () => { S.showSecret = !show; renderSettings(); }}),
      h('button', {class: 'btn sm primary', text: _t('common.copy'), disabled: !st.secret_url, onclick: copyLink})),
    h('div', {class: 'small muted', style: 'margin-top:8px', text: _t('settings.conn_opt2')}),
    h('div', {class: 'secret'}, h('input', {type: 'text', readOnly: true, value: st.mcp_url || '—'}),
      h('button', {class: 'btn sm', text: _t('common.copy'), disabled: !st.mcp_url, onclick: () => copyText(st.mcp_url, _t('common.copied'))})),
    h('div', {class: 'secret'}, h('input', {type: 'text', readOnly: true, value: 'Authorization: Bearer ' + (show ? st.token : '•'.repeat(16))}),
      h('button', {class: 'btn sm', text: _t('common.copy'), onclick: () => copyText('Bearer ' + st.token, _t('common.copied'))})),
    h('div', {class: 'btns', style: 'margin-top:10px'},
      h('button', {class: 'btn sm', text: _t('settings.conn_reconnect'), disabled: st.local_only, onclick: restartTunnel}),
      h('button', {class: 'btn sm danger', text: _t('settings.conn_rotate'), onclick: rotateToken})),
    st.tunnel === 'cloudflared' ? h('div', {class: 'small muted', style: 'margin-top:8px', text: _t('settings.conn_quick_warn')}) : null,
    h('div', {class: 'small muted', style: 'margin-top:6px'}, _t('settings.conn_local'), h('code', {text: st.local_mcp})));
}
// ── папки и доступ: правила «чтение и запись» (roots), «только чтение» (readonly_paths), «скрыта» (blocked_paths)
const MODES = [['rw', 'Чтение и запись'], ['ro', 'Только чтение'], ['hidden', 'Скрыта']];
const normHome = p => { const home = (S.st && S.st.home) || ''; p = (p || '').trim().replace(/\/+$/, '') || '/';
  return home && (p === '~' || p.startsWith('~/')) ? home + p.slice(1) : p; };
const isHome = p => normHome(p) === ((S.st && S.st.home) || '~');
function accessRules() {
  const f = S.form, def = new Set((S.st && S.st.default_blocked) || []);
  const out = [], seen = new Set();
  const add = (p, m) => { const k = normHome(p); if (seen.has(k)) return; seen.add(k); out.push({p, m}); };
  (f.roots || []).forEach(p => add(p, 'rw'));
  (f.readonly_paths || []).forEach(p => add(p, 'ro'));
  (f.blocked_paths || []).filter(p => !def.has(p)).forEach(p => add(p, 'hidden'));
  return out;
}
function setAccessRules(list) {
  const f = S.form, def = new Set((S.st && S.st.default_blocked) || []);
  f.roots = list.filter(r => r.m === 'rw').map(r => r.p);
  f.readonly_paths = list.filter(r => r.m === 'ro').map(r => r.p);
  f.blocked_paths = [...(f.blocked_paths || []).filter(p => def.has(p)), ...list.filter(r => r.m === 'hidden').map(r => r.p)];
  delete S.errors.roots; delete S.errors.readonly_paths; delete S.errors.blocked_paths;
  renderSettings();
}
// какое правило действует для пути (более точное важнее) — для подсказок
function ruleFor(p, rules) {
  const t = normHome(p);
  let best = null;
  for (const r of rules) {
    const k = normHome(r.p);
    if (t === k || t.startsWith(k === '/' ? '/' : k + '/')) if (!best || normHome(best.p).length < k.length) best = r;
  }
  return best;
}
function cardFiles(st) {
  const f = S.form;
  const rules = accessRules();
  const first = (f.roots || [])[0];
  const sorted = [...rules].sort((a, b) => normHome(a.p).localeCompare(normHome(b.p)));
  const inp = h('input', {type: 'text', placeholder: '~/Projects или /путь/к/папке'});
  const modeSel = h('select', {title: 'Доступ'}, MODES.map(([v, t]) => h('option', {value: v, text: t})));
  const add = () => {
    const p = inp.value.trim().replace(/(.)\/+$/, '$1');
    if (!p) { inp.focus(); return; }
    const list = rules.filter(r => normHome(r.p) !== normHome(p));
    list.push({p, m: modeSel.value});
    setAccessRules(list);
  };
  inp.addEventListener('keydown', e => { if (e.key === 'Enter') add(); });
  const rowsEl = sorted.map(r => {
    const sel = h('select', {title: 'Доступ для ' + r.p}, MODES.map(([v, t]) => h('option', {value: v, text: t, selected: r.m === v})));
    sel.addEventListener('change', () => setAccessRules(rules.map(x => x === r ? {p: x.p, m: sel.value} : x)));
    const parent = ruleFor(r.p, rules.filter(x => x !== r && normHome(x.p) !== normHome(r.p)));
    const sub = parent ? 'внутри ' + parent.p + ' (' + MODES.find(m => m[0] === parent.m)[1].toLowerCase() + ')' : '';
    return h('div', {class: 'root acc m-' + r.m},
      h('span', {class: 'p', title: r.p}, h('span', {text: r.p}),
        r.p === first ? h('span', {class: 'pill blue', style: 'margin-left:8px', title: 'Относительные пути ИИ-агент считает от этой папки', text: 'основная'}) : null,
        sub ? h('span', {class: 'sub', text: sub}) : null),
      sel,
      h('button', {class: 'btn xs ghost', title: 'Убрать правило', 'aria-label': 'Убрать правило', onclick: () => setAccessRules(rules.filter(x => x !== r))}, icon('x', 14)));
  });
  const anyOpen = rules.some(r => r.m !== 'hidden');
  const home = rules.find(r => isHome(r.p) && r.m !== 'hidden');
  const notes = [];
  if (!anyOpen) notes.push(h('div', {class: 'note bad small', text: 'Ни одна папка не открыта — ИИ-агент ничего не увидит. Без папок доступа нет вообще (это не «доступ ко всему»): добавь хотя бы одну.'}));
  else if (home) notes.push(h('div', {class: 'note small', text: 'Открыта вся домашняя папка' + (home.m === 'ro' ? ' (только чтение)' : '') + ', кроме секретов. Чтобы сузить доступ, убери ~ и добавь только нужные папки — или пометь лишние как «Скрыта».'}));
  else notes.push(h('div', {class: 'note ok small', text: 'Домашняя папка закрыта: ИИ-агент видит только папки из списка. Команды в песочнице — тоже (плюс система /usr, /etc только для чтения). Если сборке нужны программы из домашней папки, например ~/.nvm или ~/.cargo, открой их «Только чтение».'}));
  if (f.commands === 'full') notes.push(h('div', {class: 'note warn small', text: 'Команды сейчас «Без ограничений» — они видят и меняют всё, что доступно твоему пользователю, эти правила на них не действуют. Включи песочницу в карточке «Команды терминала».'}));
  if (f.read_only && anyOpen) notes.push(h('div', {class: 'note small', text: 'Изменения выключены — все папки сейчас работают как «Только чтение».'}));
  const def = (st.default_blocked || []);
  const rwCount = sorted.filter(r => r.m === 'rw').length;
  const roCount = sorted.filter(r => r.m === 'ro').length;
  const hidCount = sorted.filter(r => r.m === 'hidden').length;
  const statParts = [];
  if (rwCount) statParts.push('чтение и запись: ' + rwCount);
  if (roCount) statParts.push('только чтение: ' + roCount);
  if (hidCount) statParts.push('скрыто: ' + hidCount);
  const rulesSummary = 'Список папок и правил (' + sorted.length + (statParts.length ? ' · ' + statParts.join(', ') : '') + ')';
  if (S.filesOpen === undefined) S.filesOpen = sorted.length <= 4;
  const rulesDetails = h('details', {class: 'adv', open: !!S.filesOpen},
    h('summary', null, rulesSummary),
    h('div', {class: 'roots', style: 'margin-top:8px'}, rowsEl.length ? rowsEl : h('div', {class: 'small muted', text: 'Правил нет.'})));
  rulesDetails.addEventListener('toggle', () => { S.filesOpen = rulesDetails.open; });

  const allowAllBtn = h('button', {class: 'btn sm primary', type: 'button', text: 'Разрешить всё', onclick: () => {
    const next = rules.map(x => ({p: x.p, m: 'rw'}));
    f.read_only = false;
    setAccessRules(next);
    toast('Для всех папок выставлено «Чтение и запись» — нажми «Сохранить» внизу');
  }});
  const roAllBtn = h('button', {class: 'btn sm', type: 'button', text: 'Только чтение для всех', onclick: () => {
    setAccessRules(rules.map(x => ({p: x.p, m: 'ro'})));
    toast('Для всех папок выставлено «Только чтение» — нажми «Сохранить» внизу');
  }});

  return h('div', {class: 'card'}, h('h3', null, _t('settings.files_title')),
    h('div', {class: 'desc', text: 'Что ИИ-агент видит на компьютере. Всё, чего нет в списке, закрыто. Более точное правило важнее: можно открыть ~ на запись, а ~/Documents сделать «Только чтение» или «Скрыта».'}),
    h('div', {class: 'btns', style: 'margin:0 0 8px'}, allowAllBtn, roAllBtn),
    rulesDetails,
    h('div', {class: 'inline acc-add'}, inp, modeSel,
      h('button', {class: 'btn sm', text: 'Выбрать…', onclick: async () => { const p = await pickFolder(); if (p) { inp.value = p; inp.focus(); } }}),
      h('button', {class: 'btn sm primary', text: 'Добавить', onclick: add})),
    errOf('roots'), errOf('readonly_paths'), errOf('blocked_paths'),
    ...notes,
    def.length ? h('details', {class: 'adv'}, h('summary', null, 'Всегда скрыто (' + def.length + ') и настройки самого ncodex'),
      h('div', {class: 'small muted', style: 'margin:4px 0 6px', text: 'Ключи, пароли, профили браузеров и мессенджеров, конфиги Happ и туннелей. Их не видят ни файловые инструменты, ни команды в песочнице — даже внутри открытой папки.'}),
      h('div', {class: 'mono-list', text: def.join('\n')})) : null,
    row('ИИ-агент может изменять файлы', 'Перед каждым изменением — бэкап, любое можно откатить. Выключи, чтобы везде было только чтение.', toggle('read_only', true, renderSettings)),
    row('Подтверждать удаление файлов', 'Если включено, ИИ обязан сначала спросить у тебя разрешение перед delete_path.', toggle('confirm_delete')));
}
function cardCommandsWin(st) {
  const parts = [h('h3', null, _t('settings.cmd_title')), radio('commands', [
    ['full', _t('settings.cmd_on'), 'Команды выполняются в ' + (st.shell || 'PowerShell') + ' от твоего имени, как в обычном терминале. Песочницы на Windows нет — лучше подтверждать команды в клиенте ИИ.'],
    ['off', _t('settings.cmd_off'), 'Только файлы, без терминала.']])];
  if (S.form.commands === 'sandbox') parts.push(h('div', {class: 'note warn small', text: 'Песочница bwrap есть только в Linux — на Windows команды выключены, пока не выберешь «Включены».'}));
  if (S.form.commands === 'full') parts.push(
    row('Оболочка', 'auto — PowerShell 7 (pwsh), если установлен, иначе Windows PowerShell. Git Bash — если установлен Git для Windows.',
      selectIn('shell', [['auto', 'auto'], ['powershell', 'Windows PowerShell'], ['pwsh', 'PowerShell 7'], ['cmd', 'cmd.exe'], ['bash', 'Git Bash']])),
    row('Время на команду, секунд', 'По умолчанию и максимум. Cloudflare обрывает ответы дольше ~100 с — долгое ИИ-агент запускает в фоне.',
      numIn('command_timeout', 1, 3600), numIn('command_max_timeout', 5, 3600)),
    row('Лимит вывода команды, символов', 'По умолчанию 12 000 — экономит контекст и лимиты ИИ.', numIn('max_output_chars', 2000, 2000000)),
    row('Умный фильтр логов сборки/тестов', 'Сжимает длинные логи (>6 КБ) в ошибки + итог, а полный лог сохраняет в data/state/cmd_logs/.', toggle('compact_cmd_output')),
    row('Интернет для команд через Happ', 'Выдать командам http_proxy/https_proxy от Happ — если npm, git, pip без VPN не работают.', toggle('commands_use_proxy')));
  return h('div', {class: 'card'}, parts);
}
function cardCommands(st) {
  if (st.is_windows) return cardCommandsWin(st);
  const sb = st.sandbox || {};
  const parts = [h('h3', null, _t('settings.cmd_title')), radio('commands', [
    ['sandbox', _t('settings.cmd_sandbox'), 'Видят те же папки, что и ИИ-агент (по правилам выше), систему — только для чтения; секреты скрыты; sudo не работает.'],
    ['full', _t('settings.cmd_full'), 'Как в обычном терминале, от твоего имени. Лучше подтверждать команды в клиенте ИИ.'],
    ['off', _t('settings.cmd_off'), 'Только файлы, без терминала.']])];
  if (S.form.commands === 'sandbox' && st.command_mode === 'sandbox')
    parts.push(sb.ok ? h('div', {class: 'note ok small', text: '✓ песочница bwrap работает'})
      : h('div', {class: 'note bad small', text: '× песочница не работает: ' + (sb.why || '?')}));
  if (S.form.commands !== 'off') parts.push(
    row('Время на команду, секунд', 'По умолчанию и максимум. Cloudflare обрывает ответы дольше ~100 с — долгое ИИ-агент запускает в фоне.',
      numIn('command_timeout', 1, 3600), numIn('command_max_timeout', 5, 3600)),
    row('Интернет для команд через Happ', 'Выдать командам http_proxy/https_proxy от Happ — если npm, git, pip без VPN не работают.', toggle('commands_use_proxy')));
  return h('div', {class: 'card'}, parts);
}
function _overlayStatusBadge(ov) {
  if (!ov) return h('div', {class: 'note small', text: _t('settings.overlay_win_only')});
  const stMap = {
    active: ['green', _t('common.active')],
    thinking: ['blue', _L('ИИ думает…', 'AI thinking…')],
    aborted: ['red', _L('Перехват: ', 'Aborted: ') + (ov.abort_reason || _t('common.stop'))],
    hidden: [ov.enabled ? 'green' : '', ov.enabled ? _L('Готов (в простое · 0% CPU)', 'Ready (idle · 0% CPU)') : _t('common.off')],
  };
  const [tone, label] = stMap[ov.state] || ['', ov.state || '—'];
  const eng = ov.backend === 'rust' ? 'Rust Native' : 'Python Fallback';
  const hz = ov.refresh_hz ? `${ov.refresh_hz} Hz` : '';
  const fps = ov.state !== 'hidden' && ov.fps ? `${ov.fps} fps` : '';
  const ms = ov.last_render_ms ? `${ov.last_render_ms} ms` : '';
  const wda = ov.window_ready ? (ov.wda_ok ? _L('скрыт от скриншотов', 'hidden from captures') : _L('виден на скриншотах', 'visible in captures')) : _t('settings.plugins_on_demand');
  const meta = [eng, hz, fps, ms, wda].filter(Boolean).join(' · ');
  const stopBtn = (ov.state === 'active' || ov.state === 'thinking')
    ? h('button', {class: 'btn xs danger', type: 'button', text: _t('common.stop'), onclick: async () => {
        try { const r = await api('/api/win_overlay/abort', {}); if (r.status) { S.ovStatus = r.status; _patchOverlayStatus(); } }
        catch (e) { toast(e.message, true); }
      }})
    : null;
  return h('div', {id: 'ov-status-bar', class: 'btns', style: 'margin:0 0 10px;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap'},
    h('div', {class: 'btns', style: 'align-items:center;gap:8px;margin:0'},
      h('span', {class: 'pill' + (tone ? ' ' + tone : ''), text: label}),
      h('span', {class: 'small muted', text: meta})),
    stopBtn);
}
function _patchOverlayStatus() {
  const el = $('#ov-status-bar');
  if (el && S.ovStatus) el.replaceWith(_overlayStatusBadge(S.ovStatus));
}
function _ensureOverlayPoll() {
  if (S._ovTimer) return;
  S._ovTimer = setInterval(async () => {
    const visible = S.tab === 'settings' && S.settingsTab === 'system' && $('#ov-status-bar');
    if (!visible) return;
    try {
      const r = await api('/api/win_overlay/status', {});
      if (r && r.status) { S.ovStatus = r.status; _patchOverlayStatus(); }
    } catch (_) {}
  }, 1000);
}
function cardWinOverlay(st) {
  const f = S.form;
  const on = f.win_overlay !== false;
  if (!S.ovStatus && st.overlay_status) S.ovStatus = st.overlay_status;
  _ensureOverlayPoll();
  const runDemo = async () => {
    try {
      const r = await api('/api/win_overlay/demo', {});
      if (r.status) { S.ovStatus = r.status; _patchOverlayStatus(); }
      toast(r.started ? 'Демо Rust-оверлея запущено (4 сек)' : 'Демо уже идёт…');
    } catch (e) { toast(e.message, true); }
  };
  const clearOv = async () => {
    try {
      const r = await api('/api/win_overlay/clear', {});
      if (r.status) { S.ovStatus = r.status; _patchOverlayStatus(); }
      toast('Подсказки оверлея очищены');
    } catch (e) { toast(e.message, true); }
  };
  const parts = [
    h('h3', null, _t('settings.overlay_title')),
    h('div', {class: 'desc', text: on
      ? _L('Нативный Rust-оверлей 60–144 fps (0% нагрузки на Python Ncodex): режим двух курсоров (твоя мышь остаётся на месте при UIA/PostMessage, а при аппаратном клике мгновенно возвращается), липкая сессия без мигания, подсветка кнопок, векторные стрелки и координатная сетка.',
           'Native Rust 60–144 fps click-through overlay (0% Python overhead): dual-cursor mode (keeps your physical mouse untouched on UIA/PostMessage and restores instantly on hardware clicks), sticky flicker-free sessions, highlights, arrows, and coordinate grid.')
      : _L('Полностью выключен: процесс оверлея не запускается, а все инструкции и параметры оверлея убраны из контекста ИИ (0 лишних токенов). Управление окнами продолжает работать в чистом быстром режиме.',
           'Completely disabled: overlay process does not launch and all overlay docs/params are stripped from AI context (0 extra tokens). Window control remains available in fast headless mode.')}),
    on ? _overlayStatusBadge(S.ovStatus || st.overlay_status) : h('div', {class: 'note small', text: _L('Выключено · 0 процессов · 0 токенов оверлея в контексте ИИ (если только что переключил — нажми «Сохранить»).', 'Disabled · 0 processes · 0 overlay tokens in AI context (click Save if just toggled).')}),
    row(_t('settings.overlay_toggle'), on
      ? _L('Отдельный неоновый курсор ИИ, рамка активного монитора, клики и статус-панель сверху.', 'Dedicated neon AI cursor, active monitor border, click ripples, and top status pill.')
      : _L('Выключен полностью: ни визуала, ни подсказок, ни инструкций для ИИ.', 'Fully off: no visuals, hints, or AI instructions.'),
      toggle('win_overlay', false, renderSettings)),
  ];
  if (on) {
    parts.push(
      row(_t('settings.overlay_mode'), _L('В режиме «Два курсора» приоритет у UIA/фонового ввода + мгновенный возврат мыши. В «Только подсказки» ИИ ничего не нажимает.', 'Dual-cursor prioritizes UIA/background input with instant mouse restore. Guide mode draws hints only with no clicks.'),
        selectIn('win_control_mode', [
          ['control', _t('settings.overlay_mode_dual')],
          ['guide', _t('settings.overlay_mode_guide')],
        ])),
      row(_t('settings.overlay_speed'), _L('Кривая Безье считается в Rust на частоте монитора (60–144 Hz).', 'Bezier motion is computed in Rust at native monitor refresh rate (60–144 Hz).'),
        selectIn('win_mouse_speed', [
          ['turbo', _t('settings.overlay_speed_turbo')],
          ['fast', _t('settings.overlay_speed_fast')],
          ['normal', _t('settings.overlay_speed_normal')],
          ['smooth', _t('settings.overlay_speed_smooth')],
          ['instant', _t('settings.overlay_speed_instant')],
        ])),
      row(_t('settings.overlay_idle'), _L('Курсор ИИ мягко переходит в статус «ИИ думает…» между шагами и прячется сам после этой паузы (3–120 с).', 'Smoothly switches to an idle "thinking" state between steps and auto-hides after this timeout (3–120 s).'),
        numIn('win_overlay_idle_sec', 3, 120)),
      row(_t('settings.overlay_guard'), _L('Глобально работает 2×Esc и Pause/Break (без ложных срабатываний от твоей мыши); дёрг мыши отслеживается только во время drag.', 'Global 2×Esc and Pause/Break emergency stop (no false triggers from moving your mouse); jerk detection runs only during drag.'),
        toggle('win_takeover_guard')),
      h('div', {class: 'btns', style: 'margin-top:10px'},
        h('button', {class: 'btn sm primary', type: 'button', text: _t('settings.overlay_demo'), onclick: runDemo}),
        h('button', {class: 'btn sm', type: 'button', text: _t('settings.overlay_clear'), onclick: clearOv}))
    );
  }
  return h('div', {class: 'card'}, parts);
}
function cardScreen(st) {
  const f = S.form, on = f.screen !== 'off', deps = (st.screen && st.screen.deps) || {};
  const inp = h('input', {type: 'checkbox', checked: on});
  inp.addEventListener('change', () => { f.screen = inp.checked ? 'on' : 'off'; renderSettings(); });
  const parts = [h('h3', null, _t('screen.title')),
    h('div', {class: 'desc', text: _L('Невидимый отдельный рабочий стол, как у Codex: ИИ-агент открывает там программы и страницы, видит их и управляет мышью и клавиатурой, а тебе ничего не мешает. Смотреть и забирать управление — во вкладке «Экран».', 'A separate hidden desktop where the AI opens apps and pages, sees screenshots, and uses mouse/keyboard without touching yours. View or take control in the Screen tab.')}),
    row(_t('screen.title'), on
      ? _L('Программы с окнами из команд тоже открываются там, а не у тебя.', 'GUI programs launched by commands also open there instead of on your screen.')
      : _L('Выключен: инструментов экрана нет, окна из команд открываются у тебя.', 'Disabled: screen tools are hidden and GUI apps open on your normal desktop.'),
      h('label', {class: 'switch', dataset: {key: 'screen'}}, inp, h('span')))];
  if (f.commands === 'off') parts.push(h('div', {class: 'note warn small', text: _L('Экрану нужны команды терминала — сейчас они выключены.', 'Agent screen requires terminal commands, which are currently disabled.')}));
  if (on) parts.push(
    row(_L('Размер экрана', 'Screen resolution'), _L('Больше — больше помещается, но снимки тяжелее. Новый размер — после перезапуска экрана.', 'Higher resolution fits more content but produces larger screenshots.'),
      selectIn('screen_size', ((st.screen_sizes) || ['1280x800']).map(v => [v, v.replace('x', '×')]))),
    row(_L('Снимки для ИИ-агента', 'Send screenshots to AI'), _L('Прикладывать картинку экрана к ответам. Если клиент их не показывает или путается — выключи: останется распознанный текст с координатами.', 'Attach screen images to tool responses. Turn off for OCR text with coordinates only.'), toggle('screen_images')),
    row(_L('Звук программ агента', 'Agent app audio'), _L('По умолчанию выключен, чтобы ничего внезапно не заиграло.', 'Disabled by default so background apps stay silent.'), toggle('screen_sound')),
    row(_L('Браузер для страниц', 'Browser for pages'), _L('auto — первый найденный (Firefox, Chromium…). У агента свой профиль: твои вкладки, пароли и куки он не видит.', 'auto picks the first available browser with an isolated profile (your tabs, cookies, and passwords stay private).') +
      (deps.browser ? ' · ' + deps.browser : ''), textIn('screen_browser', 'auto', 160)));
  if (on && f.commands !== 'off' && !deps.xvfb) {
    const cmd = 'sudo pacman -S --needed ' + (st.screen_pkgs || '');
    parts.push(h('div', {class: 'note bad small'}, 'Нужен Xvfb: ', h('code', {text: cmd}), ' ',
      h('button', {class: 'btn xs', text: 'Копировать', onclick: () => copyText(cmd, 'Команда скопирована')})));
  }
  return h('div', {class: 'card'}, parts);
}
function proxyRow(key, label, hint, autoText) {
  key = key || 'proxy';
  const f = S.form;
  const cur = f[key] || 'auto';
  const mode = ['auto', 'off'].includes(cur) ? cur : 'custom';
  const sel = h('select', {dataset: {key}}, [['auto', autoText || 'найти прокси Happ'], ['off', 'напрямую'], ['custom', 'свой адрес']]
    .map(([v, t]) => h('option', {value: v, text: t, selected: v === mode})));
  sel.addEventListener('change', () => { f[key] = sel.value === 'custom' ? 'socks5://127.0.0.1:10808' : sel.value; renderSettings(); });
  const ctl = [sel];
  if (mode === 'custom') ctl.push(bindInput(h('input', {type: 'text', value: cur, style: 'width:230px'}), key, v => v.trim()));
  return row(label || 'Прокси для ngrok', hint || 'Через что ngrok выходит в интернет. Happ по умолчанию: SOCKS5 127.0.0.1:10808, HTTP 10809.', ...ctl);
}
function cardTunnel(st) {
  const t = S.form.tunnel;
  const curActive = (st && st.tunnel) || t;
  const quickSwitch = async (target, label) => {
    try {
      await api('/api/config', {changes: {tunnel: target}});
      S.form.tunnel = target;
      if (S.base) S.base.tunnel = target;
      toast('Переключаю туннель на ' + label + '…');
      setTimeout(() => loadState().catch(() => {}), 800);
    } catch (e) { toast(e.message, true); }
  };
  const quickBar = h('div', {class: 'btns', style: 'margin:0 0 10px;align-items:center'},
    h('span', {class: 'small muted', text: 'Быстрое переключение:'}),
    h('button', {class: 'btn sm' + (curActive === 'ngrok' ? ' primary' : ''), type: 'button', text: 'ngrok', onclick: () => quickSwitch('ngrok', 'ngrok')}),
    h('button', {class: 'btn sm' + (curActive === 'cloudflared' ? ' primary' : ''), type: 'button', text: 'Cloudflare Tunnel', onclick: () => quickSwitch('cloudflared', 'Cloudflare quick tunnel')}));
  const parts = [h('h3', null, _t('settings.tunnel_title')), quickBar, radio('tunnel', [
    ['cloudflared', 'Cloudflare quick tunnel', 'Без регистрации; адрес новый при каждом запуске.'],
    ['ngrok', 'ngrok', 'Бесплатный аккаунт, постоянный адрес, умеет ходить через прокси Happ.'],
    ['relay', 'Свой сервер (Render)', 'Постоянный адрес на бесплатном хостинге. Компьютер сам подключается к серверу — в том числе через прокси Happ.'],
    ['cloudflared-token', 'Свой Cloudflare Tunnel', 'Нужен домен в Cloudflare; постоянный адрес.'],
    ['none', 'Без туннеля', 'Только для программ на этом компьютере — облачные ИИ не достучатся.']])];
  if (t === 'cloudflared' || t === 'cloudflared-token')
    parts.push(row('Протокол cloudflared', 'http2 (TCP 7844) надёжнее через VPN, quic — по UDP.',
      selectIn('cloudflared_protocol', [['http2', 'http2'], ['quic', 'quic'], ['auto', 'auto']])));
  if (t === 'cloudflared-token') parts.push(
    secretRow('cloudflared_token', 'Токен туннеля', 'Cloudflare Zero Trust → Networks → Tunnels → твой туннель. Сервис: http://127.0.0.1:' + (S.form.port || 8765)),
    row('Публичный адрес', 'Например https://pc.example.com — его ncodex покажет как адрес MCP.', textIn('public_url', 'https://…')));
  if (t === 'ngrok') parts.push(
    secretRow('ngrok_authtoken', 'Authtoken ngrok', 'dashboard.ngrok.com → Your Authtoken' + (S.form.ngrok_authtoken_found ? ' (уже найден в конфиге ngrok)' : '')),
    row('Домен ngrok', 'dashboard.ngrok.com → Domains — бесплатный постоянный адрес. Пусто — случайный.', textIn('ngrok_domain', 'name.ngrok-free.app')),
    proxyRow());
  if (t === 'relay') parts.push(...relayRows());
  if (t === 'cloudflared') parts.push(h('div', {class: 'note small'},
    'Если в Happ для Cloudflare стоит «напрямую» (direct: trycloudflare.com, argotunnel.com, cftunnel.com), quick tunnel работает и без режима TUN. ',
    h('a', {href: '#', text: 'Проверить сеть', onclick: e => { e.preventDefault(); checkNet(); }})));
  else if (t !== 'relay') parts.push(h('div', {class: 'small'}, h('a', {href: '#', text: 'Проверить сеть и Happ', onclick: e => { e.preventDefault(); checkNet(); }})));
  parts.push(h('div', {id: 'net-result'}, S.net ? netView(S.net) : null));
  return h('div', {class: 'card'}, parts);
}
function relayRows() {
  if (!S.relay && !S.relayLoading) {
    S.relayLoading = true;
    api('/api/relay', {}).then(d => { S.relay = d; }).catch(e => { S.relay = {error: e.message}; })
      .finally(() => { S.relayLoading = false; renderSettings(); });
  }
  const R = S.relay || {};
  const shown = !!S.relayShow;
  const secret = h('code', {class: 'relay-secret', text: R.secret ? (shown ? R.secret : '•'.repeat(20)) : (R.error || '…')});
  const copySecret = () => copyText(R.secret, 'Секрет скопирован — вставь его в Render как RELAY_SECRET');
  const openFiles = async () => {
    let r = null;
    try { r = await api('/api/relay/open', {}); } catch (e) { /* ниже */ }
    if (!r || !r.ok) modal('Файлы сервера', [h('div', {text: 'Открой эту папку в файловом менеджере:'}), h('pre', {text: (r && r.path) || R.files || ''})]);
  };
  const guide = h('details', {class: 'adv', open: S.relayGuideOpen ?? !S.base.relay_url},
    h('summary', null, 'Как поднять сервер на Render — бесплатно, минут 10'),
    h('ol', {class: 'steps small'},
      h('li', null, 'Зарегистрируйся на ', h('a', {href: 'https://github.com/new', target: '_blank', text: 'github.com'}),
        ' и создай репозиторий: имя ', h('code', {text: 'ncodex-relay'}), ', можно Private → Create repository.'),
      h('li', null, 'В репозитории нажми «uploading an existing file» и перетащи все файлы (сами файлы, не папку) из ',
        h('a', {href: '#', text: 'папки с файлами сервера', onclick: e => { e.preventDefault(); openFiles(); }}), ' → Commit changes.'),
      h('li', null, 'Зайди на ', h('a', {href: 'https://dashboard.render.com/', target: '_blank', text: 'render.com'}),
        ' (вход через GitHub) → New → Blueprint → выбери ', h('code', {text: 'ncodex-relay'}), '. В поле RELAY_SECRET вставь ',
        h('a', {href: '#', text: 'секрет', onclick: e => { e.preventDefault(); copySecret(); }}),
        ' → Deploy Blueprint. Если поле не появилось — сервис → Environment → Add Environment Variable.'),
      h('li', null, 'Когда сервис станет Live, скопируй его адрес (вида https://ncodex-relay.onrender.com), вставь выше и нажми «Сохранить».'),
      h('li', null, 'Нажми «Ссылка MCP» и обнови подключение в ИИ-клиенте — последний раз: этот адрес больше не меняется.')),
    h('div', {class: 'note small', text: 'Бесплатный Render засыпает, если к нему 15 минут никто не обращается. Пока ncodex запущен, он будит сервер сам; когда компьютер выключен, ИИ-клиент получит ответ «компьютер не в сети».'}));
  guide.addEventListener('toggle', () => { S.relayGuideOpen = guide.open; });
  const check = h('button', {class: 'btn sm', text: 'Проверить сервер', disabled: !S.form.relay_url, onclick: checkRelay});
  const urlIn = textIn('relay_url', 'https://….onrender.com', 280);
  urlIn.addEventListener('input', () => { check.disabled = !S.form.relay_url; });
  return [
    row('Адрес сервера', 'Адрес сервиса из Render, вида https://ncodex-relay.onrender.com', urlIn),
    row('Секрет', 'Тот же, что RELAY_SECRET в Render. Никому его не показывай.', secret,
      h('button', {class: 'btn xs', text: shown ? 'Скрыть' : 'Показать', disabled: !R.secret, onclick: () => { S.relayShow = !shown; renderSettings(); }}),
      h('button', {class: 'btn xs', text: 'Скопировать', disabled: !R.secret, onclick: copySecret}),
      h('button', {class: 'btn xs ghost', text: 'Новый…', disabled: !R.secret, onclick: rotateRelaySecret})),
    proxyRow('proxy', 'Прокси для связи с сервером', 'Через что ncodex подключается к своему серверу: auto — через прокси Happ, если он запущен, иначе напрямую.'),
    h('div', {class: 'set-row'}, h('div', {class: 'lab'}, h('div', {text: 'Проверка'}),
      h('div', {class: 'hint', text: 'Отвечает ли сервер, подходит ли секрет и подключён ли к нему этот компьютер.'})),
      h('div', {class: 'ctl'}, check)),
    h('div', {id: 'relay-result'}, S.relayCheck ? relayView(S.relayCheck) : null),
    guide];
}
function relayView(d) {
  if (d.busy) return h('div', {class: 'note small'}, h('span', {class: 'spin'}), ' проверяю сервер (если бесплатный Render спит — до минуты)…');
  if (d.error) return h('div', {class: 'note bad small', text: d.error});
  const bad = d.lines.some(([lvl]) => lvl === 'bad');
  return h('div', {class: 'note small' + (bad ? ' warn' : '')}, d.lines.map(([lvl, text]) =>
    h('div', null, (lvl === 'ok' ? '✓ ' : lvl === 'warn' ? '! ' : '× ') + text)));
}
async function checkRelay() {
  S.relayCheck = {busy: true};
  const show = () => { const b = $('#relay-result'); if (b) b.replaceChildren(relayView(S.relayCheck)); };
  show();
  try { S.relayCheck = await api('/api/relay/check', {url: S.form.relay_url || ''}); } catch (e) { S.relayCheck = {error: e.message}; }
  show();
}
async function rotateRelaySecret() {
  if (!(await confirmBox('Новый секрет?', 'Компьютер перестанет подключаться к серверу, пока ты не вставишь новый секрет в Render (сервис → Environment → RELAY_SECRET → Save).', 'Создать новый', true))) return;
  try { S.relay = Object.assign({}, S.relay, await api('/api/relay/rotate', {})); S.relayShow = true; toast('Новый секрет создан — скопируй его в Render', false, 6000); }
  catch (e) { toast(e.message, true); }
  renderSettings();
}
async function checkNet() {
  const box = $('#net-result');
  if (box) box.replaceChildren(h('div', {class: 'note small'}, h('span', {class: 'spin'}), ' проверяю сеть (до 15 секунд)…'));
  try { S.net = await api('/api/detect'); } catch (e) { S.net = {error: e.message}; }
  const b = $('#net-result');
  if (b) b.replaceChildren(netView(S.net));
}
function netView(d) {
  if (d.error) return h('div', {class: 'note bad small', text: d.error});
  const line = (ok, text) => h('div', null, ok === null ? '• ' : ok ? '✓ ' : '× ', text);
  const direct = !d.cf_edge && !d.cf_api;
  const RULE = 'правило «напрямую» (direct) для trycloudflare.com, argotunnel.com, cftunnel.com и IP 198.41.192.0/24, 198.41.200.0/24';
  const verdict = direct
    ? (d.tun.length ? 'Cloudflare доступен (через TUN Happ или по правилу «напрямую») — quick tunnel должен подключаться.'
      : 'Cloudflare доступен напрямую — quick tunnel должен подключаться.')
    : d.tun.length
      ? 'Через TUN Happ Cloudflare не отвечает. Если без VPN Cloudflare у тебя открывается — добавь в Happ ' + RULE + '. Иначе выбери ngrok.'
      : d.socks || d.http
        ? 'Без VPN Cloudflare недоступен, а cloudflared не умеет ходить через прокси Happ. Включи в Happ режим TUN (без правила «напрямую» для Cloudflare) — или выбери ngrok: он работает через прокси Happ.'
        : 'Cloudflare недоступен: проверь интернет (или включи Happ, если без него Cloudflare заблокирован).';
  return h('div', {class: 'note small' + (direct ? '' : ' warn')},
    h('div', {style: 'font-weight:550;margin-bottom:4px', text: verdict}),
    line(!d.cf_edge, 'Cloudflare edge (TCP 7844) напрямую: ' + (d.cf_edge ? 'нет связи — ' + d.cf_edge : 'доступен')),
    line(!d.cf_api, 'api.trycloudflare.com напрямую: ' + (d.cf_api ? 'нет связи — ' + d.cf_api : 'доступен')),
    line(null, d.tun.length ? 'TUN: ' + d.tun.join(', ') + (d.via_tun ? ' — интернет идёт через него' : '') : 'TUN-интерфейса нет (Happ в режиме прокси или выключен)'),
    line(!!(d.socks || d.http), 'Прокси Happ: ' + ([d.socks, d.http].filter(Boolean).join(', ') || 'не найден на стандартных портах')),
    line(!!d.cloudflared, 'cloudflared: ' + (d.cloudflared || 'не установлен — ' + (S.st && S.st.is_windows ? 'winget install --id Cloudflare.cloudflared' : 'sudo pacman -S cloudflared'))),
    line(d.ngrok ? true : null, 'ngrok: ' + (d.ngrok ? d.ngrok + (d.ngrok_token ? ', authtoken есть' : ', нет authtoken') : 'не установлен')));
}
function cardWindow(st) {
  const svc = st.service || {};
  const auto = h('input', {type: 'checkbox', checked: !!svc.enabled, disabled: !svc.systemd});
  auto.addEventListener('change', () => setAutostart(auto.checked, auto));
  const theme = h('select', null, [['dark', _t('settings.theme_dark')], ['light', _t('settings.theme_light')], ['auto', _t('settings.theme_system')]].map(([v, t]) =>
    h('option', {value: v, text: t, selected: (localStorage.getItem('ncodex-theme') || 'dark') === v})));
  theme.addEventListener('change', () => { localStorage.setItem('ncodex-theme', theme.value); applyTheme(); });
  const curPreset = localStorage.getItem('ncodex-preset') || 'antigravity';
  const presets = [
    ['antigravity', _t('settings.preset_antigravity', null, 'Antigravity'), '#0f0f11', '#6e9ef8'],
    ['codex', _t('settings.preset_codex', null, 'Codex'), '#0c0c0d', '#e4e4e7'],
    ['claude', _t('settings.preset_claude', null, 'Claude Code'), '#161513', '#d97757'],
  ];
  const presetGrid = h('div', {class: 'preset-grid'});
  const presetBtns = presets.map(([id, lbl, bgCol, acCol]) => h('button', {
    type: 'button',
    class: 'preset-chip' + (curPreset === id ? ' active' : ''),
    dataset: {presetId: id},
    onclick: () => {
      localStorage.setItem('ncodex-preset', id);
      applyTheme();
      presetBtns.forEach(b => b.classList.toggle('active', b.dataset.presetId === id));
    },
  },
    h('span', {class: 'preset-sw'},
      h('i', {style: 'background:' + bgCol}),
      h('i', {style: 'background:' + acCol})
    ),
    h('span', {text: lbl})
  ));
  presetGrid.replaceChildren(...presetBtns);
  return h('div', {class: 'card'}, h('h3', null, _t('settings.win_title')),
    row(_t('settings.win_autostart'), !svc.systemd ? 'systemd недоступен.' : svc.enabled
      ? 'ncodex стартует при входе в систему и работает, даже когда окно закрыто.'
      : 'Сейчас ncodex работает, пока открыто окно или терминал.', h('label', {class: 'switch'}, auto, h('span'))),
    row(_t('settings.win_notify'), 'Когда меняется адрес и когда ИИ-агент пишет тебе.', toggle('notify')),
    row(_t('settings.win_start_url'), 'Какой чат или сайт открывать слева в окне ncodex (по умолчанию сохраняется последний URL).', textIn('notion_url', 'https://www.notion.so/', 220)),
    proxyRow('gui_proxy', _t('settings.win_proxy'), 'Авто: если Happ в режиме TUN — напрямую, иначе через его прокси (SOCKS5 10808). Применится после перезапуска окна.', 'авто (TUN или Happ)'),
    row(_t('settings.win_close'), 'Если ncodex запущен самим окном (без автозапуска).', selectIn('gui_close', [['ask', _t('settings.win_close_ask')], ['stop', _t('settings.win_close_stop')], ['background', _t('settings.win_close_bg')]])),
    row(_t('settings.win_theme'), null, theme),
    row(_t('settings.preset_label', null, 'Visual preset'), _t('settings.preset_hint', null, 'Applies instantly across UI and 3D canvases.'), presetGrid));
}
async function setAutostart(enable, el) {
  const svc = S.st.service || {};
  if (enable && !svc.this_is_service) {
    const ok = await confirmBox('Работать в фоне?', (S.st.is_windows ? 'ncodex перезапустится в фоне (без окна) и будет стартовать при входе в Windows.' : 'ncodex перезапустится как фоновая служба systemd и будет стартовать при входе в систему.') +
      (S.st.tunnel === 'cloudflared' ? ' Адрес quick tunnel при этом сменится — ссылку в ИИ-клиенте нужно будет обновить.' : ''), 'Включить');
    if (!ok) { el.checked = false; return; }
  }
  try {
    const r = await api('/api/autostart', {enable});
    toast(r.handover ? 'Переезжаю в фоновую службу…' : enable ? 'Автозапуск включён' : 'Автозапуск выключен');
    refreshSoon();
  } catch (e) { el.checked = !enable; toast(e.message, true); }
}
function listArea(key, rows, ph) {
  const ta = h('textarea', {rows, value: (S.form[key] || []).join('\n'), placeholder: ph || '', style: 'width:100%;font-family:var(--mono);font-size:12.5px', spellcheck: 'false'});
  ta.addEventListener('input', () => { S.form[key] = ta.value.split('\n').map(s => s.trim()).filter(Boolean); updateSaveBar(); });
  return ta;
}
function cardAdvanced(st) {
  return h('div', {class: 'card'}, h('details', {class: 'adv', open: S.advOpen || null,
    ontoggle: e => { S.advOpen = e.target.open; }}, h('summary', null, _t('settings.adv_title')),
    h('div', {class: 'set-col'}, h('div', {class: 'lab'}, 'Только для команд, чтение', h('div', {class: 'hint', text: 'По одному на строку. Пути, которые видят только команды в песочнице (не файловые инструменты), — если домашняя папка закрыта, а программам нужны, например, ~/.nvm, ~/.local/bin или ~/.gitconfig. По умолчанию пусто. Не добавляй сюда файлы с токенами.'})),
      listArea('sandbox_readable', 3, '~/.nvm\n~/.local/bin'), errOf('sandbox_readable')),
    h('div', {class: 'set-col'}, h('div', {class: 'lab'}, 'Кэши, куда командам можно писать', h('div', {class: 'hint', text: 'Даже если папка открыта только для чтения. Закрытые папки этот список не открывает.'})),
      listArea('sandbox_writable', 4)),
    row('Лимит вывода, символов', 'Сколько текста результата отдавать ИИ-агенту за раз.', numIn('max_output_chars', 2000, 2000000)),
    row('Хранить бэкапы, дней', '0 — хранить всегда.', numIn('keep_changes_days', 0, 3650)),
    row('Порт сервера', 'Вступит в силу после перезапуска.', numIn('port', 1024, 65535)),
    row('Порт панели', '0 — порт сервера + 1. После перезапуска.', numIn('ui_port', 0, 65535)),
    h('div', {class: 'small muted', style: 'margin-top:8px'}, 'Файл настроек: ', h('code', {text: st.config_path}))));
}
function cardService(st) {
  const svc = st.service || {};
  return h('div', {class: 'card'}, h('h3', null, _t('settings.svc_title')),
    h('div', {class: 'kv'}, h('div', {text: _t('settings.svc_version')}), h('div', {text: 'ncodex ' + st.version}),
      h('div', {text: _t('settings.svc_host')}), h('div', {text: st.host + ' · ' + st.os}),
      h('div', {text: _t('settings.svc_proc')}), h('div', {text: 'pid ' + st.pid + (svc.this_is_service ? (st.is_windows ? ' · background' : ' · service') : svc.gui_child ? ' · desktop app' : '')})),
    st.restart_pending ? h('div', {class: 'note warn small', text: _t('settings.svc_restart')}) : null,
    h('div', {class: 'btns', style: 'margin-top:10px'},
      h('button', {class: 'btn sm', id: 'doc-btn', text: _t('settings.svc_diag'), onclick: runDoctor}),
      h('button', {class: 'btn sm', text: _t('settings.svc_restart'), onclick: restartApp}),
      h('button', {class: 'btn sm danger', text: _t('settings.svc_stop'), onclick: stopApp})),
    h('div', {id: 'doctor-out'}, S.doctor ? h('pre', {text: S.doctor}) : null));
}
async function saveSettings() {
  const ch = changedKeys();
  try {
    const r = await api('/api/config', {changes: ch});
    const notes = [];
    if (r.tunnel_restarted) notes.push('туннель переподключается');
    if (r.restart_needed) notes.push('порт сменится после перезапуска');
    if (r.tools_changed) notes.push('переподключи ncodex в ИИ-клиенте, чтобы обновился список инструментов');
    if (r.screen_note) notes.push(r.screen_note);
    toast(_t('common.saved') + (notes.length ? ': ' + notes.join('; ') : ''), false, 6000);
    S.form = null; S.errors = {}; S.secrets = {}; S.relay = null; S.relayCheck = null;
    await loadState(false);
    renderSettings();
  } catch (e) {
    S.errors = (e.data && e.data.errors) || {};
    toast(e.message, true);
    renderSettings();
  }
}
async function restartTunnel() {
  try { await api('/api/tunnel/restart', {}); toast('Переподключаю туннель…'); } catch (e) { toast(e.message, true); }
}
async function rotateToken() {
  if (!(await confirmBox('Сменить токен?', 'Старая ссылка сразу перестанет работать — ссылку в ИИ-клиентах нужно будет обновить.', 'Сменить', true))) return;
  try { await api('/api/token/rotate', {}); toast('Токен сменён — скопируй новую ссылку и обнови подключение в ИИ-клиентах', false, 6000); S.form = null; await loadState(false); renderSettings(); }
  catch (e) { toast(e.message, true); }
}
async function runDoctor() {
  const b = $('#doc-btn');
  if (b) { b.disabled = true; b.textContent = 'Проверяю… (до минуты)'; }
  try { S.doctor = (await api('/api/doctor', {})).text; } catch (e) { S.doctor = e.message; }
  const out = $('#doctor-out');
  if (out) out.replaceChildren(h('pre', {text: S.doctor}));
  if (b) { b.disabled = false; b.textContent = 'Диагностика'; }
}
async function restartApp() {
  if (!(await confirmBox('Перезапустить ncodex?', 'Секунд на пять ИИ-агент потеряет связь с компьютером.' +
    (S.st.tunnel === 'cloudflared' ? ' У quick tunnel будет новый адрес.' : ''), 'Перезапустить'))) return;
  try { await api('/api/restart', {}); setConn(false, 'ncodex перезапускается…'); } catch (e) { toast(e.message, true); }
}
async function stopApp() {
  if (!(await confirmBox('Остановить ncodex?', 'ИИ-агент потеряет доступ к компьютеру, пока ncodex снова не запустят.', 'Остановить', true))) return;
  try { await api('/api/shutdown', {}); setConn(false, 'ncodex остановлен.'); } catch (e) { toast(e.message, true); }
}

