'use strict';

// Ncodex Sculta 3D Gallery & Zero-CDN Interactive Mesh Viewer (.stl, .obj, .glb + .png/.svg/.step/.3mf).
(function () {
  const _t = (k, v, fb) => (window.I18N ? window.I18N.t(k, v, fb) : (fb || k));
  const MAX_RENDER_TRIS = 40000;
  const MESH_EXTS = new Set(['stl', 'obj', 'glb']);

  function readCss(name, fb) {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fb;
  }

  function fmtSize(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(2) + ' MB';
  }

  // ── Pure JS Mesh Parsers ──
  function makeMeshFromTriangles(verts, rawTriCount) {
    const triCount = Math.floor(verts.length / 9);
    if (!triCount) throw new Error('No triangles found');
    let minX = Infinity, minY = Infinity, minZ = Infinity;
    let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
    for (let i = 0; i < verts.length; i += 3) {
      const x = verts[i], y = verts[i + 1], z = verts[i + 2];
      if (x < minX) minX = x; if (x > maxX) maxX = x;
      if (y < minY) minY = y; if (y > maxY) maxY = y;
      if (z < minZ) minZ = z; if (z > maxZ) maxZ = z;
    }
    const cx = (minX + maxX) * 0.5;
    const cy = (minY + maxY) * 0.5;
    const cz = (minZ + maxZ) * 0.5;
    const dx = maxX - minX, dy = maxY - minY, dz = maxZ - minZ;
    const span = Math.max(dx, dy, dz, 1e-6);
    const scale = 2.0 / span;

    const stride = triCount > MAX_RENDER_TRIS ? Math.ceil(triCount / MAX_RENDER_TRIS) : 1;
    const out = [];
    for (let t = 0; t < triCount; t += stride) {
      const b = t * 9;
      const ax = (verts[b] - cx) * scale, ay = (verts[b + 1] - cy) * scale, az = (verts[b + 2] - cz) * scale;
      const bx = (verts[b + 3] - cx) * scale, by = (verts[b + 4] - cy) * scale, bz = (verts[b + 5] - cz) * scale;
      const ex = (verts[b + 6] - cx) * scale, ey = (verts[b + 7] - cy) * scale, ez = (verts[b + 8] - cz) * scale;
      const ux = bx - ax, uy = by - ay, uz = bz - az;
      const vx = ex - ax, vy = ey - ay, vz = ez - az;
      let nx = uy * vz - uz * vy;
      let ny = uz * vx - ux * vz;
      let nz = ux * vy - uy * vx;
      const nl = Math.hypot(nx, ny, nz) || 1;
      nx /= nl; ny /= nl; nz /= nl;
      out.push({a: [ax, ay, az], b: [bx, by, bz], c: [ex, ey, ez], n: [nx, ny, nz]});
    }
    return {
      tris: out,
      triCount: rawTriCount || triCount,
      vertCount: (rawTriCount || triCount) * 3,
      dims: [dx, dy, dz],
      decimated: stride > 1,
      minYNorm: (minY - cy) * scale,
    };
  }

  function parseSTL(buffer) {
    if (buffer.byteLength >= 84) {
      const dv = new DataView(buffer);
      const count = dv.getUint32(80, true);
      if (count > 0 && 84 + count * 50 === buffer.byteLength) {
        const verts = [];
        let off = 84;
        for (let i = 0; i < count; i++) {
          off += 12; // skip stored normal
          for (let k = 0; k < 3; k++) {
            verts.push(dv.getFloat32(off, true), dv.getFloat32(off + 4, true), dv.getFloat32(off + 8, true));
            off += 12;
          }
          off += 2; // attribute byte count
        }
        return makeMeshFromTriangles(verts, count);
      }
    }
    const text = new TextDecoder('utf-8', {fatal: false}).decode(buffer);
    const rx = /vertex\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)/g;
    const verts = [];
    let m;
    while ((m = rx.exec(text)) !== null) {
      verts.push(parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3]));
    }
    return makeMeshFromTriangles(verts, Math.floor(verts.length / 9));
  }

  function parseOBJ(buffer) {
    const text = new TextDecoder('utf-8', {fatal: false}).decode(buffer);
    const pos = [];
    const verts = [];
    for (const raw of text.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line[0] === '#') continue;
      if (line.startsWith('v ')) {
        const p = line.split(/\s+/);
        if (p.length >= 4) pos.push([parseFloat(p[1]), parseFloat(p[2]), parseFloat(p[3])]);
      } else if (line.startsWith('f ')) {
        const toks = line.split(/\s+/).slice(1);
        const idx = [];
        for (const tok of toks) {
          const i = parseInt(tok.split('/')[0], 10);
          if (!Number.isFinite(i) || i === 0) continue;
          const real = i < 0 ? pos.length + i : i - 1;
          if (real >= 0 && real < pos.length) idx.push(real);
        }
        for (let k = 1; k + 1 < idx.length; k++) {
          const a = pos[idx[0]], b = pos[idx[k]], c = pos[idx[k + 1]];
          verts.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
        }
      }
    }
    return makeMeshFromTriangles(verts, Math.floor(verts.length / 9));
  }

  function parseGLB(buffer) {
    const dv = new DataView(buffer);
    if (buffer.byteLength < 20 || dv.getUint32(0, true) !== 0x46546C67) {
      throw new Error('Invalid GLB header');
    }
    const totalLen = Math.min(buffer.byteLength, dv.getUint32(8, true));
    let off = 12;
    let jsonObj = null;
    let binSlice = null;
    while (off + 8 <= totalLen) {
      const chunkLen = dv.getUint32(off, true);
      const chunkType = dv.getUint32(off + 4, true);
      off += 8;
      if (off + chunkLen > totalLen) break;
      if (chunkType === 0x4E4F534A) {
        const txt = new TextDecoder('utf-8').decode(new Uint8Array(buffer, off, chunkLen));
        jsonObj = JSON.parse(txt);
      } else if (chunkType === 0x004E4942) {
        binSlice = buffer.slice(off, off + chunkLen);
      }
      off += chunkLen;
    }
    if (!jsonObj || !binSlice) throw new Error('Missing JSON or BIN chunk in GLB');
    if ((jsonObj.extensionsRequired || []).includes('KHR_draco_mesh_compression')) {
      throw new Error(_t('sculta.draco_unsupported', null, 'Draco-compressed GLB is not supported by inline preview'));
    }

    const binDv = new DataView(binSlice);
    const readAccessor = (accIdx) => {
      const acc = (jsonObj.accessors || [])[accIdx];
      if (!acc) return null;
      const bv = (jsonObj.bufferViews || [])[acc.bufferView];
      if (!bv) return null;
      const base = (bv.byteOffset || 0) + (acc.byteOffset || 0);
      const count = acc.count || 0;
      const comp = acc.componentType;
      const comps = acc.type === 'VEC3' ? 3 : (acc.type === 'VEC2' ? 2 : 1);
      const compBytes = comp === 5126 || comp === 5125 ? 4 : (comp === 5123 ? 2 : 1);
      const stride = bv.byteStride || (comps * compBytes);
      const arr = new Float64Array(count * comps);
      for (let i = 0; i < count; i++) {
        const p = base + i * stride;
        for (let k = 0; k < comps; k++) {
          const ep = p + k * compBytes;
          if (ep + compBytes > binDv.byteLength) return null;
          if (comp === 5126) arr[i * comps + k] = binDv.getFloat32(ep, true);
          else if (comp === 5125) arr[i * comps + k] = binDv.getUint32(ep, true);
          else if (comp === 5123) arr[i * comps + k] = binDv.getUint16(ep, true);
          else arr[i * comps + k] = binDv.getUint8(ep);
        }
      }
      return arr;
    };

    const verts = [];
    let rawVerts = 0;
    for (const mesh of (jsonObj.meshes || [])) {
      for (const prim of (mesh.primitives || [])) {
        if ((prim.mode ?? 4) !== 4) continue;
        const posAcc = prim.attributes && prim.attributes.POSITION;
        if (posAcc == null) continue;
        const pos = readAccessor(posAcc);
        if (!pos) continue;
        rawVerts += pos.length / 3;
        if (prim.indices != null) {
          const idx = readAccessor(prim.indices);
          if (!idx) continue;
          for (let i = 0; i + 2 < idx.length; i += 3) {
            const a = idx[i] * 3, b = idx[i + 1] * 3, c = idx[i + 2] * 3;
            if (c + 2 < pos.length && b + 2 < pos.length && a + 2 < pos.length) {
              verts.push(pos[a], pos[a + 1], pos[a + 2], pos[b], pos[b + 1], pos[b + 2], pos[c], pos[c + 1], pos[c + 2]);
            }
          }
        } else {
          for (let i = 0; i + 8 < pos.length; i += 9) {
            verts.push(pos[i], pos[i + 1], pos[i + 2], pos[i + 3], pos[i + 4], pos[i + 5], pos[i + 6], pos[i + 7], pos[i + 8]);
          }
        }
      }
    }
    const res = makeMeshFromTriangles(verts, Math.floor(verts.length / 9));
    if (rawVerts) res.vertCount = Math.round(rawVerts);
    return res;
  }

  // ── Canvas2D Orbit Viewer (0% CPU when idle) ──
  function createMeshViewer(hostEl, mesh, opts) {
    const cv = document.createElement('canvas');
    cv.className = 'sculta-cv';
    hostEl.replaceChildren(cv);

    const st = {
      rotY: 0.65, rotX: 0.42, zoom: 1.0,
      wireframe: !!(opts && opts.wireframe), showGrid: opts && opts.showGrid !== undefined ? !!opts.showGrid : true,
      drag: false, lx: 0, ly: 0,
      cw: 520, ch: 360, raf: 0, alive: true,
    };

    function hexToRgb(hex, fb) {
      const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || '').trim());
      if (!m) return fb;
      const n = parseInt(m[1], 16);
      return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }

    function proj(x, y, z, cw, ch) {
      const cy = Math.cos(st.rotY), sy = Math.sin(st.rotY);
      const cx = Math.cos(st.rotX), sx = Math.sin(st.rotX);
      const x1 = x * cy - z * sy;
      const z1 = x * sy + z * cy;
      const y2 = y * cx - z1 * sx;
      const z2 = y * sx + z1 * cx;
      const fov = Math.min(cw, ch) * 0.92 * st.zoom;
      const d = 3.8 + z2;
      const sc = fov / Math.max(0.5, d);
      return {x: cw * 0.5 + x1 * sc, y: ch * 0.52 - y2 * sc, z: z2};
    }

    function draw() {
      st.raf = 0;
      if (!st.alive || !cv.isConnected) return;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const cw = Math.max(200, st.cw), ch = Math.max(180, st.ch);
      if (cv.width !== Math.floor(cw * dpr) || cv.height !== Math.floor(ch * dpr)) {
        cv.width = Math.floor(cw * dpr); cv.height = Math.floor(ch * dpr);
      }
      const ctx = cv.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const bg = readCss('--cv-bg', '#0f0f11');
      const gridCol = readCss('--cv-grid', 'rgba(255,255,255,0.08)');
      const accentHex = readCss('--accent', '#6e9ef8');
      const isLight = document.documentElement.dataset.theme === 'light';
      const baseRgb = isLight ? [120, 128, 142] : [178, 186, 200];
      const accentRgb = hexToRgb(accentHex, [110, 158, 248]);

      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, cw, ch);

      // Subtle architectural floor grid
      if (st.showGrid) {
        const gy = Math.min(-0.8, mesh.minYNorm - 0.04);
        ctx.strokeStyle = gridCol;
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let i = -3; i <= 3; i++) {
          const g = i * 0.45;
          const a = proj(g, gy, -1.35, cw, ch), b = proj(g, gy, 1.35, cw, ch);
          ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y);
          const c = proj(-1.35, gy, g, cw, ch), d = proj(1.35, gy, g, cw, ch);
          ctx.moveTo(c.x, c.y); ctx.lineTo(d.x, d.y);
        }
        ctx.stroke();
        // Micro XYZ axes at origin on floor
        const o = proj(0, gy, 0, cw, ch);
        const ax = proj(0.45, gy, 0, cw, ch), ay = proj(0, gy + 0.45, 0, cw, ch), az = proj(0, gy, 0.45, cw, ch);
        ctx.lineWidth = 1.4;
        ctx.strokeStyle = 'rgba(242,108,108,0.65)'; ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(ax.x, ax.y); ctx.stroke();
        ctx.strokeStyle = 'rgba(52,211,153,0.65)'; ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(ay.x, ay.y); ctx.stroke();
        ctx.strokeStyle = 'rgba(110,158,248,0.7)'; ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(az.x, az.y); ctx.stroke();
      }

      // Light direction (normalized camera-space top-right key light)
      const lx = 0.48, ly = 0.72, lz = -0.50;
      const cy = Math.cos(st.rotY), sy = Math.sin(st.rotY);
      const cx = Math.cos(st.rotX), sx = Math.sin(st.rotX);

      const drawList = [];
      for (const t of mesh.tris) {
        // Rotate normal
        const nx1 = t.n[0] * cy - t.n[2] * sy;
        const nz1 = t.n[0] * sy + t.n[2] * cy;
        const ny2 = t.n[1] * cx - nz1 * sx;
        const nz2 = t.n[1] * sx + nz1 * cx;

        const pa = proj(t.a[0], t.a[1], t.a[2], cw, ch);
        const pb = proj(t.b[0], t.b[1], t.b[2], cw, ch);
        const pc = proj(t.c[0], t.c[1], t.c[2], cw, ch);

        const cross = (pb.x - pa.x) * (pc.y - pa.y) - (pb.y - pa.y) * (pc.x - pa.x);
        if (!st.wireframe && cross < 0) continue; // backface cull (Y-down screen coords, camera at -Z)
        const depth = (pa.z + pb.z + pc.z) / 3;
        const ndl = Math.max(0, nx1 * lx + ny2 * ly + nz2 * lz);
        const hemi = 0.5 + 0.5 * ny2;
        const shade = Math.min(1.0, 0.26 + ndl * 0.60 + hemi * 0.14);
        drawList.push({pa, pb, pc, depth, shade});
      }
      drawList.sort((a, b) => b.depth - a.depth);

      const wireStroke = st.wireframe
        ? `rgba(${accentRgb[0]},${accentRgb[1]},${accentRgb[2]},${isLight ? 0.55 : 0.45})`
        : (isLight ? 'rgba(20,22,27,0.08)' : 'rgba(255,255,255,0.04)');

      ctx.lineWidth = st.wireframe ? 0.75 : 0.5;
      for (const f of drawList) {
        ctx.beginPath();
        ctx.moveTo(f.pa.x, f.pa.y);
        ctx.lineTo(f.pb.x, f.pb.y);
        ctx.lineTo(f.pc.x, f.pc.y);
        ctx.closePath();
        if (!st.wireframe) {
          const r = Math.round(baseRgb[0] * f.shade);
          const g = Math.round(baseRgb[1] * f.shade);
          const b = Math.round(baseRgb[2] * f.shade);
          ctx.fillStyle = `rgb(${r},${g},${b})`;
          ctx.fill();
        }
        ctx.strokeStyle = wireStroke;
        ctx.stroke();
      }
    }

    function req() {
      if (!st.alive || st.raf) return;
      st.raf = requestAnimationFrame(draw);
    }

    function measure() {
      const r = hostEl.getBoundingClientRect();
      if (r.width > 40 && r.height > 40) { st.cw = r.width; st.ch = r.height; req(); }
    }

    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null;
    if (ro) ro.observe(hostEl);

    const onTheme = () => req();
    window.addEventListener('ncodex-theme-change', onTheme);

    cv.addEventListener('pointerdown', e => {
      st.drag = true; st.lx = e.clientX; st.ly = e.clientY;
      cv.setPointerCapture(e.pointerId);
    });
    cv.addEventListener('pointermove', e => {
      if (!st.drag) return;
      st.rotY += (e.clientX - st.lx) * 0.01;
      st.rotX = Math.max(-1.45, Math.min(1.45, st.rotX + (e.clientY - st.ly) * 0.01));
      st.lx = e.clientX; st.ly = e.clientY;
      req();
    });
    const stopDrag = () => { st.drag = false; };
    cv.addEventListener('pointerup', stopDrag);
    cv.addEventListener('pointercancel', stopDrag);
    cv.addEventListener('dblclick', () => { st.rotY = 0.65; st.rotX = 0.42; st.zoom = 1.0; req(); });
    cv.addEventListener('wheel', e => {
      e.preventDefault();
      st.zoom = Math.max(0.35, Math.min(3.5, st.zoom * (e.deltaY > 0 ? 0.9 : 1.11)));
      req();
    }, {passive: false});

    measure();
    req();

    return {
      toggleWire() { st.wireframe = !st.wireframe; req(); return st.wireframe; },
      toggleGrid() { st.showGrid = !st.showGrid; req(); return st.showGrid; },
      reset() { st.rotY = 0.65; st.rotX = 0.42; st.zoom = 1.0; req(); },
      destroy() {
        st.alive = false;
        if (st.raf) cancelAnimationFrame(st.raf);
        if (ro) ro.disconnect();
        window.removeEventListener('ncodex-theme-change', onTheme);
      },
    };
  }

  // ── 2-Pane Sculta Studio Modal ──
  async function open() {
    let data;
    try {
      data = await api('/api/sculta/previews');
    } catch (e) {
      toast(_t('sculta.load_error', {e: e.message}, 'Gallery error: ' + e.message), true);
      return;
    }
    const items = data.items || [];
    let filter = 'all';
    let query = '';
    let selected = items.find(x => MESH_EXTS.has(String(x.ext || '').toLowerCase())) || items[0] || null;
    let viewer = null;
    let viewOpts = {wireframe: false, showGrid: true};

    const killViewer = () => { if (viewer) { viewer.destroy(); viewer = null; } };

    const listEl = h('div', {class: 'sculta-list'});
    const viewEl = h('div', {class: 'sculta-stage'});
    const metaEl = h('div', {class: 'sculta-meta'});
    const toolsEl = h('div', {class: 'sculta-tools'});
    const searchIn = h('input', {
      type: 'search',
      class: 'sculta-search',
      placeholder: _t('sculta.search_ph', null, 'Filter files…'),
    });

    const filterBtns = ['all', 'models', 'renders'].map(f => {
      const lbl = f === 'all' ? _t('common.all', null, 'All')
        : (f === 'models' ? _t('sculta.filter_models', null, 'Models') : _t('sculta.filter_renders', null, 'Renders'));
      return h('button', {
        type: 'button',
        class: 'sw-cf-pill' + (filter === f ? ' active' : ''),
        dataset: {sf: f},
        text: lbl,
        onclick: () => {
          filter = f;
          filterBtns.forEach(b => b.classList.toggle('active', b.dataset.sf === f));
          renderList();
        },
      });
    });

    const fileUrl = it => '/api/sculta/file?rel=' + encodeURIComponent(it.rel) + '&t=' + Math.floor(it.mtime || 0);

    async function showItem(it) {
      selected = it;
      killViewer();
      toolsEl.replaceChildren();
      metaEl.replaceChildren();
      listEl.querySelectorAll('.sculta-item').forEach(el => {
        el.classList.toggle('active', el.dataset.rel === (it ? it.rel : ''));
      });
      if (!it) {
        viewEl.replaceChildren(h('div', {class: 'sculta-empty', text: _t('sculta.empty', null, 'No renders yet. Ask AI to create a 3D part or preset with Sculta.')}));
        return;
      }
      const ext = String(it.ext || '').toLowerCase();
      const url = fileUrl(it);
      const dlBtn = h('a', {class: 'btn xs', href: url, download: it.name}, window.IC ? window.IC('download', 13) : null, _t('sculta.download', null, 'Download'));

      if (it.is_image) {
        viewEl.replaceChildren(h('div', {class: 'sculta-img-wrap'}, h('img', {src: url, alt: it.name})));
        toolsEl.replaceChildren(dlBtn);
        metaEl.replaceChildren(
          h('span', {class: 'pill', text: ext.toUpperCase()}),
          h('span', {class: 'small muted', text: it.name}),
          h('span', {class: 'spacer'}),
          h('span', {class: 'small muted num', text: fmtSize(it.bytes)})
        );
        return;
      }

      if (MESH_EXTS.has(ext)) {
        viewEl.replaceChildren(h('div', {class: 'sculta-empty', text: _t('sculta.loading_mesh', null, 'Loading 3D mesh…')}));
        try {
          const resp = await fetch(url, {credentials: 'same-origin'});
          if (!resp.ok) throw new Error('HTTP ' + resp.status);
          const buf = await resp.arrayBuffer();
          const mesh = ext === 'stl' ? parseSTL(buf) : (ext === 'obj' ? parseOBJ(buf) : parseGLB(buf));
          if (selected !== it) return;
          viewer = createMeshViewer(viewEl, mesh, viewOpts);
          const wireBtn = h('button', {class: 'btn xs' + (viewOpts.wireframe ? ' on' : ''), type: 'button', onclick: () => {
            const on = viewer.toggleWire();
            viewOpts.wireframe = on;
            wireBtn.classList.toggle('on', on);
          }}, window.IC ? window.IC('wireframe', 13) : null, _t('sculta.wireframe', null, 'Wireframe'));
          const gridBtn = h('button', {class: 'btn xs' + (viewOpts.showGrid ? ' on' : ''), type: 'button', onclick: () => {
            const on = viewer.toggleGrid();
            viewOpts.showGrid = on;
            gridBtn.classList.toggle('on', on);
          }}, window.IC ? window.IC('grid', 13) : null, _t('sculta.grid', null, 'Grid'));
          const resetBtn = h('button', {class: 'btn xs', type: 'button', onclick: () => viewer.reset()},
            window.IC ? window.IC('refresh', 13) : null, _t('sculta.reset_view', null, 'Reset'));
          toolsEl.replaceChildren(wireBtn, gridBtn, resetBtn, dlBtn);
          const dimsTxt = mesh.dims.map(v => v.toFixed(1)).join(' × ');
          metaEl.replaceChildren(
            h('span', {class: 'pill', text: ext.toUpperCase()}),
            h('span', {class: 'small muted num', text: `${mesh.triCount.toLocaleString()} tris` + (mesh.decimated ? ' (LOD)' : '')}),
            h('span', {class: 'small muted num', text: `${dimsTxt}`}),
            h('span', {class: 'spacer'}),
            h('span', {class: 'small muted num', text: fmtSize(it.bytes)})
          );
        } catch (err) {
          viewEl.replaceChildren(h('div', {class: 'sculta-empty'},
            h('div', {style: 'margin-bottom:8px', text: _t('sculta.preview_err', {e: err.message}, 'Could not preview 3D file: ' + err.message)}),
            dlBtn
          ));
          toolsEl.replaceChildren(dlBtn);
          metaEl.replaceChildren(h('span', {class: 'pill', text: ext.toUpperCase()}), h('span', {class: 'small muted', text: it.name}));
        }
        return;
      }

      // STEP / 3MF metadata card
      viewEl.replaceChildren(h('div', {class: 'sculta-empty sculta-cad-card'},
        window.IC ? window.IC('cube', 32) : null,
        h('div', {style: 'font-weight:600;margin-top:8px', text: it.name}),
        h('div', {class: 'small muted', style: 'margin:4px 0 12px', text: `${ext.toUpperCase()} · ${fmtSize(it.bytes)} · ` + _t('sculta.cad_hint', null, 'Open in your CAD app or slicer')}),
        h('div', {class: 'btns', style: 'justify-content:center'},
          dlBtn,
          h('button', {class: 'btn xs', type: 'button', onclick: () => api('/api/sculta/open_dir', {}).then(() => toast(_t('sculta.folder_opened', null, 'Opened Sculta folder'))).catch(e => toast(e.message, true))},
            window.IC ? window.IC('folder', 13) : null, _t('sculta.open_folder', null, 'Open folder'))
        )
      ));
      toolsEl.replaceChildren(dlBtn);
      metaEl.replaceChildren(h('span', {class: 'pill', text: ext.toUpperCase()}), h('span', {class: 'small muted num', text: fmtSize(it.bytes)}));
    }

    function renderList() {
      const q = query.trim().toLowerCase();
      const filtered = items.filter(it => {
        if (filter === 'models' && it.is_image) return false;
        if (filter === 'renders' && !it.is_image) return false;
        if (q && !String(it.name || '').toLowerCase().includes(q) && !String(it.ext || '').toLowerCase().includes(q)) return false;
        return true;
      });
      if (!filtered.length) {
        listEl.replaceChildren(h('div', {class: 'small muted', style: 'padding:12px', text: _t('sculta.no_match', null, 'No files match filter.')}));
        return;
      }
      listEl.replaceChildren(...filtered.map(it => {
        const ext = String(it.ext || '').toUpperCase();
        const isSel = selected && selected.rel === it.rel;
        return h('button', {
          type: 'button',
          class: 'sculta-item' + (isSel ? ' active' : ''),
          dataset: {rel: it.rel},
          onclick: () => showItem(it),
        },
          it.is_image
            ? h('img', {class: 'sculta-thumb', src: fileUrl(it), loading: 'lazy', alt: ''})
            : h('span', {class: 'sculta-thumb sculta-thumb-ic'}, window.IC ? window.IC('cube', 16) : null),
          h('span', {class: 'sculta-item-info'},
            h('span', {class: 'sculta-item-name', text: it.name, title: it.rel}),
            h('span', {class: 'sculta-item-sub'},
              h('span', {class: 'sculta-ext', text: ext}),
              h('span', {class: 'num', text: fmtSize(it.bytes)})
            )
          )
        );
      }));
    }

    searchIn.addEventListener('input', () => { query = searchIn.value; renderList(); });

    const topBar = h('div', {class: 'sculta-top'},
      h('span', {class: 'small muted', style: 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap', title: data.dir || '', text: data.dir || ''}),
      h('button', {class: 'btn xs', type: 'button', onclick: () => api('/api/sculta/open_dir', {}).then(() => toast(_t('sculta.folder_opened', null, 'Opened Sculta folder'))).catch(e => toast(e.message, true))},
        window.IC ? window.IC('folder', 13) : null, _t('sculta.open_folder', null, 'Open folder'))
    );

    const studio = h('div', {class: 'sculta-studio'},
      h('div', {class: 'sculta-side'},
        h('div', {class: 'sculta-side-ctl'}, searchIn, h('div', {class: 'sw-cf-pills'}, ...filterBtns)),
        listEl
      ),
      h('div', {class: 'sculta-main'},
        h('div', {class: 'sculta-toolbar'}, toolsEl),
        viewEl,
        metaEl
      )
    );

    const box = document.querySelector('#modal .box');
    if (box) box.classList.add('modal-wide');
    const prevClose = S.onModalClose;
    S.onModalClose = () => {
      killViewer();
      if (box) box.classList.remove('modal-wide');
      if (prevClose) prevClose();
    };
    modal(_t('sculta.title', null, '3D Gallery / Sculta'), [topBar, studio]);
    renderList();
    showItem(selected);
  }

  window.SCULTA3D = {open};
})();
