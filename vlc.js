// ▶ VLC buttons on twitch.tv: play a stream in VLC through Streamlink (ad-free), via the VLC helper.
// Next / Back / Random / Surf (popup or Ctrl+Alt+arrows) then hop through the row or list you clicked in,
// so browsing stays on twitch.tv - with your own recommendations and follows.
// Isolated-world content script; background.js passes the request to the helper.
(() => {
  'use strict';
  if (window.top !== window) return;   // only the main page, not Twitch's embedded frames

  const CARD_LINK = 'a[data-a-target="preview-card-image-link"]';
  const SIDE_LINK = [
    'a.side-nav-card__link',
    'a[data-test-selector="followed-channel"]',
    'a[data-test-selector="recommended-channel"]',
    'a[data-test-selector="similarity-channel"]',
    'a[data-test-selector="popular-channel"]',
  ].join(', ');
  // twitch.tv/<this> is a Twitch page, not a channel
  const NOT_CHANNELS = new Set(['directory', 'videos', 'settings', 'search', 'downloads', 'p', 'subscriptions',
    'inventory', 'drops', 'wallet', 'friends', 'messages', 'moderator', 'turbo', 'prime', 'jobs', 'store',
    'following', 'login', 'signup', 'logout', 'u', 'popout', 'embed', 'clip', 'clips', 'collections',
    'broadcast', 'dashboard', 'creatorcamp', 'bits', 'team', 'event', 'products', 'payments', 'redeem']);

  let enabled = true;

  // Twitch's pop-out chat opened for VLC (…/popout/<channel>/chat?vlcdock): give its window a title
  // the VLC helper can find, so it can dock the window next to VLC
  const chatPage = location.pathname.match(/^\/popout\/(\w+)\/chat/);
  if (chatPage && new URLSearchParams(location.search).has('vlcdock')) {
    const title = `Twitch chat (VLC) - ${chatPage[1]}`;
    const keep = () => { if (document.title !== title) document.title = title; };
    keep();
    new MutationObserver(keep).observe(document.head || document.documentElement, { childList: true, subtree: true, characterData: true });
    setInterval(keep, 2000);
  }

  function alive() {
    try { return !!(chrome.runtime && chrome.runtime.id); } catch { return false; }
  }

  function loginFrom(href) {
    try {
      const u = new URL(href, location.origin);
      if (u.origin !== location.origin) return null;   // links to other sites aren't channels
      const parts = u.pathname.split('/').filter(Boolean);
      if (parts.length !== 1) return null;
      const login = parts[0].toLowerCase();
      return /^\w{1,25}$/.test(login) && !NOT_CHANNELS.has(login) ? login : null;
    } catch { return null; }
  }

  function parseViewers(text) {
    const m = String(text || '').replace(/,/g, '').match(/([\d.]+)\s*([KkMm])?/);
    if (!m) return 0;
    const n = parseFloat(m[1]) * ({ k: 1e3, m: 1e6 }[(m[2] || '').toLowerCase()] || 1);
    return Math.round(n) || 0;
  }

  const text = (root, sel, attr) => {
    const el = root && root.querySelector(sel);
    return el ? ((attr && el.getAttribute(attr)) || el.textContent || '').trim() : '';
  };

  // A display name is the login with different capitals, or (for e.g. Korean/Japanese channels)
  // non-Latin letters. Anything else is other text from Twitch's markup (a title, or the name run
  // together with something), so the login is used instead.
  function nameOr(login, name) {
    name = String(name || '').trim();
    if (name.toLowerCase() === login) return name;
    if (name && name.length <= 25 && !/\s/.test(name) && /[^\x00-\x7F]/.test(name)) return name;
    return login;
  }

  // a "title" that is just the channel name isn't a title
  const cleanTitle = (login, t) => (String(t || '').trim().toLowerCase() === login ? '' : String(t || '').trim());

  // the first selector (in this order) that finds something
  function firstText(root, sels, attr) {
    for (const sel of sels) {
      const t = text(root, sel, attr);
      if (t) return t;
    }
    return '';
  }

  // What we know about the stream behind a card/side-nav link (best effort; the helper fills gaps).
  function info(link, kind) {
    const login = loginFrom(link.getAttribute('href'));
    if (!login) return null;
    if (kind === 'card') {
      const root = link.closest('article') || link.parentElement?.parentElement || link;
      return {
        login,
        name: nameOr(login, text(root, '[data-a-target="preview-card-channel-link"] p, [data-a-target="preview-card-channel-link"]')),
        title: cleanTitle(login, firstText(root, ['[data-a-target="preview-card-title-link"] [title]',
          '[data-a-target="preview-card-title-link"]', 'h3[title]', 'h3'], 'title')),
        game: text(root, '[data-a-target="preview-card-game-link"]'),
        viewers: parseViewers(text(root, '.tw-media-card-stat, [data-a-target="preview-card-viewer-count"]')),
      };
    }
    const root = link.closest('.side-nav-card') || link;
    if (root.querySelector('.side-nav-card__avatar--offline') || /offline/i.test(text(root, '[data-a-target="side-nav-live-status"]'))) {
      return null;     // offline: nothing to play
    }
    return {
      login,
      name: nameOr(login, text(root, '[data-a-target="side-nav-title"] p[title], [data-a-target="side-nav-title"]', 'title')),
      title: '',
      game: text(root, '[data-a-target="side-nav-game-title"]'),
      viewers: parseViewers(text(root, '[data-a-target="side-nav-live-status"]')),
    };
  }

  // The row / list a link sits in: the nearest ancestor that holds more than one such link.
  function siblings(link, selector) {
    let el = link.parentElement;
    for (let i = 0; el && i < 14; i++, el = el.parentElement) {
      if (el.querySelectorAll(selector).length > 1) return [...el.querySelectorAll(selector)];
    }
    return [link];
  }

  function rowName(link, kind) {
    if (kind === 'side') {
      const sec = link.closest('[aria-label], [role="group"]');
      return sec?.getAttribute('aria-label') || 'side bar';
    }
    const sec = link.closest('section, [data-a-target^="shelf"]');
    return text(sec, 'h2, h3, [data-a-target="shelf-title"]').slice(0, 80) || location.pathname;
  }

  function queueFor(link, kind) {
    const seen = new Set();
    const out = [];
    for (const l of siblings(link, kind === 'card' ? CARD_LINK : SIDE_LINK)) {
      const s = info(l, kind);
      if (s && !seen.has(s.login)) { seen.add(s.login); out.push(s); }
    }
    return out;
  }

  // ---- talking to the VLC helper (through the background worker)

  // newWindow: open it in another VLC window (the + button, or Shift+click on ▶)
  function play(stream, queue, from, newWindow = false) {
    if (!alive()) return toast('Twitch Ad Skipper was updated - reload this page.', true);
    toast(`Opening ${stream.name || stream.login} in ${newWindow ? 'a new VLC window' : 'VLC'}…`);
    try {
      chrome.runtime.sendMessage({ type: 'vlc-play', stream, queue, from, newWindow }, (res) => {
        if (chrome.runtime.lastError || !res) return toast('Could not reach Twitch Ad Skipper - reload this page.', true);
        if (res.ok) toast(`Playing ${stream.name || stream.login} in VLC` + (res.window > 1 ? ` window ${res.window}` : '')
          + (res.queue > 1 ? ` · Next/Surf go through ${res.queue} streams from here` : ''));
        else toast(res.error, true);
      });
    } catch {
      toast('Twitch Ad Skipper was updated - reload this page.', true);
    }
  }

  let toastEl, toastTimer;
  function toast(msg, bad = false) {
    if (!toastEl) {
      toastEl = document.createElement('div');
      toastEl.className = 'ttv-sh-toast';
      document.documentElement.appendChild(toastEl);
    }
    toastEl.textContent = msg;
    toastEl.classList.toggle('bad', bad);
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove('show'), bad ? 7000 : 3500);
  }

  // ---- buttons

  function makeButton(label, title, onClick) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'ttv-sh-btn';
    b.textContent = label;
    b.title = title;
    for (const ev of ['mousedown', 'mouseup', 'pointerdown', 'pointerup']) b.addEventListener(ev, (e) => e.stopPropagation());
    b.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); onClick(e); });
    return b;
  }

  function decorate(link, kind) {
    if (link.dataset.ttvSh) return;
    const login = loginFrom(link.getAttribute('href'));
    if (!login) return;
    link.dataset.ttvSh = '1';
    const host = link.parentElement;   // sibling of the link, so the click never opens the channel
    if (!host) return;
    if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
    const go = (newWindow) => {
      const stream = info(link, kind);
      if (!stream) return toast(`${login} is offline.`, true);
      play(stream, queueFor(link, kind), rowName(link, kind), newWindow);
    };
    const b = makeButton(kind === 'card' ? '▶ VLC' : '▶', `Watch ${login} in VLC (Shift+click: in a new VLC window)`,
      (e) => go(e.shiftKey));
    if (kind === 'card') {
      const wrap = document.createElement('div');
      wrap.className = 'ttv-sh-wrap ttv-sh-card';
      const plus = makeButton('+', `Watch ${login} in another VLC window, next to what's playing`, () => go(true));
      wrap.append(b, plus);
      host.appendChild(wrap);
    } else {
      b.classList.add('ttv-sh-side');
      host.appendChild(b);
    }
  }

  // floating "Watch in VLC" on a channel page
  let pageBtn;
  function channelPageButton() {
    const login = enabled && loginFrom(location.href);
    if (!login) { pageBtn?.remove(); pageBtn = null; return; }
    if (pageBtn?.dataset.login === login) return;
    pageBtn?.remove();
    const go = (newWindow) => {
      document.querySelectorAll('video').forEach((v) => { try { v.pause(); } catch {} });
      const sideLink = document.querySelector(`${SIDE_LINK.split(', ').map((s) => `${s}[href="/${login}" i]`).join(', ')}`);
      const queue = sideLink ? queueFor(sideLink, 'side') : [];
      const stream = (sideLink && info(sideLink, 'side')) || { login, name: login, title: document.title.replace(/ - Twitch$/, ''), game: '', viewers: 0 };
      play(stream, queue, 'channel page', newWindow);
    };
    pageBtn = document.createElement('div');
    pageBtn.className = 'ttv-sh-wrap ttv-sh-page';
    pageBtn.append(
      makeButton('▶ Watch in VLC', `Watch ${login} in VLC and pause it here (Shift+click: new VLC window)`, (e) => go(e.shiftKey)),
      makeButton('+', `Watch ${login} in another VLC window`, () => go(true)));
    pageBtn.dataset.login = login;
    document.documentElement.appendChild(pageBtn);
  }

  function scan() {
    if (!enabled) return;
    document.querySelectorAll(CARD_LINK).forEach((l) => decorate(l, 'card'));
    document.querySelectorAll(SIDE_LINK).forEach((l) => decorate(l, 'side'));
    channelPageButton();
  }

  let pending = false;
  const schedule = () => {
    if (pending) return;
    pending = true;
    setTimeout(() => { pending = false; scan(); }, 250);
  };

  function setEnabled(on) {
    enabled = on;
    document.documentElement.classList.toggle('ttv-sh-off', !on);
    if (on) scan(); else { pageBtn?.remove(); pageBtn = null; }
  }

  const style = document.createElement('style');
  style.textContent = `
    .ttv-sh-btn { position: absolute; z-index: 20; border: 0; cursor: pointer; font: 600 12px/1 system-ui, sans-serif;
      color: #fff; background: rgba(145, 71, 255, .92); border-radius: 4px; padding: 5px 8px; box-shadow: 0 1px 4px rgba(0,0,0,.5); }
    .ttv-sh-btn:hover { background: #772ce8; }
    .ttv-sh-wrap { position: absolute; z-index: 20; display: flex; gap: 4px; }
    .ttv-sh-wrap .ttv-sh-btn { position: static; }
    .ttv-sh-card { top: 6px; right: 6px; opacity: .0; transition: opacity .12s; }
    *:hover > .ttv-sh-card, .ttv-sh-card:focus { opacity: 1; }
    .ttv-sh-side { right: 4px; top: 50%; transform: translateY(-50%); padding: 3px 6px; opacity: 0; }
    *:hover > .ttv-sh-side { opacity: 1; }
    .ttv-sh-page { position: fixed; right: 18px; bottom: 18px; z-index: 2147483000; opacity: .92; }
    .ttv-sh-page .ttv-sh-btn { padding: 9px 14px; font-size: 13px; }
    .ttv-sh-off .ttv-sh-btn { display: none !important; }
    .side-nav--collapsed .ttv-sh-side { display: none; }
    .ttv-sh-toast { position: fixed; left: 50%; bottom: 24px; transform: translate(-50%, 20px); z-index: 2147483001;
      background: #18181b; color: #efeff1; border: 1px solid #9147ff; border-radius: 6px; padding: 9px 14px;
      font: 13px system-ui, sans-serif; opacity: 0; pointer-events: none; transition: opacity .15s, transform .15s; max-width: 90vw; }
    .ttv-sh-toast.show { opacity: 1; transform: translate(-50%, 0); }
    .ttv-sh-toast.bad { border-color: #eb0400; }
  `;
  (document.head || document.documentElement).appendChild(style);

  new MutationObserver(schedule).observe(document.documentElement, { childList: true, subtree: true });
  window.addEventListener('popstate', schedule);
  try {
    chrome.storage.local.get({ vlcButtons: true }, (s) => setEnabled(s.vlcButtons));
    chrome.storage.onChanged.addListener((c, area) => { if (area === 'local' && c.vlcButtons) setEnabled(c.vlcButtons.newValue); });
  } catch {}
  schedule();

  // for tests
  window.__ttvShInternals = { loginFrom, parseViewers, info, queueFor, siblings, scan };
})();
