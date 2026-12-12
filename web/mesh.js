/* Waterline background: a 3D wave mesh of pale-lime dots and lines, drawn on a 2D canvas.
   The mouse tilts the camera, raises a swell under the pointer and leaves ripples; a click sends a
   bigger ripple. window.WaterlineMesh.setEnergy(n) speeds it up while a run is going, .pulse() flashes. */
(() => {
  'use strict';
  const cv = document.getElementById('mesh');
  if (!cv || !cv.getContext) return;
  const ctx = cv.getContext('2d');
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  // still: draw a frame only when something changes (reduced motion, or ?still for screenshots)
  const still = reduce || /[?&]still\b/.test(window.location.search);
  let pending = false;
  const kick = () => { if (still && !pending) { pending = true; requestAnimationFrame(frame); } };

  const COLS = 84, ROWS = 46;
  const X0 = -56, X1 = 56, Z0 = 2.5, Z1 = 74;
  const N = COLS * ROWS;
  const PX = new Float32Array(N), PY = new Float32Array(N), PZ = new Float32Array(N), PB = new Float32Array(N);
  const GX = new Float32Array(COLS), GZ = new Float32Array(ROWS);
  for (let c = 0; c < COLS; c++) GX[c] = X0 + (X1 - X0) * c / (COLS - 1);
  for (let r = 0; r < ROWS; r++) GZ[r] = Z0 + (Z1 - Z0) * Math.pow(r / (ROWS - 1), 1.18);

  let W = 0, H = 0, DPR = 1, F = 1;
  // quality steps down by itself if frames come too slowly: 2 full, 1 lighter, 0 lightest
  const Q = [
    { dpr: 0.6, inter: 1, glow: false, minGap: 48 },
    { dpr: 1, inter: 1, glow: false, minGap: 30 },
    { dpr: 1.25, inter: 2, glow: true, minGap: 0 },
  ];
  let quality = 2, lastDraw = 0, winStart = 0, winFrames = 0;
  const CAM_H = 7.2;
  let pitch = 0.36, yaw = 0, camX = 0;
  const mouse = { x: 0.62, y: 0.5, sx: 0.62, sy: 0.5, wx: 0, wz: 30, has: false, power: 0, lastRipple: 0, lx: 0, ly: 0 };
  let energy = 1, energyTarget = 1, flash = 0, t = 0, drift = 0, last = performance.now();
  const ripples = [];

  // dot buckets: 12 brightness levels, each a flat list of x, y, size
  const LEVELS = 12, CAP = 26000;
  const bucket = Array.from({ length: LEVELS }, () => new Float32Array(CAP * 3));
  const bucketN = new Int32Array(LEVELS);
  const dotStyle = Array.from({ length: LEVELS }, (_, i) => {
    const a = 0.06 + 0.94 * Math.pow((i + 1) / LEVELS, 1.6);
    return `rgba(222, 244, 150, ${a.toFixed(3)})`;
  });
  const LINE_LEVELS = 7;
  const linePaths = Array.from({ length: LINE_LEVELS }, () => []);
  const lineStyle = Array.from({ length: LINE_LEVELS }, (_, i) =>
    `rgba(214, 240, 140, ${(0.025 + 0.2 * Math.pow((i + 1) / LINE_LEVELS, 1.5)).toFixed(3)})`);

  // a soft glow sprite for the brightest crests
  const glow = document.createElement('canvas');
  glow.width = glow.height = 64;
  {
    const g = glow.getContext('2d');
    const grd = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    grd.addColorStop(0, 'rgba(232, 252, 150, 0.55)');
    grd.addColorStop(0.35, 'rgba(214, 240, 140, 0.16)');
    grd.addColorStop(1, 'rgba(214, 240, 140, 0)');
    g.fillStyle = grd;
    g.fillRect(0, 0, 64, 64);
  }

  function resize() {
    DPR = Math.min(window.devicePixelRatio || 1, Q[quality].dpr);
    W = Math.floor(window.innerWidth * DPR);
    H = Math.floor(window.innerHeight * DPR);
    cv.width = W; cv.height = H;
    F = Math.max(H * 1.08, W * 0.62);
  }

  function height(x, z) {
    const zz = z + drift;
    let y = Math.sin(x * 0.075 + zz * 0.052 + t * 0.32) * 3.1
          + Math.sin(zz * 0.16 - t * 0.5 + x * 0.045) * 1.05
          + Math.sin(x * 0.21 - zz * 0.04 + t * 0.66) * 0.55
          + Math.sin(Math.hypot(x - 14, zz - 40) * 0.24 - t * 0.85) * 0.45;
    if (mouse.power > 0.01) {
      const dx = x - mouse.wx, dz = z - mouse.wz;
      y += mouse.power * 2.4 * Math.exp(-(dx * dx + dz * dz) / 30);
    }
    for (let i = 0; i < ripples.length; i++) {
      const rp = ripples[i];
      const age = t - rp.t0;
      const d = Math.hypot(x - rp.x, z - rp.z);
      const k = d - age * rp.speed;
      y += rp.amp * Math.exp(-k * k / 5) * Math.exp(-age * 0.75) * Math.cos(k * 0.9);
    }
    return y;
  }

  // ray from the camera through a screen point, onto the plane y = 0
  function screenToWorld(sx, sy) {
    const cp = Math.cos(pitch), sp = Math.sin(pitch), cy = Math.cos(yaw), syw = Math.sin(yaw);
    const dx = (sx * DPR - W * 0.5) / F, dy = -(sy * DPR - H * 0.5) / F;
    const ry = dy * cp - sp, rz1 = dy * sp + cp;
    const rx = dx * cy + rz1 * syw, rz = -dx * syw + rz1 * cy;
    if (ry >= -0.01) return null;
    const k = -CAM_H / ry;
    return { x: camX + rx * k, z: rz * k };
  }

  function addRipple(x, z, amp, speed) {
    ripples.push({ x, z, t0: t, amp, speed });
    if (ripples.length > 9) ripples.shift();
  }

  function frame(now) {
    pending = false;
    if (document.hidden) { last = now; if (!still) requestAnimationFrame(frame); return; }
    const gap = now - lastDraw;
    if (!still && gap < Q[quality].minGap) { requestAnimationFrame(frame); return; }
    lastDraw = now;
    // watch the pace every 2 seconds: under ~20 frames a second, drop a quality step
    if (quality > 0 && !still) {
      if (!winStart) winStart = now;
      winFrames++;
      if (now - winStart >= 2000) {
        if (winFrames / ((now - winStart) / 1000) < 20) { quality--; resize(); }
        winStart = now; winFrames = 0;
      }
    }
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    energy += (energyTarget - energy) * Math.min(1, dt * 1.5);
    flash = Math.max(0, flash - dt * 0.7);
    t += dt * (reduce ? 0.12 : 1) * energy;

    // camera follows the mouse, slowly
    mouse.sx += (mouse.x - mouse.sx) * Math.min(1, dt * 2.2);
    mouse.sy += (mouse.y - mouse.sy) * Math.min(1, dt * 2.2);
    yaw = (mouse.sx - 0.5) * 0.2;
    pitch = 0.36 + (mouse.sy - 0.5) * 0.07;
    camX = (mouse.sx - 0.5) * -3.5;
    mouse.power += ((mouse.has ? 1 : 0) - mouse.power) * Math.min(1, dt * 3);
    const wp = mouse.has ? screenToWorld(mouse.lx, mouse.ly) : null;
    if (wp) { mouse.wx += (wp.x - mouse.wx) * Math.min(1, dt * 6); mouse.wz += (wp.z - mouse.wz) * Math.min(1, dt * 6); }
    for (let i = ripples.length - 1; i >= 0; i--) if (t - ripples[i].t0 > 5) ripples.splice(i, 1);

    const cp = Math.cos(pitch), sp = Math.sin(pitch), cy = Math.cos(yaw), syw = Math.sin(yaw);
    const cx = W * 0.5, cyy = H * 0.5;
    const amp = 1 + (energy - 1) * 0.25;

    // project every node
    for (let r = 0; r < ROWS; r++) {
      const z = GZ[r];
      for (let c = 0; c < COLS; c++) {
        const i = r * COLS + c, x = GX[c];
        const y = height(x, z) * amp;
        const X = x - camX, Y = y - CAM_H;
        const Xr = X * cy - z * syw, Zr = X * syw + z * cy;
        const Y2 = Y * cp + Zr * sp, Z2 = -Y * sp + Zr * cp;
        if (Z2 < 0.8) { PZ[i] = -1; continue; }
        const k = F / Z2;
        PX[i] = cx + Xr * k;
        PY[i] = cyy - Y2 * k;
        PZ[i] = Z2;
        // brightness: crests, distance fog, the pointer's spotlight, a pass flash
        const fog = Math.min(1, Math.max(0, (Z1 * 0.92 - Z2) / (Z1 * 0.72)));
        const near = Math.min(1, (Z2 - 0.8) / 4);
        const crest = Math.min(1, Math.max(0, (y + 3.6) / 7.6));
        let spot = 0;
        if (mouse.power > 0.01) {
          const dx = x - mouse.wx, dz = z - mouse.wz;
          spot = mouse.power * Math.exp(-(dx * dx + dz * dz) / 70);
        }
        PB[i] = Math.min(1, (0.22 + 0.78 * Math.pow(crest, 1.7) + spot * 0.55 + flash * 0.35) * fog * near * (0.85 + 0.15 * energy));
      }
    }

    ctx.clearRect(0, 0, W, H);
    bucketN.fill(0);
    for (let l = 0; l < LINE_LEVELS; l++) linePaths[l].length = 0;

    const dotScale = F * 0.0105;
    const put = (x, y, b, s) => {
      if (b < 0.02 || x < -8 || y < -8 || x > W + 8 || y > H + 8) return;
      const l = Math.min(LEVELS - 1, (b * LEVELS) | 0);
      const n = bucketN[l];
      if (n >= CAP) return;
      const arr = bucket[l];
      arr[n * 3] = x; arr[n * 3 + 1] = y; arr[n * 3 + 2] = s;
      bucketN[l] = n + 1;
    };
    const seg = (i, j) => {
      if (PZ[i] < 0 || PZ[j] < 0) return;
      const b = (PB[i] + PB[j]) * 0.5;
      if (b < 0.03) return;
      linePaths[Math.min(LINE_LEVELS - 1, (b * LINE_LEVELS) | 0)].push(PX[i], PY[i], PX[j], PY[j]);
      // two small dots along the segment: the dotted-line look
      const z = (PZ[i] + PZ[j]) * 0.5;
      const s = Math.max(0.55 * DPR, Math.min(1.5 * DPR, dotScale * 0.55 / z * DPR));
      if (Q[quality].inter === 2) {
        put(PX[i] + (PX[j] - PX[i]) / 3, PY[i] + (PY[j] - PY[i]) / 3, b * 0.75, s);
        put(PX[i] + (PX[j] - PX[i]) * 2 / 3, PY[i] + (PY[j] - PY[i]) * 2 / 3, b * 0.75, s);
      } else {
        put((PX[i] + PX[j]) * 0.5, (PY[i] + PY[j]) * 0.5, b * 0.75, s);
      }
    };
    for (let r = 0; r < ROWS; r++) {
      for (let c = 0; c < COLS; c++) {
        const i = r * COLS + c;
        if (PZ[i] < 0) continue;
        if (c < COLS - 1) seg(i, i + 1);
        if (r < ROWS - 1) seg(i, i + COLS);
        const s = Math.max(0.8 * DPR, Math.min(3.4 * DPR, dotScale / PZ[i] * DPR));
        put(PX[i], PY[i], PB[i], s);
      }
    }

    ctx.lineWidth = Math.max(0.6, 0.75 * DPR);
    for (let l = 0; l < LINE_LEVELS; l++) {
      const p = linePaths[l];
      if (!p.length) continue;
      ctx.strokeStyle = lineStyle[l];
      ctx.beginPath();
      for (let k = 0; k < p.length; k += 4) { ctx.moveTo(p[k], p[k + 1]); ctx.lineTo(p[k + 2], p[k + 3]); }
      ctx.stroke();
    }
    ctx.globalCompositeOperation = 'lighter';
    for (let l = 0; l < LEVELS; l++) {
      const n = bucketN[l];
      if (!n) continue;
      ctx.fillStyle = dotStyle[l];
      const arr = bucket[l];
      for (let k = 0; k < n; k++) {
        const s = arr[k * 3 + 2];
        ctx.fillRect(arr[k * 3] - s * 0.5, arr[k * 3 + 1] - s * 0.5, s, s);
      }
    }
    // glow on the brightest nodes
    for (let l = LEVELS - 3; Q[quality].glow && l < LEVELS; l++) {
      const n = bucketN[l], arr = bucket[l];
      ctx.globalAlpha = 0.35 + 0.25 * (l - (LEVELS - 3));
      for (let k = 0; k < n; k++) {
        const s = arr[k * 3 + 2];
        if (s < 1.2 * DPR) continue;
        const g = s * 7;
        ctx.drawImage(glow, arr[k * 3] - g * 0.5, arr[k * 3 + 1] - g * 0.5, g, g);
      }
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    if (!still) requestAnimationFrame(frame);
  }

  window.addEventListener('resize', () => { resize(); kick(); }, { passive: true });
  window.addEventListener('pointermove', (e) => {
    mouse.x = e.clientX / window.innerWidth;
    mouse.y = e.clientY / window.innerHeight;
    const moved = Math.hypot(e.clientX - mouse.lx, e.clientY - mouse.ly);
    mouse.lx = e.clientX; mouse.ly = e.clientY; mouse.has = true;
    kick();
    const now = performance.now();
    if (!reduce && moved > 26 && now - mouse.lastRipple > 160) {
      const w = screenToWorld(e.clientX, e.clientY);
      if (w) addRipple(w.x, w.z, 0.55, 7);
      mouse.lastRipple = now;
    }
  }, { passive: true });
  document.addEventListener('pointerleave', () => { mouse.has = false; });
  window.addEventListener('blur', () => { mouse.has = false; });
  window.addEventListener('pointerdown', (e) => {
    if (reduce || e.target.closest('button, a, input, textarea, select, label, summary, dialog, .box, .panel, .card, .cmd')) return;
    const w = screenToWorld(e.clientX, e.clientY);
    if (w) addRipple(w.x, w.z, 1.6, 10);
  }, { passive: true });
  window.addEventListener('scroll', () => { drift = window.scrollY * 0.01; kick(); }, { passive: true });

  window.WaterlineMesh = {
    get quality() { return quality; },
    setEnergy(n) { energyTarget = n; },
    pulse() {
      flash = 1;
      const w = screenToWorld(window.innerWidth * 0.6, window.innerHeight * 0.7);
      if (w) addRipple(w.x, w.z, 2.2, 12);
    },
  };

  resize();
  requestAnimationFrame(frame);
})();
