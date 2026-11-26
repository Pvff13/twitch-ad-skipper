// Talks to the VLC helper (native/vlc_host.py), which Chrome starts on this computer.
// ▶ VLC buttons on twitch.tv and the popup's controls send their commands through here.
'use strict';

const HOST = 'com.twitch_ad_skipper.vlc';
const IDLE_MS = 60 * 1000;          // let the helper go a minute after VLC is closed and nothing plays

let port = null;
let nextId = 1;
const pending = new Map();         // command id -> callback
let idleTimer = null;

// Chrome: chrome-extension://<id>/   Firefox: moz-extension://<uuid>/
const EXT_ORIGIN = chrome.runtime.getURL ? chrome.runtime.getURL('') : `chrome-extension://${chrome.runtime.id}/`;

function explain(err) {
  const e = String(err || '');
  if (/not found|specified native messaging host|not registered|no such native application/i.test(e)) {
    return 'The VLC helper is not set up yet: double-click "install-vlc-helper.bat" in the Twitch Ad Skipper folder, then reload Twitch Ad Skipper (Chrome) or just click ▶ again (Firefox).';
  }
  if (/forbidden/i.test(e)) {
    return 'Chrome refused the VLC helper for this extension: run "install-vlc-helper.bat" again, then reload Twitch Ad Skipper.';
  }
  return 'The VLC helper stopped' + (e ? ` (${e})` : '') + '. Click ▶ again to restart it.';
}

function setStatus(st) {
  chrome.storage.session.set({ vlcStatus: st }).catch(() => {});
  if (st && st.settings) syncSettings(st.settings);
  chatQueue = chatQueue.then(() => manageChat(st)).catch(() => {});
  clearTimeout(idleTimer);
  if (st && st.state === 'idle' && !st.vlc_open && !st.surfing) {
    idleTimer = setTimeout(() => { if (port) { port.disconnect(); port = null; setStatus(null); } }, IDLE_MS);
  }
}

function connect() {
  if (port) return port;
  port = chrome.runtime.connectNative(HOST);
  port.onMessage.addListener((msg) => {
    if (msg.type === 'reply') {
      const cb = pending.get(msg.id);
      pending.delete(msg.id);
      if (cb) cb(msg);
    } else if (msg.type === 'status') {
      setStatus(msg);
    }
  });
  port.onDisconnect.addListener((p) => {
    // Chrome reports why in runtime.lastError, Firefox in port.error
    const why = (p && p.error && p.error.message) || (chrome.runtime.lastError && chrome.runtime.lastError.message);
    const err = explain(why);
    port = null;
    for (const cb of pending.values()) cb({ ok: false, error: err });
    pending.clear();
    setStatus(null);
    chrome.storage.session.set({ vlcError: err }).catch(() => {});
  });
  chrome.storage.session.remove('vlcError').catch(() => {});
  // settings changed in the popup while the helper wasn't running go first, before any command
  const p = port;
  portReady = chrome.storage.local.get({ vlcSettings: null, vlcButtonSet: null }).then(({ vlcSettings, vlcButtonSet }) => {
    if ((vlcSettings || vlcButtonSet) && p === port) {
      const msg = { id: nextId++, cmd: 'settings', ...(vlcSettings || {}) };
      if (vlcButtonSet) msg.buttons = vlcButtonSet;     // the control bar on VLC uses the same buttons
      try { p.postMessage(msg); } catch {}
    }
  }).catch(() => {});
  return port;
}
let portReady = Promise.resolve();

function command(cmd, extra = {}) {
  return new Promise(async (resolve) => {
    const id = nextId++;
    const timer = setTimeout(() => { pending.delete(id); resolve({ ok: false, error: 'The VLC helper did not answer.' }); }, 15000);
    pending.set(id, (r) => { clearTimeout(timer); resolve(r); });
    try {
      const p = connect();
      await portReady;
      (port || p).postMessage({ id, cmd, ...extra });
    } catch (e) {
      pending.delete(id);
      clearTimeout(timer);
      resolve({ ok: false, error: explain(e && e.message) });
    }
  });
}

const CMDS = new Set(['next', 'back', 'random', 'surf', 'stop', 'settings', 'status',
  'rewind', 'forward', 'live', 'clip', 'open_clips', 'activate']);

// ---- settings changed on VLC's control bar (e.g. the chat dropdown) are remembered here too,
// so they're sent back, not overwritten, when the helper starts next time
async function syncSettings(s) {
  const { vlcSettings } = await chrome.storage.local.get({ vlcSettings: null });
  const merged = { ...(vlcSettings || {}) };
  let changed = false;
  for (const k of ['audio_focus', 'dock_chat', 'dock_bar', 'quality', 'low_latency', 'surf_seconds', 'clip_seconds', 'seek_seconds', 'rewind_minutes']) {
    if (k in s && String(merged[k]) !== String(s[k])) { merged[k] = s[k]; changed = true; }
  }
  if (changed) await chrome.storage.local.set({ vlcSettings: merged });
}

// ---- Twitch chat next to VLC: the extension opens Twitch's pop-out chat in its own window
// (you're logged in there as usual); the helper docks it to VLC's left or right side
let chatQueue = Promise.resolve();

async function manageChat(st) {
  const side = st && st.settings && st.settings.dock_chat;
  // the stream being opened counts as soon as you click it, so the old chat goes straight away
  const stream = st && st.vlc_open && (st.pending || st.current);
  const login = stream && stream.login;
  const { chat } = await chrome.storage.session.get({ chat: {} });
  if (!((side === 'left' || side === 'right') && login)) {
    if (chat.winId) {
      await chrome.storage.session.set({ chat: {} });        // cleared first: this close isn't "you closed it"
      await chrome.windows.remove(chat.winId).catch(() => {});
    } else if (chat.closedFor) {
      await chrome.storage.session.set({ chat: {} });
    }
    return;
  }
  if (chat.closedFor === login) return;                      // you closed it for this stream
  const url = `https://www.twitch.tv/popout/${login}/chat?vlcdock`;
  if (chat.winId) {
    if (chat.login === login) {
      try { await chrome.windows.get(chat.winId); return; } catch { /* closed */ }
    } else {
      // another stream: close the old chat window, then open a fresh one for this stream
      await chrome.storage.session.set({ chat: {} });        // cleared first: this close isn't "you closed it"
      await chrome.windows.remove(chat.winId).catch(() => {});
    }
  }
  const win = await createWindow({ url, type: 'popup', focused: false, width: 340, height: 600 });
  await chrome.storage.session.set({ chat: { winId: win.id, tabId: win.tabs && win.tabs[0] && win.tabs[0].id, login } });
}

chrome.windows.onRemoved.addListener(async (id) => {
  const { chat } = await chrome.storage.session.get({ chat: {} });
  if (id === chat.winId) chrome.storage.session.set({ chat: { closedFor: chat.login } });
});

// opening a window without taking focus: if this browser refuses "focused", open it normally
async function createWindow(opts) {
  try {
    return await chrome.windows.create(opts);
  } catch (e) {
    if (!('focused' in opts)) throw e;
    const { focused, ...rest } = opts;
    return chrome.windows.create(rest);
  }
}

// ---- the popup in its own window: one at a time, back where you left it
const PANEL_SIZES = { vertical: { width: 330, height: 780 }, horizontal: { width: 1140, height: 400 } };

// each layout remembers its own size and spot
async function panelState() {
  const s = await chrome.storage.local.get({ panelId: null, panelLayout: 'vertical', panelBounds: null, panelBoundsH: null });
  const layout = s.panelLayout === 'horizontal' ? 'horizontal' : 'vertical';
  return { panelId: s.panelId, layout, key: layout === 'horizontal' ? 'panelBoundsH' : 'panelBounds',
           bounds: (layout === 'horizontal' ? s.panelBoundsH : s.panelBounds) || null };
}

// auto: opened because a stream started - don't take focus from VLC/twitch.tv, and leave an open one alone
async function openPanel(auto = false) {
  const { panelId, layout, bounds } = await panelState();
  const PANEL_SIZE = PANEL_SIZES[layout];
  if (panelId !== null) {
    try {
      if (auto) await chrome.windows.get(panelId);
      else await chrome.windows.update(panelId, { focused: true, state: 'normal' });
      return;
    } catch { /* it was closed */ }
  }
  const b = bounds || PANEL_SIZE;
  let win;
  try {
    win = await createWindow({ url: 'popup.html?window', type: 'popup', focused: !auto,
      width: b.width, height: b.height, ...(b.left !== undefined ? { left: b.left, top: b.top } : {}) });
  } catch {   // saved spot is off-screen now (monitor unplugged): open at the default size instead
    win = await createWindow({ url: 'popup.html?window', type: 'popup', focused: !auto, ...PANEL_SIZE });
  }
  await chrome.storage.local.set({ panelId: win.id });
}

// Firefox has no onBoundsChanged: there the window itself saves its spot (popup.js)
if (chrome.windows.onBoundsChanged) chrome.windows.onBoundsChanged.addListener(async (win) => {
  const { panelId, key } = await panelState();
  if (win.id === panelId && win.state === 'normal') {
    chrome.storage.local.set({ [key]: { left: win.left, top: win.top, width: win.width, height: win.height } });
  }
});

// layout switched (in the window or the popup): reshape an open window to that layout's size
chrome.storage.onChanged.addListener(async (c, area) => {
  if (area !== 'local' || !c.panelLayout) return;
  const { panelId, layout, bounds } = await panelState();
  if (panelId === null) return;
  try {
    const cur = await chrome.windows.get(panelId);
    const b = bounds || { ...PANEL_SIZES[layout], left: cur.left, top: cur.top };
    await chrome.windows.update(panelId, { state: 'normal', left: b.left, top: b.top, width: b.width, height: b.height });
  } catch { /* closed, or that spot is off-screen now */ }
});
chrome.windows.onRemoved.addListener(async (id) => {
  const { panelId } = await chrome.storage.local.get({ panelId: null });
  if (id === panelId) chrome.storage.local.set({ panelId: null });
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (!msg || sender.id !== chrome.runtime.id) return false;
  const fromTwitch = sender.url && /^https:\/\/([\w-]+\.)?twitch\.tv\//.test(sender.url);
  const fromPopup = sender.url && sender.url.startsWith(EXT_ORIGIN);
  if (msg.type === 'vlc-play' && fromTwitch) {
    command('play', { stream: msg.stream, queue: msg.queue, from: msg.from, new_window: !!msg.newWindow }).then(async (r) => {
      reply(r);
      if (r && r.ok) {
        const { autoPanel } = await chrome.storage.local.get({ autoPanel: false });
        if (autoPanel) openPanel(true).catch(() => {});
      }
    });
    return true;
  }
  if (msg.type === 'open-panel' && fromPopup) {
    openPanel().then(() => reply({ ok: true }), (e) => reply({ ok: false, error: String(e) }));
    return true;
  }
  if (msg.type === 'vlc-cmd' && fromPopup && CMDS.has(msg.cmd)) {
    command(msg.cmd, msg.args || {}).then(reply);
    return true;
  }
  return false;
});
