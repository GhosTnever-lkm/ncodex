'use strict';

// ── 3D-паутина (минималистичный архитектурный граф ИИ -> ncodex -> инструменты / плагины) ──
// Theme-aware (Dark / Light / 3 presets), glow sprite cache, adaptive 0% CPU idle RAF loop.
const WEB3D = (() => {
  const _t = (k, v, fb) => (window.I18N ? window.I18N.t(k, v, fb) : (fb || k));
  const CATS = [
    {id: 'cat:files', labelKey: 'web3d.leg_files', label: 'Files', color: '#34b885', tools: ['workspace_info','ncodex_help','list_dir','read_file','file_outline','edit_file','write_file','search_text','find_files','apply_patch','move_path','delete_path','make_dir','list_changes','undo_change','undo_all']},
    {id: 'cat:cmd', labelKey: 'web3d.leg_shell', label: 'Shell / Parallel', color: '#d99b3d', tools: ['run_command','batch_run','job_output','job_kill','command_history']},
    {id: 'cat:hub', labelKey: 'web3d.leg_mcp', label: 'MCP Plugins', color: '#d471a5', tools: ['mcp_hub']},
    {id: 'cat:cad', labelKey: 'web3d.leg_sculta', label: '3D / Sculta', color: '#38b2c4', tools: ['sculta']},
    {id: 'cat:win', labelKey: 'web3d.leg_win', label: 'Windows', color: '#7e8ce0', tools: ['system_manager','software_manager','network_manager','developer_manager','workspace_manager','task_automation']},
    {id: 'cat:ui', labelKey: 'web3d.leg_screen', label: 'Screen / Email', color: '#d98456', tools: ['screen_open','screen_look','screen_act','list_windows','win_look','win_act','get_ai_email_account','message_user','check_user_messages']},
    {id: 'cat:swarm', labelKey: 'web3d.leg_swarm', label: 'Swarm', color: '#d97757', tools: ['swarm_read','swarm']},
  ];
  const TOOL_TO_CAT = new Map();
  CATS.forEach(c => c.tools.forEach(t => TOOL_TO_CAT.set(t, c)));

  const glowCache = new Map();
  function getGlowSprite(hex) {
    let spr = glowCache.get(hex);
    if (spr) return spr;
    const sz = 64;
    const c = document.createElement('canvas');
    c.width = sz; c.height = sz;
    const gctx = c.getContext('2d');
    const grad = gctx.createRadialGradient(sz / 2, sz / 2, 1, sz / 2, sz / 2, sz / 2);
    grad.addColorStop(0, hex);
    grad.addColorStop(0.28, hex + '88');
    grad.addColorStop(0.65, hex + '1c');
    grad.addColorStop(1, hex + '00');
    gctx.fillStyle = grad;
    gctx.fillRect(0, 0, sz, sz);
    glowCache.set(hex, c);
    return c;
  }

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
      nodeBorder: g('--cv-node-border', isLight ? 'rgba(15,23,42,0.2)' : 'rgba(255,255,255,0.22)'),
      text: g('--cv-text', isLight ? '#14161b' : '#eceef2'),
      muted: g('--cv-muted', isLight ? '#647084' : '#8c93a2'),
      accent: g('--accent', isLight ? '#2563eb' : '#6e9ef8'),
      coreColor: isLight ? '#2563eb' : '#6e9ef8',
      aiColor: isLight ? '#6d5bd0' : '#9d8cf2',
      labelBg: isLight ? 'rgba(255,255,255,0.88)' : 'rgba(16,17,20,0.84)',
      ringColor: isLight ? 'rgba(15,23,42,0.11)' : 'rgba(255,255,255,0.085)',
      spokeColor: isLight ? 'rgba(15,23,42,0.055)' : 'rgba(255,255,255,0.04)',
    };
  }

  const W = {
    nodes: new Map(), edges: [], filaments: [], pulses: [], ripples: [], ticker: [],
    rotY: 0.45, rotX: 0.34, targetRotY: null, targetRotX: null, velY: 0, velX: 0,
    zoom: 1.0, targetZoom: 1.0, speedScale: 1.0, autoOrbit: true, visible: false, raf: 0,
    drag: false, moved: false, lx: 0, ly: 0, hover: null, mx: -999, my: -999,
    cw: 640, ch: 420, tipKey: '', theme: null,
    activeCalls: new Map(), callStartMs: new Map(),
    dirty: true, lastDrawTs: 0, lastT: 0,
  };

  function getTheme() {
    if (!W.theme) W.theme = readCanvasTheme();
    return W.theme;
  }

  function requestFrame() {
    W.dirty = true;
    if (W.visible && !document.hidden && !W.raf) {
      W.lastT = 0;
      W.raf = requestAnimationFrame(frame);
    }
  }

  function setNode(id, obj) {
    const prev = W.nodes.get(id);
    const n = Object.assign({id, x: 0, y: 0, z: 0, r: 8, color: '#6e9ef8', label: id, kind: 'tool', parent: null, calls: 0, active: 0, glow: 0, lastMs: null, lastArg: '', meta: ''}, prev || {}, obj);
    W.nodes.set(id, n);
    return n;
  }

  function sync() {
    const th = getTheme();
    const keep = new Set();
    W.edges = [];
    W.filaments = [];

    // 1. Core ncodex node
    setNode('core:ncodex', {x: 0, y: 0, z: 0, r: 21, color: th.coreColor, label: 'ncodex', kind: 'core', parent: null, meta: _t('web3d.core_desc')});
    keep.add('core:ncodex');

    // 2. AI clients crown
    const activeAI = visibleSess().filter(sessActive).slice(0, 8);
    let aiList = activeAI;
    let aiDim = false;
    if (!aiList.length) {
      const recent = visibleSess().sort((a, b) => (b.last || 0) - (a.last || 0)).slice(0, 1);
      if (recent.length) { aiList = recent; aiDim = true; }
      else { aiList = [{id: 'default', client: _t('web3d.leg_mcp_groups'), calls: 0}]; aiDim = true; }
    }
    aiList.forEach((s, i) => {
      const ang = (i / Math.max(aiList.length, 1)) * Math.PI * 2 + 0.4;
      const rad = aiList.length === 1 ? 0 : 132;
      const nid = 'ai:' + s.id;
      const lbl = s.id === 'default' ? _t('web3d.leg_mcp_groups') : (sessLabel(s.id) || s.client || 'AI');
      const col = aiDim ? '#6b7280' : th.aiColor;
      const meta = s.id === 'default'
        ? _t('web3d.waiting_ai')
        : (aiDim
          ? (s.client || 'AI') + ' · ' + _t('common.offline') + ' (' + when(s.last) + ')'
          : (s.client || 'MCP') + ' · ' + _t('web3d.calls') + s.calls);
      setNode(nid, {x: Math.cos(ang) * rad, y: -176, z: Math.sin(ang) * rad, r: aiDim ? 11.5 : 14, color: col, label: lbl, kind: 'ai', parent: 'core:ncodex', meta});
      keep.add(nid);
      W.edges.push({from: nid, to: 'core:ncodex', color: col, kind: 'ai', bend: -22});
    });

    // 3. Category ring + tool/plugin leaves
    const hubServers = (S.st && S.st.mcp_hub && S.st.mcp_hub.servers) || [];
    const availTools = new Set((S.st && S.st.tools) || []);
    const catIds = [];
    const outerRing = [];
    CATS.forEach((cat, ci) => {
      const cAng = (ci / CATS.length) * Math.PI * 2;
      const cRad = 168;
      const cx = Math.cos(cAng) * cRad, cz = Math.sin(cAng) * cRad, cy = 18 + (ci % 2 ? 20 : -16);
      setNode(cat.id, {x: cx, y: cy, z: cz, r: 12, color: cat.color, label: _t(cat.labelKey, null, cat.label), kind: 'cat', parent: 'core:ncodex', meta: _t('web3d.cluster')});
      keep.add(cat.id);
      catIds.push(cat.id);
      W.edges.push({from: 'core:ncodex', to: cat.id, color: cat.color, kind: 'cat', bend: -18});

      const leaves = [];
      if (cat.id === 'cat:hub') {
        if (hubServers.length) {
          hubServers.forEach(srv => leaves.push({
            id: 'plugin:' + srv.id, label: srv.id, color: srv.enabled ? cat.color : '#6b7280',
            meta: (srv.name || srv.id) + ' · ' + (srv.enabled ? (srv.alive ? _t('web3d.srv_alive', null, 'running') : _t('web3d.srv_ready', null, 'ready')) : _t('web3d.srv_off', null, 'disabled')),
          }));
        } else {
          ['playwright', 'chrome_devtools', 'memory', 'github'].forEach(pid => leaves.push({id: 'plugin:' + pid, label: pid, color: cat.color, meta: 'MCP plugin'}));
        }
      } else if (cat.id === 'cat:cad') {
        [
          {id: 'sculta:eval', label: 'eval', meta: 'Sculta · 3D geometry'},
          {id: 'sculta:presets', label: 'presets', meta: 'Sculta · Parametric presets'},
          {id: 'sculta:preview', label: 'preview', meta: 'Sculta · Render & camera'},
          {id: 'sculta:lint', label: 'lint', meta: 'Sculta · Engineering lint'},
          {id: 'sculta:export', label: 'export', meta: 'Sculta · GLB/STEP/STL/SVG'},
        ].forEach(st => leaves.push({id: st.id, label: st.label, color: cat.color, meta: st.meta}));
      } else {
        const tlist = cat.tools.filter(t => !availTools.size || availTools.has(t));
        (tlist.length ? tlist : cat.tools.slice(0, 4)).forEach(t => leaves.push({
          id: 'tool:' + t, label: t, color: cat.color, meta: toolTitle(t),
        }));
      }

      const spread = Math.min(0.94, 0.24 + leaves.length * 0.082);
      const leafIds = [];
      leaves.forEach((lf, li) => {
        const frac = leaves.length === 1 ? 0 : (li / (leaves.length - 1)) - 0.5;
        const lAng = cAng + frac * spread;
        const lRad = 292 + (li % 3) * 26;
        const ly = cy + 44 + ((li % 2 ? 1 : -1) * 26) + Math.sin(li * 1.2) * 18;
        setNode(lf.id, {
          x: Math.cos(lAng) * lRad, y: ly, z: Math.sin(lAng) * lRad,
          r: lf.id === 'tool:batch_run' || lf.id.startsWith('sculta:') || lf.id.startsWith('plugin:') ? 8.2 : 6.4,
          color: lf.color, label: lf.label, kind: lf.id.startsWith('plugin:') ? 'plugin' : 'tool',
          parent: cat.id, meta: lf.meta,
        });
        keep.add(lf.id);
        leafIds.push(lf.id);
        outerRing.push({id: lf.id, ang: lAng, color: cat.color});
        W.edges.push({from: cat.id, to: lf.id, color: cat.color, kind: 'leaf', bend: -14});
      });
      for (let i = 0; i < leafIds.length - 1; i++) W.filaments.push({from: leafIds[i], to: leafIds[i + 1], color: cat.color});
    });
    for (let i = 0; i < catIds.length; i++) W.filaments.push({from: catIds[i], to: catIds[(i + 1) % catIds.length], color: th.coreColor});
    outerRing.sort((a, b) => a.ang - b.ang);
    for (let i = 0; i < outerRing.length; i++) {
      const a = outerRing[i], b = outerRing[(i + 1) % outerRing.length];
      W.filaments.push({from: a.id, to: b.id, color: a.color, faint: true});
    }

    for (const id of [...W.nodes.keys()]) if (!keep.has(id)) W.nodes.delete(id);

    for (const n of W.nodes.values()) { n.calls = 0; n.active = 0; }
    W.activeCalls.clear();
    for (const c of S.calls.values()) {
      const target = resolveTarget(c);
      const tn = W.nodes.get(target.leaf);
      if (tn) { tn.calls++; if (c.ms != null) tn.lastMs = c.ms; }
      const cn = W.nodes.get(target.cat);
      if (cn) cn.calls++;
      if (c.ok == null && !c.history) {
        W.activeCalls.set(c.id, target);
        if (tn) tn.active++;
        if (cn) cn.active++;
      }
    }
    updateHud();
    requestFrame();
  }

  function resolveTarget(c) {
    const aiId = c.sid && W.nodes.has('ai:' + c.sid) ? 'ai:' + c.sid : ([...W.nodes.keys()].find(k => k.startsWith('ai:')) || 'ai:default');
    if (c.tool === 'mcp_hub' && c.args && c.args.server) {
      const pid = 'plugin:' + c.args.server;
      if (W.nodes.has(pid)) return {ai: aiId, cat: 'cat:hub', leaf: pid, label: c.args.server + (c.args.tool ? '.' + c.args.tool : '')};
    }
    if (c.tool === 'sculta') {
      const act = String((c.args && c.args.action) || 'eval').toLowerCase();
      let sid = 'sculta:eval';
      if (act === 'preset' || act === 'presets') sid = 'sculta:presets';
      else if (act === 'preview' || act === 'render_camera') sid = 'sculta:preview';
      else if (act === 'inspect' || act === 'inspect_file' || act === 'lint_cli') sid = 'sculta:lint';
      else if (act === 'export' || act === 'bundle') sid = 'sculta:export';
      const sub = (c.args && (c.args.name || c.args.profile || c.args.view)) ? '.' + (c.args.name || c.args.profile || c.args.view) : '';
      return {ai: aiId, cat: 'cat:cad', leaf: W.nodes.has(sid) ? sid : 'cat:cad', label: 'sculta.' + act + sub};
    }
    const cat = TOOL_TO_CAT.get(c.tool) || CATS[0];
    const leaf = W.nodes.has('tool:' + c.tool) ? 'tool:' + c.tool : cat.id;
    return {ai: aiId, cat: cat.id, leaf, label: c.tool};
  }

  function lineageOf(nodeId) {
    const set = new Set();
    if (!nodeId) return set;
    let cur = W.nodes.get(nodeId);
    while (cur && !set.has(cur.id)) {
      set.add(cur.id);
      cur = cur.parent ? W.nodes.get(cur.parent) : null;
    }
    if (nodeId === 'core:ncodex' || nodeId.startsWith('ai:')) {
      for (const id of W.nodes.keys()) if (id.startsWith('ai:') || id === 'core:ncodex' || id.startsWith('cat:')) set.add(id);
    } else if (nodeId.startsWith('cat:')) {
      for (const n of W.nodes.values()) if (n.parent === nodeId) set.add(n.id);
      for (const id of W.nodes.keys()) if (id.startsWith('ai:')) set.add(id);
    } else {
      for (const id of W.nodes.keys()) if (id.startsWith('ai:')) set.add(id);
    }
    return set;
  }

  function spawnChain(pathIds, color, baseSpeed) {
    const sp = (baseSpeed || 0.62) * W.speedScale;
    for (let i = 0; i < pathIds.length - 1; i++) {
      W.pulses.push({from: pathIds[i], to: pathIds[i + 1], t: -i * 0.85, speed: sp, color});
    }
    if (W.pulses.length > 160) W.pulses.splice(0, W.pulses.length - 160);
    requestFrame();
  }

  function spawnRipple(nodeId, color) {
    W.ripples.push({id: nodeId, t: 0, color});
    if (W.ripples.length > 40) W.ripples.splice(0, W.ripples.length - 40);
    requestFrame();
  }

  function pushTicker(text, cls) {
    W.ticker.unshift({text, cls});
    if (W.ticker.length > 4) W.ticker.length = 4;
    const box = $('#web3d-ticker');
    if (box) box.replaceChildren(...W.ticker.map(x => h('div', {class: 'web3d-ev ' + x.cls, text: x.text})));
  }

  function updateHud() {
    const act = W.activeCalls.size;
    const dot = $('#w3d-dot'), st = $('#w3d-status'), b = $('#b-web3d');
    if (dot) dot.className = 'pdot' + (act ? ' hot' : '');
    if (st) st.textContent = act
      ? `Live: ${act}`
      : _t('web3d.groups_live', {groups:visibleSess().filter(sessActive).length, nodes:W.nodes.size});
    if (b) { b.textContent = act ? String(act) : ''; b.classList.toggle('hot', act > 0); }
  }

  function onCall(c) {
    if (!W.nodes.size) sync();
    const tgt = resolveTarget(c);
    const leafNode = W.nodes.get(tgt.leaf);
    const catNode = W.nodes.get(tgt.cat);
    const coreNode = W.nodes.get('core:ncodex');
    const aiNode = W.nodes.get(tgt.ai);
    const ti = toolInfo(c);
    const path = [tgt.ai, 'core:ncodex', tgt.cat, tgt.leaf].filter((v, i, a) => v && W.nodes.has(v) && a.indexOf(v) === i);
    if (c.ok == null) {
      W.activeCalls.set(c.id, tgt);
      W.callStartMs.set(c.id, performance.now());
      if (leafNode) { leafNode.active++; leafNode.calls++; leafNode.glow = 1.0; leafNode.lastArg = ti.arg || ''; }
      if (catNode) { catNode.active++; catNode.glow = 0.85; }
      if (coreNode) coreNode.glow = 1.0;
      if (aiNode) { aiNode.glow = 1.0; if (W.visible) spawnRipple(aiNode.id, aiNode.color); }
      if (W.visible) {
        spawnChain(path, leafNode ? leafNode.color : getTheme().accent, 0.62);
        pushTicker((aiNode ? aiNode.label : 'AI') + ' → ' + tgt.label + (ti.arg ? ' (' + ti.arg.slice(0, 32) + ')' : ''), 'run');
      }
    } else {
      const was = W.activeCalls.get(c.id);
      const startedAt = W.callStartMs.get(c.id) || 0;
      W.activeCalls.delete(c.id);
      W.callStartMs.delete(c.id);
      if (was && leafNode && leafNode.active > 0) leafNode.active--;
      if (was && catNode && catNode.active > 0) catNode.active--;
      if (leafNode) { leafNode.glow = 1.0; if (c.ms != null) leafNode.lastMs = c.ms; }
      if (W.visible) {
        const rColor = c.ok ? '#34b885' : '#e56767';
        const hops = Math.max(1, path.length - 1);
        const fwdMs = ((1 + (hops - 1) * 0.85) / (0.62 * W.speedScale)) * 1000;
        const elapsed = startedAt ? (performance.now() - startedAt) : fwdMs;
        const waitMs = Math.max(0, Math.min(3500, Math.round(fwdMs - elapsed + 180)));
        const fireReturn = () => {
          if (leafNode) { leafNode.glow = 1.0; spawnRipple(leafNode.id, rColor); }
          spawnChain(path.slice().reverse(), rColor, 0.7);
        };
        if (waitMs > 40) setTimeout(fireReturn, waitMs); else fireReturn();
        pushTicker((c.ok ? '✓ ' : '✗ ') + tgt.label + (c.ms != null ? ' · ' + dur(c.ms) : ''), c.ok ? 'ok' : 'err');
      }
    }
    updateHud();
    if (W.visible) requestFrame();
  }

  function fireDemo() {
    if (!W.nodes.size) sync();
    const aiId = [...W.nodes.keys()].find(k => k.startsWith('ai:')) || 'ai:default';
    const demos = [
      {cat: 'cat:cmd', leaf: 'tool:run_command', color: '#d99b3d', name: 'run_command'},
      {cat: 'cat:files', leaf: 'tool:edit_file', color: '#34b885', name: 'edit_file'},
      {cat: 'cat:hub', leaf: 'plugin:playwright', color: '#d471a5', name: 'playwright'},
      {cat: 'cat:cad', leaf: 'sculta:preview', color: '#38b2c4', name: 'sculta.preview'},
    ];
    demos.forEach((d, idx) => {
      setTimeout(() => {
        const path = [aiId, 'core:ncodex', d.cat, d.leaf].filter(k => W.nodes.has(k));
        const aiNode = W.nodes.get(aiId);
        if (aiNode) { aiNode.glow = 1.0; spawnRipple(aiId, getTheme().aiColor); }
        spawnChain(path, d.color, 0.62);
        pushTicker((aiNode ? aiNode.label : 'AI') + ' → ' + d.name, 'run');
        const retDelay = Math.round(((1 + 2 * 0.85) / (0.62 * W.speedScale)) * 1000 + 250);
        setTimeout(() => {
          spawnRipple(d.leaf, '#34b885');
          spawnChain(path.slice().reverse(), '#34b885', 0.7);
        }, retDelay);
      }, idx * 300);
    });
    requestFrame();
  }

  function project(x, y, z, w, h) {
    const cy = Math.cos(W.rotY), sy = Math.sin(W.rotY);
    const cx = Math.cos(W.rotX), sx = Math.sin(W.rotX);
    const x1 = x * cy - z * sy;
    const z1 = x * sy + z * cy;
    const y2 = y * cx - z1 * sx;
    const z2 = y * sx + z1 * cx;
    const fov = 720 * W.zoom;
    const d = 820 + z2;
    const sc = fov / Math.max(130, d);
    return {sx: w * 0.5 + x1 * sc, sy: h * 0.52 + y2 * sc, sc, z: z2};
  }

  function quadPoint(a, c, b, t) {
    const it = 1 - t;
    return {
      x: it * it * a.sx + 2 * it * t * c.sx + t * t * b.sx,
      y: it * it * a.sy + 2 * it * t * c.sy + t * t * b.sy,
    };
  }

  function edgeCtrl(na, nb, bend, cw, ch) {
    return project((na.x + nb.x) * 0.5, (na.y + nb.y) * 0.5 + (bend || -16), (na.z + nb.z) * 0.5, cw, ch);
  }

  function draw3DRing(ctx, radius, yOff, tiltX, tiltZ, spin, segments, color, alpha, lw, cw, ch) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.globalAlpha = alpha;
    ctx.lineWidth = lw;
    ctx.beginPath();
    const ctX = Math.cos(tiltX), stX = Math.sin(tiltX);
    const ctZ = Math.cos(tiltZ), stZ = Math.sin(tiltZ);
    for (let i = 0; i <= segments; i++) {
      const a = (i / segments) * Math.PI * 2 + spin;
      const rx = Math.cos(a) * radius, rz = Math.sin(a) * radius;
      const ry1 = -rz * stX, rz1 = rz * ctX;
      const rx2 = rx * ctZ - ry1 * stZ, ry2 = rx * stZ + ry1 * ctZ;
      const p = project(rx2, ry2 + yOff, rz1, cw, ch);
      if (i === 0) ctx.moveTo(p.sx, p.sy); else ctx.lineTo(p.sx, p.sy);
    }
    ctx.stroke();
    ctx.restore();
  }

  function frame(now) {
    W.raf = 0;
    if (!W.visible || document.hidden) return;
    const cv = $('#web3d-canvas');
    if (!cv) return;

    // Determine whether we need high-FPS (interactive / pulsing) or calm throttled orbit
    let anyGlow = false;
    for (const n of W.nodes.values()) { if (n.glow > 0.01 || n.active > 0) { anyGlow = true; break; } }
    const highFps = W.drag || W.pulses.length > 0 || W.ripples.length > 0 || W.activeCalls.size > 0
      || W.targetRotY != null || Math.abs(W.targetZoom - W.zoom) > 0.002
      || Math.abs(W.velY) > 0.0004 || Math.abs(W.velX) > 0.0004 || anyGlow || W.dirty;

    // Throttle calm auto-orbit to ~20 FPS to minimize CPU/GPU usage
    if (!highFps && W.autoOrbit && now - W.lastDrawTs < 48) {
      W.raf = requestAnimationFrame(frame);
      return;
    }

    const dt = Math.min(0.08, (now - (W.lastT || now)) / 1000);
    W.lastT = now;
    W.lastDrawTs = now;
    W.dirty = false;

    const th = getTheme();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cw = Math.max(300, W.cw || 640), ch = Math.max(300, W.ch || 420);
    if (cv.width !== Math.floor(cw * dpr) || cv.height !== Math.floor(ch * dpr)) {
      cv.width = Math.floor(cw * dpr); cv.height = Math.floor(ch * dpr);
    }
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Camera physics
    W.zoom += (W.targetZoom - W.zoom) * Math.min(1, dt * 10);
    if (W.targetRotY != null) {
      let diff = W.targetRotY - W.rotY;
      while (diff > Math.PI) diff -= Math.PI * 2;
      while (diff < -Math.PI) diff += Math.PI * 2;
      W.rotY += diff * Math.min(1, dt * 6);
      if (W.targetRotX != null) W.rotX += (W.targetRotX - W.rotX) * Math.min(1, dt * 6);
      if (Math.abs(diff) < 0.005) { W.targetRotY = null; W.targetRotX = null; }
    } else if (!W.drag) {
      W.rotY += W.velY;
      W.rotX = Math.max(-1.25, Math.min(1.25, W.rotX + W.velX));
      W.velY *= Math.pow(0.06, dt);
      W.velX *= Math.pow(0.06, dt);
      if (Math.abs(W.velY) < 0.0003) W.velY = 0;
      if (Math.abs(W.velX) < 0.0003) W.velX = 0;
      if (W.autoOrbit) W.rotY += dt * 0.095;
    }

    // 1. Minimal canvas background + dot grid
    ctx.fillStyle = th.bg;
    ctx.fillRect(0, 0, cw, ch);
    ctx.fillStyle = th.grid;
    for (let gx = 16; gx < cw; gx += 32) {
      for (let gy = 16; gy < ch; gy += 32) {
        ctx.fillRect(gx, gy, 1.3, 1.3);
      }
    }

    // 2. Architectural coordinate rings & spokes
    draw3DRing(ctx, 96, 6, 0.05, 0.03, 0, 56, th.ringColor, 1, 1, cw, ch);
    draw3DRing(ctx, 170, 18, 0.03, -0.02, 0, 64, th.ringColor, 1, 1, cw, ch);
    draw3DRing(ctx, 304, 54, -0.02, 0.02, 0, 72, th.ringColor, 0.85, 0.9, cw, ch);
    const cProj0 = project(0, 0, 0, cw, ch);
    ctx.save();
    ctx.strokeStyle = th.spokeColor;
    ctx.lineWidth = 0.85;
    for (let i = 0; i < 12; i++) {
      const a = (i / 12) * Math.PI * 2;
      const rim = project(Math.cos(a) * 314, 54, Math.sin(a) * 314, cw, ch);
      ctx.beginPath(); ctx.moveTo(cProj0.sx, cProj0.sy); ctx.lineTo(rim.sx, rim.sy); ctx.stroke();
    }
    ctx.restore();

    // 3. Project all nodes
    const proj = new Map();
    const hovSet = W.hover ? lineageOf(W.hover.n.id) : null;
    for (const [id, n] of W.nodes) {
      if (n.glow > 0) n.glow = Math.max(0, n.glow - dt * 0.25);
      proj.set(id, project(n.x, n.y, n.z, cw, ch));
    }

    // 4. Core aura sprite + crisp wireframe gyro
    const coreN = W.nodes.get('core:ncodex');
    const coreP = proj.get('core:ncodex');
    if (coreP && coreN) {
      const spriteSz = (118 + coreN.glow * 52) * coreP.sc;
      ctx.save();
      ctx.globalAlpha = th.isLight ? (0.14 + coreN.glow * 0.16) : (0.28 + coreN.glow * 0.22);
      ctx.drawImage(getGlowSprite(coreN.color), coreP.sx - spriteSz / 2, coreP.sy - spriteSz / 2, spriteSz, spriteSz);
      ctx.restore();
      draw3DRing(ctx, 40, 0, 0.95, 0.35, now * 0.00045, 44, coreN.color, 0.32 + coreN.glow * 0.25, 1.05, cw, ch);
      draw3DRing(ctx, 50, 0, -0.8, 0.7, -now * 0.00035, 44, th.aiColor, 0.22 + coreN.glow * 0.2, 0.9, cw, ch);
    }

    // 5. Thin cross filaments
    for (const f of W.filaments) {
      const na = W.nodes.get(f.from), nb = W.nodes.get(f.to);
      const a = proj.get(f.from), b = proj.get(f.to);
      if (!a || !b || !na || !nb) continue;
      const c = edgeCtrl(na, nb, 8, cw, ch);
      const dim = hovSet ? (hovSet.has(f.from) && hovSet.has(f.to) ? 0.28 : 0.04) : (f.faint ? 0.075 : 0.14);
      ctx.save();
      ctx.strokeStyle = f.color || th.muted;
      ctx.globalAlpha = dim;
      ctx.lineWidth = f.faint ? 0.65 : 0.85;
      ctx.beginPath(); ctx.moveTo(a.sx, a.sy); ctx.quadraticCurveTo(c.sx, c.sy, b.sx, b.sy); ctx.stroke();
      ctx.restore();
    }

    // 6. Primary curved edges
    for (const e of W.edges) {
      const a = proj.get(e.from), b = proj.get(e.to);
      const na = W.nodes.get(e.from), nb = W.nodes.get(e.to);
      if (!a || !b || !na || !nb) continue;
      const c = edgeCtrl(na, nb, e.bend, cw, ch);
      const depthA = Math.max(0.32, Math.min(1, 0.92 - ((a.z + b.z) * 0.5) / 960));
      const inHov = hovSet ? (hovSet.has(e.from) && hovSet.has(e.to)) : false;
      const hot = Math.max(nb.active ? 0.95 : 0, nb.glow, inHov ? 0.85 : 0);
      const baseAlpha = hovSet ? (inHov ? 0.82 : 0.07) : (hot ? (0.34 + hot * 0.54) : (e.kind === 'leaf' ? 0.22 : 0.38));
      ctx.save();
      ctx.strokeStyle = e.color;
      ctx.globalAlpha = baseAlpha * depthA;
      ctx.lineWidth = hot ? (1.5 + hot * 1.4) : (e.kind === 'ai' ? 1.6 : 1.05);
      ctx.beginPath(); ctx.moveTo(a.sx, a.sy); ctx.quadraticCurveTo(c.sx, c.sy, b.sx, b.sy); ctx.stroke();
      if (nb.active > 0) {
        ctx.fillStyle = th.text;
        ctx.globalAlpha = 0.88;
        for (let k = 0; k < 3; k++) {
          const ft = ((now * 0.00055 * W.speedScale) + k / 3) % 1;
          const pt = quadPoint(a, c, b, ft);
          ctx.beginPath(); ctx.arc(pt.x, pt.y, 2.2, 0, Math.PI * 2); ctx.fill();
        }
      }
      ctx.restore();
    }

    // 7. Pulses (using cached glow sprite — zero shadowBlur)
    for (let i = W.pulses.length - 1; i >= 0; i--) {
      const pu = W.pulses[i];
      pu.t += dt * pu.speed;
      if (pu.t >= 1) {
        const dst = W.nodes.get(pu.to);
        if (dst) { dst.glow = 1.0; spawnRipple(dst.id, pu.color); }
        W.pulses.splice(i, 1);
        continue;
      }
      if (pu.t < 0) continue;
      const na = W.nodes.get(pu.from), nb = W.nodes.get(pu.to);
      const a = proj.get(pu.from), b = proj.get(pu.to);
      if (!a || !b || !na || !nb) continue;
      const bend = (pu.from === 'core:ncodex' || pu.to === 'core:ncodex') ? -18 : -14;
      const c = edgeCtrl(na, nb, bend, cw, ch);
      const head = quadPoint(a, c, b, pu.t);
      const spr = getGlowSprite(pu.color);
      ctx.save();
      ctx.strokeStyle = pu.color;
      ctx.lineWidth = 2.6;
      ctx.lineCap = 'round';
      ctx.beginPath();
      for (let s = 0; s <= 6; s++) {
        const st = Math.max(0, pu.t - 0.26 * (1 - s / 6));
        const pt = quadPoint(a, c, b, st);
        if (s === 0) ctx.moveTo(pt.x, pt.y); else ctx.lineTo(pt.x, pt.y);
      }
      ctx.stroke();
      ctx.drawImage(spr, head.x - 16, head.y - 16, 32, 32);
      ctx.fillStyle = th.isLight ? th.text : '#ffffff';
      ctx.beginPath(); ctx.arc(head.x, head.y, 3.2, 0, Math.PI * 2); ctx.fill();
      ctx.restore();
    }

    // 8. Ripples
    for (let i = W.ripples.length - 1; i >= 0; i--) {
      const rp = W.ripples[i];
      rp.t += dt * 1.15;
      if (rp.t >= 1) { W.ripples.splice(i, 1); continue; }
      const p = proj.get(rp.id), n = W.nodes.get(rp.id);
      if (!p || !n) continue;
      const rad = Math.max(4, n.r * p.sc) + rp.t * 28;
      ctx.save();
      ctx.strokeStyle = rp.color;
      ctx.globalAlpha = (1 - rp.t) * 0.78;
      ctx.lineWidth = 1.8 * (1 - rp.t * 0.45);
      ctx.beginPath(); ctx.arc(p.sx, p.sy, rad, 0, Math.PI * 2); ctx.stroke();
      ctx.restore();
    }

    // 9. Nodes (Z-sorted, cached glow sprites, crisp architectural circles)
    const ordered = [...W.nodes.values()].map(n => ({n, p: proj.get(n.id)})).sort((a, b) => b.p.z - a.p.z);
    let bestHover = null, bestDist = 26;
    const labelCandidates = [];
    for (const {n, p} of ordered) {
      const rad = Math.max(3.2, n.r * p.sc);
      const dist = Math.hypot(W.mx - p.sx, W.my - p.sy);
      if (dist < Math.max(14, rad + 7) && dist < bestDist) { bestDist = dist; bestHover = {n, p}; }
      const energy = Math.min(1, (n.active ? 1 : 0) + n.glow);
      const depthAlpha = Math.max(0.42, Math.min(1, 0.96 - p.z / 920));
      const dim = hovSet ? (hovSet.has(n.id) ? 1 : 0.2) : 1;

      ctx.save();
      ctx.globalAlpha = depthAlpha * dim;
      if (energy > 0.08 || n.kind === 'core' || (hovSet && hovSet.has(n.id))) {
        const gsz = rad * (n.kind === 'core' ? 4.4 : 4.0);
        ctx.save();
        ctx.globalAlpha = depthAlpha * dim * (th.isLight ? 0.22 : 0.42) * Math.max(0.35, energy);
        ctx.drawImage(getGlowSprite(n.color), p.sx - gsz / 2, p.sy - gsz / 2, gsz, gsz);
        ctx.restore();
      }
      if (n.active > 0) {
        const pulseR = rad + 4 + ((now * 0.022) % 16);
        ctx.strokeStyle = n.color;
        ctx.globalAlpha = Math.max(0, 1 - ((now * 0.022) % 16) / 16) * 0.8;
        ctx.lineWidth = 1.6;
        ctx.beginPath(); ctx.arc(p.sx, p.sy, pulseR, 0, Math.PI * 2); ctx.stroke();
        ctx.globalAlpha = depthAlpha * dim;
      }

      // Clean matte node disc with crisp ring
      ctx.fillStyle = th.node;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, rad, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = n.color;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, rad * (n.kind === 'core' ? 0.56 : 0.68), 0, Math.PI * 2); ctx.fill();
      ctx.strokeStyle = (hovSet && hovSet.has(n.id)) ? th.text : n.color;
      ctx.lineWidth = n.kind === 'core' ? 1.8 : 1.15;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, rad, 0, Math.PI * 2); ctx.stroke();
      ctx.restore();

      const prio = (W.hover && W.hover.n.id === n.id) ? 100
        : n.kind === 'core' ? 95
        : n.kind === 'ai' ? 90
        : n.active > 0 ? 85
        : n.kind === 'cat' ? 80
        : energy > 0.15 ? 70
        : n.kind === 'plugin' ? 60
        : n.calls > 0 ? 50
        : p.sc > 0.88 ? 30 : 10;
      if (prio >= 30 || (hovSet && hovSet.has(n.id))) labelCandidates.push({n, p, rad, energy, dim, prio});
    }

    // 10. Non-overlapping labels (avoid neighboring spheres + clamp inside canvas)
    const nodeBoxes = ordered.map(({n, p}) => {
      const r = Math.max(3.2, n.r * p.sc) + (n.kind === 'core' ? 7 : 3);
      return {id: n.id, x: p.sx - r, y: p.sy - r, w: r * 2, h: r * 2};
    });
    const rectHits = (ax, ay, aw, ah, b) => !(ax + aw < b.x || ax > b.x + b.w || ay + ah < b.y || ay > b.y + b.h);
    labelCandidates.sort((a, b) => b.prio - a.prio || a.p.z - b.p.z);
    const placed = [];
    for (const item of labelCandidates) {
      const {n, p, rad, energy, dim, prio} = item;
      const isBig = n.kind === 'core' || n.kind === 'cat' || n.kind === 'ai';
      const font = (n.kind === 'core' ? '600 12.5px ' : isBig ? '600 11px ' : '10px ') + 'Inter,system-ui,sans-serif';
      ctx.font = font;
      const tw = ctx.measureText(n.label).width;
      const bw = tw + 10, bh = isBig ? 17 : 15;
      const bx = Math.max(6, Math.min(cw - bw - 6, p.sx - tw * 0.5 - 5));
      const yCandidates = [
        Math.max(6, Math.min(ch - bh - 6, p.sy + rad + 5)),
        Math.max(6, Math.min(ch - bh - 6, p.sy - rad - bh - 5)),
      ];
      let chosenY = null;
      for (const cy of yCandidates) {
        const hitLabel = placed.some(r => rectHits(bx, cy, bw, bh, r));
        const hitNode = nodeBoxes.some(nb => nb.id !== n.id && rectHits(bx, cy, bw, bh, nb));
        if (!hitLabel && !hitNode) { chosenY = cy; break; }
      }
      if (chosenY === null) {
        if (prio < 85) continue;
        chosenY = yCandidates[0];
      }
      const by = chosenY;
      placed.push({x: bx, y: by, w: bw, h: bh});
      ctx.save();
      ctx.globalAlpha = (energy > 0.15 || isBig ? 0.94 : 0.78) * dim;
      if (isBig || energy > 0.2 || prio >= 50 || (hovSet && hovSet.has(n.id))) {
        ctx.fillStyle = th.labelBg;
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(bx, by, bw, bh, 4); else ctx.rect(bx, by, bw, bh);
        ctx.fill();
      }
      ctx.font = font;
      ctx.textAlign = 'center';
      ctx.fillStyle = (energy > 0.2 || isBig || (hovSet && hovSet.has(n.id))) ? th.text : th.muted;
      ctx.fillText(n.label, bx + bw * 0.5, by + bh - 4);
      ctx.restore();
    }

    W.hover = bestHover;
    renderTip(bestHover, cw, ch);

    // Schedule next frame only when animating or orbiting (0% CPU when completely idle!)
    const stillMoving = W.drag || W.pulses.length > 0 || W.ripples.length > 0 || W.activeCalls.size > 0
      || W.targetRotY != null || Math.abs(W.targetZoom - W.zoom) > 0.002
      || Math.abs(W.velY) > 0.0003 || Math.abs(W.velX) > 0.0003 || anyGlow || W.autoOrbit;
    if (stillMoving) W.raf = requestAnimationFrame(frame);
  }

  function renderTip(hov, cw, ch) {
    const tip = $('#web3d-tip');
    if (!tip) return;
    if (!hov) {
      if (W.tipKey) { W.tipKey = ''; tip.classList.add('hidden'); }
      return;
    }
    const {n, p} = hov;
    const key = `${n.id}|${n.calls}|${n.active}|${n.lastMs}|${n.lastArg || ''}`;
    if (W.tipKey !== key) {
      W.tipKey = key;
      const lines = [
        h('div', {class: 'tt', text: n.label}),
        h('div', {class: 'tm', text: (n.meta || n.kind) + (n.active ? _t('web3d.running_now') : '')}),
        h('div', {class: 'tm', text: _t('web3d.calls') + n.calls + (n.lastMs != null ? _t('web3d.last') + dur(n.lastMs) : '')}),
      ];
      if (n.lastArg) lines.push(h('div', {class: 'ta', text: n.lastArg.slice(0, 120)}));
      tip.replaceChildren(...lines);
      tip.classList.remove('hidden');
    }
    const tx = Math.round(Math.min(cw - 260, Math.max(10, p.sx + 16)));
    const ty = Math.round(Math.min(ch - 120, Math.max(52, p.sy - 12)));
    tip.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
  }

  function measureCanvas() {
    const cv = $('#web3d-canvas');
    if (!cv) return;
    const r = cv.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) { W.cw = Math.floor(r.width); W.ch = Math.floor(r.height); requestFrame(); }
  }

  function bindEvents() {
    const cv = $('#web3d-canvas');
    if (!cv) return;
    measureCanvas();
    if (typeof ResizeObserver !== 'undefined') new ResizeObserver(measureCanvas).observe(cv);
    else window.addEventListener('resize', measureCanvas);

    cv.addEventListener('pointerdown', e => {
      W.drag = true; W.moved = false; W.velY = 0; W.velX = 0;
      W.targetRotY = null; W.targetRotX = null;
      W.lx = e.clientX; W.ly = e.clientY;
      cv.setPointerCapture(e.pointerId);
      requestFrame();
    });
    cv.addEventListener('pointermove', e => {
      const r = cv.getBoundingClientRect();
      W.mx = e.clientX - r.left; W.my = e.clientY - r.top;
      if (W.drag) {
        const dx = e.clientX - W.lx, dy = e.clientY - W.ly;
        if (Math.abs(dx) + Math.abs(dy) > 2) W.moved = true;
        W.velY = dx * 0.0075; W.velX = dy * 0.0075;
        W.rotY += W.velY; W.rotX = Math.max(-1.25, Math.min(1.25, W.rotX + W.velX));
        W.lx = e.clientX; W.ly = e.clientY;
      }
      requestFrame();
    });
    const up = () => {
      if (W.drag && !W.moved && W.hover) {
        const n = W.hover.n;
        if (n.x || n.z) {
          W.targetRotY = Math.atan2(n.x, -n.z);
          W.targetRotX = Math.max(-0.8, Math.min(0.9, n.y * 0.0022 + 0.25));
        }
      }
      W.drag = false;
      requestFrame();
    };
    cv.addEventListener('pointerup', up);
    cv.addEventListener('pointercancel', up);
    cv.addEventListener('pointerleave', () => { W.mx = -999; W.my = -999; requestFrame(); });
    cv.addEventListener('wheel', e => {
      e.preventDefault();
      W.targetZoom = Math.max(0.55, Math.min(2.2, W.targetZoom * (e.deltaY > 0 ? 0.91 : 1.09)));
      requestFrame();
    }, {passive: false});

    const SPEEDS = [0.5, 1.0, 2.0];
    const closeW3dMenu = () => { const m = $('#w3d-more-menu'); if (m) m.classList.add('hidden'); };
    const wmBtn = $('#w3d-more-btn');
    if (wmBtn) {
      wmBtn.addEventListener('click', e => {
        e.stopPropagation();
        const m = $('#w3d-more-menu');
        if (m) m.classList.toggle('hidden');
      });
      document.addEventListener('click', e => {
        const m = $('#w3d-more-menu');
        if (m && !m.classList.contains('hidden') && !m.contains(e.target) && e.target !== wmBtn) m.classList.add('hidden');
      });
    }
    const spdBtn = $('#w3d-speed');
    if (spdBtn) {
      spdBtn.textContent = _t('web3d.speed', {s: W.speedScale});
      spdBtn.addEventListener('click', e => {
        const idx = (SPEEDS.indexOf(W.speedScale) + 1) % SPEEDS.length;
        W.speedScale = SPEEDS[idx];
        e.target.textContent = _t('web3d.speed', {s: W.speedScale});
      });
    }
    const orb = $('#w3d-orbit');
    if (orb) orb.addEventListener('click', e => { W.autoOrbit = !W.autoOrbit; e.target.classList.toggle('on', W.autoOrbit); requestFrame(); });
    const rst = $('#w3d-reset');
    if (rst) rst.addEventListener('click', () => { W.targetRotY = 0.45; W.targetRotX = 0.34; W.targetZoom = 1.0; W.velY = 0; W.velX = 0; closeW3dMenu(); requestFrame(); });
    const dm = $('#w3d-demo');
    if (dm) dm.addEventListener('click', () => { fireDemo(); closeW3dMenu(); });
    const wp = $('#w3d-pause'); if (wp) wp.addEventListener('click', togglePause);
    const wg = $('#w3d-gallery'); if (wg) wg.addEventListener('click', openScultaGallery);
    window.addEventListener('ncodex-theme-change', () => {
      W.theme = readCanvasTheme();
      sync();
      requestFrame();
    });
  }
  bindEvents();

  function setVisible(v) {
    W.visible = v;
    if (v && !document.hidden) {
      W.theme = readCanvasTheme();
      measureCanvas();
      sync();
      requestFrame();
    }
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && W.visible) requestFrame();
  });
  return {sync, onCall, setVisible, fireDemo};
})();
window._w3d = WEB3D;
