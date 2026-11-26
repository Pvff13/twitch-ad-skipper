// Runs in the page's own JS world (MAIN) at document_start, before Twitch's scripts.
//
// Twitch stitches ads into the HLS stream on the server, so blocking ad domains does
// nothing. The video player fetches its playlists from inside a Web Worker, so we
// replace window.Worker with a version that prepends our own code to Twitch's worker.
// That code wraps fetch() for .m3u8 playlists and, whenever a playlist contains ads:
//   1. asks Twitch for a stream token as a different player type (embed, popout, ...),
//      which is often served without ads, and hands that playlist to the player, or
//   2. if every backup has ads too, cuts the ad segments out of the playlist
//      (the player then shows a short freeze instead of the ad).
(() => {
  'use strict';
  if (window.__ttvAdSkipper) return;
  window.__ttvAdSkipper = true;

  // BroadcastChannel reaches every same-origin tab, so the name is unique per page:
  // otherwise one tab's ad breaks would be counted (and hidden) in every Twitch tab.
  const BC_NAME = 'ttv-ad-skipper-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
  const bc = new BroadcastChannel(BC_NAME);
  let enabled = true;
  let replacePlayer = true; // built-in player (player.js) handles ads itself when on

  // ---- hiding + muting an ad we couldn't get rid of (pre-roll on a fresh stream) ------
  const mutedByUs = new Set();
  let coverTimer = null;
  function applyCover() {
    for (const v of document.querySelectorAll('video:not(.ttv-as-video)')) {
      if (!v.muted) { v.muted = true; mutedByUs.add(v); }
      v.style.setProperty('opacity', '0', 'important');
      const host = v.parentElement;
      if (host && !host.querySelector(':scope > .ttv-ad-skipper-cover')) {
        const div = document.createElement('div');
        div.className = 'ttv-ad-skipper-cover';
        div.textContent = 'Ad hidden by Twitch Ad Skipper — the stream starts when it ends';
        div.style.cssText = 'position:absolute;inset:0;display:flex;align-items:center;justify-content:center;' +
          'background:#0e0e10;color:#adadb8;font:14px system-ui,sans-serif;text-align:center;padding:16px;pointer-events:none;z-index:1';
        host.appendChild(div);
      }
    }
  }
  function setCover(on) {
    if (on) {
      applyCover();
      if (!coverTimer) coverTimer = setInterval(applyCover, 500); // Twitch may swap/unmute the video
      return;
    }
    clearInterval(coverTimer);
    coverTimer = null;
    for (const d of document.querySelectorAll('.ttv-ad-skipper-cover')) d.remove();
    for (const v of document.querySelectorAll('video')) v.style.removeProperty('opacity');
    for (const v of mutedByUs) v.muted = false;
    mutedByUs.clear();
  }

  // ---- settings / stats bridge (bridge.js <-> page <-> workers) --------------------
  window.addEventListener('message', (e) => {
    if (e.source !== window || !e.data || e.data.ttvAdSkipper !== 'settings') return;
    enabled = e.data.enabled !== false;
    replacePlayer = e.data.replacePlayer !== false;
    if (!enabled || replacePlayer) setCover(false);
    bc.postMessage({ type: 'settings', enabled, replacePlayer });
  });
  bc.onmessage = (e) => {
    const d = e.data;
    if (!d) return;
    if (d.type === 'hello') bc.postMessage({ type: 'settings', enabled, replacePlayer });
    if (d.type === 'playing') {
      window.dispatchEvent(new CustomEvent('ttv-ad-skipper-playing', { detail: { channel: d.channel, usherUrl: d.usherUrl } }));
    }
    if (d.type === 'cover') setCover(!!d.on && enabled && !replacePlayer);
    // With the built-in player on, Twitch's own (paused) player is irrelevant: don't count its ads.
    if (d.type === 'ad' && !replacePlayer) {
      if (d.blocked !== false) window.postMessage({ ttvAdSkipper: 'ad', mode: d.mode, channel: d.channel }, location.origin);
      console.info(`[Twitch Ad Skipper] ad break on ${d.channel}: ${d.mode}`);
    }
  };
  window.postMessage({ ttvAdSkipper: 'ready' }, location.origin);

  function getCookie(name) {
    const m = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : null;
  }

  function readSync(url) {
    const xhr = new XMLHttpRequest();
    xhr.open('GET', url, false); // must be sync: Worker constructor can't await
    xhr.send();
    return (xhr.status >= 200 && xhr.status < 300) || xhr.status === 0 ? xhr.responseText : null;
  }

  // ---- code that runs inside Twitch's video worker ---------------------------------
  // Serialized with toString(), so it must not reference anything outside itself.
  function workerMain(cfg) {
    const realFetch = self.fetch.bind(self);
    const bc = new BroadcastChannel(cfg.bcName);
    let enabled = cfg.enabled;
    let replacePlayer = cfg.replacePlayer; // built-in player on: Twitch's own player is just a paused placeholder
    bc.onmessage = (e) => {
      if (e.data && e.data.type === 'settings') {
        enabled = e.data.enabled;
        replacePlayer = e.data.replacePlayer !== false;
      }
    };
    bc.postMessage({ type: 'hello' });

    const CLIENT_ID = 'kimne78kx3ncx6brgo4mv6wki5h1ko'; // Twitch's public web client id
    const BACKUP_PLAYER_TYPES = ['embed', 'popout', 'autoplay', 'picture-by-picture'];
    const TOKEN_QUERY =
      'query PlaybackAccessToken_Template($login: String!, $isLive: Boolean!, $vodID: ID!, $isVod: Boolean!, $playerType: String!, $platform: String!) {' +
      ' streamPlaybackAccessToken(channelName: $login, params: {platform: $platform, playerBackend: "mediaplayer", playerType: $playerType}) @include(if: $isLive) { value signature __typename }' +
      ' videoPlaybackAccessToken(id: $vodID, params: {platform: $platform, playerBackend: "mediaplayer", playerType: $playerType}) @include(if: $isVod) { value signature __typename } }';
    const AD_MARKER = /stitched-ad|X-TV-TWITCH-AD|twitch-ad-|EXT-X-CUE-OUT|SCTE35-OUT/i;

    const variants = new Map(); // media playlist url -> { channel, width, height, fps }
    const streams = new Map(); // channel -> state

    function stream(channel) {
      let s = streams.get(channel);
      if (!s) {
        s = { usherUrl: null, inAd: false, dead: new Set(), backups: new Map(), mode: null, counted: false, status: {} };
        streams.set(channel, s);
      }
      return s;
    }

    function urlOf(input) {
      if (typeof input === 'string') return input;
      if (input instanceof URL) return input.href;
      return input && input.url;
    }

    function isUsherLive(url) {
      return /usher\.ttvnw\.net\/api\/(v\d+\/)?channel\/hls\//.test(url);
    }

    function channelFromUsher(url) {
      const m = url.match(/\/channel\/hls\/([^/?.]+)\.m3u8/);
      return m ? decodeURIComponent(m[1]).toLowerCase() : null;
    }

    function parseMaster(text, baseUrl) {
      const out = [];
      const lines = text.split('\n');
      for (let i = 0; i < lines.length; i++) {
        const line = lines[i].trim();
        if (!line.startsWith('#EXT-X-STREAM-INF:')) continue;
        const res = line.match(/RESOLUTION=(\d+)x(\d+)/);
        const fps = line.match(/FRAME-RATE=([\d.]+)/);
        let j = i + 1;
        while (j < lines.length && (lines[j].trim() === '' || lines[j].trim().startsWith('#'))) j++;
        if (j >= lines.length) break;
        out.push({
          url: new URL(lines[j].trim(), baseUrl).href,
          width: res ? +res[1] : 0,
          height: res ? +res[2] : 0,
          fps: fps ? +fps[1] : 0,
        });
        i = j;
      }
      return out;
    }

    function pickVariant(list, want) {
      if (!list.length) return null;
      if (!want || !want.height) return list.reduce((a, b) => (b.height > a.height ? b : a));
      let best = null;
      let bestScore = Infinity;
      for (const v of list) {
        const score = Math.abs(v.height - want.height) * 10 + Math.abs(v.fps - want.fps);
        if (score < bestScore) { best = v; bestScore = score; }
      }
      return best;
    }

    function hasAds(text) {
      return AD_MARKER.test(text);
    }

    // Drop every segment whose EXTINF title isn't "live", plus ad tags and prefetch hints.
    function stripAds(text) {
      const lines = text.split('\n');
      const out = [];
      for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        if (line.startsWith('#EXTINF')) {
          const title = line.slice(line.indexOf(',') + 1).trim();
          if (line.indexOf(',') !== -1 && title !== 'live') {
            // also drop a PROGRAM-DATE-TIME tag that belonged to this segment
            if (out.length && out[out.length - 1].startsWith('#EXT-X-PROGRAM-DATE-TIME')) out.pop();
            i++; // skip the segment URL line
            continue;
          }
        }
        if (line.startsWith('#EXT-X-TWITCH-PREFETCH')) continue;
        if (line.startsWith('#EXT-X-DATERANGE') && AD_MARKER.test(line)) continue;
        out.push(line);
      }
      return out.join('\n');
    }

    function respond(orig, text) {
      const headers = new Headers(orig.headers);
      headers.delete('content-length');
      headers.delete('content-encoding');
      return new Response(text, { status: orig.status, statusText: orig.statusText, headers });
    }

    function countSegments(text) {
      return (text.match(/^#EXTINF/gm) || []).length;
    }

    // Ask the page to hide + mute the video (only while an ad is unavoidably playing).
    let coverOn = false;
    function cover(on) {
      if (coverOn === on) return;
      coverOn = on;
      bc.postMessage({ type: 'cover', on });
    }

    function report(channel, mode, blocked = true) {
      bc.postMessage({ type: 'ad', channel, mode, blocked });
    }

    async function getToken(channel, playerType) {
      const headers = { 'Client-ID': CLIENT_ID, 'Content-Type': 'text/plain;charset=UTF-8' };
      if (cfg.deviceId) headers['X-Device-Id'] = cfg.deviceId;
      const resp = await realFetch('https://gql.twitch.tv/gql', {
        method: 'POST',
        headers,
        body: JSON.stringify({
          operationName: 'PlaybackAccessToken_Template',
          query: TOKEN_QUERY,
          variables: { isLive: true, login: channel, isVod: false, vodID: '', playerType, platform: 'web' },
        }),
      });
      if (!resp.ok) throw new Error('token http ' + resp.status);
      const json = await resp.json();
      if (json && json.errors && json.errors.length) {
        throw new Error('token error: ' + json.errors.map((e) => e.message).join('; '));
      }
      const tok = json && json.data && json.data.streamPlaybackAccessToken;
      if (!tok || !tok.value || !tok.signature) throw new Error('no token in reply');
      return tok;
    }

    // Media playlist URL of an ad-free backup stream, matching the current quality.
    async function backupMediaUrl(channel, s, playerType, want) {
      let entry = s.backups.get(playerType);
      if (!entry) {
        const tok = await getToken(channel, playerType);
        const u = new URL(s.usherUrl);
        u.searchParams.set('sig', tok.signature);
        u.searchParams.set('token', tok.value);
        u.searchParams.set('p', String(Math.floor(Math.random() * 9999999)));
        const resp = await realFetch(u.href);
        if (!resp.ok) throw new Error('usher http ' + resp.status);
        entry = { list: parseMaster(await resp.text(), u.href) };
        s.backups.set(playerType, entry);
      }
      const v = pickVariant(entry.list, want);
      if (!v) throw new Error('no variants');
      return v.url;
    }

    // Current playlist of every backup player type, fetched in parallel. A backup with ads
    // is NOT given up on: each new token gets its own pre-roll, and once that finishes the
    // backup is usually clean, so it is re-checked on every refresh. Only types whose
    // token/playlist requests fail are skipped for the rest of the break.
    async function fetchBackups(channel, s, want) {
      const types = BACKUP_PLAYER_TYPES.filter((t) => !s.dead.has(t));
      const results = await Promise.all(types.map(async (type) => {
        try {
          const mediaUrl = await backupMediaUrl(channel, s, type, want);
          const resp = await realFetch(mediaUrl);
          if (!resp.ok) throw new Error('playlist http ' + resp.status);
          const text = await resp.text();
          s.status[type] = hasAds(text) ? 'has ads' : 'clean';
          return { type, text };
        } catch (err) {
          s.status[type] = 'failed (' + ((err && err.message) || err) + ')';
          s.dead.add(type);
          s.backups.delete(type);
          return null;
        }
      }));
      return results.filter(Boolean);
    }

    const lastGood = new Map(); // media playlist url -> last ad-free playlist we served
    let unknownMode = null; // last mode logged for playlists we couldn't match to a channel

    async function handleMaster(url, input, init) {
      const resp = await realFetch(input, init);
      if (!resp.ok) return resp;
      const text = await resp.text();
      const channel = channelFromUsher(url);
      if (channel) {
        const s = stream(channel);
        s.usherUrl = url;
        s.backups.clear();
        for (const v of parseMaster(text, url)) variants.set(v.url, { channel, ...v });
        bc.postMessage({ type: 'playing', channel, usherUrl: url });
      }
      return respond(resp, text);
    }

    async function handleMedia(url, input, init) {
      const resp = await realFetch(input, init);
      if (!resp.ok) return resp;
      const text = await resp.text();
      const info = variants.get(url);
      const s = info ? stream(info.channel) : null;

      // With the built-in player on, Twitch's paused player only has to stay quiet: remove
      // the ad markers so it never enters ad mode (its ad label and the small "stream
      // continues here" window above chat). No backup requests are needed for it.
      if (replacePlayer) {
        return respond(resp, hasAds(text) ? text.split('\n').filter((l) => !AD_MARKER.test(l)).join('\n') : text);
      }

      const channel = info ? info.channel : 'unknown';
      // Log every change of what we're doing during a break, with each backup's state,
      // but count the break as blocked only once.
      const once = (mode, blocked) => {
        if (!s) {
          if (unknownMode !== mode) { unknownMode = mode; report(channel, mode, false); }
          return;
        }
        if (s.mode === mode) return;
        s.mode = mode;
        const summary = Object.entries(s.status).map(([k, v]) => k + ': ' + v).join(', ');
        if (!s.usherUrl) mode += ' (stream info missing, backups not tried)';
        report(channel, mode + (summary ? ' | backups: ' + summary : ''), blocked && !s.counted);
        if (blocked) s.counted = true;
      };

      if (!hasAds(text)) {
        if (s && s.inAd) {
          report(channel, 'ad break over', false);
          s.inAd = false;
          s.backups.clear(); // tokens are per break; get fresh ones next time
          s.dead.clear();
        }
        lastGood.set(url, text);
        cover(false);
        return respond(resp, text);
      }

      if (s && !s.inAd) {
        s.inAd = true;
        s.mode = null;
        s.counted = false;
        s.status = {};
      }

      const backups = s && s.usherUrl ? await fetchBackups(channel, s, info) : [];
      const clean = backups.find((b) => !hasAds(b.text));
      if (clean) {
        once('switched to ad-free ' + clean.type + ' stream', true);
        lastGood.set(url, clean.text);
        cover(false);
        return respond(resp, clean.text);
      }

      // No clean backup: cut the ads out of whichever playlist keeps the most live video.
      let best = null;
      let bestCount = 0;
      for (const t of [text, ...backups.map((b) => b.text)]) {
        const stripped = stripAds(t);
        const n = countSegments(stripped);
        if (n > bestCount) { best = stripped; bestCount = n; }
      }
      if (best) {
        once('stripped ad segments', true);
        lastGood.set(url, best);
        cover(false);
        return respond(resp, best);
      }

      // Every playlist is 100% ad. An empty playlist makes Twitch show the channel as
      // offline, so re-serve the last live playlist (player waits) if there is one...
      const last = lastGood.get(url);
      if (last) {
        once('holding last live video until the ad ends', true);
        cover(false);
        return respond(resp, last);
      }
      // ...otherwise (pre-roll on a stream we just opened) let the ad play rather than
      // break the stream. Backups keep being re-checked and take over once clean.
      once('pre-roll: no ad-free source yet, hiding + muting it', true);
      cover(true);
      return respond(resp, text);
    }

    self.fetch = async function (input, init) {
      const url = urlOf(input);
      if (!enabled || !url || url.indexOf('.m3u8') === -1) return realFetch(input, init);
      try {
        if (isUsherLive(url)) return await handleMaster(url, input, init);
        if (/ttvnw\.net|video-weaver|twitch/i.test(url)) return await handleMedia(url, input, init);
      } catch (err) {
        console.warn('[Twitch Ad Skipper] playlist handling failed, passing through:', err);
      }
      return realFetch(input, init);
    };

    return { parseMaster, pickVariant, hasAds, stripAds }; // used by the offline tests
  }

  // ---- Worker replacement -----------------------------------------------------------
  const RealWorker = window.Worker;
  const isTwitchWorkerSource = (src) => /amazon-ivs|wasmworker|ivs-worker|twitch/i.test(src);

  function prelude() {
    const cfg = { bcName: BC_NAME, enabled, replacePlayer, deviceId: getCookie('unique_id') };
    return `(${workerMain.toString()})(${JSON.stringify(cfg)});\n`;
  }

  class Worker extends RealWorker {
    constructor(scriptURL, options) {
      let body = null;
      try {
        const href = new URL(scriptURL instanceof URL ? scriptURL.href : String(scriptURL), location.href).href;
        const isModule = options && options.type === 'module';
        if (!isModule) {
          if (href.startsWith('blob:')) {
            const src = readSync(href);
            if (src && isTwitchWorkerSource(src)) body = src;
          } else if (/(^|\.)(twitch\.tv|ttvnw\.net|twitchcdn\.net)$/.test(new URL(href).hostname) && isTwitchWorkerSource(href)) {
            body = `importScripts(${JSON.stringify(href)});`;
          }
        }
      } catch (err) {
        console.warn('[Twitch Ad Skipper] could not inspect worker, leaving it alone:', err);
        body = null;
      }
      if (body === null) {
        super(scriptURL, options);
        return;
      }
      const blobUrl = URL.createObjectURL(new Blob([prelude() + body], { type: 'text/javascript' }));
      super(blobUrl, options);
      setTimeout(() => URL.revokeObjectURL(blobUrl), 30000);
    }
  }
  // Look like the native constructor to anything that checks.
  const nativeToString = Function.prototype.toString.call(RealWorker);
  Object.defineProperty(Worker, 'toString', { value: () => nativeToString, configurable: true });
  window.Worker = Worker;

  window.__ttvAdSkipperWorkerMain = workerMain; // exposed for debugging/tests
})();
