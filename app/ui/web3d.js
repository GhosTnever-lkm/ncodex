'use strict';

// ── 3D-паутина (живой граф связей ИИ -> ncodex -> инструменты / плагины) ──
const WEB3D = (() => {
  const _t = (k, v, fb) => window.I18N ? window.I18N.t(k, v, fb) : (fb || k);
  const CATS = [
    {id: 'cat:files', labelKey: 'web3d.leg_files', label: 'Files', color: '#34d399', tools: ['workspace_info','ncodex_help','list_dir','read_file','file_outline','edit_file','write_file','search_text','find_files','apply_patch','move_path','delete_path','make_dir','list_changes','undo_change','undo_all']},
    {id: 'cat:cmd', labelKey: 'web3d.leg_shell', label: 'Shell / Parallel', color: '#fbbf24', tools: ['run_command','batch_run','job_output','job_kill','command_history']},
    {id: 'cat:hub', labelKey: 'web3d.leg_mcp', label: 'MCP Plugins', color: '#f472b6', tools: ['mcp_hub']},
    {id: 'cat:cad', labelKey: 'web3d.leg_sculta', label: '3D / Sculta', color: '#22d3ee', tools: ['sculta']},
    {id: 'cat:win', labelKey: 'web3d.leg_win', label: 'Windows', color: '#818cf8', tools: ['system_manager','software_manager','network_manager','developer_manager','workspace_manager','task_automation']},
    {id: 'cat:ui', labelKey: 'web3d.leg_screen', label: 'Screen / Email', color: '#fb923c', tools: ['screen_open','screen_look','screen_act','list_windows','win_look','win_act','get_ai_email_account','message_user','check_user_messages']},
    {id: 'cat:swarm', labelKey: 'web3d.leg_swarm', label: 'Swarm', color: '#f97316', tools: ['swarm_read','swarm']},
  ];
  const TOOL_TO_CAT = new Map();
  CATS.forEach(c => c.tools.forEach(t => TOOL_TO_CAT.set(t, c)));

  const W = {
    nodes: new Map(), edges: [], filaments: [], pulses: [], ripples: [], ambient: [], ticker: [],
    rotY: 0.45, rotX: 0.34, targetRotY: null, targetRotX: null, velY: 0, velX: 0,
    zoom: 1.0, targetZoom: 1.0, speedScale: 1.0, autoOrbit: true, visible: false, raf: 0,
    drag: false, moved: false, lx: 0, ly: 0, hover: null, mx: -999, my: -999,
    cw: 640, ch: 420, tipKey: '',
    activeCalls: new Map(), callStartMs: new Map(),
    stars: Array.from({length: 110}, () => ({
      x: (Math.random() - .5) * 1100, y: (Math.random() - .5) * 800, z: (Math.random() - .5) * 1100,
      r: 0.6 + Math.random() * 1.5, a: 0.14 + Math.random() * 0.42, tw: Math.random() * Math.PI * 2
    })),
  };

  function setNode(id, obj) {
    const prev = W.nodes.get(id);
    const n = Object.assign({id, x: 0, y: 0, z: 0, r: 9, color: '#38bdf8', label: id, kind: 'tool', parent: null, calls: 0, active: 0, glow: 0, lastMs: null, lastArg: '', meta: ''}, prev || {}, obj);
    W.nodes.set(id, n);
    return n;
  }

  function sync() {
    const keep = new Set();
    W.edges = [];
    W.filaments = [];

    // 1. Ядро ncodex в центре
    setNode('core:ncodex', {x: 0, y: 0, z: 0, r: 23, color: '#38bdf8', label: 'ncodex', kind: 'core', parent: null, meta: _t('web3d.core_desc')});
    keep.add('core:ncodex');

    // 2. ИИ-клиенты сверху короной (только активные, без старых и пустых тех-пингов)
    const activeAI = visibleSess().filter(sessActive).slice(0, 8);
    let aiList = activeAI;
    let aiDim = false;
    if (!aiList.length) {
      const recent = visibleSess().sort((a, b) => (b.last || 0) - (a.last || 0)).slice(0, 1);
      if (recent.length) { aiList = recent; aiDim = true; }
      else { aiList = [{id: 'default', client: _t('web3d.leg_clients'), calls: 0}]; aiDim = true; }
    }
    aiList.forEach((s, i) => {
      const ang = (i / Math.max(aiList.length, 1)) * Math.PI * 2 + 0.4;
      const rad = aiList.length === 1 ? 0 : 135;
      const nid = 'ai:' + s.id;
      const lbl = s.id === 'default' ? _t('web3d.leg_clients') : (sessLabel(s.id) || s.client || 'AI');
      const col = aiDim ? '#64748b' : '#a78bfa';
      const meta = s.id === 'default'
        ? _t('web3d.waiting_ai')
        : (aiDim
          ? (s.client || 'AI') + ' · ' + _t('common.offline') + ' (' + when(s.last) + ')'
          : (s.client || 'MCP') + ' · ' + _t('web3d.calls') + s.calls);
      setNode(nid, {x: Math.cos(ang) * rad, y: -180, z: Math.sin(ang) * rad, r: aiDim ? 12.5 : 15.5, color: col, label: lbl, kind: 'ai', parent: 'core:ncodex', meta});
      keep.add(nid);
      W.edges.push({from: nid, to: 'core:ncodex', color: col, kind: 'ai', bend: -26});
    });

    // 3. Категории по среднему кольцу + листья (инструменты и плагины)
    const hubServers = (S.st && S.st.mcp_hub && S.st.mcp_hub.servers) || [];
    const availTools = new Set((S.st && S.st.tools) || []);
    const catIds = [];
    const outerRing = [];
    CATS.forEach((cat, ci) => {
      const cAng = (ci / CATS.length) * Math.PI * 2;
      const cRad = 172;
      const cx = Math.cos(cAng) * cRad, cz = Math.sin(cAng) * cRad, cy = 18 + (ci % 2 ? 22 : -18);
      setNode(cat.id, {x: cx, y: cy, z: cz, r: 13.5, color: cat.color, label: _t(cat.labelKey, null, cat.label), kind: 'cat', parent: 'core:ncodex', meta: _t('web3d.cluster')});
      keep.add(cat.id);
      catIds.push(cat.id);
      W.edges.push({from: 'core:ncodex', to: cat.id, color: cat.color, kind: 'cat', bend: -22});

      const leaves = [];
      if (cat.id === 'cat:hub') {
        if (hubServers.length) {
          hubServers.forEach(srv => leaves.push({
            id: 'plugin:' + srv.id, label: srv.id, color: srv.enabled ? '#f472b6' : '#64748b',
            meta: (srv.name || srv.id) + ' · ' + (srv.enabled ? (srv.alive ? 'работает' : 'готов') : 'выключен'), enabled: !!srv.enabled
          }));
        } else {
          ['playwright', 'chrome_devtools', 'memory', 'github'].forEach(pid => leaves.push({id: 'plugin:' + pid, label: pid, color: '#f472b6', meta: 'MCP плагин', enabled: true}));
        }
      } else if (cat.id === 'cat:cad') {
        [
          {id: 'sculta:eval', label: 'eval', meta: 'Sculta · Построение 3D-геометрии'},
          {id: 'sculta:presets', label: 'presets', meta: 'Sculta · Параметрические пресеты'},
          {id: 'sculta:preview', label: 'preview', meta: 'Sculta · Рендер и 3D-камера'},
          {id: 'sculta:lint', label: 'lint', meta: 'Sculta · Проверка и CAD-линт'},
          {id: 'sculta:export', label: 'export', meta: 'Sculta · Экспорт GLB/STEP/STL/SVG'},
        ].forEach(st => leaves.push({id: st.id, label: st.label, color: cat.color, meta: st.meta, enabled: true}));
      } else {
        const tlist = cat.tools.filter(t => !availTools.size || availTools.has(t));
        (tlist.length ? tlist : cat.tools.slice(0, 4)).forEach(t => leaves.push({
          id: 'tool:' + t, label: t, color: cat.color, meta: toolTitle(t), enabled: true
        }));
      }

      const spread = Math.min(0.96, 0.24 + leaves.length * 0.085);
      const leafIds = [];
      leaves.forEach((lf, li) => {
        const frac = leaves.length === 1 ? 0 : (li / (leaves.length - 1)) - 0.5;
        const lAng = cAng + frac * spread;
        const lRad = 300 + (li % 3) * 28;
        const ly = cy + 48 + ((li % 2 ? 1 : -1) * 30) + Math.sin(li * 1.2) * 22;
        setNode(lf.id, {
          x: Math.cos(lAng) * lRad, y: ly, z: Math.sin(lAng) * lRad,
          r: lf.id === 'tool:batch_run' || lf.id.startsWith('sculta:') || lf.id.startsWith('plugin:') ? 9.5 : 7.5,
          color: lf.color, label: lf.label, kind: lf.id.startsWith('plugin:') ? 'plugin' : 'tool',
          parent: cat.id, meta: lf.meta
        });
        keep.add(lf.id);
        leafIds.push(lf.id);
        outerRing.push({id: lf.id, ang: lAng, color: cat.color});
        W.edges.push({from: cat.id, to: lf.id, color: cat.color, kind: 'leaf', bend: -16});
      });
      for (let i = 0; i < leafIds.length - 1; i++) W.filaments.push({from: leafIds[i], to: leafIds[i + 1], color: cat.color});
    });
    for (let i = 0; i < catIds.length; i++) W.filaments.push({from: catIds[i], to: catIds[(i + 1) % catIds.length], color: '#38bdf8'});
    outerRing.sort((a, b) => a.ang - b.ang);
    for (let i = 0; i < outerRing.length; i++) {
      const a = outerRing[i], b = outerRing[(i + 1) % outerRing.length];
      W.filaments.push({from: a.id, to: b.id, color: a.color, faint: true});
    }

    for (const id of [...W.nodes.keys()]) if (!keep.has(id)) W.nodes.delete(id);

    // Инициализируем фоновые «дышащие» искры по паутине
    if (!W.ambient.length && W.edges.length) {
      for (let i = 0; i < 14; i++) {
        const e = W.edges[Math.floor(Math.random() * W.edges.length)];
        W.ambient.push({edgeIdx: W.edges.indexOf(e), t: Math.random(), dir: Math.random() > 0.5 ? 1 : -1, sp: 0.08 + Math.random() * 0.12});
      }
    }

    // Пересчитываем историю вызовов и активные вызовы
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
    const sp = (baseSpeed || 0.58) * W.speedScale;
    for (let i = 0; i < pathIds.length - 1; i++) {
      W.pulses.push({from: pathIds[i], to: pathIds[i + 1], t: -i * 0.85, speed: sp, color});
    }
    if (W.pulses.length > 180) W.pulses.splice(0, W.pulses.length - 180);
  }

  function spawnRipple(nodeId, color) {
    W.ripples.push({id: nodeId, t: 0, color});
    if (W.ripples.length > 48) W.ripples.splice(0, W.ripples.length - 48);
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
      : _t('web3d.status_live', {ai: S.sess.size, nodes: W.nodes.size});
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
      if (catNode) { catNode.active++; catNode.glow = 0.9; }
      if (coreNode) coreNode.glow = 1.0;
      if (aiNode) { aiNode.glow = 1.0; spawnRipple(aiNode.id, aiNode.color); }
      spawnChain(path, leafNode ? leafNode.color : '#38bdf8', 0.58);
      pushTicker('⚡ ' + (aiNode ? aiNode.label : 'ИИ') + ' → ncodex → ' + tgt.label + (ti.arg ? ' (' + ti.arg.slice(0, 32) + ')' : ''), 'run');
    } else {
      const was = W.activeCalls.get(c.id);
      const startedAt = W.callStartMs.get(c.id) || 0;
      W.activeCalls.delete(c.id);
      W.callStartMs.delete(c.id);
      if (was && leafNode && leafNode.active > 0) leafNode.active--;
      if (was && catNode && catNode.active > 0) catNode.active--;
      if (leafNode) { leafNode.glow = 1.0; if (c.ms != null) leafNode.lastMs = c.ms; }
      const rColor = c.ok ? '#34d399' : '#f87171';
      const hops = Math.max(1, path.length - 1);
      const fwdMs = ((1 + (hops - 1) * 0.85) / (0.58 * W.speedScale)) * 1000;
      const elapsed = startedAt ? (performance.now() - startedAt) : fwdMs;
      const waitMs = Math.max(0, Math.min(3500, Math.round(fwdMs - elapsed + 180)));
      const fireReturn = () => {
        if (leafNode) { leafNode.glow = 1.0; spawnRipple(leafNode.id, rColor); }
        spawnChain(path.slice().reverse(), rColor, 0.65);
      };
      if (waitMs > 40) setTimeout(fireReturn, waitMs); else fireReturn();
      pushTicker((c.ok ? '✓ ' : '✗ ') + tgt.label + (c.ms != null ? ' · ' + dur(c.ms) : ''), c.ok ? 'ok' : 'err');
    }
    updateHud();
  }

  function fireDemo() {
    if (!W.nodes.size) sync();
    const aiId = [...W.nodes.keys()].find(k => k.startsWith('ai:')) || 'ai:default';
    const demos = [
      {cat: 'cat:cmd', leaf: 'tool:run_command', color: '#fbbf24', name: 'run_command'},
      {cat: 'cat:files', leaf: 'tool:edit_file', color: '#34d399', name: 'edit_file'},
      {cat: 'cat:hub', leaf: 'plugin:playwright', color: '#f472b6', name: 'playwright'},
      {cat: 'cat:cad', leaf: 'sculta:preview', color: '#22d3ee', name: 'sculta.preview'},
    ];
    demos.forEach((d, idx) => {
      setTimeout(() => {
        const path = [aiId, 'core:ncodex', d.cat, d.leaf].filter(k => W.nodes.has(k));
        const aiNode = W.nodes.get(aiId);
        if (aiNode) { aiNode.glow = 1.0; spawnRipple(aiId, '#a78bfa'); }
        spawnChain(path, d.color, 0.58);
        pushTicker('⚡ ' + (aiNode ? aiNode.label : 'AI') + ' → ncodex → ' + d.name, 'run');
        const retDelay = Math.round(((1 + 2 * 0.85) / (0.58 * W.speedScale)) * 1000 + 250);
        setTimeout(() => {
          spawnRipple(d.leaf, '#34d399');
          spawnChain(path.slice().reverse(), '#34d399', 0.65);
        }, retDelay);
      }, idx * 320);
    });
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
    const mx = (na.x + nb.x) * 0.5;
    const my = (na.y + nb.y) * 0.5 + (bend || -18);
    const mz = (na.z + nb.z) * 0.5;
    return project(mx, my, mz, cw, ch);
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
      let rx = Math.cos(a) * radius, ry = 0, rz = Math.sin(a) * radius;
      const ry1 = ry * ctX - rz * stX, rz1 = ry * stX + rz * ctX;
      const rx2 = rx * ctZ - ry1 * stZ, ry2 = rx * stZ + ry1 * ctZ;
      const p = project(rx2, ry2 + yOff, rz1, cw, ch);
      if (i === 0) ctx.moveTo(p.sx, p.sy); else ctx.lineTo(p.sx, p.sy);
    }
    ctx.stroke();
    ctx.restore();
  }

  let lastT = 0;
  function frame(now) {
    if (!W.visible || document.hidden) { W.raf = 0; return; }
    const dt = Math.min(0.05, (now - (lastT || now)) / 1000);
    lastT = now;
    const cv = $('#web3d-canvas');
    if (!cv) { W.raf = 0; return; }
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cw = Math.max(300, W.cw || 640), ch = Math.max(300, W.ch || 420);
    if (cv.width !== Math.floor(cw * dpr) || cv.height !== Math.floor(ch * dpr)) {
      cv.width = Math.floor(cw * dpr); cv.height = Math.floor(ch * dpr);
    }
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cw, ch);

    // Плавная физика камеры (инерция, фокус по клику, зум)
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
      if (W.autoOrbit) W.rotY += dt * 0.12;
    }

    // 1. Мерцающие фоновые звёзды
    for (const st of W.stars) {
      const p = project(st.x, st.y, st.z, cw, ch);
      if (p.z > -550) {
        const tw = 0.65 + 0.35 * Math.sin(now * 0.0018 + st.tw);
        ctx.fillStyle = 'rgba(148,163,184,' + (st.a * tw * Math.min(1, p.sc)).toFixed(2) + ')';
        ctx.beginPath(); ctx.arc(p.sx, p.sy, st.r * p.sc, 0, Math.PI * 2); ctx.fill();
      }
    }

    // 2. Объёмные концентрические кольца-паутина вокруг ядра
    const breath = 1 + Math.sin(now * 0.0012) * 0.015;
    draw3DRing(ctx, 98 * breath, 6, 0.08, 0.05, now * 0.00012, 48, '#38bdf8', 0.11, 1, cw, ch);
    draw3DRing(ctx, 176 * breath, 20, 0.04, -0.04, -now * 0.00009, 60, '#38bdf8', 0.13, 1, cw, ch);
    draw3DRing(ctx, 312 * breath, 58, -0.03, 0.03, now * 0.00006, 72, '#64748b', 0.10, 0.9, cw, ch);
    // 12 тонких лучей-спиц паутины
    const cProj0 = project(0, 0, 0, cw, ch);
    ctx.save();
    ctx.strokeStyle = 'rgba(56,189,248,0.06)';
    ctx.lineWidth = 0.85;
    for (let i = 0; i < 12; i++) {
      const a = (i / 12) * Math.PI * 2 + now * 0.00004;
      const rim = project(Math.cos(a) * 320, 58, Math.sin(a) * 320, cw, ch);
      ctx.beginPath(); ctx.moveTo(cProj0.sx, cProj0.sy); ctx.lineTo(rim.sx, rim.sy); ctx.stroke();
    }
    ctx.restore();

    // 3. Проекция всех узлов
    const proj = new Map();
    const hovSet = W.hover ? lineageOf(W.hover.n.id) : null;
    for (const [id, n] of W.nodes) {
      if (n.glow > 0) n.glow = Math.max(0, n.glow - dt * 0.22);
      proj.set(id, project(n.x, n.y, n.z, cw, ch));
    }

    // 4. Мягкая аура и 3D-гироскоп ядра ncodex
    const coreN = W.nodes.get('core:ncodex');
    const coreP = proj.get('core:ncodex');
    if (coreP && coreN) {
      const auraR = (68 + coreN.glow * 34) * coreP.sc;
      const ag = ctx.createRadialGradient(coreP.sx, coreP.sy, 4, coreP.sx, coreP.sy, auraR);
      ag.addColorStop(0, 'rgba(56,189,248,' + (0.28 + coreN.glow * 0.25).toFixed(2) + ')');
      ag.addColorStop(0.5, 'rgba(14,165,233,0.08)');
      ag.addColorStop(1, 'rgba(14,165,233,0)');
      ctx.fillStyle = ag;
      ctx.beginPath(); ctx.arc(coreP.sx, coreP.sy, auraR, 0, Math.PI * 2); ctx.fill();
      draw3DRing(ctx, 42, 0, 0.95, 0.35, now * 0.0007, 44, '#38bdf8', 0.34 + coreN.glow * 0.3, 1.25, cw, ch);
      draw3DRing(ctx, 52, 0, -0.8, 0.7, -now * 0.00055, 44, '#a78bfa', 0.26 + coreN.glow * 0.25, 1.1, cw, ch);
      draw3DRing(ctx, 34, 0, 1.35, -0.5, now * 0.0011, 36, '#22d3ee', 0.22, 0.9, cw, ch);
    }

    // 5. Тонкие поперечные нити паутины (изогнутые)
    for (const f of W.filaments) {
      const na = W.nodes.get(f.from), nb = W.nodes.get(f.to);
      const a = proj.get(f.from), b = proj.get(f.to);
      if (!a || !b || !na || !nb) continue;
      const c = edgeCtrl(na, nb, 10, cw, ch);
      const dim = hovSet ? (hovSet.has(f.from) && hovSet.has(f.to) ? 0.32 : 0.05) : (f.faint ? 0.09 : 0.17);
      ctx.save();
      ctx.strokeStyle = f.color || '#64748b';
      ctx.globalAlpha = dim;
      ctx.lineWidth = f.faint ? 0.7 : 0.95;
      ctx.beginPath(); ctx.moveTo(a.sx, a.sy); ctx.quadraticCurveTo(c.sx, c.sy, b.sx, b.sy); ctx.stroke();
      ctx.restore();
    }

    // 6. Основные связи (изогнутые Безье + живой поток при активности)
    const edgeCache = [];
    for (const e of W.edges) {
      const a = proj.get(e.from), b = proj.get(e.to);
      const na = W.nodes.get(e.from), nb = W.nodes.get(e.to);
      if (!a || !b || !na || !nb) { edgeCache.push(null); continue; }
      const c = edgeCtrl(na, nb, e.bend, cw, ch);
      edgeCache.push({a, b, c, e});
      const depthA = Math.max(0.35, Math.min(1, 0.92 - ((a.z + b.z) * 0.5) / 950));
      const inHov = hovSet ? (hovSet.has(e.from) && hovSet.has(e.to)) : false;
      const hot = Math.max(nb.active ? 0.95 : 0, nb.glow, inHov ? 0.85 : 0);
      const baseAlpha = hovSet ? (inHov ? 0.85 : 0.08) : (hot ? (0.36 + hot * 0.58) : (e.kind === 'leaf' ? 0.24 : 0.44));
      ctx.save();
      ctx.strokeStyle = e.color;
      ctx.globalAlpha = baseAlpha * depthA;
      ctx.lineWidth = hot ? (1.7 + hot * 1.9) : (e.kind === 'ai' ? 1.9 : 1.2);
      if (hot > 0.35) { ctx.shadowColor = e.color; ctx.shadowBlur = 10; }
      ctx.beginPath(); ctx.moveTo(a.sx, a.sy); ctx.quadraticCurveTo(c.sx, c.sy, b.sx, b.sy); ctx.stroke();
      // Непрерывный бегущий поток частиц, пока инструмент выполняется
      if (nb.active > 0) {
        ctx.fillStyle = '#ffffff';
        ctx.shadowColor = e.color;
        ctx.shadowBlur = 10;
        ctx.globalAlpha = 0.9;
        for (let k = 0; k < 3; k++) {
          const ft = ((now * 0.00055 * W.speedScale) + k / 3) % 1;
          const pt = quadPoint(a, c, b, ft);
          ctx.beginPath(); ctx.arc(pt.x, pt.y, 2.6, 0, Math.PI * 2); ctx.fill();
        }
      }
      ctx.restore();
    }

    // 7. Спокойные фоновые микро-искры, чтобы паутина «жила» даже в покое
    for (const am of W.ambient) {
      am.t += dt * am.sp * am.dir;
      if (am.t > 1 || am.t < 0) {
        am.edgeIdx = Math.floor(Math.random() * W.edges.length);
        am.dir = Math.random() > 0.5 ? 1 : -1;
        am.t = am.dir > 0 ? 0 : 1;
      }
      const ec = edgeCache[am.edgeIdx];
      if (!ec) continue;
      const pt = quadPoint(ec.a, ec.c, ec.b, am.t);
      ctx.save();
      ctx.fillStyle = ec.e.color;
      ctx.globalAlpha = hovSet ? 0.12 : 0.42;
      ctx.beginPath(); ctx.arc(pt.x, pt.y, 1.8, 0, Math.PI * 2); ctx.fill();
      ctx.restore();
    }

    // 8. Живые импульсы по изогнутым рёбрам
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
      const bend = (pu.from === 'core:ncodex' || pu.to === 'core:ncodex') ? -22 : -16;
      const c = edgeCtrl(na, nb, bend, cw, ch);
      const head = quadPoint(a, c, b, pu.t);
      const steps = 8;
      ctx.save();
      ctx.strokeStyle = pu.color;
      ctx.lineWidth = 3.8;
      ctx.lineCap = 'round';
      ctx.shadowColor = pu.color;
      ctx.shadowBlur = 18;
      ctx.beginPath();
      for (let s = 0; s <= steps; s++) {
        const st = Math.max(0, pu.t - 0.30 * (1 - s / steps));
        const pt = quadPoint(a, c, b, st);
        if (s === 0) ctx.moveTo(pt.x, pt.y); else ctx.lineTo(pt.x, pt.y);
      }
      ctx.stroke();
      ctx.fillStyle = '#ffffff';
      ctx.beginPath(); ctx.arc(head.x, head.y, 4.6, 0, Math.PI * 2); ctx.fill();
      ctx.restore();
    }

    // 9. Кольца-вспышки при прилёте импульса в узел
    for (let i = W.ripples.length - 1; i >= 0; i--) {
      const rp = W.ripples[i];
      rp.t += dt * 1.1;
      if (rp.t >= 1) { W.ripples.splice(i, 1); continue; }
      const p = proj.get(rp.id), n = W.nodes.get(rp.id);
      if (!p || !n) continue;
      const rad = Math.max(4, n.r * p.sc) + rp.t * 32;
      ctx.save();
      ctx.strokeStyle = rp.color;
      ctx.globalAlpha = (1 - rp.t) * 0.88;
      ctx.lineWidth = 2.4 * (1 - rp.t * 0.5);
      ctx.beginPath(); ctx.arc(p.sx, p.sy, rad, 0, Math.PI * 2); ctx.stroke();
      ctx.restore();
    }

    // 10. Узлы (Z-сортировка от дальних к ближним + глубина резкости)
    const ordered = [...W.nodes.values()].map(n => ({n, p: proj.get(n.id)})).sort((a, b) => b.p.z - a.p.z);
    let bestHover = null, bestDist = 28;
    const labelCandidates = [];
    for (const {n, p} of ordered) {
      const rad = Math.max(3.6, n.r * p.sc);
      const dist = Math.hypot(W.mx - p.sx, W.my - p.sy);
      if (dist < Math.max(15, rad + 7) && dist < bestDist) { bestDist = dist; bestHover = {n, p}; }
      const energy = Math.min(1, (n.active ? 1 : 0) + n.glow);
      const depthAlpha = Math.max(0.42, Math.min(1, 0.96 - p.z / 900));
      const dim = hovSet ? (hovSet.has(n.id) ? 1 : 0.22) : 1;

      ctx.save();
      ctx.globalAlpha = depthAlpha * dim;
      if (n.active > 0) {
        const pulseR = rad + 5 + ((now * 0.022) % 18);
        ctx.strokeStyle = n.color;
        ctx.globalAlpha = Math.max(0, 1 - ((now * 0.022) % 18) / 18) * 0.9;
        ctx.lineWidth = 2.2;
        ctx.beginPath(); ctx.arc(p.sx, p.sy, pulseR, 0, Math.PI * 2); ctx.stroke();
        ctx.globalAlpha = depthAlpha * dim;
      }
      ctx.shadowColor = n.color;
      ctx.shadowBlur = n.kind === 'core' ? 28 : (energy > 0.1 || (hovSet && hovSet.has(n.id)) ? 20 : 9);
      const grad = ctx.createRadialGradient(p.sx - rad * 0.32, p.sy - rad * 0.32, rad * 0.08, p.sx, p.sy, rad);
      grad.addColorStop(0, '#ffffff');
      grad.addColorStop(0.32, n.color);
      grad.addColorStop(1, 'rgba(9,14,28,0.92)');
      ctx.fillStyle = grad;
      ctx.beginPath(); ctx.arc(p.sx, p.sy, rad, 0, Math.PI * 2); ctx.fill();
      if (n.kind === 'core' || n.kind === 'ai' || n.kind === 'cat') {
        ctx.strokeStyle = 'rgba(255,255,255,0.28)';
        ctx.lineWidth = 1;
        ctx.stroke();
      }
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
      if (prio >= 30 || (hovSet && hovSet.has(n.id))) {
        labelCandidates.push({n, p, rad, energy, dim, prio});
      }
    }

    // 11. Умные подписи без наложений друг на друга
    labelCandidates.sort((a, b) => b.prio - a.prio || a.p.z - b.p.z);
    const placed = [];
    for (const item of labelCandidates) {
      const {n, p, rad, energy, dim, prio} = item;
      const isBig = n.kind === 'core' || n.kind === 'cat' || n.kind === 'ai';
      const font = (n.kind === 'core' ? '600 13px ' : isBig ? '600 11.5px ' : '10.5px ') + 'system-ui,sans-serif';
      ctx.font = font;
      const tw = ctx.measureText(n.label).width;
      const bx = p.sx - tw * 0.5 - 5, by = p.sy + rad + 4, bw = tw + 10, bh = isBig ? 18 : 16;
      const hits = placed.some(r => !(bx + bw < r.x || bx > r.x + r.w || by + bh < r.y || by > r.y + r.h));
      if (hits && prio < 85) continue;
      placed.push({x: bx, y: by, w: bw, h: bh});
      ctx.save();
      ctx.globalAlpha = (energy > 0.15 || isBig ? 0.95 : 0.8) * dim;
      if (isBig || energy > 0.25 || (hovSet && hovSet.has(n.id))) {
        ctx.fillStyle = 'rgba(7,11,22,0.72)';
        ctx.beginPath();
        ctx.roundRect ? ctx.roundRect(bx, by, bw, bh, 5) : ctx.rect(bx, by, bw, bh);
        ctx.fill();
      }
      ctx.font = font;
      ctx.textAlign = 'center';
      ctx.fillStyle = energy > 0.2 || (hovSet && hovSet.has(n.id)) ? '#ffffff' : (isBig ? '#f1f5f9' : '#cbd5e1');
      ctx.fillText(n.label, p.sx, by + bh - 4);
      ctx.restore();
    }

    W.hover = bestHover;
    renderTip(bestHover, cw, ch);
    W.raf = requestAnimationFrame(frame);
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
    if (r.width > 0 && r.height > 0) { W.cw = Math.floor(r.width); W.ch = Math.floor(r.height); }
  }

  function bindEvents() {
    const cv = $('#web3d-canvas');
    if (!cv) return;
    measureCanvas();
    if (typeof ResizeObserver !== 'undefined') {
      new ResizeObserver(measureCanvas).observe(cv);
    } else {
      window.addEventListener('resize', measureCanvas);
    }
    cv.addEventListener('pointerdown', e => {
      W.drag = true; W.moved = false; W.velY = 0; W.velX = 0;
      W.targetRotY = null; W.targetRotX = null;
      W.lx = e.clientX; W.ly = e.clientY;
      cv.setPointerCapture(e.pointerId);
    });
    cv.addEventListener('pointermove', e => {
      const r = cv.getBoundingClientRect();
      W.mx = e.clientX - r.left; W.my = e.clientY - r.top;
      if (!W.drag) return;
      const dx = e.clientX - W.lx, dy = e.clientY - W.ly;
      if (Math.abs(dx) + Math.abs(dy) > 2) W.moved = true;
      W.velY = dx * 0.0075;
      W.velX = dy * 0.0075;
      W.rotY += W.velY;
      W.rotX = Math.max(-1.25, Math.min(1.25, W.rotX + W.velX));
      W.lx = e.clientX; W.ly = e.clientY;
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
    };
    cv.addEventListener('pointerup', up);
    cv.addEventListener('pointercancel', up);
    cv.addEventListener('pointerleave', () => { W.mx = -999; W.my = -999; });
    cv.addEventListener('wheel', e => {
      e.preventDefault();
      W.targetZoom = Math.max(0.55, Math.min(2.2, W.targetZoom * (e.deltaY > 0 ? 0.91 : 1.09)));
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
    if (spdBtn) spdBtn.textContent = _t('web3d.speed', {s: W.speedScale});
    $('#w3d-speed').addEventListener('click', e => {
      const idx = (SPEEDS.indexOf(W.speedScale) + 1) % SPEEDS.length;
      W.speedScale = SPEEDS[idx];
      e.target.textContent = _t('web3d.speed', {s: W.speedScale});
    });
    $('#w3d-orbit').addEventListener('click', e => { W.autoOrbit = !W.autoOrbit; e.target.classList.toggle('on', W.autoOrbit); });
    $('#w3d-reset').addEventListener('click', () => { W.targetRotY = 0.45; W.targetRotX = 0.34; W.targetZoom = 1.0; W.velY = 0; W.velX = 0; closeW3dMenu(); });
    $('#w3d-demo').addEventListener('click', () => { fireDemo(); closeW3dMenu(); });
    const wp = $('#w3d-pause'); if (wp) wp.addEventListener('click', togglePause);
    const wg = $('#w3d-gallery'); if (wg) wg.addEventListener('click', openScultaGallery);
  }
  bindEvents();

  function setVisible(v) {
    W.visible = v;
    if (v && !document.hidden) {
      measureCanvas();
      sync();
      if (!W.raf) { lastT = 0; W.raf = requestAnimationFrame(frame); }
    }
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && W.visible && !W.raf) { lastT = 0; W.raf = requestAnimationFrame(frame); }
  });
  return {sync, onCall, setVisible, fireDemo};
})();
window._w3d = WEB3D;

