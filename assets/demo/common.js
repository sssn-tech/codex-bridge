// Shared helpers for the codex-bridge README storyboards.
// Every visual state is a pure function of story time `t` (seconds). Each storyboard defines its own
// render(t) using these helpers and then calls boot(DURATION, render).
//   - Open the HTML in a browser to preview (autoplays, loops). ?t=12.3 freezes at story time 12.3.
//   - render.mjs calls window.__setT(t) per frame and screenshots via headless Chromium.
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const prog = (t, t0, d) => clamp((t - t0) / d);
const eOut = x => 1 - Math.pow(1 - x, 3);
const eIO = x => x < .5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
const $ = s => document.querySelector(s);
const $$ = s => Array.from(document.querySelectorAll(s));
const stage = $('#stage');

// ---- params: ?lang=en|zh  ?speed=1.5 ----
const PARAMS = new URLSearchParams(location.search);
const LANG = PARAMS.get('lang') === 'zh' ? 'zh' : 'en';
const SPEED = +(PARAMS.get('speed') || 1.5);

/** Replace every [data-k] element's HTML with the zh string (English is the inline default). */
function applyI18n(zh) {
  const dict = LANG === 'zh' ? zh : {};
  document.documentElement.lang = LANG === 'zh' ? 'zh-CN' : 'en';
  $$('[data-k]').forEach(el => { const v = dict[el.dataset.k]; if (v !== undefined) el.innerHTML = v; });
  return k => (k in dict ? dict[k] : null);
}

function rect(el) {
  const r = el.getBoundingClientRect(), s = stage.getBoundingClientRect();
  return { l: r.left - s.left, t: r.top - s.top, r: r.right - s.left, b: r.bottom - s.top, w: r.width, h: r.height };
}

// ---- feed items: .item[data-at][data-until] grow in smoothly ----
let ITEMS = [];
function measureItems() {
  ITEMS = $$('.item');
  ITEMS.forEach(el => { el.style.height = ''; el.dataset.h = el.scrollHeight; });
}
function renderItems(t) {
  ITEMS.forEach(el => {
    const at = +el.dataset.at, until = el.dataset.until ? +el.dataset.until : Infinity;
    let q = at < 0 ? 1 : eOut(prog(t, at, 0.38));
    if (t > until) q = 1 - eOut(prog(t, until, 0.3));
    el.style.height = (q * +el.dataset.h) + 'px';
    el.style.opacity = q;
    el.firstElementChild.style.transform = `translateY(${(1 - q) * 10}px)`;
  });
}
/** Keep the bottom of each feed in view. pairs: [[viewSel, feedSel], ...] */
function scrollFeeds(pairs) {
  pairs.forEach(([v, f]) => {
    const vh = $(v).clientHeight, fh = $(f).offsetHeight;
    $(f).style.transform = `translateY(${Math.min(0, vh - fh - 4)}px)`;
  });
}

// ---- header steps: spans[i] = [[from, to], ...] when step i is active ----
function renderSteps(t, spans) {
  $$('.step').forEach((el, i) => {
    const sp = spans[i] || [];
    const on = sp.some(([a, b]) => t >= a && t < b);
    el.classList.toggle('on', on);
    el.classList.toggle('done', !on && sp.some(([a]) => t >= a));
  });
}

// ---- captions: .cap[data-from][data-to] ----
function renderCaptions(t) {
  $$('.cap').forEach(c => {
    const a = +c.dataset.from, b = +c.dataset.to;
    const o = Math.min(eOut(prog(t, a, .35)), 1 - eOut(prog(t, b - .3, .3)));
    c.style.opacity = a === 0 ? (t < b - .3 ? 1 : o) : o;
    c.style.transform = `translateX(-50%) translateY(${(1 - clamp(o)) * 6}px)`;
  });
}

// ---- Leader input box typing. msgs: [{text, start, cps, send}] ----
function renderInput(t, msgs, placeholder) {
  const ltext = $('#ltext');
  const m = msgs.find(m => t >= m.start && t < m.send);
  const n = m ? Math.floor(clamp((t - m.start) * m.cps, 0, m.text.length)) : 0;
  if (!m || n === 0) {
    ltext.innerHTML = `<span class="ph">${placeholder}</span>`;
  } else {
    const shown = m.text.slice(0, n);
    let k = 0;  // keep the end of the line visible in the input box
    do {
      const tail = k ? '…' + shown.slice(k) : shown;
      ltext.innerHTML = tail.replace(/&/g, '&amp;').replace(/</g, '&lt;') + '<span class="caret"></span>';
      k++;
    } while (ltext.scrollWidth > ltext.clientWidth && k < shown.length);
  }
  const press = Math.max(0, ...msgs.map(m => 1 - Math.abs(t - m.send + 0.05) / 0.12));
  $('#linput .send').style.transform = `scale(${1 - 0.12 * press})`;
}

// ---- context meter. keys: [[t, pct], ...] ascending; polls: [t, ...] ----
function renderMeter(t, keys, polls, pollLabel) {
  let v = keys[0][1];
  for (let i = 1; i < keys.length; i++) {
    const [tk, pk] = keys[i], pv = keys[i - 1][1];
    if (t >= tk) v = pv + (pk - pv) * eOut(prog(t, tk, 0.45));
  }
  const bar = $('#ctx .bar i');
  bar.style.width = v + '%';
  bar.style.background = v < 40 ? '#22c55e' : v < 65 ? '#f59e0b' : '#ef4444';
  $('#ctx .pct').textContent = Math.round(v) + '%';
  $('#ctx .pct').style.color = v < 65 ? '#29261b' : '#b42318';
  const n = polls.filter(p => t >= p).length;
  const pe = $('#ctx .polls');
  pe.textContent = pollLabel(n);
  pe.style.background = n ? '#fde8e8' : '#e4f4ea';
  pe.style.color = n ? '#b42318' : '#2f7d4f';
}

// ---- comets: {t0, d, label, color, from(), to(), via?, node?, small?} ----
function bez(p0, p1, p2, p3, u) {
  const a = (1 - u) ** 3, b = 3 * (1 - u) ** 2 * u, c = 3 * (1 - u) * u * u, d = u ** 3;
  return { x: a * p0.x + b * p1.x + c * p2.x + d * p3.x, y: a * p0.y + b * p1.y + c * p2.y + d * p3.y };
}
function cometPath(c) {
  const A = c.from(), B = c.to();
  if (c.via) {
    const M = c.via, dir = Math.sign(B.x - A.x) || 1;
    return [[A, { x: A.x + dir * 30, y: A.y }, { x: M.x - dir * 40, y: M.y }, M], [M, { x: M.x + dir * 40, y: M.y }, { x: B.x - dir * 40, y: B.y }, B]];
  }
  const dir = Math.sign(B.x - A.x) || -1;
  return [[A, { x: A.x + dir * 60, y: A.y }, { x: B.x - dir * 60, y: B.y }, B]];
}
function samplePath(segs, u) {
  const n = segs.length, k = Math.min(n - 1, Math.floor(u * n)), lu = u * n - k;
  const s = segs[k]; return bez(s[0], s[1], s[2], s[3], clamp(lu));
}
/** Draws comets into #comets; returns {nodeKey: heat 0..1} for bridge-node flashes. */
function renderComets(t, comets) {
  let svg = '';
  const heat = {};
  comets.forEach(c => {
    const u = (t - c.t0) / c.d;
    if (c.node) {
      const tPass = c.t0 + c.d * (c.via ? 0.5 : 1.0);
      heat[c.node] = Math.max(heat[c.node] || 0, Math.max(0, 1 - Math.abs(t - tPass) / 0.35));
    }
    if (u < -0.05 || u > 1.6) return;
    const segs = cometPath(c);
    const fade = u > 1 ? 1 - clamp((u - 1) / 0.6) : clamp((u + 0.05) / 0.15);
    let d = '';
    segs.forEach(s => { d += `M${s[0].x},${s[0].y} C${s[1].x},${s[1].y} ${s[2].x},${s[2].y} ${s[3].x},${s[3].y} `; });
    svg += `<path d="${d}" stroke="${c.color}" stroke-opacity="${(c.small ? .18 : .28) * fade}" stroke-width="1.5" fill="none" stroke-dasharray="3 5"/>`;
    const uu = eIO(clamp(u));
    let tail = '';
    for (let k = 0; k <= 12; k++) { const p = samplePath(segs, clamp(uu - k * 0.018)); tail += (k ? 'L' : 'M') + p.x.toFixed(1) + ',' + p.y.toFixed(1); }
    const head = samplePath(segs, uu);
    if (u <= 1.02) {
      svg += `<path d="${tail}" stroke="${c.color}" stroke-width="${c.small ? 2 : 3}" stroke-linecap="round" fill="none" opacity="${0.8 * fade}" filter="url(#glow)"/>`;
      svg += `<circle cx="${head.x}" cy="${head.y}" r="${c.small ? 3.5 : 5.5}" fill="#fff" opacity="${fade}" filter="url(#glow)"/>`;
      const lw = [...c.label].reduce((w, ch) => w + (ch.charCodeAt(0) > 0x2e80 ? 11 : 6.9), 0) + 16, ly = head.y - (c.small ? 18 : 22);
      svg += `<g opacity="${fade}"><rect x="${head.x - lw / 2}" y="${ly - 10}" width="${lw}" height="18" rx="9" fill="#0b0d12" stroke="${c.color}" stroke-opacity=".7"/><text x="${head.x}" y="${ly + 3.2}" text-anchor="middle" font-family="JetBrains Mono, Noto Sans CJK SC, monospace" font-size="${c.small ? 10 : 11}" font-weight="700" fill="${c.color}">${c.label}</text></g>`;
    }
  });
  $('#comets').innerHTML = svg;
  return heat;
}
function nodeStyle(el, hot, col) {
  el.style.borderColor = hot > 0.02 ? col : '#3a4257';
  el.style.background = hot > 0.02 ? col : '#1a1f2c';
  el.style.boxShadow = `0 0 ${18 * hot}px ${col}`;
  el.style.transform = `scale(${1 + 0.35 * hot})`;
}
/** Window emphasis glow; col like 'rgba(239,68,68,A)'. */
function glow(el, col, a, base = 'rgba(255,255,255,.06)') {
  el.style.boxShadow = `0 24px 60px rgba(0,0,0,.5), 0 0 0 1px ${a > 0.01 ? col.replace('A', (0.55 * a).toFixed(3)) : base}, 0 0 ${28 * a}px ${col.replace('A', (0.28 * a).toFixed(3))}`;
}

// ---- end card + loop fade ----
function renderEnd(t, t0, duration) {
  const E = eOut(prog(t, t0, 0.7));
  const ec = $('#endcard');
  ec.style.opacity = E; ec.style.visibility = E > 0 ? 'visible' : 'hidden';
  $$('.pillar').forEach((p, i) => { const q = eOut(prog(t, t0 + 0.4 + i * 0.25, .5)); p.style.opacity = q; p.style.transform = `translateY(${(1 - q) * 14}px)`; });
  $$('.endx').forEach((p, i) => { p.style.opacity = eOut(prog(t, t0 + 1.3 + i * 0.3, .5)); });
  const F = prog(t, duration - 0.45, 0.45);  // fade to dark so the GIF loops smoothly
  stage.style.filter = F > 0 ? `brightness(${1 - 0.85 * F})` : '';
}

function boot(DURATION, render) {
  // story time runs SPEED x faster than wall-clock time
  window.__DURATION = DURATION / SPEED;
  window.__setT = t => { render(t * SPEED); return true; };
  window.__ready = document.fonts.ready.then(() => { measureItems(); render(0); return true; });
  if (!/[?&]render=1/.test(location.search)) {
    const m = location.search.match(/[?&]t=([\d.]+)/);
    window.__ready.then(() => {
      if (m) { render(+m[1]); return; }  // ?t= is story time
      const t0 = performance.now();
      const loop = now => { render(((now - t0) / 1000 * SPEED) % DURATION); requestAnimationFrame(loop); };
      requestAnimationFrame(loop);
    });
  }
}

// ---- shared SVG symbols (stylised marks, not official artwork) ----
document.body.insertAdjacentHTML('afterbegin', `<svg width="0" height="0" style="position:absolute"><defs>
  <symbol id="claude" viewBox="-12 -12 24 24"><g stroke="#d97757" stroke-linecap="round" fill="none">
    <line x1="0" y1="0" x2="0" y2="-10.5" stroke-width="2.6"/><line x1="0" y1="0" x2="5.6" y2="-8.6" stroke-width="2.4"/>
    <line x1="0" y1="0" x2="9.6" y2="-4.2" stroke-width="2.6"/><line x1="0" y1="0" x2="10.2" y2="2.2" stroke-width="2.3"/>
    <line x1="0" y1="0" x2="7.4" y2="7.4" stroke-width="2.6"/><line x1="0" y1="0" x2="2.4" y2="10.2" stroke-width="2.3"/>
    <line x1="0" y1="0" x2="-3.6" y2="9.6" stroke-width="2.6"/><line x1="0" y1="0" x2="-8.4" y2="6.0" stroke-width="2.4"/>
    <line x1="0" y1="0" x2="-10.4" y2="0.6" stroke-width="2.6"/><line x1="0" y1="0" x2="-8.8" y2="-5.6" stroke-width="2.3"/>
    <line x1="0" y1="0" x2="-4.6" y2="-9.4" stroke-width="2.5"/></g></symbol>
  <linearGradient id="gem" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#4f8df7"/><stop offset=".55" stop-color="#9b72cb"/><stop offset="1" stop-color="#d96570"/></linearGradient>
  <symbol id="gemini" viewBox="0 0 24 24"><path fill="url(#gem)" d="M12 0C12.6 6.4 17.6 11.4 24 12C17.6 12.6 12.6 17.6 12 24C11.4 17.6 6.4 12.6 0 12C6.4 11.4 11.4 6.4 12 0Z"/></symbol>
  <symbol id="codexicon" viewBox="0 0 24 24"><rect x="0.5" y="0.5" width="23" height="23" rx="6.5" fill="#f4f5f7"/>
    <path d="M6.5 8.2l4 3.8-4 3.8" stroke="#0b0d12" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
    <line x1="12.6" y1="16" x2="17.6" y2="16" stroke="#0b0d12" stroke-width="2.2" stroke-linecap="round"/></symbol>
  <symbol id="bolt" viewBox="0 0 16 16"><path d="M9.2 1L3 9.2h4.2L6.6 15 13 6.6H8.8z" fill="currentColor"/></symbol>
  <symbol id="check" viewBox="0 0 16 16"><circle cx="8" cy="8" r="7" fill="#16341f"/><path d="M4.8 8.2l2.1 2.1 4.3-4.5" stroke="#4ade80" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="okmark" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5" stroke="currentColor" stroke-width="2.4" fill="none" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="xmark" viewBox="0 0 24 24"><path d="M6.5 6.5l11 11M17.5 6.5l-11 11" stroke="currentColor" stroke-width="2.4" fill="none" stroke-linecap="round"/></symbol>
  <symbol id="term" viewBox="0 0 16 16"><rect x="1" y="2" width="14" height="12" rx="2.5" stroke="currentColor" stroke-width="1.3" fill="none"/><path d="M4.2 6.2l2.2 1.8-2.2 1.8M8 10.2h3.6" stroke="currentColor" stroke-width="1.3" fill="none" stroke-linecap="round"/></symbol>
  <symbol id="pen" viewBox="0 0 16 16"><path d="M10.8 2.4l2.8 2.8-7.9 7.9H2.9v-2.8z" stroke="currentColor" stroke-width="1.3" fill="none" stroke-linejoin="round"/></symbol>
  <symbol id="plug" viewBox="0 0 16 16"><path d="M6 1.5v3.5M10 1.5v3.5M4 5h8v2.5a4 4 0 0 1-8 0zM8 11.5V15" stroke="currentColor" stroke-width="1.4" fill="none" stroke-linecap="round"/></symbol>
  <symbol id="ext" viewBox="0 0 16 16"><path d="M9 2.5h4.5V7M13.5 2.5L7.5 8.5M11.5 9.5v3a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h3" stroke="currentColor" stroke-width="1.4" fill="none" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="book" viewBox="0 0 16 16"><path d="M3 2.5h7.5a2 2 0 0 1 2 2V14H5a2 2 0 0 1-2-2z M3 12a2 2 0 0 1 2-2h7.5" stroke="currentColor" stroke-width="1.3" fill="none" stroke-linejoin="round"/></symbol>
  <symbol id="eye" viewBox="0 0 24 24"><path d="M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12z" stroke="currentColor" stroke-width="1.8" fill="none"/><circle cx="12" cy="12" r="3" stroke="currentColor" stroke-width="1.8" fill="none"/></symbol>
  <symbol id="eyeoff" viewBox="0 0 24 24"><path d="M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12z" stroke="currentColor" stroke-width="1.8" fill="none"/><circle cx="12" cy="12" r="3" stroke="currentColor" stroke-width="1.8" fill="none"/><path d="M4 4l16 16" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></symbol>
  <symbol id="swap" viewBox="0 0 24 24"><path d="M4 8h14l-4-4M20 16H6l4 4" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="layers" viewBox="0 0 24 24"><path d="M12 3l9 5-9 5-9-5z M3 12.5l9 5 9-5 M3 16.5l9 5 9-5" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linejoin="round"/></symbol>
  <symbol id="loop" viewBox="0 0 24 24"><path d="M20 12a8 8 0 1 1-2.4-5.7M20 4v5h-5" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="spin" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke="#2c3240" stroke-width="2" fill="none"/><path d="M8 2a6 6 0 0 1 6 6" stroke="#9aa3b5" stroke-width="2" fill="none" stroke-linecap="round"/></symbol>
  <symbol id="spinl" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" stroke="#e4e0d4" stroke-width="2" fill="none"/><path d="M8 2a6 6 0 0 1 6 6" stroke="#9a9483" stroke-width="2" fill="none" stroke-linecap="round"/></symbol>
</defs></svg>`);
