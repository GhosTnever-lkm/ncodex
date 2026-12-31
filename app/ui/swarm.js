'use strict';

// ── Рой агентов (Swarm UI + отдельная 3D-паутина роя) ──
const SWARM_UI = (() => {
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  let state = {enabled: false, goal: '', agents: [], tasks: [], locks: [], build_lock: null, messages: [], reports: [], events: []};
  let demoMode = false;
  let lastEvId = 0;

  const W = {
    nodes: new Map(), edges: [], pulses: [],
    subagents: [], subPos: new Map(), railRect: null,
    layout: 'ring', // 'ring' | 'tree'
    showAll: false,
    hideInactive: true,
    rotY: 0, rotX: 0, zoom: 1.0, targetZoom: 1.0, autoOrbit: false, visible: false, raf: 0,
    drag: false, lx: 0, ly: 0, mx: -999, my: -999, hover: null, lastTs: 0,
    cw: 640, ch: 420, tipKey: '',
    allBroadcastCount: 0,
    routeCache: new Map(),
    theme: null,
  };
  function readCanvasTheme() {
    const cs = getComputedStyle(document.documentElement);
    const g = (k, fb) => cs.getPropertyValue(k).trim() || fb;
    const isLight = document.documentElement.dataset.theme === 'light' ||
      (!document.documentElement.hasAttribute('data-theme') && window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches);
    return {
      isLight,
      bg: g('--cv-bg', isLight ? '#f8f9fb' : '#101114'),
      grid: g('--cv-grid', isLight ? 'rgba(15,23,42,0.06)' : 'rgba(255,255,255,0.045)'),
      node: g('--cv-node', isLight ? '#ffffff' : '#181a1f'),
      nodeBorder: g('--cv-node-border', isLight ? 'rgba(15,23,42,0.22)' : 'rgba(255,255,255,0.26)'),
      edge: g('--cv-edge', isLight ? 'rgba(30,41,59,0.22)' : 'rgba(226,232,240,0.24)'),
      edgeStrong: g('--cv-edge-strong', isLight ? 'rgba(15,23,42,0.65)' : 'rgba(236,238,242,0.72)'),
      text: g('--cv-text', isLight ? '#14161b' : '#eceef2'),
      muted: g('--cv-muted', isLight ? '#647084' : '#8c93a2'),
      railBg: g('--cv-rail-bg', isLight ? 'rgba(244,246,249,0.86)' : 'rgba(21,23,28,0.78)'),
      railBorder: g('--cv-rail-border', isLight ? 'rgba(15,23,42,0.16)' : 'rgba(255,255,255,0.14)'),
      subAccent: g('--cv-sub-accent', isLight ? '#0d9488' : '#2dd4bf'),
      subBg: g('--cv-sub-bg', isLight ? 'rgba(232,248,246,0.95)' : 'rgba(16,38,38,0.92)'),
      accent: g('--accent', isLight ? '#2563eb' : '#6e9ef8'),
      red: g('--red', isLight ? '#dc2626' : '#e56767'),
    };
  }
  function getTheme() {
    if (!W.theme) W.theme = readCanvasTheme();
    return W.theme;
  }
  let sideTab = localStorage.getItem('ncodex-sw-tab') || 'chat';
  if (!['chat', 'tasks', 'members', 'decisions'].includes(sideTab)) sideTab = 'chat';
  let demoTimer = 0;
  let demoPhase = 0;
  let selectedTo = new Set(['all']);
  let lastAgentOpts = [];
  let chatFilter = 'all';
  let chatSearch = '';
  let soundEnabled = localStorage.getItem('ncodex-sw-sound') !== '0';
  let seenInit = false;
  let lastNotifReportId = 0;
  let lastShutdownSeen = false;
  let downX = 0, downY = 0;

  function playSoftChime() {
    if (!soundEnabled) return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      const ctx = new AC();
      const now = ctx.currentTime;
      const tone = (freq, start, dur, gain) => {
        const osc = ctx.createOscillator();
        const g = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(freq, start);
        g.gain.setValueAtTime(0.0001, start);
        g.gain.exponentialRampToValueAtTime(gain, start + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, start + dur);
        osc.connect(g); g.connect(ctx.destination);
        osc.start(start); osc.stop(start + dur + 0.02);
      };
      tone(587.33, now, 0.16, 0.07);
      tone(880.0, now + 0.13, 0.26, 0.08);
      setTimeout(() => { try { ctx.close(); } catch (_) {} }, 600);
    } catch (_) {}
  }

  function notifyHuman(title, body) {
    playSoftChime();
    toast(title + (body ? ': ' + body.slice(0, 90) : ''));
    try {
      if (document.hidden && 'Notification' in window && Notification.permission === 'granted') {
        new Notification(title, {body: String(body || '').slice(0, 180)});
      }
    } catch (_) {}
  }

  function replyToAgent(agentId) {
    if (!agentId || agentId === 'user') return;
    selectedTo = new Set([agentId]);
    renderToMenu();
    updateToTriggerLabel();
    applySideTab('chat');
    const inp = $('#sw-say-in');
    if (inp) { inp.focus(); }
  }

  function openAgentModal(agentId) {
    const a = (state.agents || []).find(x => x.id === agentId);
    if (!a) return;
    const isSub = !!(a.is_subagent || String(a.role || '').toLowerCase() === 'subagent');
    const isLeader = !!a.is_leader || a.id === state.leader_sid;
    const busySub = isSub && a.subagent_state === 'assigned';
    const agLocks = (state.locks || []).filter(lk => lk.owner === a.id || lk.owner_name === a.name);
    const agTasks = (state.tasks || []).filter(t => t.owner === a.id && t.status !== 'done');

    const nameIn = h('input', {type: 'text', value: a.name || a.id, maxlength: 28, placeholder: 'Короткое имя (1-3 слова)'});
    const saveRename = () => {
      const nv = (nameIn.value || '').trim();
      if (!nv || demoMode) return;
      api('/api/swarm/rename', {sid: a.id, name: nv}).then(r => {
        sync(r.swarm);
        toast(`Имя обновлено: ${nv}`);
      }).catch(e => toast(e.message, true));
    };
    nameIn.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); saveRename(); } });

    const body = h('div', {class: 'sw-node-card'},
      h('div', {class: 'sw-node-meta'},
        h('div', {}, h('b', {text: _t('swarm.role_lbl', null, 'Role: ')}), h('span', {text: isLeader ? _t('swarm.legend_leader', null, 'Commander') : (isSub ? `${_t('swarm.legend_subagent', null, 'Sub-agent')} (${a.specialty || 'general'})` : (a.role || 'Worker'))})),
        h('div', {}, h('b', {text: _t('swarm.status_lbl', null, 'Status: ')}), h('span', {text: isSub ? (busySub ? `${_t('swarm.helping', null, 'helping')} ${a.assigned_to_name || a.assigned_to}` : _t('swarm.sub_docked_hint', null, 'docked in pool')) : (a.state || 'working')})),
        (a.subagent_task || a.focus) ? h('div', {}, h('b', {text: _t('swarm.focus_lbl', null, 'Focus: ')}), h('span', {text: a.subagent_task || a.focus})) : null,
        agTasks.length ? h('div', {}, h('b', {text: _t('swarm.active_tasks_lbl', null, 'Active tasks: ')}), h('span', {text: agTasks.map(t => `${t.id} (${t.title})`).join('; ')})) : null
      ),
      !demoMode ? h('div', {class: 'sw-node-row'},
        nameIn,
        h('button', {class: 'btn sm primary', type: 'button', text: _t('swarm.rename_btn', null, 'Rename'), onclick: saveRename})
      ) : null,
      agLocks.length ? h('div', {},
        h('div', {class: 'small muted', style: 'margin-bottom:4px;font-weight:600', text: _t('swarm.locked_count', {n: agLocks.length}, `Locked files: ${agLocks.length}`)}),
        h('div', {class: 'sw-node-locks'}, ...agLocks.map(lk =>
          h('div', {class: 'swarm-item'},
            h('code', {style: 'overflow:hidden;text-overflow:ellipsis', text: lk.path}),
            !demoMode ? h('button', {class: 'btn xs ghost', text: _t('swarm.unlock_one', null, 'Unlock'), onclick: () => api('/api/swarm/unlock', {path: lk.path}).then(r => { sync(r.swarm); toast(_t('swarm.unlocked_toast', null, 'Lock released')); }).catch(e => toast(e.message, true))}) : null
          )
        ))
      ) : null,
      h('div', {class: 'sw-node-row', style: 'justify-content:flex-end;margin-top:4px'},
        h('button', {class: 'btn sm primary', type: 'button', onclick: () => {
          closeModal();
          replyToAgent(a.id);
        }}, window.IC ? window.IC('message', 13) : null, _t('swarm.write_btn', null, 'Message')),
        (!demoMode && busySub) ? h('button', {class: 'btn sm', type: 'button', onclick: () => {
          api('/api/swarm/subagent_release', {sid: a.id}).then(r => {
            sync(r.swarm); toast(_t('swarm.sub_return_toast', null, 'Sub-agent returned to pool'));
            closeModal();
          }).catch(e => toast(e.message, true));
        }}, window.IC ? window.IC('undo', 13) : null, _t('swarm.sub_return_btn', null, 'Return to pool')) : null,
        (!demoMode && !isLeader && !isSub) ? h('button', {class: 'btn sm', type: 'button', onclick: () => {
          api('/api/swarm/leader', {sid: a.id}).then(r => {
            sync(r.swarm); toast(_t('swarm.sub_leader_updated', null, 'Promoted to Commander'));
            closeModal();
          }).catch(e => toast(e.message, true));
        }}, window.IC ? window.IC('crown', 13) : null, _t('swarm.sub_make_leader', null, 'Make Commander')) : null,
        !demoMode ? h('button', {class: 'btn sm danger', type: 'button', onclick: () => {
          api('/api/swarm/dismiss', {sid: a.id}).then(r => {
            sync(r.swarm); toast(_t('swarm.sub_dismiss_toast', null, 'Agent dismissed'));
            closeModal();
          }).catch(e => toast(e.message, true));
        }}, window.IC ? window.IC('stop', 12) : null, _t('swarm.sub_dismiss', null, 'Dismiss')) : null
      )
    );
    modal((a.name || a.id) + (isLeader ? ' · ' + _t('swarm.legend_leader', null, 'Commander') : (isSub ? ' · ' + _t('swarm.legend_subagent', null, 'Sub-agent') : '')), body);
  }

  function exportSwarmMarkdown() {
    const d = state || {};
    const now = new Date();
    const pad = n => String(n).padStart(2, '0');
    const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}`;
    const lines = [
      `# Отчёт сессии Роя Ncodex (${stamp})`,
      '',
      '## Цель',
      (d.goal || '(не задана)').trim(),
      '',
      '## Команда',
    ];
    for (const a of (d.agents || [])) {
      const icon = a.is_leader ? '👑' : (a.is_subagent ? '🧩' : '🤖');
      const role = a.is_subagent ? `subagent:${a.specialty || 'general'}` : (a.role || 'Agent');
      lines.push(`- ${icon} **${a.name || a.id}** (${role}, статус: ${a.state || 'working'})${a.focus ? ' - ' + a.focus : ''}`);
    }
    if (!(d.agents || []).length) lines.push('- (участников нет)');
    lines.push('', '## Решения (Decisions)');
    for (const dec of (d.decisions || [])) {
      lines.push(`- **${dec.id || 'D'}**: ${dec.text}`);
    }
    if (!(d.decisions || []).length) lines.push('- (нет)');
    lines.push('', '## Задачи');
    for (const t of (d.tasks || [])) {
      const mark = t.status === 'done' ? '[x]' : '[ ]';
      lines.push(`- ${mark} **${t.id}** (${t.status || 'pending'}${t.owner_name ? ', ' + t.owner_name : ''}): ${t.title}`);
      if (t.result) lines.push(`  - Итог: ${String(t.result).replace(/\n/g, ' ')}`);
    }
    if (!(d.tasks || []).length) lines.push('- (нет)');
    if ((d.reports || []).length) {
      lines.push('', '## Ключевые доклады');
      for (const r of d.reports.slice(-20)) {
        lines.push(`- **[${r.level || 'info'}] ${r.from_name || r.from_id || 'Agent'}**: ${r.text}`);
      }
    }
    const blob = new Blob([lines.join('\n') + '\n'], {type: 'text/markdown;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const aEl = document.createElement('a');
    aEl.href = url;
    aEl.download = `ncodex-swarm-report-${stamp}.md`;
    document.body.appendChild(aEl);
    aEl.click();
    aEl.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast('Отчёт Роя сохранён в .md');
  }

  function updateToTriggerLabel() {
    const lbl = $('#sw-to-label');
    const btn = $('#sw-to-btn');
    if (!lbl || !btn) return;
    if (!selectedTo.size || selectedTo.has('all')) {
      const allTxt = _t('swarm.say_to_all');
      lbl.textContent = allTxt;
      btn.title = 'Кому: ' + allTxt + ' (нажми, чтобы выбрать конкретных агентов галочками)';
      return;
    }
    const optMap = new Map(lastAgentOpts.map(o => [o.id, o.label]));
    const names = [...selectedTo].map(id => optMap.get(id) || id);
    if (names.length <= 2) {
      lbl.textContent = names.join(', ');
    } else {
      lbl.textContent = `Выбрано: ${names.length}`;
    }
    btn.title = 'Кому: ' + names.join(', ');
  }

  function renderToMenu() {
    const menu = $('#sw-to-menu');
    if (!menu) return;
    const isAll = !selectedTo.size || selectedTo.has('all');
    const mkRow = (id, label, roleHint, checked, onChange) => {
      const cb = h('input', {type: 'checkbox'});
      cb.checked = !!checked;
      cb.addEventListener('change', () => onChange(cb.checked));
      return h('label', {class: 'sw-to-opt' + (checked ? ' checked' : '')},
        cb,
        h('span', {class: 'sw-to-opt-name', text: label}),
        roleHint ? h('span', {class: 'sw-to-opt-role', text: roleHint}) : null
      );
    };
    const rows = [
      mkRow('all', _t('swarm.say_to_all'), '@all', isAll, checked => {
        if (checked) {
          selectedTo = new Set(['all']);
        } else if (lastAgentOpts.length) {
          selectedTo = new Set([lastAgentOpts[0].id]);
        } else {
          selectedTo = new Set(['all']);
        }
        renderToMenu();
        updateToTriggerLabel();
      }),
    ];
    if (lastAgentOpts.length) {
      rows.push(h('div', {class: 'sw-to-sep'}));
      for (const o of lastAgentOpts) {
        const isChk = !isAll && selectedTo.has(o.id);
        rows.push(mkRow(o.id, o.label, o.roleHint, isChk, checked => {
          if (checked) {
            selectedTo.delete('all');
            selectedTo.add(o.id);
          } else {
            selectedTo.delete(o.id);
            if (!selectedTo.size) selectedTo = new Set(['all']);
          }
          renderToMenu();
          updateToTriggerLabel();
        }));
      }
    }
    menu.replaceChildren(...rows);
  }

  function formatMsgTo(toStr) {
    const raw = String(toStr || 'all').trim();
    if (!raw || raw.toLowerCase() === 'all') return _t('swarm.say_to_all');
    const byId = new Map((state.agents || []).map(a => [String(a.id || '').toLowerCase(), a.name || a.id]));
    const parts = raw.split(/[;,]+/).map(s => s.trim()).filter(Boolean);
    return parts.map(p => {
      const low = p.replace(/^@/, '').toLowerCase();
      if (low === 'all' || low === '*') return _t('swarm.say_to_all');
      return byId.get(low) || p;
    }).join(', ');
  }

  function roleColor(role, name) {
    const r = (String(role || '') + ' ' + String(name || '')).toLowerCase();
    if (r.includes('lead') || r.includes('coord') || r.includes('команд') || r.includes('лидер')) return '#f97316';
    if (r.includes('test') || r.includes('тест') || r.includes('integrat') || r.includes('tactic')) return '#6366f1';
    if (r.includes('critic') || r.includes('regress') || r.includes('civil') || r.includes('weap')) return '#ef4444';
    if (r.includes('compat') || r.includes('balanc') || r.includes('ops')) return '#10b981';
    if (r.includes('refactor') || r.includes('idea') || r.includes('ui')) return '#ec4899';
    if (r.includes('optim') || r.includes('anatom') || r.includes('arch')) return '#a855f7';
    if (r.includes('spawn') || r.includes('back') || r.includes('scout') || r.includes('развед')) return '#38bdf8';
    return '#38bdf8';
  }

  function demoData() {
    const t = Date.now() / 1000;
    const isRu = !window.I18N || window.I18N.lang === 'ru';
    const isJa = window.I18N && window.I18N.lang === 'ja';
    const L = (ru, en, ja) => isJa && ja ? ja : (isRu ? ru : en);
    const agents = [
      {id: 'coord', name: 'coordinator', role: 'Leader', focus: L('Координация роя', 'Swarm coordination', 'スウォーム統括'), is_leader: true, state: 'working', active: true},
      {id: 'fxp', name: 'fx-particles', role: 'Module', focus: 'ParticleSystem.cs', is_leader: false, state: 'working', active: true},
      {id: 'npc', name: 'npc-ai', role: 'AI', focus: L('Поведение NPC', 'NPC behavior', 'NPC挙動'), is_leader: false, state: 'working', active: true},
      {id: 'comp', name: 'compat', role: 'Compat', focus: L('Проверка API', 'API checks', 'API検証'), is_leader: false, state: 'working', active: true},
      {id: 'crit', name: 'critic-2', role: 'Critic', focus: L('Ревью кода', 'Code review', 'コードレビュー'), is_leader: false, state: 'working', active: true},
      {id: 'idea', name: 'ideas-2', role: 'Ideas', focus: L('Ждёт приказа', 'Waiting', '待機中'), is_leader: false, state: 'standby', active: true},
      {id: 'intg', name: 'integrator', role: 'Integrator', focus: L('Слияние веток', 'Branch merge', 'ブランチ統合'), is_leader: false, state: 'working', active: true},
      {id: 'mass', name: 'mass-spawn', role: 'Backend', focus: L('Спавн-система', 'Spawn pipeline', 'スポーン処理'), is_leader: false, state: 'working', active: true},
      {id: 'opt', name: 'optimization', role: 'Optimizer', focus: L('Профайлинг FPS', 'FPS profiling', 'FPS計測'), is_leader: false, state: 'working', active: true},
      {id: 'ref', name: 'refactor-core', role: 'Refactor', focus: L('Чистка ядра', 'Core cleanup', 'コア整理'), is_leader: false, state: 'working', active: true},
      {id: 'reg', name: 'regression', role: 'QA', focus: L('Регресс-тесты', 'Regression tests', '回帰テスト'), is_leader: false, state: 'working', active: true},
      {id: 'tac', name: 'tactics-ai', role: 'AI', focus: L('Тактика отрядов', 'Squad tactics', '隊列AI'), is_leader: false, state: 'working', active: true},
      {id: 'tst', name: 'tester', role: 'Tester', focus: L('Ждёт приказа', 'Waiting', '待機中'), is_leader: false, state: 'standby', active: true},
      {id: 'sub-1', name: L('Суб-Scout', 'Sub-Scout', 'Sub-Scout'), role: 'subagent', specialty: 'scout', is_subagent: true, subagent_state: (demoPhase === 0 || demoPhase === 2) ? 'assigned' : 'docked', assigned_to: demoPhase === 0 ? 'intg' : (demoPhase === 2 ? 'mass' : null), assigned_to_name: demoPhase === 0 ? 'integrator' : (demoPhase === 2 ? 'mass-spawn' : ''), subagent_task: demoPhase === 0 ? L('Поиск конфликтов', 'Conflict scan', '競合スキャン') : (demoPhase === 2 ? L('Трассировка очередей', 'Queue trace', 'キュー追跡') : ''), allow_write_paths: [], state: (demoPhase === 0 || demoPhase === 2) ? 'working' : 'standby', active: true, focus: 'Pool (scout)'},
      {id: 'sub-2', name: L('Суб-QA', 'Sub-QA', 'Sub-QA'), role: 'subagent', specialty: 'qa', is_subagent: true, subagent_state: (demoPhase === 0 || demoPhase === 1) ? 'assigned' : 'docked', assigned_to: (demoPhase === 0 || demoPhase === 1) ? 'opt' : null, assigned_to_name: (demoPhase === 0 || demoPhase === 1) ? 'optimization' : '', subagent_task: (demoPhase === 0 || demoPhase === 1) ? L('Бенчмарк FPS', 'FPS benchmark', 'FPSベンチマーク') : '', allow_write_paths: [], state: (demoPhase === 0 || demoPhase === 1) ? 'working' : 'standby', active: true, focus: 'Pool (qa)'},
      {id: 'sub-3', name: L('Суб-3D', 'Sub-3D', 'Sub-3D'), role: 'subagent', specialty: '3d', is_subagent: true, subagent_state: demoPhase === 1 ? 'assigned' : 'docked', assigned_to: demoPhase === 1 ? 'coord' : null, assigned_to_name: demoPhase === 1 ? 'coordinator' : '', subagent_task: demoPhase === 1 ? L('Аудит LOD-моделей', 'LOD mesh audit', 'LODモデル監査') : '', allow_write_paths: [], state: demoPhase === 1 ? 'working' : 'standby', active: true, focus: 'Pool (3d)'},
    ];
    const demoBusy = agents.filter(a => a.is_subagent && a.subagent_state === 'assigned').length;
    const demoSubTotal = agents.filter(a => a.is_subagent).length;
    const demoLinks = [
      ['coord', 'fxp', 24], ['coord', 'npc', 25], ['coord', 'comp', 24], ['coord', 'crit', 23],
      ['coord', 'idea', 22], ['coord', 'intg', 37], ['coord', 'mass', 24], ['coord', 'opt', 25],
      ['coord', 'ref', 26], ['coord', 'reg', 24], ['coord', 'tac', 24], ['coord', 'tst', 25],
      ['opt', 'mass', 14], ['ref', 'opt', 11], ['mass', 'intg', 10], ['crit', 'intg', 8],
      ['reg', 'tac', 2], ['fxp', 'crit', 3], ['npc', 'comp', 3], ['idea', 'crit', 3],
      ['tst', 'reg', 4], ['intg', 'ref', 9], ['tac', 'mass', 2], ['comp', 'intg', 7],
    ];
    return {
      enabled: true,
      goal: L('Релиз v2.0.0: тесты, доки, сборка', 'Release v2.0.0: tests, docs, build', 'v2.0.0 公開: テスト・文書・ビルド'),
      leader_sid: 'coord',
      agents,
      tasks: [
        {id: 'T1', title: L('Слияние веток в main', 'Merge branches into main', 'mainへのブランチ統合'), status: 'in_progress', owner: 'intg', owner_name: 'integrator'},
        {id: 'T2', title: L('Профайлинг спавна', 'Profile spawn loop', 'スポーン処理のプロファイル'), status: 'in_progress', owner: 'opt', owner_name: 'optimization'},
        {id: 'T3', title: L('Регресс-тесты AI', 'AI regression suite', 'AI回帰テスト'), status: 'done', owner: 'reg', owner_name: 'regression'},
      ],
      locks: [
        {norm: 'particles.cs', path: 'src/ParticleSystem.cs', owner: 'fxp', owner_name: 'fx-particles', reason: L('правка', 'edit', '編集')},
        {norm: 'spawn.cs', path: 'src/MassSpawn.cs', owner: 'mass', owner_name: 'mass-spawn', reason: L('оптимизация', 'optimization', '最適化')},
      ],
      messages: [
        {id: 'demo-' + (isJa ? 'ja' : (isRu ? 'ru' : 'en')) + '-1', from_id: 'coord', from_name: 'coordinator', from_role: 'Leader', to: 'all', text: L('Синхронизируем ветки через @integrator, держим замки файлов.', 'Syncing branches via @integrator, holding file locks.', '@integrator 経由でブランチを同期中、ファイルロックを維持。'), time: t - 45},
        {id: 'demo-' + (isJa ? 'ja' : (isRu ? 'ru' : 'en')) + '-2', from_id: 'opt', from_name: 'optimization', from_role: 'Optimizer', to: 'mass-spawn', text: L('Снял аллокации в цикле спавна, +18% FPS.', 'Removed allocations in spawn loop, +18% FPS.', 'スポーンループの割り当て削減、FPS +18%。'), time: t - 18},
      ],
      _demoLinks: demoLinks,
      _demoAllCount: 17,
      subagent_queue: [],
      subagents_summary: {total: demoSubTotal, docked: demoSubTotal - demoBusy, busy: demoBusy, queued: 0},
      events: []
    };
  }

  function activeData() {
    return (demoMode && (!state.agents || !state.agents.length)) ? demoData() : state;
  }

  function trimLabel(s, maxLen = 13) {
    const str = String(s || '');
    return str.length > maxLen ? str.slice(0, maxLen - 1) + '…' : str;
  }

  function rebuildGraph() {
    W.routeCache.clear();
    const d = activeData();
    W.nodes.clear();
    W.edges = [];
    const allAgents = d.agents || [];
    const visibleAll = W.hideInactive
      ? allAgents.filter(a => (a.state !== 'offline' && a.state !== 'dismissed') || a.id === d.leader_sid)
      : allAgents;
    const isSub = a => !!(a.is_subagent || String(a.role || '').toLowerCase() === 'subagent');
    const agents = visibleAll.filter(a => !isSub(a));
    W.subagents = visibleAll.filter(isSub);
    const locks = d.locks || [];
    const tasks = d.tasks || [];
    const subCntByAgent = new Map();
    for (const sa of W.subagents) {
      if (sa.subagent_state === 'assigned' && sa.assigned_to) {
        subCntByAgent.set(sa.assigned_to, (subCntByAgent.get(sa.assigned_to) || 0) + 1);
      }
    }

    // Считаем замки и задачи по агентам
    const locksByAgent = new Map();
    for (const lk of locks) locksByAgent.set(lk.owner, (locksByAgent.get(lk.owner) || 0) + 1);
    const taskByAgent = new Map();
    for (const t of tasks) if (t.owner && t.status === 'in_progress') taskByAgent.set(t.owner, t.id + ': ' + t.title);

    // Определяем Командира (всегда на вершине графа)
    let leader = agents.find(a => a.is_leader || a.id === d.leader_sid || String(a.role || '').toLowerCase() === 'leader');
    const workers = agents.filter(a => a !== leader);

    // Если агентов нет вообще - показываем пустой центральный узел Ядра
    if (!agents.length) {
      W.nodes.set('core', {
        id: 'core', label: d.enabled ? 'coordinator' : 'Рой выключен',
        sub: d.goal || 'Нажми «Демо-рой» или подключи агентов',
        x: 0, y: 0, z: 0, color: d.enabled ? '#f97316' : '#64748b',
        isLeader: true, state: d.enabled ? 'standby' : 'offline', locks: 0, task: '', msgs: 0
      });
      W.allBroadcastCount = 0;
      return;
    }

    // Расстановка координат (Ring или Tree/Hierarchy)
    const addNode = (a, x, y, z, isL) => {
      const st = a.state || (a.active ? 'working' : 'offline');
      const stTxt = st === 'standby' ? 'ждёт приказа' : (st === 'offline' ? 'офлайн' : (st === 'dismissed' ? 'отпущен' : 'в работе'));
      const lkCnt = locksByAgent.get(a.id) || 0;
      const curTask = taskByAgent.get(a.id) || '';
      W.nodes.set(a.id, {
        id: a.id,
        rawName: a.name || a.id,
        label: trimLabel(a.name || a.id, isL ? 15 : 13),
        sub: `${a.role || 'unassigned'} · ${stTxt}` + (curTask ? ` · ${curTask}` : (a.focus ? ` · ${a.focus}` : '')) + (lkCnt ? ` · 🔒 ${lkCnt}` : ''),
        x, y, z,
        color: roleColor(a.role, a.name),
        isLeader: isL,
        state: st,
        locks: lkCnt,
        subCount: subCntByAgent.get(a.id) || 0,
        task: curTask,
        msgs: 0,
      });
    };

    if (W.layout === 'tree') {
      if (leader) addNode(leader, 0, -155, 0, true);
      const cols = Math.min(5, Math.max(2, Math.ceil(Math.sqrt(workers.length * 1.5))));
      const rows = Math.ceil(workers.length / cols);
      workers.forEach((a, i) => {
        const r = Math.floor(i / cols);
        const c = i % cols;
        const inRow = (r === rows - 1 && workers.length % cols !== 0) ? (workers.length % cols) : cols;
        const spanX = Math.min(560, Math.max(240, (inRow - 1) * 135));
        const x = inRow === 1 ? 0 : (-spanX / 2 + (c / (inRow - 1)) * spanX);
        const y = -55 + r * 82 + (c % 2 ? 12 : -6);
        const z = (r - (rows - 1) / 2) * 32;
        addNode(a, x, y, z, false);
      });
    } else {
      // Ring layout: Командир ровно наверху (12 часов), исполнители по эллипсу вокруг него
      const rx = 285, ry = 162;
      if (leader) {
        addNode(leader, 0, -ry - 6, 0, true);
        const n = workers.length;
        // Leave a wider angular gap around the leader at 12 o'clock so neighbors never touch it
        const gap = n >= 6 ? 0.44 : 0.56;
        const arc = Math.PI * 2 - gap * 2;
        workers.forEach((a, i) => {
          const frac = n === 1 ? 0.5 : i / (n - 1);
          const ang = -Math.PI / 2 + gap + frac * arc;
          const x = Math.cos(ang) * rx;
          const y = Math.sin(ang) * ry + 10;
          const z = Math.sin(ang * 2) * 24;
          addNode(a, x, y, z, false);
        });
      } else {
        const n = workers.length;
        workers.forEach((a, i) => {
          const ang = -Math.PI / 2 + (i / Math.max(1, n)) * Math.PI * 2;
          addNode(a, Math.cos(ang) * rx, Math.sin(ang) * ry, Math.sin(ang * 2) * 24, false);
        });
      }
    }

    // Собираем веса связей (количество взаимодействий между узлами)
    const edgeMap = new Map();
    const addEdge = (from, to, weight, isAll = false) => {
      if (!W.nodes.has(from) || !W.nodes.has(to) || from === to) return;
      const key = `${from}=>${to}:${isAll ? 'a' : 'd'}`;
      const ex = edgeMap.get(key);
      if (ex) ex.count += weight;
      else edgeMap.set(key, {from, to, count: weight, isAll});
    };

    const nameToId = new Map();
    for (const [id, n] of W.nodes) {
      nameToId.set(id.toLowerCase(), id);
      if (n.rawName) nameToId.set(n.rawName.toLowerCase(), id);
    }
    for (const a of agents) {
      if (a.role && W.nodes.has(a.id)) nameToId.set(String(a.role).trim().toLowerCase(), a.id);
    }
    if (leader) {
      nameToId.set('leader', leader.id);
      nameToId.set('commander', leader.id);
      nameToId.set('лидер', leader.id);
      nameToId.set('командир', leader.id);
    }

    let allCnt = 0;
    if (d._demoLinks) {
      allCnt = d._demoAllCount || 12;
      for (const [f, t, w] of d._demoLinks) addEdge(f, t, w, false);
      if (W.showAll && leader) {
        for (const w of workers) addEdge(leader.id, w.id, 2, true);
      }
    } else {
      // Реальные сообщения (поддержка мультиадресатов через запятую и @роли)
      for (const m of (d.messages || [])) {
        const fromId = m.from_id;
        const parts = String(m.to || 'all').split(/[,;]+/).map(s => s.trim().replace(/^@+/, '').toLowerCase()).filter(Boolean);
        let sawAll = false;
        for (const tok of parts) {
          if (tok === 'all' || tok === '*' || tok === 'swarm') {
            sawAll = true;
            if (W.showAll && W.nodes.has(fromId)) {
              for (const [oid] of W.nodes) if (oid !== fromId) addEdge(fromId, oid, 1, true);
            }
          } else {
            const toId = nameToId.get(tok);
            if (toId && W.nodes.has(fromId)) addEdge(fromId, toId, 1, false);
          }
        }
        if (sawAll) allCnt++;
      }
      // События assign / task_done / say
      for (const ev of (d.events || [])) {
        if (ev.kind === 'assign' || ev.kind === 'say') addEdge(ev.from, ev.to, 1, false);
      }
      // Базовая связь Командир -> каждый подключенный исполнитель (или пунктирное кольцо между живыми, если Командир временно офлайн)
      if (leader) {
        for (const w of workers) {
          const directKey = `${leader.id}=>${w.id}:d`;
          if (!edgeMap.has(directKey)) addEdge(leader.id, w.id, 1, false);
        }
      } else if (edgeMap.size === 0 && workers.length >= 2) {
        for (let i = 0; i < workers.length; i++) {
          const a = workers[i], b = workers[(i + 1) % workers.length];
          addEdge(a.id, b.id, 1, true);
        }
      }
    }

    W.allBroadcastCount = allCnt;
    W.edges = [...edgeMap.values()];
    for (const e of W.edges) {
      const na = W.nodes.get(e.from), nb = W.nodes.get(e.to);
      if (na) na.msgs += e.count;
      if (nb) nb.msgs += e.count;
    }
  }

  function spawnPulse(fromId, toId, color, label) {
    const fallback = [...W.nodes.keys()][0];
    const a = W.nodes.get(fromId) || W.nodes.get(fallback);
    if (!a) return;
    if (toId === 'all') {
      for (const n of W.nodes.values()) {
        if (n.id !== a.id) W.pulses.push({from: a.id, to: n.id, t: 0, speed: 0.72, color: color || '#f8fafc', label: label || ''});
      }
      return;
    }
    const b = W.nodes.get(toId) || W.nodes.get(fallback);
    if (b && a.id !== b.id) {
      W.pulses.push({from: a.id, to: b.id, t: 0, speed: 0.8, color: color || '#f8fafc', label: label || ''});
    }
  }

  function project(p, graphW, graphH, graphTop = 0) {
    const cy = Math.cos(W.rotY), sy = Math.sin(W.rotY);
    const cx = Math.cos(W.rotX), sx = Math.sin(W.rotX);
    const x1 = p.x * cy - p.z * sy;
    const z1 = p.x * sy + p.z * cy;
    const y2 = p.y * cx - z1 * sx;
    const z2 = p.y * sx + z1 * cx;
    // Dynamic fit so bottom ring/tree nodes always clear the bottom sub-agent lane
    const fitX = (graphW - 60) / 680;
    const fitY = (graphH - 56) / 380;
    const fit = Math.max(0.45, Math.min(1.22, Math.min(fitX, fitY)));
    const fov = 760 * W.zoom * fit;
    const dist = 760 + z2;
    const sc = fov / Math.max(180, dist);
    return {x: graphW / 2 + x1 * sc, y: graphTop + graphH / 2 + y2 * sc, sc, z: z2};
  }

  function quadPt(a, cx, cy, b, t) {
    const mt = 1 - t;
    return {
      x: mt * mt * a.x + 2 * mt * t * cx + t * t * b.x,
      y: mt * mt * a.y + 2 * mt * t * cy + t * t * b.y,
    };
  }

  function curveCtrl(a, b, cw, ch, isLeaderEdge, graphTop = 0) {
    const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
    const dx = b.x - a.x, dy = b.y - a.y;
    const len = Math.hypot(dx, dy) || 1;
    const centerY = graphTop + ch / 2;
    // Мягкий изгиб к центру для веерных лучей Командира
    const pull = isLeaderEdge ? 0.14 : 0.12;
    const cx = mx + (cw / 2 - mx) * pull - (dy / len) * (isLeaderEdge ? 6 : 14);
    const cy = my + (centerY - my) * pull + (dx / len) * (isLeaderEdge ? 6 : 14);
    return {cx, cy};
  }

  function segHitsRect(x1, y1, x2, y2, r) {
    let t0 = 0, t1 = 1;
    const dx = x2 - x1, dy = y2 - y1;
    const checks = [
      [-dx, x1 - r.left],
      [dx, r.right - x1],
      [-dy, y1 - r.top],
      [dy, r.bottom - y1],
    ];
    for (const [p, q] of checks) {
      if (Math.abs(p) < 1e-9) {
        if (q <= 0) return false;
      } else {
        const t = q / p;
        if (p < 0) { if (t > t1) return false; if (t > t0) t0 = t; }
        else { if (t < t0) return false; if (t < t1) t1 = t; }
      }
    }
    return t0 < t1;
  }

  function pathHitsAny(pts, rects, rpInner) {
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i], b = pts[i + 1];
      if (Math.hypot(b.x - a.x, b.y - a.y) < 0.5) continue;
      for (const r of rects) {
        if (segHitsRect(a.x, a.y, b.x, b.y, r)) return true;
      }
      if (rpInner && i < pts.length - 2 && segHitsRect(a.x, a.y, b.x, b.y, rpInner)) return true;
    }
    return false;
  }

  function simplifyPts(pts) {
    const out = [];
    for (const p of pts) {
      if (!out.length || Math.hypot(p.x - out[out.length - 1].x, p.y - out[out.length - 1].y) >= 1.5) {
        out.push({x: p.x, y: p.y});
      }
    }
    const clean = [];
    for (const p of out) {
      if (clean.length >= 2) {
        const a = clean[clean.length - 2], b = clean[clean.length - 1];
        const colX = Math.abs(a.x - b.x) < 0.8 && Math.abs(b.x - p.x) < 0.8;
        const colY = Math.abs(a.y - b.y) < 0.8 && Math.abs(b.y - p.y) < 0.8;
        if (colX || colY) { clean[clean.length - 1] = p; continue; }
      }
      clean.push(p);
    }
    return clean;
  }

  function pathCost(pts) {
    let len = 0;
    for (let i = 0; i < pts.length - 1; i++) {
      len += Math.hypot(pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y);
    }
    return len + Math.max(0, pts.length - 2) * 24;
  }

  function cubicPt(p0, p1, p2, p3, t) {
    const mt = 1 - t;
    return {
      x: mt * mt * mt * p0.x + 3 * mt * mt * t * p1.x + 3 * mt * t * t * p2.x + t * t * t * p3.x,
      y: mt * mt * mt * p0.y + 3 * mt * mt * t * p1.y + 3 * mt * t * t * p2.y + t * t * t * p3.y,
    };
  }

  function expandObstacles(rawNodes, padX, padY) {
    return rawNodes.map(o => {
      const n = o.n;
      const extraTop = n && (n.subCount > 0 || n.isLeader) ? 8 : 0;
      const extraBot = n && n.locks > 0 ? 8 : 0;
      return {
        left: o.x - o.pw / 2 - padX,
        right: o.x + o.pw / 2 + padX,
        top: o.y - o.ph / 2 - padY - extraTop,
        bottom: o.y + o.ph / 2 + padY + extraBot,
      };
    });
  }

  function routeTether(sx, sy, rp, rawObstacles, laneIdx, bounds) {
    const minX = bounds ? bounds.minX : 14;
    const maxX = bounds ? bounds.maxX : 600;
    const minY = bounds ? bounds.minY : 38;
    const laneY = bounds ? bounds.laneY : Math.max(sy - 14, rp.y + rp.ph / 2 + 24);
    const bot = {x: rp.x, y: rp.y + rp.ph / 2};
    const rpInner = {
      left: rp.x - rp.pw / 2 + 2,
      right: rp.x + rp.pw / 2 - 2,
      top: rp.y - rp.ph / 2 + 2,
      bottom: rp.y + rp.ph / 2 - 2,
    };

    const tryWithPadding = (padX, padY) => {
      const obs = expandObstacles(rawObstacles, padX, padY);
      // 1. Быстрый путь: плавная S-кривая Безье, если полностью свободна
      if (sy > bot.y + 14) {
        const midY = (sy + bot.y) * 0.5;
        const p0 = {x: sx, y: sy}, p1 = {x: sx, y: midY}, p2 = {x: bot.x, y: midY}, p3 = bot;
        const samples = [];
        for (let i = 0; i <= 10; i++) samples.push(cubicPt(p0, p1, p2, p3, i / 10));
        if (!pathHitsAny(samples, obs, null)) {
          return {type: 'bezier', pts: [p0, p1, p2, p3]};
        }
      }

      // 2. Ортогональные скруглённые коридоры через нижнюю горизонтальную магистраль
      const hy = Math.max(minY + 12, Math.min(sy, laneY - 12 - (laneIdx % 4) * 7));
      const shift = (laneIdx % 3) * 6;
      const cxSet = new Set([
        Math.round(minX + shift),
        Math.round(maxX - shift),
        Math.round(Math.max(minX, Math.min(maxX, sx))),
        Math.round(Math.max(minX, Math.min(maxX, rp.x))),
      ]);
      const sorted = [...obs].sort((a, b) => a.left - b.left);
      for (const r of sorted) {
        const lx = Math.round(r.left - 4 - shift);
        const rx = Math.round(r.right + 4 + shift);
        if (lx >= minX && lx <= maxX) cxSet.add(lx);
        if (rx >= minX && rx <= maxX) cxSet.add(rx);
      }
      for (let i = 0; i < sorted.length - 1; i++) {
        if (sorted[i + 1].left - sorted[i].right >= 6) {
          const mid = Math.round((sorted[i].right + sorted[i + 1].left) / 2);
          if (mid >= minX && mid <= maxX) cxSet.add(mid);
        }
      }
      const cxs = [...cxSet];
      const topTarget = Math.max(minY, Math.min(rp.y - rp.ph / 2 - 14 - shift, sorted.reduce((m, r) => Math.min(m, r.top - 4), rp.y - rp.ph / 2 - 14)));
      const startSeg = sy > hy + 1 ? [{x: sx, y: sy}, {x: sx, y: hy}] : [{x: sx, y: sy}];
      const yRun = sy > hy + 1 ? hy : sy;

      let best = null;
      let bestCost = Infinity;
      const consider = rawPts => {
        const pts = simplifyPts(rawPts);
        if (pts.length < 2) return;
        if (pathHitsAny(pts, obs, rpInner)) return;
        const c = pathCost(pts);
        if (c < bestCost) { bestCost = c; best = pts; }
      };

      const entBottom = {x: rp.x, y: rp.y + rp.ph / 2};
      const entLeft = {x: rp.x - rp.pw / 2, y: rp.y};
      const entRight = {x: rp.x + rp.pw / 2, y: rp.y};
      const entTop = {x: rp.x, y: rp.y - rp.ph / 2};

      for (const cx of cxs) {
        // Прямой заход снизу по cx
        if (Math.abs(cx - entBottom.x) <= 2 && entBottom.y <= yRun) {
          consider([...startSeg, {x: entBottom.x, y: yRun}, entBottom]);
        }
        // Спуск/подход снизу через короткий отвод под rp
        const underY = Math.min(yRun, entBottom.y + 12 + (laneIdx % 2) * 5);
        if (underY <= yRun && underY > entBottom.y + 1) {
          consider([...startSeg, {x: cx, y: yRun}, {x: cx, y: underY}, {x: entBottom.x, y: underY}, entBottom]);
        }
        // Боковой заход слева
        if (cx <= entLeft.x - 4) {
          consider([...startSeg, {x: cx, y: yRun}, {x: cx, y: entLeft.y}, entLeft]);
        }
        // Боковой заход справа
        if (cx >= entRight.x + 4) {
          consider([...startSeg, {x: cx, y: yRun}, {x: cx, y: entRight.y}, entRight]);
        }
        // Обход сверху (для Командира или полностью окружённого узла)
        if (topTarget < entTop.y - 2) {
          consider([...startSeg, {x: cx, y: yRun}, {x: cx, y: topTarget}, {x: entTop.x, y: topTarget}, entTop]);
        }
      }
      return best ? {type: 'poly', pts: best} : null;
    };

    const r1 = tryWithPadding(12, 10);
    if (r1) return r1;
    const r2 = tryWithPadding(4, 3);
    if (r2) return r2;

    // Крайний fallback: внешний коридор (никогда не режет через середину графа)
    const goLeft = Math.abs(sx - minX) + Math.abs(rp.x - minX) <= Math.abs(maxX - sx) + Math.abs(maxX - rp.x);
    const fx = goLeft ? minX : maxX;
    const hy = Math.max(minY + 12, Math.min(sy, laneY - 12 - (laneIdx % 4) * 7));
    const entry = goLeft ? {x: rp.x - rp.pw / 2, y: rp.y} : {x: rp.x + rp.pw / 2, y: rp.y};
    return {type: 'poly', pts: simplifyPts([{x: sx, y: sy}, {x: sx, y: hy}, {x: fx, y: hy}, {x: fx, y: entry.y}, entry])};
  }

  function drawRoundedPolyline(ctx, pts, radius = 12) {
    if (!pts.length) return;
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i = 1; i < pts.length - 1; i++) {
      const p0 = pts[i - 1], p1 = pts[i], p2 = pts[i + 1];
      const d1 = Math.hypot(p1.x - p0.x, p1.y - p0.y);
      const d2 = Math.hypot(p2.x - p1.x, p2.y - p1.y);
      const r = Math.min(radius, d1 * 0.45, d2 * 0.45);
      if (r < 0.5) ctx.lineTo(p1.x, p1.y);
      else ctx.arcTo(p1.x, p1.y, p2.x, p2.y, r);
    }
    ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
  }

  function drawTetherRoute(ctx, route) {
    if (route.type === 'bezier' && route.pts.length === 4) {
      const [p0, p1, p2, p3] = route.pts;
      ctx.beginPath();
      ctx.moveTo(p0.x, p0.y);
      ctx.bezierCurveTo(p1.x, p1.y, p2.x, p2.y, p3.x, p3.y);
      ctx.stroke();
    } else {
      drawRoundedPolyline(ctx, route.pts, 12);
      ctx.stroke();
    }
  }

  function tetherBadgePoint(route) {
    if (route.type === 'bezier' && route.pts.length === 4) {
      return cubicPt(route.pts[0], route.pts[1], route.pts[2], route.pts[3], 0.5);
    }
    const pts = route.pts;
    let bestLen = -1, bestPt = pts[0] || {x: 0, y: 0};
    for (let i = 0; i < pts.length - 1; i++) {
      const l = Math.hypot(pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y);
      if (l > bestLen) {
        bestLen = l;
        bestPt = {x: (pts[i].x + pts[i + 1].x) / 2, y: (pts[i].y + pts[i + 1].y) / 2};
      }
    }
    return bestPt;
  }

  function drawPill(ctx, x, y, w, h) {
    const r = h / 2;
    ctx.beginPath();
    ctx.moveTo(x - w / 2 + r, y - h / 2);
    ctx.lineTo(x + w / 2 - r, y - h / 2);
    ctx.arc(x + w / 2 - r, y, r, -Math.PI / 2, Math.PI / 2);
    ctx.lineTo(x - w / 2 + r, y + h / 2);
    ctx.arc(x - w / 2 + r, y, r, Math.PI / 2, -Math.PI / 2);
    ctx.closePath();
  }

  function measureSwarmCanvas() {
    const cv = $('#swarm3d-canvas');
    if (!cv) return;
    const r = cv.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) { W.cw = Math.floor(r.width); W.ch = Math.floor(r.height); }
  }

  function requestDraw() {
    if (!W.visible || document.hidden || W.raf) return;
    W.lastTs = 0;
    W.raf = requestAnimationFrame(draw);
  }

  function draw(ts) {
    W.raf = 0;
    if (!W.visible || document.hidden) return;
    const dt = Math.min(0.05, (ts - (W.lastTs || ts)) / 1000);
    W.lastTs = ts;
    const cv = $('#swarm3d-canvas');
    if (!cv) return;
    const cw = Math.max(240, W.cw || 640), ch = Math.max(240, W.ch || 420);
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (cv.width !== cw * dpr || cv.height !== ch * dpr) { cv.width = cw * dpr; cv.height = ch * dpr; }
    const ctx = cv.getContext('2d');
    const th = getTheme();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cw, ch);

    // Subtle engineering dot grid background (minimal Antigravity/Codex aesthetic)
    ctx.fillStyle = th.bg;
    ctx.fillRect(0, 0, cw, ch);
    ctx.fillStyle = th.grid;
    const gStep = 26;
    for (let gx = 13; gx < cw; gx += gStep) {
      for (let gy = 13; gy < ch; gy += gStep) {
        ctx.fillRect(gx, gy, 1.4, 1.4);
      }
    }

    W.zoom += (W.targetZoom - W.zoom) * Math.min(1, dt * 8);
    if (W.autoOrbit && !W.drag) W.rotY += dt * 0.22;

    const laneH = 66;
    const laneX = 10;
    const laneW = Math.max(200, cw - 20);
    const laneY = ch - laneH - 10;
    const railW = cw < 560 ? 124 : 150;
    const railX = cw - railW - 10;
    const railY = 10;
    const railH = Math.max(110, laneY - 20);
    W.railRect = {x: railX, y: railY, w: railW, h: railH};
    const graphTop = 44;
    const graphW = Math.max(200, railX - 18);
    const graphH = Math.max(140, laneY - graphTop - 26);

    const proj = new Map();
    const maxNodeY = laneY - 26;
    for (const [id, n] of W.nodes) {
      const p = project(n, graphW, graphH, graphTop);
      const fontSize = Math.max(10, Math.min(12.2, 11.4 * p.sc));
      ctx.font = `600 ${fontSize.toFixed(1)}px Inter,system-ui,sans-serif`;
      const textW = ctx.measureText(n.label || '').width;
      const ph = Math.max(24, Math.min(32, (n.isLeader ? 29 : 26) * p.sc));
      const dotR = Math.max(4, ph * 0.21);
      const minW = Math.ceil(ph * 0.5 + dotR + 7 + textW + 14);
      const pw = Math.max(minW, Math.min(186, (n.isLeader ? 128 : 114) * p.sc));
      // Hard clamp vertical clearance so bottom pills never touch the active sub-agent lane
      const clampedY = Math.min(maxNodeY - ph / 2, Math.max(graphTop + ph / 2 + 2, p.y));
      proj.set(id, {n, ...p, y: clampedY, pw, ph});
    }

    // 0. Докнутый правый столбик (только свободные суб-агенты) и нижняя полоса «В РАБОТЕ» на всю ширину
    const busyCount = W.subagents.filter(sa => sa.subagent_state === 'assigned' && sa.assigned_to && proj.has(sa.assigned_to)).length;
    const dockedCount = W.subagents.length - busyCount;

    ctx.save();
    // Правый столбик
    ctx.fillStyle = th.railBg;
    ctx.strokeStyle = th.railBorder;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(railX, railY, railW, railH, 10);
    else ctx.rect(railX, railY, railW, railH);
    ctx.fill();
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = th.muted;
    ctx.font = '600 9.5px Inter,system-ui,sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(window.I18N ? window.I18N.t('swarm.rail_title', {n: dockedCount}) : `SUB-AGENTS · ${dockedCount}`, railX + railW / 2, railY + 17);
    ctx.strokeStyle = th.railBorder;
    ctx.beginPath();
    ctx.moveTo(railX + 12, railY + 29);
    ctx.lineTo(railX + railW - 12, railY + 29);
    ctx.stroke();
    if (!W.subagents.length) {
      ctx.fillStyle = th.muted;
      ctx.font = '500 10.5px Inter,system-ui,sans-serif';
      ctx.fillText(window.I18N ? window.I18N.t('swarm.rail_empty') : 'Pool empty', railX + railW / 2, railY + railH / 2 - 9);
      ctx.fillStyle = th.subAccent;
      ctx.fillText(window.I18N ? window.I18N.t('swarm.rail_add_hint') : '+ Sub-agent (click)', railX + railW / 2, railY + railH / 2 + 9);
    } else if (dockedCount === 0) {
      ctx.fillStyle = th.muted;
      ctx.font = '500 10px Inter,system-ui,sans-serif';
      ctx.fillText(window.I18N ? window.I18N.t('swarm.rail_all_busy') : 'All working', railX + railW / 2, railY + railH / 2);
    }

    // Нижняя горизонтальная полоса «В РАБОТЕ · M»
    ctx.fillStyle = th.railBg;
    ctx.strokeStyle = th.railBorder;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(laneX, laneY, laneW, laneH, 10);
    else ctx.rect(laneX, laneY, laneW, laneH);
    ctx.fill();
    ctx.stroke();
    ctx.setLineDash([]);
    const laneLblW = Math.min(104, Math.max(82, laneW * 0.16));
    ctx.fillStyle = th.muted;
    ctx.font = '600 9.5px Inter,system-ui,sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(window.I18N ? window.I18N.t('swarm.lane_title', {n: busyCount}) : `ACTIVE · ${busyCount}`, laneX + laneLblW / 2, laneY + laneH / 2);
    ctx.strokeStyle = th.railBorder;
    ctx.beginPath();
    ctx.moveTo(laneX + laneLblW, laneY + 13);
    ctx.lineTo(laneX + laneLblW, laneY + laneH - 13);
    ctx.stroke();
    if (busyCount === 0) {
      ctx.fillStyle = th.muted;
      ctx.font = '500 10.5px Inter,system-ui,sans-serif';
      ctx.textAlign = 'center';
      const hintTxt = laneW < 520
        ? (window.I18N ? window.I18N.t('swarm.lane_empty') : 'Requested sub-agents fly here')
        : (window.I18N ? window.I18N.t('swarm.lane_empty_sub') : 'When an agent requests a sub-agent, it moves here with obstacle-avoiding links');
      ctx.fillText(hintTxt, laneX + laneLblW + (laneW - laneLblW) / 2, laneY + laneH / 2);
    }
    ctx.restore();

    // Целевые позиции суб-агентов: свободные -> правый столбик; занятые -> нижняя полоса под X заказчика
    const subVisuals = [];
    const busyItems = [];
    const liveSubIds = new Set();
    const dockPw = Math.max(96, Math.min(railW - 20, 122)), dockPh = 28;
    let dockSlot = 0;
    for (const sa of W.subagents) {
      liveSubIds.add(sa.id);
      const isBusy = sa.subagent_state === 'assigned' && sa.assigned_to && proj.has(sa.assigned_to);
      if (isBusy) {
        const rp = proj.get(sa.assigned_to);
        busyItems.push({sa, rp, isBusy: true});
      } else {
        const tx = railX + railW / 2;
        const ty = Math.min(railY + railH - 20, railY + 50 + dockSlot * 38);
        dockSlot++;
        let cur = W.subPos.get(sa.id);
        if (!cur) {
          cur = {x: tx, y: ty, pw: dockPw, ph: dockPh};
          W.subPos.set(sa.id, cur);
        }
        cur.tx = tx;
        cur.ty = ty;
        cur.tpw = dockPw;
        cur.tph = dockPh;
        subVisuals.push({sa, isBusy: false, cur, laneIdx: -1});
      }
    }

    busyItems.sort((a, b) => (a.rp.x - b.rp.x) || String(a.sa.id).localeCompare(String(b.sa.id)));
    const laneInnerLeft = laneX + laneLblW + 12;
    const laneInnerRight = laneX + laneW - 12;
    const availLaneW = Math.max(120, laneInnerRight - laneInnerLeft);
    const gap = 10;
    const busyPw = busyItems.length
      ? Math.max(98, Math.min(138, Math.floor((availLaneW - gap * (busyItems.length - 1)) / busyItems.length)))
      : 138;
    const busyPh = 42;
    const minSubX = laneInnerLeft + busyPw / 2;
    const maxSubX = Math.max(minSubX, laneInnerRight - busyPw / 2);
    for (const item of busyItems) {
      item.tx = Math.max(minSubX, Math.min(maxSubX, item.rp.x));
    }
    const step = busyPw + gap;
    for (let i = 1; i < busyItems.length; i++) {
      if (busyItems[i].tx - busyItems[i - 1].tx < step) busyItems[i].tx = busyItems[i - 1].tx + step;
    }
    if (busyItems.length && busyItems[busyItems.length - 1].tx > maxSubX) {
      busyItems[busyItems.length - 1].tx = maxSubX;
      for (let i = busyItems.length - 2; i >= 0; i--) {
        if (busyItems[i + 1].tx - busyItems[i].tx < step) busyItems[i].tx = busyItems[i + 1].tx - step;
      }
    }
    if (busyItems.length && busyItems[0].tx < minSubX) {
      busyItems[0].tx = minSubX;
      for (let i = 1; i < busyItems.length; i++) {
        if (busyItems[i].tx - busyItems[i - 1].tx < step) busyItems[i].tx = Math.min(maxSubX, busyItems[i - 1].tx + step);
      }
    }
    const busyY = laneY + laneH / 2;
    busyItems.forEach((item, idx) => {
      let cur = W.subPos.get(item.sa.id);
      if (!cur) {
        cur = {x: item.tx, y: busyY, pw: busyPw, ph: busyPh};
        W.subPos.set(item.sa.id, cur);
      }
      cur.tx = item.tx;
      cur.ty = busyY;
      cur.tpw = busyPw;
      cur.tph = busyPh;
      subVisuals.push({sa: item.sa, isBusy: true, rp: item.rp, cur, laneIdx: idx});
    });
    for (const k of [...W.subPos.keys()]) if (!liveSubIds.has(k)) W.subPos.delete(k);

    // Определяем hover заранее (основные узлы + суб-агенты)
    let hoveredId = null;
    for (const p of proj.values()) {
      if (Math.abs(W.mx - p.x) <= p.pw / 2 + 4 && Math.abs(W.my - p.y) <= p.ph / 2 + 4) {
        hoveredId = p.n.id;
        W.hover = p;
        break;
      }
    }
    if (!hoveredId) {
      for (const sv of subVisuals) {
        const hw = (sv.cur.pw || dockPw) / 2 + 4;
        const hh = (sv.cur.ph || dockPh) / 2 + 4;
        if (Math.abs(W.mx - sv.cur.x) <= hw && Math.abs(W.my - sv.cur.y) <= hh) {
          const sa = sv.sa;
          hoveredId = sa.id;
          W.hover = {
            n: {
              id: sa.id,
              rawName: sa.name || sa.id,
              label: sa.name || sa.id,
              isSubagent: true,
              sub: `${sa.specialty || 'general'} · ${(sa.allow_write_paths || []).length ? 'RW' : 'read-only'}`
                + (sv.isBusy ? ` · помогает ${sa.assigned_to_name || sa.assigned_to}` : ' · свободен в пуле')
                + (sa.subagent_task ? ` · ${sa.subagent_task}` : ''),
              msgs: 0,
            }
          };
          break;
        }
      }
    }
    if (!hoveredId) W.hover = null;

    const maxCount = Math.max(1, ...W.edges.map(e => e.count || 1));

    // 1. Сначала тонкие перекрёстные связи между исполнителями, затем яркие лучи Командира
    const sortedEdges = [...W.edges].sort((ea, eb) => {
      const aL = (W.nodes.get(ea.from)?.isLeader || W.nodes.get(ea.to)?.isLeader) ? 1 : 0;
      const bL = (W.nodes.get(eb.from)?.isLeader || W.nodes.get(eb.to)?.isLeader) ? 1 : 0;
      return (aL - bL) || (ea.count - eb.count);
    });

    for (const e of sortedEdges) {
      const a = proj.get(e.from), b = proj.get(e.to);
      if (!a || !b) continue;
      const isLeaderEdge = !!(a.n.isLeader || b.n.isLeader);
      const weightRatio = Math.min(1, e.count / Math.max(8, maxCount));
      const related = !hoveredId || e.from === hoveredId || e.to === hoveredId;

      const {cx, cy} = curveCtrl(a, b, graphW, graphH, isLeaderEdge, graphTop);
      const lw = e.isAll ? 1.1 : (isLeaderEdge ? (1.4 + weightRatio * 2.8) : (0.85 + weightRatio * 1.4));
      let alpha = e.isAll ? 0.22 : (isLeaderEdge ? (0.45 + weightRatio * 0.5) : (0.14 + weightRatio * 0.28));
      if (hoveredId) alpha = related ? Math.min(1, alpha + 0.35) : alpha * 0.18;

      ctx.save();
      ctx.strokeStyle = isLeaderEdge ? (related ? th.edgeStrong : th.edge) : th.edge;
      ctx.globalAlpha = Math.max(0.06, Math.min(1, alpha));
      ctx.lineWidth = lw;
      if (e.isAll) ctx.setLineDash([4, 5]);
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.quadraticCurveTo(cx, cy, b.x, b.y);
      ctx.stroke();

      // Стрелка направления возле цели
      if (!e.isAll && (isLeaderEdge || related)) {
        const ptTip = quadPt(a, cx, cy, b, 0.84);
        const ptPre = quadPt(a, cx, cy, b, 0.79);
        const ang = Math.atan2(ptTip.y - ptPre.y, ptTip.x - ptPre.x);
        const al = 5.5;
        ctx.setLineDash([]);
        ctx.fillStyle = isLeaderEdge ? th.edgeStrong : th.edge;
        ctx.beginPath();
        ctx.moveTo(ptTip.x, ptTip.y);
        ctx.lineTo(ptTip.x - al * Math.cos(ang - 0.42), ptTip.y - al * Math.sin(ang - 0.42));
        ctx.lineTo(ptTip.x - al * Math.cos(ang + 0.42), ptTip.y - al * Math.sin(ang + 0.42));
        ctx.closePath();
        ctx.fill();
      }

      // Числовой счётчик взаимодействий на линии (сдвиг при столкновении с пилюлей)
      if (!e.isAll && e.count >= 2 && (!hoveredId || related)) {
        const tCands = isLeaderEdge ? [0.56, 0.40, 0.70, 0.30] : [0.48, 0.34, 0.64, 0.24];
        ctx.font = '600 10px Inter,system-ui,sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const txt = String(e.count);
        const tw = ctx.measureText(txt).width + 7;
        const thH = 13;
        let placedPt = null;
        for (const tPos of tCands) {
          const cand = quadPt(a, cx, cy, b, tPos);
          let hitsPill = false;
          for (const p of proj.values()) {
            if (Math.abs(cand.x - p.x) < p.pw / 2 + tw / 2 + 5 && Math.abs(cand.y - p.y) < p.ph / 2 + thH / 2 + 4) {
              hitsPill = true;
              break;
            }
          }
          if (!hitsPill) { placedPt = cand; break; }
        }
        if (placedPt) {
          ctx.fillStyle = th.bg;
          ctx.globalAlpha = 0.92;
          ctx.fillRect(placedPt.x - tw / 2, placedPt.y - 6.5, tw, thH);
          ctx.fillStyle = isLeaderEdge ? th.text : th.muted;
          ctx.fillText(txt, placedPt.x, placedPt.y + 0.5);
        }
      }
      ctx.restore();
    }

    // 2. Живые светящиеся импульсы по кривым Безье
    for (let i = W.pulses.length - 1; i >= 0; i--) {
      const pl = W.pulses[i];
      pl.t += dt * pl.speed;
      if (pl.t >= 1) { W.pulses.splice(i, 1); continue; }
      const a = proj.get(pl.from), b = proj.get(pl.to);
      if (!a || !b) continue;
      const isLeaderEdge = !!(a.n.isLeader || b.n.isLeader);
      const {cx, cy} = curveCtrl(a, b, graphW, graphH, isLeaderEdge, graphTop);
      const pt = quadPt(a, cx, cy, b, pl.t);
      const g = ctx.createRadialGradient(pt.x, pt.y, 1, pt.x, pt.y, 13);
      g.addColorStop(0, '#ffffff');
      g.addColorStop(0.4, pl.color);
      g.addColorStop(1, 'transparent');
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 13, 0, Math.PI * 2);
      ctx.fill();
    }

    // 2b. Плавный шаг анимации суб-агентов и расчёт огибающих пунктирных связей (рисуются позади основных пилюль)
    let subMoving = false;
    const tetherRoutes = [];
    const tetherBounds = {minX: 16, maxX: Math.max(40, railX - 18), minY: graphTop + 4, laneY};
    const anySubHover = !!hoveredId && subVisuals.some(sv => sv.isBusy && (hoveredId === sv.sa.id || hoveredId === sv.sa.assigned_to));
    const railCenterX = railX + railW / 2;
    const laneCenterY = laneY + laneH / 2;
    for (const sv of subVisuals) {
      const {sa, isBusy, cur, rp, laneIdx} = sv;
      const ddx = cur.tx - cur.x, ddy = cur.ty - cur.y;
      const ddw = cur.tpw - (cur.pw || cur.tpw), ddh = cur.tph - (cur.ph || cur.tph);
      if (Math.hypot(ddx, ddy) > 0.8 || Math.abs(ddw) > 0.4 || Math.abs(ddh) > 0.4) {
        // Corridor-guided motion along right rail / bottom lane so sub-agents never cross over graph nodes
        let wpX = cur.tx, wpY = cur.ty;
        if (isBusy && Math.abs(cur.y - laneCenterY) > 10) {
          wpX = railCenterX;
          wpY = laneCenterY;
        } else if (!isBusy && Math.abs(cur.x - railCenterX) > 10) {
          wpX = railCenterX;
          wpY = laneCenterY;
        }
        const k = Math.min(1, dt * 11.5);
        cur.x += (wpX - cur.x) * k;
        cur.y += (wpY - cur.y) * k;
        cur.pw = (cur.pw || cur.tpw) + ddw * k;
        cur.ph = (cur.ph || cur.tph) + ddh * k;
        subMoving = true;
      } else {
        cur.x = cur.tx;
        cur.y = cur.ty;
        cur.pw = cur.tpw;
        cur.ph = cur.tph;
      }
      if (isBusy && rp) {
        const startY = cur.y - cur.ph / 2;
        const rKey = `${cw}x${ch}|${W.rotY.toFixed(3)}|${W.rotX.toFixed(3)}|${W.zoom.toFixed(3)}|${sa.id}|${Math.round(cur.x)},${Math.round(startY)}|${Math.round(rp.x)},${Math.round(rp.y)}|${W.nodes.size}`;
        let route = W.routeCache.get(sa.id);
        if (!route || route.key !== rKey) {
          const obstacles = [];
          for (const [id, p] of proj) if (id !== sa.assigned_to) obstacles.push(p);
          const computed = routeTether(cur.x, startY, rp, obstacles, laneIdx, tetherBounds);
          route = {key: rKey, data: computed};
          W.routeCache.set(sa.id, route);
        }
        const isHi = hoveredId === sa.id || hoveredId === sa.assigned_to;
        tetherRoutes.push({sv, route: route.data, isHi});
      }
    }

    for (const tr of tetherRoutes) {
      if (tr.isHi) continue; // подсвеченную связь рисуем поверх узлов
      ctx.save();
      ctx.strokeStyle = th.subAccent;
      ctx.globalAlpha = anySubHover ? 0.16 : 0.48;
      ctx.lineWidth = 1.3;
      ctx.setLineDash([4, 4]);
      drawTetherRoute(ctx, tr.route);
      ctx.restore();
    }

    // 3. Пилюли-агенты (от дальних по Z к ближним)
    const sortedNodes = [...proj.values()].sort((a, b) => b.z - a.z);
    for (const p of sortedNodes) {
      const n = p.n;
      const isDim = hoveredId && hoveredId !== n.id && !W.edges.some(e => (e.from === hoveredId && e.to === n.id) || (e.to === hoveredId && e.from === n.id));
      const isStandby = n.state === 'standby';
      const isOff = n.state === 'offline' || n.state === 'dismissed';

      ctx.save();
      if (isOff) ctx.globalAlpha = 0.36;
      else if (isDim) ctx.globalAlpha = 0.42;

      // Лёгкий halo-контур без дорогого shadowBlur
      if (n.isLeader || hoveredId === n.id) {
        drawPill(ctx, p.x, p.y, p.pw + 5, p.ph + 5);
        ctx.strokeStyle = n.isLeader ? n.color : th.accent;
        ctx.globalAlpha *= 0.28;
        ctx.lineWidth = 2.5;
        ctx.stroke();
        ctx.globalAlpha = isOff ? 0.36 : (isDim ? 0.42 : 1);
      }

      // Дышащее кольцо ожидания для standby
      if (isStandby && !isOff) {
        const pad = 2.5 + Math.sin(ts * 0.0045) * 1.6;
        drawPill(ctx, p.x, p.y, p.pw + pad * 2, p.ph + pad * 2);
        ctx.strokeStyle = th.accent;
        ctx.globalAlpha *= 0.42;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([4, 3]);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.globalAlpha = isOff ? 0.36 : (isDim ? 0.42 : 1);
      }

      // Основная капсула-пилюля
      drawPill(ctx, p.x, p.y, p.pw, p.ph);
      ctx.fillStyle = th.node;
      ctx.fill();

      ctx.strokeStyle = hoveredId === n.id ? th.accent : (n.isLeader ? th.edgeStrong : th.nodeBorder);
      ctx.lineWidth = n.isLeader ? 1.8 : 1.15;
      if (isStandby || isOff) ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.setLineDash([]);

      // Цветная иконка-индикатор роли слева внутри пилюли
      const dotR = Math.max(4, p.ph * 0.21);
      const dotX = p.x - p.pw / 2 + p.ph * 0.5;
      ctx.fillStyle = n.color;
      ctx.beginPath();
      ctx.arc(dotX, p.y, dotR, 0, Math.PI * 2);
      ctx.fill();

      // Имя агента внутри пилюли
      const fontSize = Math.max(10, Math.min(12.2, 11.4 * p.sc));
      ctx.fillStyle = th.text;
      ctx.font = `600 ${fontSize.toFixed(1)}px Inter,system-ui,sans-serif`;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(n.label, dotX + dotR + 7, p.y + 0.5);

      // Мини-бейдж @all сверху справа у Командира
      if (n.isLeader && W.allBroadcastCount > 0) {
        const bx = p.x + p.pw / 2 - 4, by = p.y - p.ph / 2 - 1;
        const btxt = `@all ${W.allBroadcastCount}`;
        ctx.font = '600 9px Inter,system-ui,sans-serif';
        const bw = ctx.measureText(btxt).width + 10;
        drawPill(ctx, bx, by, bw, 14);
        ctx.fillStyle = th.bg;
        ctx.fill();
        ctx.strokeStyle = th.nodeBorder;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = th.text;
        ctx.textAlign = 'center';
        ctx.fillText(btxt, bx, by + 0.5);
      }

      // Мини-бейдж замков файлов / прикреплённых суб-агентов (чистая векторная типографика без эмодзи)
      if (n.locks > 0) {
        const lx = p.x + p.pw / 2 - 6, ly = p.y + p.ph / 2 + 1;
        const ltxt = `L${n.locks}`;
        ctx.font = '700 8.5px "JetBrains Mono",ui-monospace,monospace';
        const lw = ctx.measureText(ltxt).width + 10;
        drawPill(ctx, lx, ly, lw, 13.5);
        ctx.fillStyle = th.isLight ? '#fee2e2' : '#351719';
        ctx.fill();
        ctx.strokeStyle = th.red;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = th.red;
        ctx.textAlign = 'center';
        ctx.fillText(ltxt, lx, ly + 0.5);
      }
      if (n.subCount > 0) {
        const sx = p.x - p.pw / 2 + 10, sy = p.y - p.ph / 2 - 1;
        const stxt = `S${n.subCount}`;
        ctx.font = '700 8.5px "JetBrains Mono",ui-monospace,monospace';
        const sw = ctx.measureText(stxt).width + 10;
        drawPill(ctx, sx, sy, sw, 13.5);
        ctx.fillStyle = th.subBg;
        ctx.fill();
        ctx.strokeStyle = th.subAccent;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = th.subAccent;
        ctx.textAlign = 'center';
        ctx.fillText(stxt, sx, sy + 0.5);
      }
      ctx.restore();
    }

    // 3b. Подсвеченные связи суб-агентов (поверх узлов при hover на суб-агенте или заказчике)
    for (const tr of tetherRoutes) {
      if (!tr.isHi) continue;
      const {sa} = tr.sv;
      ctx.save();
      ctx.strokeStyle = th.subAccent;
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      ctx.lineDashOffset = -((ts * 0.032) % 20);
      drawTetherRoute(ctx, tr.route);
      ctx.restore();

      const taskTxt = String(sa.subagent_task || sa.assigned_to_name || '').trim();
      if (taskTxt) {
        const bp = tetherBadgePoint(tr.route);
        const label = trimLabel(taskTxt, 26);
        ctx.save();
        ctx.font = '600 10px Inter,system-ui,sans-serif';
        const bw = ctx.measureText(label).width + 14;
        const bx = Math.max(bw / 2 + 6, Math.min(cw - bw / 2 - 6, bp.x));
        const by = Math.max(graphTop + 10, Math.min(laneY - 12, bp.y));
        drawPill(ctx, bx, by, bw, 18);
        ctx.fillStyle = th.subBg;
        ctx.fill();
        ctx.strokeStyle = th.subAccent;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = th.text;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(label, bx, by + 0.5);
        ctx.restore();
      }
    }

    // 3c. Пилюли суб-агентов (в правом столбике 1 строка; в нижней полосе 2 строки с «→ заказчик»)
    for (const sv of subVisuals) {
      const {sa, isBusy, cur} = sv;
      const pw = cur.pw || (isBusy ? busyPw : dockPw);
      const ph = cur.ph || (isBusy ? busyPh : dockPh);
      const isHover = hoveredId === sa.id || (isBusy && hoveredId === sa.assigned_to);
      const isDim = anySubHover && !isHover && isBusy;
      const isRW = (sa.allow_write_paths || []).length > 0;
      const specTag = String(sa.specialty || 'gen').slice(0, isBusy ? 5 : 2).toUpperCase();
      ctx.save();
      if (isDim) ctx.globalAlpha = 0.42;
      if (isHover) {
        ctx.beginPath();
        if (isBusy && ctx.roundRect) ctx.roundRect(cur.x - pw / 2 - 2.5, cur.y - ph / 2 - 2.5, pw + 5, ph + 5, 11);
        else drawPill(ctx, cur.x, cur.y, pw + 5, ph + 5);
        ctx.strokeStyle = th.subAccent;
        ctx.globalAlpha *= 0.35;
        ctx.lineWidth = 2.5;
        ctx.stroke();
        ctx.globalAlpha = isDim ? 0.42 : 1;
      }
      ctx.beginPath();
      if (isBusy && ctx.roundRect) ctx.roundRect(cur.x - pw / 2, cur.y - ph / 2, pw, ph, 9);
      else drawPill(ctx, cur.x, cur.y, pw, ph);
      ctx.fillStyle = isBusy ? th.subBg : th.node;
      ctx.fill();
      ctx.strokeStyle = isHover ? th.text : (isBusy ? th.subAccent : th.railBorder);
      ctx.lineWidth = isHover ? 1.6 : (isBusy ? 1.2 : 1.05);
      if (!isBusy) ctx.setLineDash([3, 3]);
      ctx.stroke();
      ctx.setLineDash([]);

      if (isBusy && ph >= 34) {
        const topY = cur.y - 7.5;
        const botY = cur.y + 8.5;
        const dx = cur.x - pw / 2 + 12;
        ctx.fillStyle = th.subAccent;
        ctx.beginPath();
        ctx.arc(dx, topY, 3.4, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = th.text;
        ctx.font = '600 10.5px Inter,system-ui,sans-serif';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.fillText(trimLabel(sa.name || sa.id, pw < 116 ? 8 : 10), dx + 7, topY + 0.5);
        ctx.fillStyle = isRW ? '#d99b3d' : th.subAccent;
        ctx.font = '600 8.5px "JetBrains Mono",ui-monospace,monospace';
        ctx.textAlign = 'right';
        ctx.fillText(isRW ? 'RW' : specTag, cur.x + pw / 2 - 8, topY + 0.5);
        ctx.fillStyle = th.muted;
        ctx.font = '500 9.5px Inter,system-ui,sans-serif';
        ctx.textAlign = 'left';
        const reqLabel = trimLabel(sa.assigned_to_name || sa.assigned_to || '', pw < 116 ? 11 : 15);
        ctx.fillText(`→ ${reqLabel}`, cur.x - pw / 2 + 10, botY);
      } else {
        const dx = cur.x - pw / 2 + 12;
        ctx.fillStyle = th.subAccent;
        ctx.beginPath();
        ctx.arc(dx, cur.y, 3.6, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = th.text;
        ctx.font = '600 10.5px Inter,system-ui,sans-serif';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.fillText(trimLabel(sa.name || sa.id, 10), dx + 8, cur.y + 0.5);
        ctx.fillStyle = isRW ? '#d99b3d' : th.subAccent;
        ctx.font = '600 8.5px "JetBrains Mono",ui-monospace,monospace';
        ctx.textAlign = 'right';
        ctx.fillText(isRW ? 'RW' : specTag, cur.x + pw / 2 - 8, cur.y + 0.5);
      }
      ctx.restore();
    }

    // 4. Тултип при наведении (кэш DOM + GPU transform без reflow на 60 FPS)
    const tip = $('#swarm3d-tip');
    if (tip) {
      if (W.hover) {
        const hn = W.hover.n;
        const tkey = `${hn.id}|${hn.sub || ''}|${hn.msgs || 0}|${hn.locks || 0}`;
        if (W.tipKey !== tkey) {
          W.tipKey = tkey;
          tip.replaceChildren(
            h('b', { text: hn.rawName || hn.label }),
            h('div', { class: 'small muted', text: hn.sub || '' }),
            h('div', { class: 'small muted', text: _t('swarm.tip_links', {n: hn.msgs || 0}, `Links/messages: ${hn.msgs || 0}`) }),
          );
          tip.classList.remove('hidden');
          W.tipW = tip.offsetWidth || 240;
          W.tipH = tip.offsetHeight || 88;
        }
        const tw = W.tipW || 240, th = W.tipH || 88;
        const tx = Math.round(W.mx + 14 + tw > cw - 8 ? Math.max(8, W.mx - tw - 12) : Math.max(8, W.mx + 14));
        const ty = Math.round(W.my + 14 + th > ch - 8 ? Math.max(8, W.my - th - 12) : Math.max(8, W.my + 14));
        tip.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
      } else if (W.tipKey) {
        W.tipKey = '';
        tip.classList.add('hidden');
      }
    }

    // Планируем следующий кадр только если граф реально анимируется (0% CPU в покое)
    let hasStandby = false;
    for (const n of W.nodes.values()) {
      if (n.state === 'standby') { hasStandby = true; break; }
    }
    if (W.autoOrbit || W.drag || W.pulses.length > 0 || Math.abs(W.targetZoom - W.zoom) > 0.002 || hasStandby || subMoving || anySubHover) {
      W.raf = requestAnimationFrame(draw);
    }
  }

  function renderPanel() {
    const d = activeData();
    const b = $('#b-swarm');
    if (b) {
      const cnt = (state.agents || []).length;
      b.textContent = state.enabled ? (cnt || 'ON') : '';
      b.classList.toggle('hot', state.enabled);
    }
    const dot = $('#s3d-dot'), stEl = $('#s3d-status'), tog = $('#sw-toggle'), apBtn = $('#sw-autopilot');
    if (dot) dot.className = 'pdot ' + (d.enabled ? 'on' : '');
    if (stEl) stEl.textContent = d.enabled
      ? _t('swarm.status_active', {ver: d.state_ver || 1, agents: (d.agents || []).length, tasks: (d.tasks || []).length, locks: (d.locks || []).length})
      : _t('swarm.status_off');
    if (tog) {
      tog.textContent = d.enabled ? _t('swarm.disable') : _t('swarm.enable');
      tog.classList.toggle('on', !!d.enabled);
    }
    if (apBtn) {
      const apOn = !!state.autopilot_enabled;
      const apLbl = $('#sw-autopilot-lbl');
      const txt = apOn ? _t('swarm.autopilot_on') : _t('swarm.autopilot_off');
      if (apLbl) apLbl.textContent = txt;
      else apBtn.textContent = txt;
      apBtn.classList.toggle('on', apOn);
    }
    const goalIn = $('#sw-goal');
    if (goalIn && document.activeElement !== goalIn) goalIn.value = state.goal || '';

    // Участники + Суб-агенты + очередь
    const agBox = $('#sw-agents');
    const agents = d.agents || [];
    const subSum = d.subagents_summary || {};
    const subQueue = d.subagent_queue || [];
    if ($('#sw-agents-cnt')) $('#sw-agents-cnt').textContent = String(agents.length);
    if ($('#sw-sub-summary')) {
      $('#sw-sub-summary').textContent = subSum.total
        ? `${subSum.busy || 0}/${subSum.total}` + (subSum.queued ? _t('swarm.queue_suffix', {n: subSum.queued}) : '')
        : '';
    }
    if (agBox) {
      const stLabel = st => st === 'standby' ? _t('swarm.state_waiting') : (st === 'offline' ? _t('swarm.state_offline') : (st === 'dismissed' ? _t('swarm.state_dismissed') : _t('swarm.state_working')));
      const mainA = agents.filter(a => !(a.is_subagent || String(a.role || '').toLowerCase() === 'subagent'));
      const subA = agents.filter(a => (a.is_subagent || String(a.role || '').toLowerCase() === 'subagent'));
      const rows = mainA.map(a => h('div', {class: 'swarm-item'},
        h('div', {style: 'flex:1;min-width:0'},
          a.is_leader && window.IC ? h('span', {style: 'color:var(--accent);margin-right:4px;display:inline-flex;vertical-align:-2px'}, window.IC('crown', 12)) : null,
          h('b', {text: a.name || a.id}), ' ',
          h('span', {class: 'swarm-pill ' + (a.is_leader ? 'done' : 'in_progress'), text: a.role || 'unassigned'}),
          a.focus ? h('div', {class: 'small muted', text: a.focus}) : null),
        h('span', {class: 'small muted', text: stLabel(a.state || (a.active ? 'working' : 'offline'))}),
        (!demoMode && !a.is_leader && a.active) ? h('button', {class: 'btn xs ghost icon-only', title: _t('swarm.sub_make_leader'), onclick: () => api('/api/swarm/leader', {sid: a.id}).then(r => { sync(r.swarm); toast(_t('swarm.sub_leader_updated')); }).catch(e => toast(e.message, true))}, window.IC ? window.IC('crown', 12) : 'L') : null,
        (!demoMode && a.active) ? h('button', {class: 'btn xs ghost icon-only', title: _t('swarm.sub_dismiss'), onclick: () => api('/api/swarm/dismiss', {sid: a.id}).then(r => { sync(r.swarm); toast(_t('swarm.sub_dismiss_toast')); }).catch(e => toast(e.message, true))}, window.IC ? window.IC('stop', 11) : '×') : null
      ));
      if (subA.length) {
        rows.push(h('div', {class: 'small muted', style: 'margin-top:6px;font-weight:600', text: _t('swarm.sub_pool_title', {n: subA.length})}));
        for (const sa of subA) {
          const busy = sa.subagent_state === 'assigned';
          const rw = (sa.allow_write_paths || []).length > 0;
          rows.push(h('div', {class: 'swarm-item'},
            h('div', {style: 'flex:1;min-width:0'},
              h('b', {text: sa.name || sa.id}), ' ',
              h('span', {class: 'swarm-pill subagent', text: (sa.specialty || 'general') + (rw ? ' · RW' : ' · RO')}),
              h('div', {class: 'small muted', text: busy ? (`→ ${sa.assigned_to_name || sa.assigned_to}: ${sa.subagent_task || ''}`) : _t('swarm.sub_docked_hint')})),
            (!demoMode && busy) ? h('button', {class: 'btn xs ghost icon-only', title: _t('swarm.sub_return_btn'), onclick: () => api('/api/swarm/subagent_release', {sid: sa.id}).then(r => { sync(r.swarm); toast(_t('swarm.sub_return_toast')); }).catch(e => toast(e.message, true))}, window.IC ? window.IC('undo', 12) : '↩') : null,
            (!demoMode && sa.active) ? h('button', {class: 'btn xs ghost icon-only', title: _t('swarm.sub_release'), onclick: () => api('/api/swarm/dismiss', {sid: sa.id}).then(r => sync(r.swarm)).catch(e => toast(e.message, true))}, window.IC ? window.IC('stop', 11) : '×') : null
          ));
        }
      }
      if (subQueue.length) {
        rows.push(h('div', {class: 'small muted', style: 'margin-top:6px;font-weight:600', text: _t('swarm.sub_queue_title', {n: subQueue.length})}));
        for (const q of subQueue) {
          rows.push(h('div', {class: 'swarm-item'},
            h('div', {style: 'flex:1'},
              h('b', {text: q.id + ' '}), h('span', {text: `${q.requester_name}: ${q.task}`}))));
        }
      }
      agBox.replaceChildren(...(rows.length ? rows : [h('div', {class: 'small muted', text: _t('swarm.members_empty')})]));
    }

    // Отправитель и получатели в чате роя (только активные, Командир сверху, суб-агенты внизу, мультивыбор галочками)
    const toMenu = $('#sw-to-menu');
    const selAs = $('#sw-say-as');
    if (toMenu || selAs) {
      const liveSel = (state.agents || [])
        .filter(a => (a.state !== 'offline' && a.state !== 'dismissed') || a.id === state.leader_sid)
        .sort((a, b) => {
          const aLead = a.is_leader ? 2 : (a.is_subagent ? 0 : 1);
          const bLead = b.is_leader ? 2 : (b.is_subagent ? 0 : 1);
          return (bLead - aLead) || String(a.id).localeCompare(String(b.id), undefined, {numeric: true});
        });
      const nameCounts = new Map();
      for (const a of liveSel) {
        const n = a.name || a.id;
        nameCounts.set(n, (nameCounts.get(n) || 0) + 1);
      }
      const agentOpts = liveSel.map(a => {
        const base = a.name || a.id;
        const prefix = a.is_leader ? '[L] ' : (a.is_subagent ? '[S] ' : '');
        const label = prefix + (nameCounts.get(base) > 1 ? `${base} (${a.id})` : base);
        const roleHint = a.is_leader ? 'Leader' : (a.is_subagent ? (a.specialty || 'sub') : (a.role && a.role !== 'unassigned' ? a.role : ''));
        return {id: a.id, label, roleHint};
      });
      lastAgentOpts = agentOpts;
      const validIds = new Set(agentOpts.map(o => o.id));
      if (!selectedTo.has('all')) {
        for (const id of [...selectedTo]) {
          if (!validIds.has(id)) selectedTo.delete(id);
        }
        if (!selectedTo.size) selectedTo = new Set(['all']);
      }
      if (toMenu) {
        renderToMenu();
        updateToTriggerLabel();
      }
      if (selAs) {
        const curAs = selAs.value || 'user';
        selAs.replaceChildren(h('option', {value: 'user', text: _t('swarm.say_from_user')}),
          ...agentOpts.map(o => h('option', {value: o.id, text: _t('swarm.say_from_prefix') + o.label})));
        if ([...selAs.options].some(o => o.value === curAs)) selAs.value = curAs;
      }
    }

    // Доска решений
    const dBox = $('#sw-decisions');
    const decs = d.decisions || [];
    if ($('#sw-dec-ver')) $('#sw-dec-ver').textContent = 'v' + String(d.decisions_version || 0) + (decs.length ? ' · ' + decs.length : '');
    if (dBox) {
      dBox.replaceChildren(...(decs.length ? decs.map(dec => h('div', {class: 'swarm-item', style: 'align-items:flex-start'},
        h('div', {style: 'flex:1;min-width:0;overflow-wrap:anywhere;word-break:break-word;white-space:pre-wrap'},
          h('b', {text: (dec.id || 'D') + ' '}), h('span', {text: dec.text})),
        !demoMode ? h('button', {class: 'btn xs ghost', text: '×', title: 'Удалить правило', onclick: () => api('/api/swarm/decision', {op: 'delete', decision_id: dec.id}).then(r => sync(r.swarm)).catch(e => toast(e.message, true))}) : null
      )) : [h('div', {class: 'small muted', text: 'Пока пусто. Решения отсюда автоматически получают все новые агенты при join.'})]));
    }

    // Доска задач
    const tBox = $('#sw-tasks');
    const tasks = d.tasks || [];
    const archCnt = Number(d.archived_done_count || 0);
    if ($('#sw-tasks-cnt')) $('#sw-tasks-cnt').textContent = String(tasks.length);
    if ($('#sw-tasks-sub')) $('#sw-tasks-sub').textContent = 'DAG-доска задач' + (archCnt > 0 ? ` · +${archCnt} в архиве` : '');
    const tStatusLabel = st => st === 'done' ? 'готово' : (st === 'review' ? 'на проверке' : (st === 'in_progress' ? 'в работе' : (st === 'blocked' ? 'блок' : 'свободно')));
    const priLabel = p => p === 'critical' ? 'CRIT' : (p === 'high' ? 'HIGH' : (p === 'low' ? 'LOW' : ''));
    if (tBox) {
      tBox.replaceChildren(...(tasks.length ? tasks.map(t => {
        const pri = priLabel(t.priority);
        const deps = (t.depends_on || []).length ? ' · ждёт: ' + t.depends_on.join(', ') : '';
        const chk = t.check_result ? ` · cmd rc=${t.check_result.rc}` : '';
        const meta = (t.owner_name ? ' · ' + t.owner_name : '') + deps + chk;
        const detStr = String(t.details || '').trim();
        const accStr = String(t.acceptance || '').trim();
        const accPreview = accStr.length > 140 ? accStr.slice(0, 139) + '…' : accStr;
        const hasMore = !!(detStr || t.result || t.review_note || t.check_cmd || (t.files && t.files.length) || accStr.length > 140);
        const detPreview = detStr ? (detStr.length > 110 ? detStr.slice(0, 109).replace(/\s+/g, ' ') + '…' : detStr.replace(/\s+/g, ' ')) : '';
        return h('div', {class: 'swarm-item sw-task-item'},
          h('div', {class: 'sw-task-body', title: 'Нажми, чтобы открыть полный текст задачи', onclick: () => openTaskModal(t)},
            h('b', {text: t.id + ' '}),
            pri ? h('span', {class: 'swarm-pill ' + (t.priority === 'critical' ? 'in_progress' : 'pending'), text: pri, style: 'margin-right:4px'}) : null,
            h('span', {class: 'sw-task-title', text: t.title}),
            meta ? h('span', {class: 'small muted', text: meta}) : null,
            detPreview ? h('div', {class: 'small muted', style: 'margin-top:3px', text: detPreview}) : null,
            accPreview ? h('div', {class: 'small muted', style: 'margin-top:2px', text: '✓ ' + accPreview}) : null,
            hasMore ? h('div', {class: 'sw-task-more', text: detStr ? `⤢ Подробнее (${detStr.length} симв.)` : '⤢ Подробнее'}) : null),
          h('span', {class: 'swarm-pill ' + (t.status || 'pending'), text: tStatusLabel(t.status)}),
          !demoMode ? h('button', {class: 'btn xs ghost', text: '✓', title: 'Переключить статус', onclick: () => api('/api/swarm/task', {op: 'toggle', task_id: t.id}).catch(e => toast(e.message, true))}) : null,
          !demoMode ? h('button', {class: 'btn xs ghost', text: '×', title: 'Удалить', onclick: () => api('/api/swarm/task', {op: 'delete', task_id: t.id}).catch(e => toast(e.message, true))}) : null
        );
      }) : [h('div', {class: 'small muted', text: 'Доска пуста. Добавь задачи здесь или поручи Лидеру разбить цель.'})]));
    }

    // Занятые файлы и build_lock
    const blBox = $('#sw-build-lock');
    if (blBox) {
      const bl = d.build_lock;
      if (bl && bl.owner_name) {
        blBox.classList.remove('hidden');
        blBox.textContent = `Build lock: ${bl.owner_name} (${bl.label || 'build'})`;
      } else {
        blBox.classList.add('hidden');
      }
    }
    const lBox = $('#sw-locks');
    const locks = d.locks || [];
    if (lBox) {
      lBox.replaceChildren(...(locks.length ? locks.map(lk => h('div', {class: 'swarm-item'},
        h('div', {style: 'overflow:hidden;text-overflow:ellipsis'}, h('code', {text: lk.path}), h('div', {class: 'small muted', text: (lk.owner_name || '') + ' · ' + (lk.reason || '')})),
        !demoMode ? h('button', {class: 'btn xs ghost', text: 'Снять', onclick: () => api('/api/swarm/unlock', {path: lk.path}).catch(e => toast(e.message, true))}) : null
      )) : [h('div', {class: 'small muted', text: 'Заблокированных файлов нет.'})]));
    }

    // Чат роя (ответы тебе подсвечиваются синим; не дёргаем скролл, если ты читаешь выше)
    const cBox = $('#sw-chat');
    const msgs = d.messages || [];
    if ($('#sw-msgs-cnt')) $('#sw-msgs-cnt').textContent = String(msgs.length);
    if (cBox) {
      const qStr = chatSearch.trim().toLowerCase();
      const msgSig = (msgs.length
        ? `${msgs.length}:${msgs[0].id || msgs[0].time}:${msgs[msgs.length - 1].id || msgs[msgs.length - 1].time}`
        : '0') + `|${chatFilter}|${qStr}`;
      if (cBox.dataset.msgSig !== msgSig) {
        const wasInited = cBox.dataset.inited === '1';
        const nearBottom = !wasInited || (cBox.scrollHeight - cBox.scrollTop - cBox.clientHeight) <= 60;
        const prevTop = cBox.scrollTop;
        const isReplyToUser = (m, idx) => {
          if (!m || m.from_id === 'user') return false;
          if (m.is_report) return true;
          const toL = String(m.to || '').trim().toLowerCase();
          if (/(^|[\s,(])(ты|user|owner|владелец|доклад)([\s,)]|$)/.test(toL)) return true;
          // Если сообщение явно адресовано лидеру или другому агенту — это НЕ ответ тебе
          if (toL && toL !== 'all') return false;
          // Если ты только что написал конкретному агенту/лидеру (или группе агентов) и он ответил следующим сообщением в @all
          if (idx > 0 && msgs[idx - 1] && msgs[idx - 1].from_id === 'user') {
            const prevParts = String(msgs[idx - 1].to || '').toLowerCase().split(/[;,]+/).map(s => s.trim()).filter(Boolean);
            if (prevParts.length && !prevParts.includes('all') && m.from_id && prevParts.includes(String(m.from_id).toLowerCase())) return true;
          }
          return false;
        };
        const isDirectAnswerToUser = (m, idx) => {
          if (!m || m.from_id === 'user') return false;
          const fromL = String(m.from_id || '').trim().toLowerCase();
          for (let j = idx - 1; j >= Math.max(0, idx - 4); j--) {
            const pm = msgs[j];
            if (!pm) continue;
            if (pm.from_id === 'user') {
              const dt = (m.time || 0) - (pm.time || 0);
              if (dt > 180) return false;
              const pParts = String(pm.to || '').toLowerCase().split(/[;,]+/).map(s => s.trim()).filter(Boolean);
              if (!pParts.length || pParts.includes('all') || pParts.includes(fromL) || (pParts.includes('leader') && fromL.startsWith('leader'))) {
                return true;
              }
              return false;
            }
            // Если этот же агент уже отвечал пользователю раньше, следующий его доклад — уже отдельный доклад
            if (fromL && String(pm.from_id || '').trim().toLowerCase() === fromL && isReplyToUser(pm, j)) {
              return false;
            }
          }
          return false;
        };
        const cards = [];
        for (let idx = 0; idx < msgs.length; idx++) {
          const m = msgs[idx];
          const isOwner = m.from_id === 'user';
          const isReply = isReplyToUser(m, idx);
          const isReportCard = isReply && !!m.is_report && !isDirectAnswerToUser(m, idx);
          if (chatFilter === 'me' && !isReply && !isOwner) continue;
          if (chatFilter === 'reports' && !isReportCard) continue;
          if (qStr) {
            const hay = `${m.from_name || ''} ${m.from_role || ''} ${formatMsgTo(m.to)} ${m.text || ''}`.toLowerCase();
            if (!hay.includes(qStr)) continue;
          }
          const cls = 'swarm-msg' + (isOwner ? ' owner' : (isReply ? (' to-owner' + (isReportCard ? ' is-report' : '')) : ''));
          const headLeft = h('span', {},
            isReply ? h('span', {class: 'swarm-reply-badge', text: isReportCard ? 'ДОКЛАД ТЕБЕ' : 'ОТВЕТ ТЕБЕ'}) : null,
            (m.from_name || '') + (m.from_role ? ' (' + m.from_role + ')' : '') + ' → ' + formatMsgTo(m.to));
          const canReply = !isOwner && m.from_id && m.from_id !== 'user';
          const headRight = h('span', {class: 'sw-msg-right'},
            canReply ? h('button', {class: 'sw-reply-btn', type: 'button', text: '↩', title: `Ответить ${m.from_name || m.from_id}`, onclick: () => replyToAgent(m.from_id)}) : null,
            h('span', {text: hm(m.time)})
          );
          cards.push(h('div', {class: cls},
            h('div', {class: 'meta'}, headLeft, headRight),
            h('div', {text: m.text})
          ));
        }
        const emptyTxt = msgs.length ? 'По фильтру сообщений не найдено.' : 'Здесь появится живая переписка агентов между собой и твои команды рою.';
        cBox.replaceChildren(...(cards.length ? cards : [h('div', {class: 'small muted', text: emptyTxt})]));
        cBox.dataset.msgSig = msgSig;
        cBox.dataset.inited = '1';
        if (nearBottom) {
          cBox.scrollTop = cBox.scrollHeight;
        } else {
          cBox.scrollTop = prevTop;
        }
      }
    }
  }

  function updateBadgeOnly() {
    const b = $('#b-swarm');
    if (b) {
      const cnt = (state.agents || []).length;
      b.textContent = state.enabled ? (cnt || 'ON') : '';
      b.classList.toggle('hot', state.enabled);
    }
  }

  function sync(next) {
    if (next) state = next;
    if ((state.agents || []).length > 0) demoMode = false;
    updateBadgeOnly();
    const reps = state.reports || [];
    if (!seenInit) {
      seenInit = true;
      lastNotifReportId = reps.length ? Number(reps[reps.length - 1].id || reps.length) : 0;
      lastShutdownSeen = !!state.shutdown;
    } else {
      for (const r of reps) {
        const rid = Number(r.id || 0);
        if (rid > lastNotifReportId) {
          lastNotifReportId = rid;
          if (r.level === 'need_human') {
            notifyHuman('Рой ждёт твоего ответа', `${r.from_name || 'Командир'}: ${r.text || ''}`);
          }
        }
      }
      if (state.shutdown && !lastShutdownSeen) {
        lastShutdownSeen = true;
        notifyHuman('Рой завершил работу', (state.shutdown_info && state.shutdown_info.reason) || 'Цель выполнена');
      } else if (!state.shutdown) {
        lastShutdownSeen = false;
      }
    }
    for (const ev of (state.events || [])) {
      if (ev.id > lastEvId) {
        lastEvId = ev.id;
        if (W.visible) {
          const col = ev.kind === 'lock' || ev.kind === 'shutdown' ? '#f87171'
            : (ev.kind === 'task_done' ? '#34d399'
            : (ev.kind === 'report' ? '#a78bfa'
            : (ev.kind === 'assign' ? '#fbbf24' : '#38bdf8')));
          spawnPulse(ev.from, ev.to, col, ev.label);
        }
      }
    }
    if (!W.visible) return;
    rebuildGraph();
    renderPanel();
    requestDraw();
  }

  function setVisible(v) {
    W.visible = !!v;
    if (W.visible) {
      measureSwarmCanvas();
      rebuildGraph();
      renderPanel();
      requestDraw();
    }
  }

  const SW_MAX_GOAL = 12000;

  function openGoalModal() {
    const goalIn = $('#sw-goal');
    const curVal = (goalIn && goalIn.value) || state.goal || '';
    const counter = h('div', {class: 'small muted', style: 'margin-top:6px'});
    const ta = h('textarea', {
      class: 'sw-modal-ta',
      value: curVal,
      maxlength: SW_MAX_GOAL,
      placeholder: 'Подробная цель / ТЗ для Командира и всего Роя (до 12 000 символов)…',
    });
    const updCount = () => { counter.textContent = `${ta.value.length} / ${SW_MAX_GOAL} символов`; };
    ta.addEventListener('input', updCount);
    const saveGoal = () => {
      const val = (ta.value || '').trim();
      api('/api/swarm/goal', {goal: val}).then(r => {
        if (goalIn) goalIn.value = (r.swarm && r.swarm.goal) || val;
        sync(r.swarm);
        closeModal();
        toast('Цель роя сохранена');
      }).catch(e => toast(e.message, true));
    };
    ta.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); saveGoal(); }
    });
    updCount();
    modal('Цель роя (полный текст)', [ta, counter], [
      h('button', {class: 'btn sm', text: 'Копировать', onclick: () => copyText(ta.value, 'Цель скопирована')}),
      h('button', {class: 'btn sm', text: 'Отмена', onclick: () => closeModal()}),
      h('button', {class: 'btn sm primary', text: 'Сохранить (Ctrl+Enter)', onclick: saveGoal}),
    ]);
    setTimeout(() => ta.focus(), 20);
  }

  function openTaskModal(t) {
    if (!t) return;
    const stMap = {done: 'готово', review: 'на проверке', in_progress: 'в работе', blocked: 'блок', pending: 'свободно'};
    const metaParts = [
      t.priority && t.priority !== 'normal' ? `Приоритет: ${t.priority.toUpperCase()}` : '',
      `Статус: ${stMap[t.status] || t.status || 'свободно'}`,
      t.owner_name ? `Исполнитель: ${t.owner_name}` : '',
      (t.depends_on || []).length ? `Зависит от: ${t.depends_on.join(', ')}` : '',
    ].filter(Boolean);
    const body = [
      metaParts.length ? h('div', {class: 'small muted', style: 'margin-bottom:8px', text: metaParts.join(' · ')}) : null,
      h('div', {class: 'small muted', style: 'font-weight:600;margin-top:4px', text: 'Заголовок'}),
      h('pre', {class: 'sw-task-full-pre', text: t.title || ''}),
    ];
    if (t.details) {
      body.push(h('div', {class: 'small muted', style: 'font-weight:600;margin-top:10px', text: `Описание / ТЗ (${String(t.details).length} симв.)`}));
      body.push(h('pre', {class: 'sw-task-full-pre', text: String(t.details)}));
    }
    if (t.acceptance) {
      body.push(h('div', {class: 'small muted', style: 'font-weight:600;margin-top:10px', text: 'Критерии приёмки (acceptance)'}));
      body.push(h('pre', {class: 'sw-task-full-pre', text: String(t.acceptance)}));
    }
    if ((t.files || []).length) {
      body.push(h('div', {class: 'small muted', style: 'font-weight:600;margin-top:10px', text: 'Файлы'}));
      body.push(h('pre', {class: 'sw-task-full-pre', text: t.files.join('\n')}));
    }
    if (t.check_cmd) {
      body.push(h('div', {class: 'small muted', style: 'font-weight:600;margin-top:10px', text: 'check_cmd'}));
      body.push(h('pre', {class: 'sw-task-full-pre', text: t.check_cmd + (t.check_cwd ? `\n(cwd: ${t.check_cwd})` : '')}));
    }
    if (t.check_result) {
      body.push(h('div', {class: 'small muted', style: 'font-weight:600;margin-top:10px', text: `check_result (rc=${t.check_result.rc})`}));
      body.push(h('pre', {class: 'sw-task-full-pre', text: String(t.check_result.tail || '')}));
    }
    if (t.result) {
      body.push(h('div', {class: 'small muted', style: 'font-weight:600;margin-top:10px', text: 'Результат'}));
      body.push(h('pre', {class: 'sw-task-full-pre', text: String(t.result)}));
    }
    if (t.review_note) {
      body.push(h('div', {class: 'small muted', style: 'font-weight:600;margin-top:10px', text: 'Комментарий ревью'}));
      body.push(h('pre', {class: 'sw-task-full-pre', text: String(t.review_note)}));
    }
    const copyPayload = [
      `${t.id}: ${t.title || ''}`,
      t.details ? `\n${t.details}` : '',
      t.acceptance ? `\nAcceptance:\n${t.acceptance}` : '',
      t.result ? `\nResult:\n${t.result}` : '',
    ].filter(Boolean).join('\n');
    modal(`Задача ${t.id || ''}`, body, [
      h('button', {class: 'btn sm', text: 'Копировать', onclick: () => copyText(copyPayload, 'Текст задачи скопирован')}),
      h('button', {class: 'btn sm primary', text: 'Закрыть', onclick: () => closeModal()}),
    ]);
  }

  async function openArchiveModal() {
    try {
      const data = await api('/api/swarm/archive?limit=100');
      const tasks = data.tasks || [];
      const past = data.past_runs || [];
      const body = [];
      if (past.length) {
        body.push(h('div', {class: 'small muted', style: 'margin-bottom:8px', text: `Предыдущих архивных забегов в swarm_archives/: ${past.length}`}));
      }
      if (!tasks.length) {
        body.push(h('div', {class: 'muted', text: 'Архив текущего забега пуст.'}));
      } else {
        body.push(h('div', {class: 'swarm-list', style: 'max-height:55vh'},
          ...tasks.map(t => h('div', {class: 'swarm-item sw-task-item'},
            h('div', {class: 'sw-task-body', title: 'Нажми, чтобы открыть полный текст задачи', onclick: () => openTaskModal(t)},
              h('b', {text: t.id + ' '}), h('span', {class: 'sw-task-title', text: t.title || ''}),
              h('div', {class: 'small muted', text: [
                t.owner_name ? 'исп.: ' + t.owner_name : '',
                t.reviewer ? 'ревью: ' + t.reviewer : '',
                t.check_result ? 'check rc=' + t.check_result.rc : '',
              ].filter(Boolean).join(' · ')})),
            h('span', {class: 'swarm-pill done', text: 'готово'})))));
      }
      modal(`Архив задач роя (${tasks.length})`, body);
    } catch (e) { toast('Ошибка архива: ' + e.message, true); }
  }

  function buildLeaderPrompt() {
    const goal = (($('#sw-goal') && $('#sw-goal').value) || state.goal || '').trim();
    return [
      'Ты — Командир команды агентов (Swarm) в Ncodex. Организуй работу исполнителей, веди общую доску задач и решений, проверяй результаты и доведи цель до полного завершения.',
      goal ? `Общая цель: ${goal}` : 'Общая цель: (уточни из контекста проекта или сообщения пользователя).',
      '',
      'Протокол Командира (совместим с ChatGPT, Gemini, Claude):',
      '1. Старт: вызови workspace_info (живая карта всех инструментов/плагинов) и swarm(action="join", role="leader", name="Командир"). Запомни your_agent_id и передавай agent_id в каждом вызове. Подробная справка при необходимости: ncodex_help(topic="swarm").',
      '2. Общие правила: зафиксируй ключевые решения через swarm(action="decisions", op="add", agent_id=..., text="..."), чтобы каждый вошедший агент получил их автоматически.',
      '3. План и DAG-доска: разбей цель на независимые подзадачи и добавь через swarm(action="board", op="add", agent_id=..., title="[Роль] Название", details="ТЗ", files=[...], priority="high"|"normal", depends_on=["T1"], acceptance="критерии приёмки", check_cmd="команда проверки", check_cwd="..."). Держи 3–5 свободных задач в очереди для auto_claim.',
      '4. Назначение, имена и ревью: следи за командой через read-only swarm_read(action="status", agent_id=..., since_ver=v). При assign(...) задавай исполнителю короткое понятное имя (name="Оружие-3D" / "UI-Сетка"). Для быстрой разведки, чтения больших логов, тестов или ревью используй пул суб-агентов (чтобы не забивать свой контекст): swarm(action="subagent", op="request", agent_id=..., task="...", name="Поиск-Багов", specialty="scout|qa|reviewer|3d"). Закрывай review-задачи через board(op="done", task_id=...) или возвращай через board(op="reject", note="...").',
      '5. Непрерывное дежурство (Keep-Alive): докладывай вехи в панель через swarm(action="report", ...). Всегда выполняй директиву `next` из ответа (обычно swarm_read(action="wait", agent_id=..., timeout_sec=28, since_ver=v)). После любой паузы восстанавливай контекст за 1 вызов: swarm(action="resume", agent_id=...). Не пиши финальный итог пользователю, пока цель не закрыта.',
      '6. Завершение: только когда всё проверено, вызови swarm(action="shutdown", agent_id=..., reason="Цель выполнена").'
    ].join('\n');
  }

  function buildWorkerPrompt() {
    const goal = (($('#sw-goal') && $('#sw-goal').value) || state.goal || '').trim();
    return [
      'Ты — Исполнитель в команде агентов (Swarm) Ncodex под управлением Командира.',
      goal ? `Общая цель команды: ${goal}` : '',
      '',
      'Протокол Исполнителя (совместим с ChatGPT, Gemini, Claude):',
      '1. Вход: вызови workspace_info и swarm(action="join", role="unassigned"). Запомни your_agent_id (например ag-2) и передавай agent_id в каждом вызове swarm / swarm_read и инструментов правки. Прочитай decisions из ответа join.',
      '2. Связь: координируйся внутри Роя через swarm(action="say", agent_id=..., to="leader", text="...") — не уходи в основной чат к пользователю с промежуточными отчётами.',
      '3. Получение задачи и короткое имя: проверь swarm_read(action="inbox", agent_id=..., since_ver=v). Забирая задачу через swarm(action="board", op="claim", agent_id=..., task_id=..., name="Короткое-Имя") или получив приказ от Командира, сразу поставь себе короткое понятное имя из 1-3 слов по сути задачи (например "Оружие-3D", "Физика", "UI-Сетка") через name=... или swarm(action="rename", agent_id=..., name="..."). Если задач пока нет - переходи к swarm_read(action="wait", agent_id=..., timeout_sec=28, since_ver=v).',
      '4. Работа и разгрузка контекста через суб-агентов: перед правкой заблокируй файлы через swarm(action="lock", agent_id=..., paths=[...]), перед сборкой/тестами бери build_lock. ВАЖНО: активно используй свободных суб-агентов из правого столбика! Если нужно поискать по множеству файлов, прочитать длинные логи, прогнать тесты, проверить регрессии или сделать быструю проверку - отдай это суб-агенту: swarm(action="subagent", op="request", agent_id=..., task="...", name="Поиск-Логов", specialty="scout|qa|reviewer"). Суб-агент потратит СВОЙ контекст и вернёт тебе короткую готовую выжимку, а твой контекст останется чистым.',
      '5. Сдача и авто-продолжение: сдай задачу через swarm(action="board", op="review", agent_id=..., task_id=..., details="что сделано и проверено", auto_claim=true). Если вернулась next_task — сразу начинай её; иначе сразу выполняй директиву `next` (swarm_read wait). После перерыва — swarm(action="resume", agent_id=...). Останавливайся только по сигналу dismiss или shutdown.'
    ].filter(Boolean).join('\n');
  }

  function buildSubagentPrompt() {
    const goal = (($('#sw-goal') && $('#sw-goal').value) || state.goal || '').trim();
    return [
      'Ты — Суб-агент (универсальный дежурный помощник) в пуле Роя Ncodex. Ты ждёшь в правом столбике и временно помогаешь тому агенту (Командиру или Исполнителю), который тебя запросил.',
      goal ? `Общая цель команды: ${goal}` : '',
      '',
      'Протокол Суб-агента:',
      '1. Вход в пул: вызови workspace_info и swarm(action="join", role="subagent", specialty="general"). (При желании укажи specialty: scout | qa | reviewer | 3d | ui | backend.) Запомни your_agent_id и передавай agent_id в каждом вызове.',
      '2. Ожидание вызова и короткое имя: сразу встань на дежурство через swarm_read(action="wait", agent_id=..., timeout_sec=28, since_ver=v). Не бери крупные задачи с общей доски - жди wake="subagent_task". Получив задание, при необходимости сразу поставь себе короткое понятное имя из 1-3 слов по сути текущего поручения (например "Поиск-Багов", "Тест-Сборки", "Аудит-UI") через swarm(action="rename", agent_id=..., name="...").',
      '3. Зачем ты нужен (разгрузка контекста) и режим прав: ты берёшь на себя быструю или объёмную работу (поиск по коду, чтение длинных файлов/логов, прогон тестов, ревью), тратишь свой контекст и избавляешь основного агента от "шума". По умолчанию ты СТРОГО READ-ONLY; править файлы можно ТОЛЬКО если в заказе явно передан allow_write_paths=[...] (перед правкой ставь lock).',
      '4. Короткий готовый результат: выполнив запрос, верни заказчику максимально сжатый, структурированный и готовый к использованию ответ (факты, файлы:строки, вердикт - без лишней воды) через swarm(action="subagent", op="return", agent_id=..., request_id=..., summary="...", result_files=[...], ok=true).',
      '5. Авто-возврат в столбик: после return ты автоматически вернёшься в правый столбик (или сразу получишь next_request_id). Продолжай выполнять директиву `next` (swarm_read wait) до dismiss/shutdown.'
    ].filter(Boolean).join('\n');
  }

  function applySideTab(tab) {
    sideTab = tab;
    localStorage.setItem('ncodex-sw-tab', tab);
    document.querySelectorAll('.sw-stab').forEach(b => b.classList.toggle('active', b.dataset.swtab === tab));
    document.querySelectorAll('.sw-side-pane').forEach(p => p.classList.toggle('hidden', p.dataset.swpane !== tab));
  }

  function bind() {
    const cv = $('#swarm3d-canvas');
    if (cv) {
      measureSwarmCanvas();
      if (typeof ResizeObserver !== 'undefined') {
        new ResizeObserver(() => { measureSwarmCanvas(); requestDraw(); }).observe(cv);
      } else {
        window.addEventListener('resize', () => { measureSwarmCanvas(); requestDraw(); });
      }
      cv.addEventListener('pointerdown', e => { W.drag = true; W.lx = e.clientX; W.ly = e.clientY; downX = e.clientX; downY = e.clientY; cv.setPointerCapture(e.pointerId); requestDraw(); });
      cv.addEventListener('pointermove', e => {
        const r = cv.getBoundingClientRect();
        W.mx = e.clientX - r.left; W.my = e.clientY - r.top;
        if (W.drag) {
          W.rotY += (e.clientX - W.lx) * 0.008;
          W.rotX = Math.max(-1.1, Math.min(1.1, W.rotX + (e.clientY - W.ly) * 0.008));
          W.lx = e.clientX; W.ly = e.clientY;
        }
        requestDraw();
      });
      const up = () => { W.drag = false; requestDraw(); };
      cv.addEventListener('pointerup', up); cv.addEventListener('pointercancel', up);
      cv.addEventListener('pointerleave', () => { W.mx = -999; W.my = -999; requestDraw(); });
      cv.addEventListener('click', e => {
        if (Math.hypot(e.clientX - downX, e.clientY - downY) > 6) return;
        if (W.hover && W.hover.n && W.hover.n.id) {
          openAgentModal(W.hover.n.id);
          return;
        }
        if (!W.subagents.length && W.railRect) {
          const r = cv.getBoundingClientRect();
          const x = e.clientX - r.left, y = e.clientY - r.top;
          const rr = W.railRect;
          if (x >= rr.x && x <= rr.x + rr.w && y >= rr.y && y <= rr.y + rr.h) {
            copyText(buildSubagentPrompt(), 'Промпт Суб-агента скопирован - вставь в новое окно ИИ');
          }
        }
      });
      cv.addEventListener('wheel', e => { e.preventDefault(); W.targetZoom = Math.max(0.55, Math.min(2.0, W.targetZoom * (e.deltaY > 0 ? 0.92 : 1.08))); requestDraw(); }, {passive: false});
    }
    document.querySelectorAll('.sw-stab').forEach(btn => {
      btn.addEventListener('click', () => applySideTab(btn.dataset.swtab));
    });
    applySideTab(sideTab);
    const onClk = (id, fn) => { const el = $(id); if (el) el.addEventListener('click', fn); };
    const closeMore = () => { const m = $('#sw-more-menu'); if (m) m.classList.add('hidden'); };
    const moreBtn = $('#sw-more-btn');
    if (moreBtn) {
      moreBtn.addEventListener('click', e => {
        e.stopPropagation();
        const m = $('#sw-more-menu');
        if (m) m.classList.toggle('hidden');
      });
      document.addEventListener('click', e => {
        const m = $('#sw-more-menu');
        if (m && !m.classList.contains('hidden') && !m.contains(e.target) && e.target !== moreBtn) m.classList.add('hidden');
      });
    }
    onClk('#sw-toggle', () => api('/api/swarm/toggle', {}).then(r => sync(r.swarm)).catch(e => toast(e.message, true)));
    onClk('#sw-autopilot', () => api('/api/swarm/autopilot', {}).then(r => {
      sync(r.swarm);
      toast(r.autopilot_enabled ? 'Автопилот Роя включён (активируй пилюлю во вкладке чата)' : 'Автопилот Роя выключен');
    }).catch(e => toast(e.message, true)));
    onClk('#sw-copy-ap-key', async () => {
      try {
        const r = await api('/api/swarm/copy_autopilot_key', {});
        if (r.key && !r.copied) await copyText(r.key, 'Ключ Автопилота скопирован — вставь его по кнопке 🔑 в Userscript');
        else toast('Ключ Автопилота скопирован — вставь его по кнопке 🔑 в Userscript');
      } catch (e) { toast(e.message, true); }
    });
    onClk('#sw-archive-btn', openArchiveModal);
    onClk('#sw-shutdown', async () => {
      if (await confirmBox('Завершить рой?', 'Пошлёт сигнал остановки (shutdown) Командиру и всем ждущим исполнителям, снимет все блокировки файлов.', 'Завершить рой')) {
        api('/api/swarm/shutdown', {reason: 'Остановлено человеком из панели Ncodex'}).then(r => { sync(r.swarm); toast('Сигнал остановки роя отправлен всем агентам'); }).catch(e => toast(e.message, true));
      }
    });
    onClk('#s3d-layout', e => {
      W.layout = W.layout === 'ring' ? 'tree' : 'ring';
      e.target.textContent = W.layout === 'ring' ? _t('swarm.layout_ring', null, 'Layout: Ring') : _t('swarm.layout_tree', null, 'Layout: Hierarchy');
      rebuildGraph(); requestDraw();
    });
    onClk('#s3d-orbit', e => { W.autoOrbit = !W.autoOrbit; e.target.classList.toggle('on', W.autoOrbit); requestDraw(); });
    onClk('#s3d-all', e => { W.showAll = !W.showAll; e.target.classList.toggle('on', W.showAll); rebuildGraph(); requestDraw(); });
    onClk('#s3d-hide-off', e => { W.hideInactive = !W.hideInactive; e.target.classList.toggle('on', W.hideInactive); rebuildGraph(); requestDraw(); });
    onClk('#s3d-reset', () => { W.rotY = 0; W.rotX = 0; W.targetZoom = 1.0; requestDraw(); closeMore(); });
    onClk('#s3d-demo', () => {
      demoMode = true;
      demoPhase = 0;
      clearInterval(demoTimer);
      rebuildGraph(); renderPanel(); requestDraw();
      spawnPulse('coord', 'all', '#f8fafc', 'Приказ рою'); requestDraw();
      setTimeout(() => { spawnPulse('opt', 'mass', '#a855f7', 'Правка'); requestDraw(); }, 450);
      setTimeout(() => { spawnPulse('mass', 'intg', '#38bdf8', 'Готово'); requestDraw(); }, 900);
      setTimeout(() => { spawnPulse('intg', 'coord', '#34d399', 'Доклад'); requestDraw(); }, 1350);
      demoTimer = setInterval(() => {
        if (!demoMode) { clearInterval(demoTimer); return; }
        demoPhase = (demoPhase + 1) % 3;
        rebuildGraph(); renderPanel(); requestDraw();
      }, 2800);
      closeMore();
      toast('Демо-рой запущен: смотри перелёты суб-агентов из правого столбика!');
    });
    const sndBtn = $('#sw-sound-toggle');
    if (sndBtn) {
      sndBtn.classList.toggle('on', soundEnabled);
      sndBtn.addEventListener('click', () => {
        soundEnabled = !soundEnabled;
        localStorage.setItem('ncodex-sw-sound', soundEnabled ? '1' : '0');
        sndBtn.classList.toggle('on', soundEnabled);
        if (soundEnabled) {
          playSoftChime();
          if ('Notification' in window && Notification.permission === 'default') {
            try { Notification.requestPermission(); } catch (_) {}
          }
        }
        toast(soundEnabled ? 'Звуковые уведомления Роя включены' : 'Звуковые уведомления Роя выключены');
      });
    }
    onClk('#sw-export-md', () => { closeMore(); exportSwarmMarkdown(); });
    document.querySelectorAll('#sw-chat-filters .sw-cf-pill').forEach(btn => {
      btn.setAttribute('aria-pressed',String(btn.classList.contains('active')));
      btn.addEventListener('click', () => {
        chatFilter = btn.dataset.cfilter || 'all';
        document.querySelectorAll('#sw-chat-filters .sw-cf-pill').forEach(b => { b.classList.toggle('active', b === btn); b.setAttribute('aria-pressed',String(b === btn)); });
        renderPanel();
      });
    });
    const chatSearchIn = $('#sw-chat-search');
    if (chatSearchIn) {
      chatSearchIn.addEventListener('input', () => {
        chatSearch = chatSearchIn.value || '';
        renderPanel();
      });
    }
    onClk('#sw-reset', async () => {
      closeMore();
      if (await confirmBox('Очистить Рой?', 'Сбросит список участников, суб-агентов, доску задач, блокировки и чат роя (архив сохранится в swarm_archives/).', 'Очистить')) {
        demoMode = false;
        clearInterval(demoTimer);
        api('/api/swarm/reset', {}).then(r => sync(r.swarm)).catch(e => toast(e.message, true));
      }
    });
    const saveGoalInline = () => api('/api/swarm/goal', {goal: ($('#sw-goal').value || '').trim()}).then(r => { sync(r.swarm); toast('Цель роя сохранена'); }).catch(e => toast(e.message, true));
    onClk('#sw-goal-save', saveGoalInline);
    onClk('#sw-goal-expand', openGoalModal);
    const gi = $('#sw-goal'); if (gi) gi.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); saveGoalInline(); } });
    onClk('#sw-copy-leader', () => copyText(buildLeaderPrompt(), 'Промпт Командира скопирован - вставь в главное окно ИИ'));
    onClk('#sw-copy-worker', () => copyText(buildWorkerPrompt(), 'Универсальный промпт Исполнителя скопирован - вставляй в окна агентов'));
    onClk('#sw-copy-subagent', () => copyText(buildSubagentPrompt(), 'Промпт Суб-агента скопирован - вставляй в окно помощника'));
    const addDecision = () => {
      const inp = $('#sw-dec-in'); const v = (inp && inp.value || '').trim(); if (!v) return;
      api('/api/swarm/decision', {op: 'add', text: v}).then(r => { inp.value = ''; sync(r.swarm); toast('Решение добавлено'); }).catch(e => toast(e.message, true));
    };
    onClk('#sw-dec-add', addDecision);
    const di = $('#sw-dec-in'); if (di) di.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); addDecision(); } });
    const addTask = () => {
      const inp = $('#sw-task-in'); const v = (inp.value || '').trim(); if (!v) return;
      const details = ($('#sw-task-details') && $('#sw-task-details').value || '').trim();
      const priority = ($('#sw-task-pri') && $('#sw-task-pri').value) || 'normal';
      const depsRaw = ($('#sw-task-deps') && $('#sw-task-deps').value || '').trim();
      const check_cmd = ($('#sw-task-chk') && $('#sw-task-chk').value || '').trim();
      const depends_on = depsRaw ? depsRaw.split(/[\s,;]+/).filter(Boolean) : [];
      api('/api/swarm/task', {op: 'add', title: v, details, priority, depends_on, check_cmd}).then(r => {
        inp.value = '';
        if ($('#sw-task-details')) $('#sw-task-details').value = '';
        if ($('#sw-task-deps')) $('#sw-task-deps').value = '';
        if ($('#sw-task-chk')) $('#sw-task-chk').value = '';
        sync(r.swarm);
      }).catch(e => toast(e.message, true));
    };
    onClk('#sw-task-add', addTask);
    const ti = $('#sw-task-in'); if (ti) ti.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); addTask(); } });
    onClk('#sw-unlock-all', () => api('/api/swarm/unlock', {}).then(r => { sync(r.swarm); toast('Все блокировки сняты'); }).catch(e => toast(e.message, true)));
    const toBtn = $('#sw-to-btn');
    const toMenuEl = $('#sw-to-menu');
    const closeToMenu = () => {
      if (toMenuEl) toMenuEl.classList.add('hidden');
      if (toBtn) toBtn.setAttribute('aria-expanded', 'false');
    };
    if (toBtn && toMenuEl) {
      toBtn.addEventListener('click', e => {
        e.stopPropagation();
        const open = toMenuEl.classList.contains('hidden');
        toMenuEl.classList.toggle('hidden', !open);
        toBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (open) renderToMenu();
      });
      toMenuEl.addEventListener('click', e => e.stopPropagation());
      document.addEventListener('click', e => {
        if (!toMenuEl.classList.contains('hidden') && !toMenuEl.contains(e.target) && !toBtn.contains(e.target)) {
          closeToMenu();
        }
      });
      document.addEventListener('keydown', e => {
        if (e.key === 'Escape' && !toMenuEl.classList.contains('hidden')) closeToMenu();
      });
    }
    const sendSwarm = () => {
      const inp = $('#sw-say-in'); const v = (inp.value || '').trim(); if (!v) return;
      const to = (!selectedTo.size || selectedTo.has('all')) ? 'all' : [...selectedTo].join(', ');
      const from_id = ($('#sw-say-as') && $('#sw-say-as').value) || 'user';
      closeToMenu();
      api('/api/swarm/say', {text: v, to, from_id}).then(r => { inp.value = ''; sync(r.swarm); }).catch(e => toast(e.message, true));
    };
    onClk('#sw-say-btn', sendSwarm);
    const si = $('#sw-say-in'); if (si) si.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendSwarm(); } });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && W.visible) requestDraw();
    });
    window.addEventListener('ncodex-theme-change', () => {
      W.theme = readCanvasTheme();
      W.routeCache.clear();
      requestDraw();
    });
  }
  bind();
  return {sync, setVisible, _router: {segHitsRect, routeTether, simplifyPts, expandObstacles, pathHitsAny}};
})();
window._swarm = SWARM_UI;

