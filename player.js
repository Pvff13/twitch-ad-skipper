// Streamlink-style replacement player (page world, loaded after vendor/hls.min.js and inject.js).
//
// Like Streamlink, it gets its own stream token, loads the HLS playlists itself and drops
// the ad segments, so ads are never downloaded or shown. It plays the result with hls.js
// in a <video> laid over Twitch's player. Twitch's own player is paused and muted
// underneath. Chat and the rest of the page are left alone.
//
// inject.js tells us when Twitch's player starts a live channel (from inside its worker),
// so we know which channel to play and when the player appears or goes away.
(() => {
  'use strict';
  if (window.__ttvAdSkipperPlayer) return;
  window.__ttvAdSkipperPlayer = true;

  const Hls = window.Hls;
  try { delete window.Hls; } catch { /* keep the page's globals tidy */ }
  if (!Hls || !Hls.isSupported()) {
    console.warn('[Twitch Ad Skipper] built-in player unavailable (hls.js missing or MSE unsupported)');
    return;
  }

  const LOG = '[Twitch Ad Skipper]';
  const CLIENT_ID = 'kimne78kx3ncx6brgo4mv6wki5h1ko';
  const TOKEN_QUERY =
    'query PlaybackAccessToken_Template($login: String!, $isLive: Boolean!, $vodID: ID!, $isVod: Boolean!, $playerType: String!, $platform: String!) {' +
    ' streamPlaybackAccessToken(channelName: $login, params: {platform: $platform, playerBackend: "mediaplayer", playerType: $playerType}) @include(if: $isLive) { value signature __typename }' +
    ' videoPlaybackAccessToken(id: $vodID, params: {platform: $platform, playerBackend: "mediaplayer", playerType: $playerType}) @include(if: $isVod) { value signature __typename } }';
  const AD_MARKER = /stitched-ad|X-TV-TWITCH-AD|twitch-ad-|EXT-X-CUE-OUT|SCTE35-OUT/i;
  const WAIT = null; // processPlaylist() result: nothing playable yet, ask again shortly

  let settings = { enabled: true, replacePlayer: true };
  let current = null; // { channel, usherUrl } of the stream Twitch's player opened
  let player = null;
  let failedChannel = null; // don't keep retrying a channel we couldn't play
  const retries = new Map(); // channel -> reconnects since it last played

  // ---- playlist filtering (the Streamlink part) ---------------------------------------
  const hasAds = (text) => AD_MARKER.test(text);

  // Ad segments are kept in place but marked #EXT-X-GAP, so hls.js never downloads them
  // and the segment numbering of the live ones stays correct. It skips straight over them.
  function gapAds(text) {
    const lines = text.split('\n');
    const out = [];
    let live = 0;
    for (const line of lines) {
      if (line.startsWith('#EXT-X-TWITCH-PREFETCH')) continue;
      if (line.startsWith('#EXT-X-DATERANGE') && AD_MARKER.test(line)) continue;
      if (line.startsWith('#EXTINF')) {
        const comma = line.indexOf(',');
        const title = comma === -1 ? 'live' : line.slice(comma + 1).trim();
        if (title === 'live') live++;
        else out.push('#EXT-X-GAP');
      }
      out.push(line);
    }
    return { text: out.join('\n'), live };
  }

  const seenLive = new Set(); // playlist urls that have had at least one live segment
  function processPlaylist(text, url, onAd) {
    if (!hasAds(text)) {
      onAd(false);
      seenLive.add(url);
      return text;
    }
    onAd(true);
    const r = gapAds(text);
    if (r.live > 0) seenLive.add(url);
    else if (!seenLive.has(url)) return WAIT; // pre-roll before any live video: hold the player back
    return r.text;
  }

  // Master playlists we already fetched while checking sources. Fetching a master playlist
  // from Twitch again starts a NEW viewer session (with its own pre-roll), so the player is
  // handed the copy we checked, keeping the exact session we know is ad-free.
  const manifestCache = new Map(); // master url -> master playlist text

  function fakeStats(bytes) {
    const now = performance.now();
    return {
      aborted: false, loaded: bytes, retry: 0, total: bytes, chunkCount: 0, bwEstimate: 0,
      loading: { start: now, first: now, end: now }, parsing: { start: 0, end: 0 }, buffering: { start: 0, first: 0, end: 0 },
    };
  }

  // hls.js playlist loader that filters playlists and can hold one back during a pre-roll.
  function makePlaylistLoader(Base, onAd) {
    return class PlaylistLoader {
      constructor(config) {
        this.config = config;
        this.inner = new Base(config);
        this.timer = null;
        this.dead = false;
      }
      get stats() { return this.cachedStats || this.inner.stats; }
      get context() { return this.cachedContext || this.inner.context; }
      getCacheAge() { return this.inner.getCacheAge ? this.inner.getCacheAge() : null; }
      getResponseHeader(name) { return this.inner.getResponseHeader ? this.inner.getResponseHeader(name) : null; }
      destroy() { this.dead = true; clearTimeout(this.timer); this.inner.destroy(); }
      abort() { this.dead = true; clearTimeout(this.timer); this.inner.abort(); }
      load(context, config, callbacks) {
        this.dead = false;
        if (context.type === 'manifest' && manifestCache.has(context.url)) {
          const data = manifestCache.get(context.url);
          this.cachedStats = fakeStats(data.length);
          this.cachedContext = context;
          this.timer = setTimeout(() => {
            if (!this.dead) callbacks.onSuccess({ url: context.url, data }, this.cachedStats, context, null);
          }, 0);
          return;
        }
        const started = Date.now();
        const attempt = () => {
          this.inner.load(context, config, Object.assign({}, callbacks, {
            onSuccess: (response, stats, ctx, net) => {
              if (ctx.type !== 'manifest' && typeof response.data === 'string') {
                const out = processPlaylist(response.data, ctx.url, onAd);
                if (out === WAIT) {
                  if (this.dead) return;
                  if (Date.now() - started > 180000) {
                    callbacks.onError({ code: 0, text: 'ad break did not end' }, ctx, null, stats);
                    return;
                  }
                  this.timer = setTimeout(() => {
                    if (this.dead) return;
                    this.inner.destroy();
                    this.inner = new Base(this.config); // hls.js loaders are single-use
                    attempt();
                  }, 2000);
                  return;
                }
                response.data = out;
              }
              callbacks.onSuccess(response, stats, ctx, net);
            },
          }));
        };
        attempt();
      }
    };
  }

  window.__ttvAdSkipperPlayerInternals = { gapAds, processPlaylist, makePlaylistLoader, get survey() { return survey; }, get pick() { return pick; }, get describe() { return describe; } }; // for tests/debugging

  // ---- stream access (own token, like Streamlink) --------------------------------------
  function getCookie(name) {
    const m = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : null;
  }

  // Each token is its own "viewer session" with its own ad schedule, and some player types
  // get fewer or no pre-rolls. All of these are tried at once; the best ad-free one plays.
  const SOURCES = [
    { playerType: 'embed', platform: 'web', login: false },
    { playerType: 'popout', platform: 'web', login: false },
    { playerType: 'autoplay', platform: 'android', login: false },
    { playerType: 'picture-by-picture', platform: 'web', login: false },
    { playerType: 'frontpage', platform: 'web', login: false },
    { playerType: 'embed', platform: 'web', login: true }, // your Turbo/sub ad-free status
    { playerType: 'site', platform: 'web', login: true },
  ].map((s) => ({ ...s, name: s.playerType + '/' + s.platform + (s.login ? '+login' : '') }));

  async function ownMasterUrl(channel, source) {
    const headers = { 'Client-ID': CLIENT_ID, 'Content-Type': 'text/plain;charset=UTF-8' };
    const device = getCookie('unique_id');
    if (device) headers['X-Device-Id'] = device;
    if (source.login) {
      const auth = getCookie('auth-token');
      if (!auth) throw new Error('not logged in');
      headers.Authorization = 'OAuth ' + auth;
    }
    const resp = await fetch('https://gql.twitch.tv/gql', {
      method: 'POST',
      headers,
      body: JSON.stringify({
        operationName: 'PlaybackAccessToken_Template',
        query: TOKEN_QUERY,
        variables: { isLive: true, login: channel, isVod: false, vodID: '', playerType: source.playerType, platform: source.platform },
      }),
    });
    if (!resp.ok) throw new Error('token http ' + resp.status);
    const json = await resp.json();
    if (json.errors && json.errors.length) throw new Error(json.errors.map((e) => e.message).join('; '));
    const tok = json.data && json.data.streamPlaybackAccessToken;
    if (!tok || !tok.value) throw new Error('no token in reply');
    const u = new URL('https://usher.ttvnw.net/api/channel/hls/' + encodeURIComponent(channel) + '.m3u8');
    const params = {
      player: 'twitchweb', type: 'any', allow_source: 'true', allow_audio_only: 'true', allow_spectre: 'false',
      fast_bread: 'true', playlist_include_framerate: 'true', reassignments_supported: 'true',
      p: String(Math.floor(Math.random() * 9999999)), sig: tok.signature, token: tok.value,
    };
    for (const [k, v] of Object.entries(params)) u.searchParams.set(k, v);
    return u.href;
  }

  function parseMaster(text, baseUrl) {
    const out = [];
    const lines = text.split('\n').map((l) => l.trim());
    for (let i = 0; i < lines.length; i++) {
      if (!lines[i].startsWith('#EXT-X-STREAM-INF:')) continue;
      const res = lines[i].match(/RESOLUTION=\d+x(\d+)/);
      let j = i + 1;
      while (j < lines.length && (!lines[j] || lines[j].startsWith('#'))) j++;
      if (j >= lines.length) break;
      out.push({ url: new URL(lines[j], baseUrl).href, height: res ? +res[1] : 0 });
      i = j;
    }
    return out;
  }

  // Check one source: its best-quality playlist right now is 'clean', 'ads' (ads but some
  // live video), 'all-ad', or 'failed'. Tokens/master playlists are cached for 10 minutes.
  async function probe(p, source) {
    try {
      let e = p.sources.get(source.name);
      if (!e || Date.now() - e.at > 600000) {
        const master = source.usherUrl || (await ownMasterUrl(p.channel, source));
        const r = await fetch(master);
        if (!r.ok) throw new Error('usher http ' + r.status);
        const masterText = await r.text();
        manifestCache.set(master, masterText);
        const variants = parseMaster(masterText, master);
        const best = variants.reduce((a, b) => (!a || b.height > a.height ? b : a), null);
        if (!best) throw new Error('no variants');
        e = { master, mediaUrl: best.url, height: best.height, at: Date.now() };
        p.sources.set(source.name, e);
      }
      const r = await fetch(e.mediaUrl);
      if (!r.ok) { p.sources.delete(source.name); throw new Error('playlist http ' + r.status); }
      const text = await r.text();
      const state = !hasAds(text) ? 'clean' : gapAds(text).live > 0 ? 'ads' : 'all-ad';
      return { name: source.name, master: e.master, height: e.height, state };
    } catch (err) {
      return { name: source.name, state: 'failed', why: (err && err.message) || String(err) };
    }
  }

  async function survey(p) {
    const list = SOURCES.slice();
    if (p.twitchUsher) list.push({ name: 'twitch-player', usherUrl: p.twitchUsher });
    const results = await Promise.all(list.map((s) => probe(p, s)));
    for (const r of results) if (r.height > p.bestHeight) p.bestHeight = r.height;
    return results;
  }

  const pick = (results, state) =>
    results.filter((r) => r.state === state).sort((a, b) => b.height - a.height)[0] || null;

  function describe(results) {
    return results.map((r) => r.name + ': ' + (r.state === 'failed' ? 'failed (' + r.why + ')' : r.state + (r.height ? ' ' + r.height + 'p' : ''))).join(', ');
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---- finding / silencing Twitch's own player ----------------------------------------
  function twitchVideo() {
    const all = [...document.querySelectorAll('video:not(.ttv-as-video)')];
    return all.find((v) => v.closest('.video-player, [data-a-target="video-player"]')) || all[0] || null;
  }

  // Twitch's ad-break extras: the small "stream continues here" window (picture-by-picture)
  // that appears above chat, and its ad labels. Hidden while the built-in player is on.
  const AD_UI = '[class*="picture-by-picture" i], [class*="pbyp" i], [data-a-target*="picture-by-picture" i], ' +
    '[data-a-target*="pbyp" i], [data-a-target="video-ad-label"], [data-a-target="video-ad-countdown"]';
  const hideStyle = document.createElement('style');
  hideStyle.textContent = AD_UI.split(', ').map((s) => s + ':not(.ttv-as-player *)').join(',\n') + ' { display: none !important; }';

  function silenceTwitch(p) {
    if (!hideStyle.isConnected) (document.head || document.documentElement).appendChild(hideStyle);
    for (const v of document.querySelectorAll('video:not(.ttv-as-video)')) {
      if (!p.host.contains(v) && !v.closest(AD_UI)) continue; // leave e.g. sidebar hover previews alone
      if (!v.muted) { v.muted = true; p.mutedTwitch.add(v); }
      if (!v.paused) v.pause();
    }
  }

  // ---- the player ---------------------------------------------------------------------
  const store = {
    get(k, d) { try { const v = localStorage.getItem('ttvAdSkipper.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem('ttvAdSkipper.' + k, JSON.stringify(v)); } catch { /* private mode */ } },
  };

  function levelLabel(l) {
    if (!l.height) return 'audio only';
    const fps = l.frameRate || (l.attrs && parseFloat(l.attrs['FRAME-RATE'])) || 0;
    return l.height + 'p' + (fps > 31 ? Math.round(fps) : '');
  }

  function start(info) {
    const tv = twitchVideo();
    if (!tv) return false; // player not in the page yet; the watchdog retries
    const host = tv.closest('.video-player__container') || tv.parentElement;
    if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
    host.style.isolation = 'isolate'; // our huge z-index stays inside the player box

    const wrap = document.createElement('div');
    wrap.className = 'ttv-as-player';
    // above every Twitch overlay in the player (its "Ad" label, controls, pause screen)
    wrap.style.cssText = 'position:absolute;inset:0;z-index:2147483000;background:#000;';
    const video = document.createElement('video');
    video.className = 'ttv-as-video';
    video.controls = true;
    video.autoplay = true;
    video.playsInline = true;
    video.style.cssText = 'width:100%;height:100%;object-fit:contain;display:block;background:#000;';
    video.volume = store.get('volume', 0.5);
    video.muted = store.get('muted', false);
    video.addEventListener('volumechange', () => { store.set('volume', video.volume); store.set('muted', video.muted); });

    const badge = document.createElement('div');
    badge.style.cssText = 'position:absolute;top:10px;left:10px;padding:4px 8px;border-radius:4px;background:rgba(145,71,255,.9);' +
      'color:#fff;font:12px system-ui,sans-serif;pointer-events:none;display:none;';
    const quality = document.createElement('select');
    quality.title = 'Quality';
    quality.style.cssText = 'position:absolute;top:10px;right:10px;background:rgba(0,0,0,.7);color:#fff;border:1px solid #555;' +
      'border-radius:4px;font:12px system-ui,sans-serif;padding:2px 4px;opacity:.85;';
    const note = document.createElement('div');
    note.style.cssText = 'position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#adadb8;' +
      'font:14px system-ui,sans-serif;text-align:center;padding:16px;pointer-events:none;';
    note.textContent = 'Finding an ad-free stream…';
    wrap.append(video, note, badge, quality);
    host.appendChild(wrap);

    const p = {
      channel: info.channel, twitchUsher: info.usherUrl, host, wrap, video, hls: null, mutedTwitch: new Set(),
      inAd: false, sources: new Map(), bestHeight: 0, current: null, hunting: false, timers: [],
    };
    player = p;
    silenceTwitch(p);

    const countAd = (mode) => {
      console.info(`${LOG} ad break on ${p.channel}: ${mode}`);
      window.postMessage({ ttvAdSkipper: 'ad', mode, channel: p.channel }, location.origin);
    };

    // Switch the player to another source (reloads the stream, ~1-2 s).
    const play = (src, why) => {
      if (player !== p) return;
      p.current = src;
      console.info(`${LOG} ${p.channel}: playing ${src.name} (${src.height ? src.height + 'p' : '?'}, ${src.state}) - ${why}`);
      p.hls.loadSource(src.master);
    };

    // During an ad break on the current source, keep looking for a source without one.
    const hunt = async () => {
      if (p.hunting) return;
      p.hunting = true;
      try {
        while (player === p && p.inAd) {
          const results = await survey(p);
          if (player !== p || !p.inAd) break;
          const clean = pick(results, 'clean');
          if (clean && (!p.current || clean.name !== p.current.name)) {
            console.info(`${LOG} ${p.channel} sources: ${describe(results)}`);
            play(clean, 'current source is showing an ad');
            break;
          }
          await sleep(4000);
        }
      } finally {
        p.hunting = false;
      }
    };

    const onAd = (on) => {
      if (on === p.inAd) return;
      p.inAd = on;
      badge.textContent = 'Ad skipped — looking for an ad-free stream';
      badge.style.display = on ? 'block' : 'none';
      if (on) {
        countAd('skipping ad segments, looking for an ad-free source');
        hunt();
      }
    };

    video.addEventListener('playing', () => { note.textContent = ''; retries.delete(p.channel); });

    // Every 15 s: if we're on a lower quality than another source offers, move up once that
    // source is ad-free (e.g. we started on a 360p ad-free source to dodge a pre-roll).
    let lastUpgradeLog = '';
    p.timers.push(setInterval(async () => {
      if (player !== p || p.inAd || p.hunting || p.upgrading || !p.current || p.current.height >= p.bestHeight) return;
      p.upgrading = true;
      try {
        const results = await survey(p);
        if (player !== p || p.inAd) return;
        const clean = pick(results, 'clean');
        if (clean && clean.height > p.current.height) {
          console.info(`${LOG} ${p.channel} sources: ${describe(results)}`);
          play(clean, 'better quality is ad-free now');
          return;
        }
        const msg = `staying on ${p.current.name} ${p.current.height}p, no better ad-free source yet: ${describe(results)}`;
        if (msg !== lastUpgradeLog) { lastUpgradeLog = msg; console.info(`${LOG} ${p.channel} ${msg}`); }
      } finally {
        p.upgrading = false;
      }
    }, 15000));

    (async () => {
      let results = await survey(p);
      if (player !== p) return;
      console.info(`${LOG} ${p.channel} sources: ${describe(results)}`);
      if (results.every((r) => r.state === 'failed')) { giveUp(p, 'no source worked'); return; }

      // Prefer an ad-free source; else one with ads but also live video (the ads become gaps).
      // If every source is pure ad (pre-roll everywhere), wait for the first one to clear.
      let src = pick(results, 'clean') || pick(results, 'ads');
      if (!src) {
        countAd('every source is showing a pre-roll, waiting for the first to clear');
        const t0 = Date.now();
        while (!src && player === p) {
          note.textContent = `Every stream source is showing a pre-roll ad (${Math.round((Date.now() - t0) / 1000)} s)… playing as soon as one is clear`;
          await sleep(2000);
          if (player !== p) return;
          results = await survey(p);
          src = pick(results, 'clean') || pick(results, 'ads');
        }
        if (player !== p) return;
        console.info(`${LOG} ${p.channel} sources: ${describe(results)}`);
      } else if (results.some((r) => r.state === 'all-ad' || r.state === 'ads')) {
        countAd('pre-roll avoided by picking an ad-free source');
      }
      note.textContent = 'Loading stream…';

      const hls = new Hls({
        enableWorker: false,
        lowLatencyMode: false,
        liveSyncDurationCount: 3,
        backBufferLength: 30,
        pLoader: makePlaylistLoader(Hls.DefaultConfig.loader, onAd),
      });
      p.hls = hls;

      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        const levels = hls.levels.map((l, i) => ({ i, l })).sort((a, b) => (b.l.height || 0) - (a.l.height || 0));
        quality.innerHTML = '';
        quality.append(new Option('Auto', '-1'));
        for (const { i, l } of levels) quality.append(new Option(levelLabel(l), String(i)));
        const saved = store.get('quality', 'Auto');
        const match = levels.find(({ l }) => levelLabel(l) === saved);
        if (match) { hls.currentLevel = match.i; quality.value = String(match.i); }
        video.play().catch(() => { video.muted = true; video.play().catch(() => {}); });
      });
      quality.addEventListener('change', () => {
        hls.currentLevel = +quality.value;
        store.set('quality', quality.selectedOptions[0].textContent);
      });

      hls.on(Hls.Events.ERROR, (_, data) => {
        if (!data.fatal || player !== p) return;
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR) { hls.recoverMediaError(); return; }
        const n = (retries.get(p.channel) || 0) + 1;
        retries.set(p.channel, n);
        if (n > 3) { giveUp(p, data.details); return; }
        console.info(`${LOG} stream error (${data.details}), reconnecting (try ${n}/3)`);
        destroy(); // the watchdog starts a fresh player (fresh tokens) right away
      });

      hls.attachMedia(video);
      play(src, 'best source at start');
    })();
    return true;
  }

  function giveUp(p, why) {
    console.warn(`${LOG} built-in player gave up on ${p.channel} (${why}); showing Twitch's player instead`);
    failedChannel = p.channel;
    destroy();
  }

  function destroy() {
    const p = player;
    if (!p) return;
    player = null;
    for (const t of p.timers) clearInterval(t);
    hideStyle.remove();
    try { if (p.hls) p.hls.destroy(); } catch { /* already gone */ }
    p.video.removeAttribute('src');
    p.wrap.remove();
    for (const v of p.mutedTwitch) {
      v.muted = false;
      if (v.isConnected) v.play().catch(() => {});
    }
  }

  function sync() {
    const want = settings.enabled && settings.replacePlayer && current && current.channel !== failedChannel;
    if (!want) { destroy(); return; }
    if (player && player.channel === current.channel && player.wrap.isConnected) return;
    destroy();
    start(current);
  }

  // ---- wiring -------------------------------------------------------------------------
  window.addEventListener('message', (e) => {
    if (e.source !== window || !e.data || e.data.ttvAdSkipper !== 'settings') return;
    settings = { enabled: e.data.enabled !== false, replacePlayer: e.data.replacePlayer !== false };
    if (!settings.replacePlayer || !settings.enabled) failedChannel = null;
    sync();
  });

  window.addEventListener('ttv-ad-skipper-playing', (e) => {
    const d = e.detail || {};
    if (!d.channel) return;
    if (!current || current.channel !== d.channel) failedChannel = null;
    current = { channel: d.channel, usherUrl: d.usherUrl };
    sync();
  });

  // Watchdog: Twitch is a single-page app, so players appear, move and disappear.
  setInterval(() => {
    if (player) {
      if (!player.wrap.isConnected || !player.host.isConnected || !twitchVideo()) {
        destroy();
        current = null; // the next stream Twitch opens tells us what to play
        return;
      }
      silenceTwitch(player);
    } else {
      sync();
    }
  }, 500);
})();
