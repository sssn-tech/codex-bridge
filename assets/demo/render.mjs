#!/usr/bin/env node
// Capture storyboard.html frame-by-frame with headless Chromium (zero npm deps; Node >= 22 for WebSocket).
// Usage: node render.mjs <out_frames_dir> [fps=12.5] [lang=en|zh] [speed=1.5]
// Then:  python3 encode.py <out_frames_dir> ../demo-<lang>.gif
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const outDir = resolve(process.argv[2] || join(here, 'frames'));
const fps = Number(process.argv[3] || 12.5);
const lang = process.argv[4] || 'en';
const speed = process.argv[5] || '1.5';
const W = 1200, H = 675, PORT = 9300 + Math.floor(Math.random() * 500);
const bin = process.env.CHROME_BIN || 'chromium';
mkdirSync(outDir, { recursive: true });

const chrome = spawn(bin, [
  '--headless=new', `--remote-debugging-port=${PORT}`, '--hide-scrollbars', '--no-first-run',
  '--force-color-profile=srgb', '--font-render-hinting=none',
  `--user-data-dir=${mkdtempSync(join(tmpdir(), 'cb-demo-'))}`, `--window-size=${W},${H}`, 'about:blank',
], { stdio: 'ignore' });
const sleep = ms => new Promise(r => setTimeout(r, ms));

let wsUrl;
for (let i = 0; i < 100 && !wsUrl; i++) {
  try { wsUrl = (await (await fetch(`http://127.0.0.1:${PORT}/json/version`)).json()).webSocketDebuggerUrl; } catch { await sleep(100); }
}
if (!wsUrl) { chrome.kill(); throw new Error('Chromium did not start'); }

const ws = new WebSocket(wsUrl);
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
let seq = 0; const pending = new Map();
ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const { res, rej } = pending.get(m.id); pending.delete(m.id); m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result); } };
const send = (method, params = {}, sessionId) => new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params, sessionId })); });

const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
const S = (m, p) => send(m, p, sessionId);
await S('Page.enable');
await S('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: false });
await S('Page.navigate', { url: pathToFileURL(join(here, 'storyboard.html')).href + `?render=1&lang=${lang}&speed=${speed}` });
const ev = async expr => (await S('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true })).result.value;
for (let i = 0; i < 200; i++) { if (await ev('location.protocol === "file:" && document.readyState === "complete" && !!window.__ready').catch(() => false)) break; await sleep(100); }
await ev('window.__ready');
await sleep(300);
const duration = await ev('window.__DURATION');
if (!(duration > 0)) { chrome.kill(); throw new Error(`storyboard not ready (duration=${duration})`); }

const n = Math.round(duration * fps);
for (let i = 0; i < n; i++) {
  await ev(`window.__setT(${(i / fps).toFixed(4)})`);
  const { data } = await S('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: W, height: H, scale: 1 } });
  writeFileSync(join(outDir, `f${String(i).padStart(4, '0')}.png`), Buffer.from(data, 'base64'));
  if (i % 50 === 0) console.log(`frame ${i}/${n}`);
}
console.log(`done: ${n} frames @ ${fps}fps -> ${outDir}`);
ws.close(); chrome.kill();
process.exit(0);
