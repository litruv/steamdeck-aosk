#!/usr/bin/env node
/**
 * Drive Steam's OSK via SteamClient.Input (Steam Input action set + keyboard).
 * Uses Steam CEF remote debugging (localhost:8080).
 */
import http from 'node:http';

const DEBUG = process.env.STEAM_CDP || 'http://127.0.0.1:8080';
const action = (process.argv[2] || 'show').toLowerCase();

function getJson(url) {
  return new Promise((resolve, reject) => {
    http.get(url, (res) => {
      let d = '';
      res.on('data', (c) => (d += c));
      res.on('end', () => {
        try { resolve(JSON.parse(d)); }
        catch (e) { reject(e); }
      });
    }).on('error', reject);
  });
}

function cdpEval(wsUrl, expression) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    let id = 0;
    const pending = new Map();
    const send = (method, params = {}) => {
      const i = ++id;
      ws.send(JSON.stringify({ id: i, method, params }));
      return new Promise((res, rej) => pending.set(i, { res, rej }));
    };
    ws.addEventListener('open', async () => {
      try {
        await send('Runtime.enable');
        const result = await send('Runtime.evaluate', {
          expression,
          awaitPromise: true,
          returnByValue: true,
        });
        resolve(result);
        ws.close();
      } catch (e) {
        reject(e);
        try { ws.close(); } catch {}
      }
    });
    ws.addEventListener('message', (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && pending.has(msg.id)) {
        const { res, rej } = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.error) rej(new Error(JSON.stringify(msg.error)));
        else res(msg.result);
      }
    });
    ws.addEventListener('error', reject);
  });
}

const probeExpr = `(() => {
  const has = typeof SteamClient !== 'undefined' && SteamClient && SteamClient.Input;
  if (!has) return { ok: false, reason: 'no SteamClient.Input' };
  const methods = Object.keys(SteamClient.Input || {}).slice(0, 30);
  return { ok: true, methods };
})()`;

const showExpr = `(() => {
  if (!SteamClient?.Input) return { ok: false, reason: 'no Input' };
  // Enable Steam Input keyboard action set (trackpad typing mode)
  try { SteamClient.Input.SetKeyboardActionset(true, true); } catch (e) {
    return { ok: false, reason: 'SetKeyboardActionset: ' + e };
  }
  // Keep it alive briefly like Steam's own watchdog
  if (!window.__deckOskWatchdog) {
    window.__deckOskWatchdog = setInterval(() => {
      try { SteamClient.Input.SetKeyboardActionset(true, true); } catch {}
    }, 1000);
  }
  return { ok: true, actionset: true };
})()`;

const hideExpr = `(() => {
  if (!SteamClient?.Input) return { ok: false, reason: 'no Input' };
  try {
    if (window.__deckOskWatchdog) {
      clearInterval(window.__deckOskWatchdog);
      window.__deckOskWatchdog = null;
    }
    SteamClient.Input.SetKeyboardActionset(false, false);
    try { SteamClient.Input.StandaloneKeyboardDismissed(); } catch {}
    try { SteamClient.Input.ModalKeyboardDismissed(); } catch {}
  } catch (e) {
    return { ok: false, reason: String(e) };
  }
  return { ok: true };
})()`;

const sendTextExpr = (text) => `(() => {
  if (!SteamClient?.Input?.ControllerKeyboardSendText)
    return { ok: false, reason: 'no ControllerKeyboardSendText' };
  SteamClient.Input.SetKeyboardActionset(true, true);
  SteamClient.Input.ControllerKeyboardSendText(${JSON.stringify(text)});
  return { ok: true };
})()`;

async function findInputPage(pages) {
  for (const p of pages) {
    if (!p.webSocketDebuggerUrl) continue;
    try {
      const r = await cdpEval(p.webSocketDebuggerUrl, probeExpr);
      const v = r?.result?.value;
      if (v?.ok) return { page: p, info: v };
    } catch {}
  }
  return null;
}

const pages = await getJson(`${DEBUG}/json/list`);
const found = await findInputPage(pages);
if (!found) {
  console.error('No Steam CEF page with SteamClient.Input (is Steam running?)');
  process.exit(2);
}
console.log('page:', found.page.title);

let expr = showExpr;
if (action === 'hide' || action === 'dismiss' || action === 'close') expr = hideExpr;
else if (action === 'type') {
  const text = process.argv.slice(3).join(' ') || '';
  expr = sendTextExpr(text);
} else if (action === 'probe') {
  console.log(JSON.stringify(found.info, null, 2));
  process.exit(0);
}

const result = await cdpEval(found.page.webSocketDebuggerUrl, expr);
console.log(JSON.stringify(result?.result?.value ?? result, null, 2));

// After enabling action set, open the standalone Steam OSK window
if (action === 'show' || action === 'toggle' || action === 'open') {
  const { spawn } = await import('node:child_process');
  spawn('steam', ['steam://open/keyboard'], { detached: true, stdio: 'ignore' }).unref();
}
