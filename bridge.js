// Isolated-world content script: passes the on/off setting from extension storage to
// inject.js (page world), and counts ad breaks that inject.js reports back.
(() => {
  'use strict';

  // After the extension is reloaded/updated, this old copy keeps running in already-open
  // tabs but can no longer reach chrome.storage. Go quiet instead of throwing.
  function alive() {
    try {
      return !!(chrome.runtime && chrome.runtime.id);
    } catch {
      return false;
    }
  }

  function safely(fn) {
    if (!alive()) return;
    try {
      fn();
    } catch {
      /* extension context went away mid-call */
    }
  }

  function sendSettings() {
    safely(() => chrome.storage.local.get({ enabled: true, replacePlayer: true }, (s) => {
      window.postMessage({ ttvAdSkipper: 'settings', enabled: s.enabled, replacePlayer: s.replacePlayer }, location.origin);
    }));
  }

  window.addEventListener('message', (e) => {
    if (e.source !== window || !e.data) return;
    if (e.data.ttvAdSkipper === 'ready') sendSettings();
    if (e.data.ttvAdSkipper === 'ad') {
      safely(() => chrome.storage.local.get({ blocked: 0 }, (s) => {
        safely(() => chrome.storage.local.set({ blocked: s.blocked + 1 }));
      }));
    }
  });

  safely(() => chrome.storage.onChanged.addListener((changes, area) => {
    if (area === 'local' && (changes.enabled || changes.replacePlayer)) sendSettings();
  }));

  sendSettings();
})();
