const $ = (id) => document.getElementById(id);

// ---- the same panel in its own window (popup.html?window)
const isWindow = new URLSearchParams(location.search).has('window');
if (isWindow) document.body.classList.add('window');

// tall or wide window (the toolbar popup itself is always tall)
function applyLayout(layout) {
  $('layout').value = layout;
  document.body.classList.toggle('horizontal', isWindow && layout === 'horizontal');
  $('layoutBtn').textContent = layout === 'horizontal' ? '⇅' : '⇆';
  $('layoutBtn').title = layout === 'horizontal' ? 'Switch to a tall window' : 'Switch to a wide window';
}
const setLayout = (layout) => chrome.storage.local.set({ panelLayout: layout });   // background resizes the window
chrome.storage.local.get({ panelLayout: 'vertical' }, (s) => applyLayout(s.panelLayout));
$('layout').addEventListener('change', () => setLayout($('layout').value));
$('layoutBtn').addEventListener('click', () => setLayout($('layout').value === 'horizontal' ? 'vertical' : 'horizontal'));
// Firefox tells the background nothing when a window moves, so the window notes its own spot
if (isWindow && chrome.windows && !chrome.windows.onBoundsChanged) {
  let last = '', quietUntil = 0;
  chrome.storage.onChanged.addListener((c, area) => { if (area === 'local' && c.panelLayout) quietUntil = Date.now() + 2000; });
  setInterval(async () => {
    if (Date.now() < quietUntil) return;            // being reshaped for the other layout
    try {
      const [w, s] = await Promise.all([chrome.windows.getCurrent(), chrome.storage.local.get({ panelLayout: 'vertical', panelId: null })]);
      if (w.id !== s.panelId || w.state !== 'normal') return;
      const key = s.panelLayout === 'horizontal' ? 'panelBoundsH' : 'panelBounds';
      const b = { left: w.left, top: w.top, width: w.width, height: w.height };
      if (key + JSON.stringify(b) !== last) { last = key + JSON.stringify(b); chrome.storage.local.set({ [key]: b }); }
    } catch { /* closing */ }
  }, 1000);
}
$('popOut').addEventListener('click', () => {
  chrome.runtime.sendMessage({ type: 'open-panel' }, () => window.close());
});
const DEFAULT_BUTTONS = { seek: [60, 30, 10], fwd: 10, clip: [30, 60, 120] };
let buttons = { ...DEFAULT_BUTTONS };

// ---- ad blocking
chrome.storage.local.get({ enabled: true, replacePlayer: true, blocked: 0, vlcButtons: true, autoPanel: false }, (s) => {
  $('autoPanel').checked = s.autoPanel;
  $('enabled').checked = s.enabled;
  $('replacePlayer').checked = s.replacePlayer;
  $('blocked').textContent = s.blocked;
  $('vlcButtons').checked = s.vlcButtons;
});
$('enabled').addEventListener('change', () => chrome.storage.local.set({ enabled: $('enabled').checked }));
$('replacePlayer').addEventListener('change', () => chrome.storage.local.set({ replacePlayer: $('replacePlayer').checked }));
$('vlcButtons').addEventListener('change', () => chrome.storage.local.set({ vlcButtons: $('vlcButtons').checked }));
$('autoPanel').addEventListener('change', () => chrome.storage.local.set({ autoPanel: $('autoPanel').checked }));
$('reset').addEventListener('click', () => chrome.storage.local.set({ blocked: 0 }));

// ---- VLC (through the helper)
const cmd = (name, args) => new Promise((res) => chrome.runtime.sendMessage({ type: 'vlc-cmd', cmd: name, args }, (r) => {
  if (chrome.runtime.lastError || !r) return res({ ok: false, error: 'Twitch Ad Skipper is restarting - try again.' });
  if (!r.ok) showError(r.error);
  res(r);
}));

let status = null;
let settingsShown = false;

function showError(msg) {
  $('nowMsg').textContent = msg || '';
  $('nowMsg').classList.toggle('err', !!msg);
}

function render(st, err) {
  status = st;
  const cur = st && (st.pending || st.current);
  $('dot').className = 'dot ' + (st ? st.state : '');
  $('nowName').textContent = cur ? cur.name + (st.pending ? ' (opening…)' : '') : 'Nothing playing';
  $('nowTitle').textContent = cur ? (cur.title || cur.game || '') : 'Click ▶ VLC on any stream on twitch.tv.';
  if (err && !st) showError(err);
  else { showError(''); $('nowMsg').textContent = (st && st.message) || ''; }
  const live = !!st;
  $('back').disabled = !live || !st.can_back;
  $('next').disabled = $('random').disabled = !live || !st.queue_len;
  $('surf').disabled = !live || !st.queue_len;
  $('stop').disabled = !live || (!cur && !st.surfing);
  const playing = live && st.state === 'playing';
  document.querySelectorAll('[data-seek], [data-clip], #live').forEach((b) => { b.disabled = !playing; });
  const fmt = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  $('behind').textContent = !playing ? 'starts when a stream plays'
    : (st.behind > 3 ? `${fmt(st.behind)} behind live` : 'live') + (st.buffered ? ` · ${fmt(st.buffered)} recorded` : '');
  $('live').classList.toggle('on', playing && st.behind > 3);
  $('clipNote').textContent = (st && st.clip) || '';
  if (st && st.settings && st.settings.dock_chat && document.activeElement !== $('dockChat')) $('dockChat').value = st.settings.dock_chat;
  if (st && st.settings && 'audio_focus' in st.settings) $('audioFocus').checked = st.settings.audio_focus;
  // several VLC windows: one button each; the highlighted one gets these controls
  const wins = (st && st.windows) || [];
  $('winBtns').hidden = wins.length < 2;
  const key = JSON.stringify(wins);
  if ($('winBtns').dataset.key !== key) {
    $('winBtns').dataset.key = key;
    $('winBtns').replaceChildren(...wins.map((w) => {
      const b = document.createElement('button');
      b.textContent = `${w.n} · ${w.name || 'empty'}`;
      b.title = w.active ? 'Active: the buttons below control this VLC window' : `Control VLC window ${w.n}`;
      b.classList.toggle('on', w.active);
      b.addEventListener('click', () => cmd('activate', { window: w.n }));
      return b;
    }));
  }
  $('surf').classList.toggle('on', !!(st && st.surfing));
  $('surf').textContent = st && st.surfing ? `Surfing ${st.surf_left}s ■` : 'Surf';
  if (st && st.settings && !settingsShown) {     // the helper's saved settings
    settingsShown = true;
    $('quality').value = st.settings.quality;
    $('lowLat').checked = !!st.settings.low_latency;
    $('surfSecs').value = st.settings.surf_seconds;
    $('clipSecs').value = st.settings.clip_seconds;
    $('seekSecs').value = st.settings.seek_seconds || 10;
    $('dockBar').checked = st.settings.dock_bar !== false;
    $('rewindMins').value = st.settings.rewind_minutes;
    if (typeof buildButtons === 'function') buildButtons();
  }
}

chrome.storage.session.get({ vlcStatus: null, vlcError: '' }, (s) => render(s.vlcStatus, s.vlcError));
chrome.storage.onChanged.addListener((c, area) => {
  if (area === 'session' && (c.vlcStatus || c.vlcError)) {
    chrome.storage.session.get({ vlcStatus: null, vlcError: '' }, (s) => render(s.vlcStatus, s.vlcError));
  }
  if (area === 'local' && c.blocked) $('blocked').textContent = c.blocked.newValue;
  if (area === 'local' && c.panelLayout) applyLayout(c.panelLayout.newValue);
});

$('next').addEventListener('click', () => cmd('next'));
$('back').addEventListener('click', () => cmd('back'));
$('random').addEventListener('click', () => cmd('random'));
$('surf').addEventListener('click', () => cmd('surf', { on: !(status && status.surfing) }));
$('stop').addEventListener('click', () => cmd('stop'));
$('seekBtns').addEventListener('click', (e) => {
  const b = e.target.closest('[data-seek]');
  if (b) { const n = Number(b.dataset.seek); cmd(n < 0 ? 'rewind' : 'forward', { seconds: Math.abs(n) }); }
});
$('live').addEventListener('click', () => cmd('live'));
$('clipBtns').addEventListener('click', (e) => {
  const b = e.target.closest('[data-clip]');
  if (b) cmd('clip', { seconds: Number(b.dataset.clip) });
});
$('openClips').addEventListener('click', () => cmd('open_clips'));

// ---- your own rewind / clip buttons

function label(sec) {
  if (sec < 60) return `${sec}s`;
  if (sec % 3600 === 0) return `${sec / 3600}h`;
  if (sec % 60 === 0) return `${sec / 60}m`;
  return `${Math.floor(sec / 60)}m${sec % 60}s`;
}

// "60, 30, 10" -> [60, 30, 10]; anything that isn't a sensible number is reported, not silently used
function parseList(text, min, max) {
  const bad = [];
  const out = [];
  for (const part of String(text).split(/[\s,;]+/).filter(Boolean)) {
    const m = part.match(/^(\d+)\s*([smh]?)$/i);
    const n = m ? Number(m[1]) * ({ m: 60, h: 3600 }[m[2].toLowerCase()] || 1) : NaN;
    if (Number.isInteger(n) && n >= min && n <= max) { if (!out.includes(n)) out.push(n); } else bad.push(part);
  }
  return { list: out.slice(0, 6), bad, tooMany: out.length > 6 };
}

function buildButtons() {
  document.querySelectorAll('#seekBtns [data-seek], #clipBtns [data-clip]').forEach((b) => b.remove());
  const maxClip = (Number($('rewindMins').value) || 30) * 60;
  for (const sec of [...buttons.seek].sort((a, b) => b - a)) {
    const b = document.createElement('button');
    b.dataset.seek = -sec; b.textContent = `⏪ ${label(sec)}`; b.title = `Back ${label(sec)}`;
    $('seekBtns').insertBefore(b, $('live'));
  }
  const f = document.createElement('button');
  f.dataset.seek = buttons.fwd; f.textContent = `${label(buttons.fwd)} ⏩`; f.title = `Forward ${label(buttons.fwd)}`;
  $('seekBtns').insertBefore(f, $('live'));
  [...buttons.clip].sort((a, b) => a - b).forEach((sec, i) => {
    const b = document.createElement('button');
    b.dataset.clip = sec; b.textContent = `${i === 0 ? '✂ Clip ' : '✂ '}${label(sec)}`;
    b.title = sec > maxClip ? `Longer than you can rewind (${label(maxClip)}): saves ${label(maxClip)}` : `Save the last ${label(sec)} you watched as an .mp4`;
    $('clipBtns').insertBefore(b, $('openClips'));
  });
  $('seekList').value = [...buttons.seek].sort((a, b) => b - a).join(', ');
  $('clipList').value = [...buttons.clip].sort((a, b) => a - b).join(', ');
  $('fwdSecs').value = buttons.fwd;
  render(status);
}

function saveButtons() {
  const seek = parseList($('seekList').value, 1, 4 * 3600);
  const clip = parseList($('clipList').value, 5, 4 * 3600);
  const fwd = Math.round(Number($('fwdSecs').value));
  const problems = [];
  if (seek.bad.length) problems.push(`ignored ${seek.bad.join(', ')} in rewind buttons`);
  if (clip.bad.length) problems.push(`ignored ${clip.bad.join(', ')} in clip buttons (5 s or more)`);
  if (seek.tooMany || clip.tooMany) problems.push('only the first 6 of each are used');
  $('customHint').textContent = problems.length ? problems.join('; ') + '.'
    : 'Up to 6 buttons each, separated by commas (10, 90 or 2m). Clips can be as long as you can rewind.';
  $('customHint').classList.toggle('err', problems.length > 0);
  buttons = {
    seek: seek.list.length ? seek.list : DEFAULT_BUTTONS.seek,
    clip: clip.list.length ? clip.list : DEFAULT_BUTTONS.clip,
    fwd: fwd >= 1 && fwd <= 3600 ? fwd : DEFAULT_BUTTONS.fwd,
  };
  chrome.storage.local.set({ vlcButtonSet: buttons });
  if (status) cmd('settings', { buttons });
  buildButtons();
}

chrome.storage.local.get({ vlcButtonSet: DEFAULT_BUTTONS }, (s) => { buttons = { ...DEFAULT_BUTTONS, ...s.vlcButtonSet }; buildButtons(); });
for (const id of ['seekList', 'clipList', 'fwdSecs']) $(id).addEventListener('change', saveButtons);
$('rewindMins').addEventListener('change', buildButtons);

// settings are kept by the helper (in native/vlc_host.json); without a running helper, remember them here
function saveSettings(args) {
  chrome.storage.local.set({ vlcSettings: { quality: $('quality').value, low_latency: $('lowLat').checked, surf_seconds: $('surfSecs').value,
    clip_seconds: $('clipSecs').value, seek_seconds: $('seekSecs').value, rewind_minutes: $('rewindMins').value,
    dock_bar: $('dockBar').checked, dock_chat: $('dockChat').value, audio_focus: $('audioFocus').checked } });
  if (status) cmd('settings', args);
}
chrome.storage.local.get({ vlcSettings: null }, (s) => {
  if (s.vlcSettings && !settingsShown) {
    $('quality').value = s.vlcSettings.quality;
    $('lowLat').checked = !!s.vlcSettings.low_latency;
    $('surfSecs').value = s.vlcSettings.surf_seconds;
    $('clipSecs').value = s.vlcSettings.clip_seconds || 60;
    $('rewindMins').value = s.vlcSettings.rewind_minutes || 30;
    $('seekSecs').value = s.vlcSettings.seek_seconds || 10;
    $('dockBar').checked = s.vlcSettings.dock_bar !== false;
    $('dockChat').value = s.vlcSettings.dock_chat || 'off';
  }
});
$('quality').addEventListener('change', () => saveSettings({ quality: $('quality').value }));
$('lowLat').addEventListener('change', () => saveSettings({ low_latency: $('lowLat').checked }));
$('surfSecs').addEventListener('change', () => saveSettings({ surf_seconds: $('surfSecs').value }));
$('clipSecs').addEventListener('change', () => saveSettings({ clip_seconds: $('clipSecs').value }));
$('seekSecs').addEventListener('change', () => saveSettings({ seek_seconds: $('seekSecs').value }));
$('dockBar').addEventListener('change', () => saveSettings({ dock_bar: $('dockBar').checked }));
$('dockChat').addEventListener('change', () => saveSettings({ dock_chat: $('dockChat').value }));
$('audioFocus').addEventListener('change', () => saveSettings({ audio_focus: $('audioFocus').checked }));
$('rewindMins').addEventListener('change', () => saveSettings({ rewind_minutes: $('rewindMins').value }));
if (!$('clipSecs').value) $('clipSecs').value = 60;
if (!$('rewindMins').value) $('rewindMins').value = 30;
if (!$('seekSecs').value) $('seekSecs').value = 10;

// ---- new version notice: compares this copy's version with the latest release on GitHub.
// Only that public release info is fetched (at most every 6 hours); nothing about you is sent.
const REPO = 'https://github.com/Pvff13/twitch-ad-skipper';
const LATEST_URL = 'https://api.github.com/repos/Pvff13/twitch-ad-skipper/releases/latest';
const CHECK_EVERY = 6 * 60 * 60 * 1000;
const current = chrome.runtime.getManifest().version;
const IS_FIREFOX = location.protocol === 'moz-extension:';

function newer(a, b) {             // is version a newer than b? ("3.10.0" > "3.9.1")
  const x = String(a).split('.').map(Number), y = String(b).split('.').map(Number);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (x[i] || 0) - (y[i] || 0);
    if (d) return d > 0;
  }
  return false;
}

function showUpdate(latest, dismissed, url) {
  const show = !!latest && newer(latest, current) && latest !== dismissed;
  $('update').hidden = !show;
  if (!show) return;
  $('updVer').textContent = latest;
  $('curVer').textContent = current;
  // Firefox updates the add-on by itself (update_url); the notice is for the impatient
  $('updAuto').textContent = IS_FIREFOX ? ' Firefox installs it on its own within a day, or get it now:' : '';
  // the release's zip; its page if it has none
  $('updZip').href = url && url.startsWith(REPO + '/') ? url : `${REPO}/releases/latest`;
  $('updHow').href = `${REPO}#updating`;
}

async function checkUpdate() {
  const s = await chrome.storage.local.get({ checkUpdates: true, updateCheck: null, updateDismissed: null });
  $('checkUpdates').checked = s.checkUpdates;
  if (!s.checkUpdates) return showUpdate(null);
  const c = s.updateCheck || {};
  showUpdate(c.latest, s.updateDismissed, c.url);
  if (s.updateCheck && Date.now() - s.updateCheck.at < CHECK_EVERY) return;
  try {
    const r = await fetch(LATEST_URL, { cache: 'no-store', credentials: 'omit',
      headers: { Accept: 'application/vnd.github+json' } });
    if (!r.ok) return;
    const rel = await r.json();
    const latest = String(rel.tag_name || '').replace(/^v/i, '');
    if (!/^\d+(\.\d+)*$/.test(latest)) return;
    const pkg = IS_FIREFOX ? /\.xpi$/i : /\.zip$/i;     // Firefox installs the .xpi straight from the link
    const zip = (rel.assets || []).find((a) => pkg.test(a.name || ''));
    const url = (zip && zip.browser_download_url) || rel.html_url || '';
    await chrome.storage.local.set({ updateCheck: { at: Date.now(), latest, url } });
    showUpdate(latest, s.updateDismissed, url);
  } catch { /* offline: try again next time */ }
}

$('updLater').addEventListener('click', async () => {
  await chrome.storage.local.set({ updateDismissed: $('updVer').textContent });
  $('update').hidden = true;
});
$('checkUpdates').addEventListener('change', async () => {
  await chrome.storage.local.set({ checkUpdates: $('checkUpdates').checked, updateCheck: null });
  checkUpdate();
});
checkUpdate();
