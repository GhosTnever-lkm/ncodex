'use strict';

// Ncodex Command Palette (Ctrl+K / Cmd+K) — zero external deps, full keyboard navigation.
(function () {
  const _t = (k, v, fb) => (window.I18N ? window.I18N.t(k, v, fb) : (fb || k));
  let overlay = null;
  let inputEl = null;
  let listEl = null;
  let activeIdx = 0;
  let visibleItems = [];

  function buildCommands() {
    const st = (window.ncodexUI && window.ncodexUI.S && window.ncodexUI.S.st) || {};
    const sw = (st && st.swarm) || {};
    const navGroup = _t('cmdk.group_nav', null, 'Navigation');
    const swGroup = _t('cmdk.group_swarm', null, 'Swarm');
    const profGroup = _t('cmdk.group_profiles', null, 'MCP Profiles');
    const lookGroup = _t('cmdk.group_theme', null, 'Appearance');
    const actGroup = _t('cmdk.group_actions', null, 'Actions');

    const cmds = [
      // Navigation
      {id: 'tab:swarm', group: navGroup, icon: 'swarm', label: _t('nav.swarm', null, 'Swarm'), hint: '1', run: () => showTab('swarm')},
      {id: 'tab:chat', group: navGroup, icon: 'activity', label: _t('nav.activity', null, 'Activity'), hint: '2', run: () => showTab('chat')},
      {id: 'tab:web3d', group: navGroup, icon: 'web3d', label: _t('nav.web3d', null, '3D Web'), hint: '3', run: () => showTab('web3d')},
      {id: 'tab:screen', group: navGroup, icon: 'screen', label: _t('nav.screen', null, 'Screen'), hint: '4', run: () => showTab('screen')},
      {id: 'tab:settings', group: navGroup, icon: 'settings', label: _t('nav.settings', null, 'Settings'), hint: '5', run: () => showTab('settings')},
      {id: 'dr:changes', group: navGroup, icon: 'changes', label: _t('nav.changes', null, 'Changes'), run: () => toggleDrawer('changes')},
      {id: 'dr:jobs', group: navGroup, icon: 'jobs', label: _t('nav.jobs', null, 'Jobs'), run: () => toggleDrawer('jobs')},
      {id: 'dr:log', group: navGroup, icon: 'log', label: _t('nav.log', null, 'Log'), run: () => toggleDrawer('log')},

      // Actions
      {id: 'act:copy-url', group: actGroup, icon: 'copy', label: _t('cmdk.copy_mcp', null, 'Copy MCP Link'), run: () => copyLink()},
      {id: 'act:pause', group: actGroup, icon: st.paused ? 'play' : 'pause', label: st.paused ? _t('nav.resume', null, 'Resume') : _t('nav.pause', null, 'Stop / Pause'), run: () => togglePause()},
      {id: 'act:gallery', group: actGroup, icon: 'cube', label: _t('web3d.gallery', null, '3D Gallery'), run: () => openScultaGallery()},
      {id: 'act:sculta-dir', group: actGroup, icon: 'folder', label: _t('sculta.open_folder', null, 'Open 3D folder'), run: () => api('/api/sculta/open_dir', {}).then(() => toast(_t('sculta.folder_opened', null, 'Opened Sculta folder'))).catch(e => toast(e.message, true))},
      {id: 'act:undo-all', group: actGroup, icon: 'undo', label: _t('drawer.undo_all', null, 'Undo all agent work'), run: () => undoAll()},

      // Swarm
      {id: 'sw:toggle', group: swGroup, icon: 'power', label: sw.enabled ? _t('swarm.disable', null, 'Disable Swarm') : _t('swarm.enable', null, 'Enable Swarm'), run: () => { const b = document.getElementById('sw-toggle'); if (b) b.click(); }},
      {id: 'sw:autopilot', group: swGroup, icon: 'bolt', label: _t('cmdk.sw_autopilot', null, 'Toggle Swarm Autopilot'), run: () => { const b = document.getElementById('sw-autopilot'); if (b) b.click(); }},
      {id: 'sw:goal', group: swGroup, icon: 'expand', label: _t('cmdk.sw_goal', null, 'Edit Swarm goal'), run: () => { showTab('swarm'); const b = document.getElementById('sw-goal-expand'); if (b) b.click(); }},
      {id: 'sw:leader', group: swGroup, icon: 'crown', label: _t('swarm.copy_leader_title', null, 'Copy Commander prompt'), run: () => { const b = document.getElementById('sw-copy-leader'); if (b) b.click(); }},
      {id: 'sw:worker', group: swGroup, icon: 'bot', label: _t('swarm.copy_worker_title', null, 'Copy Worker prompt'), run: () => { const b = document.getElementById('sw-copy-worker'); if (b) b.click(); }},
      {id: 'sw:subagent', group: swGroup, icon: 'puzzle', label: _t('swarm.copy_subagent_title', null, 'Copy Sub-agent prompt'), run: () => { const b = document.getElementById('sw-copy-subagent'); if (b) b.click(); }},
      {id: 'sw:demo', group: swGroup, icon: 'sparkles', label: _t('swarm.demo', null, 'Demo Swarm'), run: () => { showTab('swarm'); const b = document.getElementById('s3d-demo'); if (b) b.click(); }},
      {id: 'sw:export', group: swGroup, icon: 'download', label: _t('swarm.export_md', null, 'Export report (.md)'), run: () => { const b = document.getElementById('sw-export-md'); if (b) b.click(); }},
      {id: 'sw:reset', group: swGroup, icon: 'trash', label: _t('swarm.clear_all', null, 'Clear Swarm'), run: () => { showTab('swarm'); const b = document.getElementById('sw-reset'); if (b) b.click(); }},

      // Appearance
      {id: 'th:dark', group: lookGroup, icon: 'moon', label: _t('cmdk.theme_dark', null, 'Theme: Dark'), run: () => { localStorage.setItem('ncodex-theme', 'dark'); applyTheme(); }},
      {id: 'th:light', group: lookGroup, icon: 'sun', label: _t('cmdk.theme_light', null, 'Theme: Light'), run: () => { localStorage.setItem('ncodex-theme', 'light'); applyTheme(); }},
      {id: 'th:auto', group: lookGroup, icon: 'screen', label: _t('cmdk.theme_system', null, 'Theme: System'), run: () => { localStorage.setItem('ncodex-theme', 'auto'); applyTheme(); }},
      {id: 'pr:antigravity', group: lookGroup, icon: 'palette', label: _t('cmdk.preset_antigravity', null, 'Style: Antigravity'), run: () => { localStorage.setItem('ncodex-preset', 'antigravity'); applyTheme(); }},
      {id: 'pr:codex', group: lookGroup, icon: 'palette', label: _t('cmdk.preset_codex', null, 'Style: Codex'), run: () => { localStorage.setItem('ncodex-preset', 'codex'); applyTheme(); }},
      {id: 'pr:claude', group: lookGroup, icon: 'palette', label: _t('cmdk.preset_claude', null, 'Style: Claude Code'), run: () => { localStorage.setItem('ncodex-preset', 'claude'); applyTheme(); }},
    ];

    if (Array.isArray(st.tool_profiles)) {
      for (const p of st.tool_profiles) {
        const lbl = _t('settings.prof_' + p.id + '_label', null, p.label);
        cmds.push({
          id: 'prof:' + p.id,
          group: profGroup,
          icon: 'sliders',
          label: lbl + (p.saved_pct > 0 ? ` (−${p.saved_pct}%)` : ''),
          hint: `${p.count}`,
          keywords: p.id + ' profile mcp ' + (p.desc || ''),
          run: async () => {
            try {
              await api('/api/config', {changes: {tool_profile: p.id}});
              await loadState(false);
              toast(`${lbl} · ${p.count}`);
            } catch (e) { toast(e.message, true); }
          },
        });
      }
    }
    return cmds;
  }

  function renderList(q) {
    if (!listEl) return;
    const query = String(q || '').trim().toLowerCase();
    const all = buildCommands();
    visibleItems = query
      ? all.filter(c => (`${c.label} ${c.group} ${c.keywords || ''}`).toLowerCase().includes(query))
      : all;
    if (activeIdx >= visibleItems.length) activeIdx = Math.max(0, visibleItems.length - 1);

    if (!visibleItems.length) {
      const empty = document.createElement('div');
      empty.className = 'cmdk-empty';
      empty.textContent = _t('cmdk.empty', null, 'No matching commands');
      listEl.replaceChildren(empty);
      return;
    }

    const frag = document.createDocumentFragment();
    let lastGroup = '';
    visibleItems.forEach((cmd, idx) => {
      if (cmd.group !== lastGroup) {
        lastGroup = cmd.group;
        const gh = document.createElement('div');
        gh.className = 'cmdk-group';
        gh.textContent = cmd.group;
        frag.appendChild(gh);
      }
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cmdk-item' + (idx === activeIdx ? ' active' : '');
      btn.dataset.idx = String(idx);
      const icWrap = document.createElement('span');
      icWrap.className = 'cmdk-ic';
      icWrap.appendChild(window.IC ? window.IC(cmd.icon, 14) : document.createTextNode(''));
      const lbl = document.createElement('span');
      lbl.className = 'cmdk-lbl';
      lbl.textContent = cmd.label;
      btn.appendChild(icWrap);
      btn.appendChild(lbl);
      if (cmd.hint) {
        const kbd = document.createElement('kbd');
        kbd.className = 'cmdk-hint';
        kbd.textContent = cmd.hint;
        btn.appendChild(kbd);
      }
      btn.addEventListener('mouseenter', () => {
        activeIdx = idx;
        updateActiveClass();
      });
      btn.addEventListener('click', () => {
        close();
        try { cmd.run(); } catch (e) { console.error(e); }
      });
      frag.appendChild(btn);
    });
    listEl.replaceChildren(frag);
    const activeEl = listEl.querySelector('.cmdk-item.active');
    if (activeEl) activeEl.scrollIntoView({block: 'nearest'});
  }

  function updateActiveClass() {
    if (!listEl) return;
    listEl.querySelectorAll('.cmdk-item').forEach(el => {
      el.classList.toggle('active', Number(el.dataset.idx) === activeIdx);
    });
  }

  function ensureDom() {
    if (overlay) return;
    overlay = document.createElement('div');
    overlay.id = 'cmdk-overlay';
    overlay.className = 'hidden';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-label', _t('cmdk.placeholder', null, 'Command palette'));

    const box = document.createElement('div');
    box.className = 'cmdk-box';

    const head = document.createElement('div');
    head.className = 'cmdk-head';
    if (window.IC) {
      const s = document.createElement('span');
      s.className = 'cmdk-search-ic';
      s.appendChild(window.IC('search', 15));
      head.appendChild(s);
    }
    inputEl = document.createElement('input');
    inputEl.type = 'text';
    inputEl.id = 'cmdk-input';
    inputEl.autocomplete = 'off';
    inputEl.spellcheck = false;
    head.appendChild(inputEl);

    const escKbd = document.createElement('kbd');
    escKbd.className = 'cmdk-esc';
    escKbd.textContent = 'ESC';
    head.appendChild(escKbd);

    listEl = document.createElement('div');
    listEl.className = 'cmdk-list';

    box.appendChild(head);
    box.appendChild(listEl);
    overlay.appendChild(box);
    document.body.appendChild(overlay);

    overlay.addEventListener('mousedown', e => {
      if (e.target === overlay) close();
    });
    inputEl.addEventListener('input', () => {
      activeIdx = 0;
      renderList(inputEl.value);
    });
    inputEl.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        if (visibleItems.length) {
          activeIdx = (activeIdx + 1) % visibleItems.length;
          updateActiveClass();
          const a = listEl.querySelector('.cmdk-item.active');
          if (a) a.scrollIntoView({block: 'nearest'});
        }
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        if (visibleItems.length) {
          activeIdx = (activeIdx - 1 + visibleItems.length) % visibleItems.length;
          updateActiveClass();
          const a = listEl.querySelector('.cmdk-item.active');
          if (a) a.scrollIntoView({block: 'nearest'});
        }
      } else if (e.key === 'Enter') {
        e.preventDefault();
        const cmd = visibleItems[activeIdx];
        if (cmd) {
          close();
          try { cmd.run(); } catch (err) { console.error(err); }
        }
      } else if (e.key === 'Escape') {
        e.preventDefault();
        close();
      }
    });
  }

  function open() {
    ensureDom();
    inputEl.placeholder = _t('cmdk.placeholder', null, 'Type a command or jump to…');
    inputEl.value = '';
    activeIdx = 0;
    overlay.classList.remove('hidden');
    renderList('');
    setTimeout(() => inputEl.focus(), 10);
  }

  function close() {
    if (overlay) overlay.classList.add('hidden');
  }

  function toggle() {
    if (!overlay || overlay.classList.contains('hidden')) open();
    else close();
  }

  document.addEventListener('keydown', e => {
    if (e.isComposing) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      const m = document.getElementById('modal');
      if (m && !m.classList.contains('hidden')) return;
      e.preventDefault();
      toggle();
    }
  });

  window.CMDK = {open, close, toggle};
})();
