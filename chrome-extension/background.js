// Service worker: the link between Fab's page (content.js), Chrome's downloads, and the FabBridge desktop app (through the
// native-messaging host "com.fabbridge.host", which only Chrome can start and only this extension is allowed to call).
//
// Background operation: FabBridge asks for a listing; the tab is opened INACTIVE, in the background, so you stay in FabBridge.
// NOTHING here ever activates a tab or focuses a window on its own. When something genuinely needs you (sign-in, a license
// choice, Chrome's "allow downloads" prompt, an unrecognised dialog) the extension only REPORTS it; FabBridge explains what is
// needed and offers a "Show in Chrome" button, and only when you press it does `focus_tab` bring the tab forward.
// If Chrome has no window at all, the listing opens in a MINIMIZED, unfocused window instead of a visible one.
//
// What crosses to the app: listing id/url/title/format names, progress, and for a finished download its local file path,
// size and the host name it came from. Never cookies, tokens, signed URLs or page contents beyond that.
const HOST = "com.fabbridge.host";
const ARM_WINDOW_MS = 10 * 60 * 1000;
const MIN_GAP_MS = 4 * 1000;                  // several assets can run at once, but each starts a few seconds after the last: a polite pace
const NO_DOWNLOAD_MS = 45 * 1000;             // after pressing Download: if Chrome shows no download by then, ask the user
const DOWNLOAD_EXTS = /\.(zip|7z|rar|fbx|obj|glb|gltf|usd|usdc|usda|usdz|abc|exr|hdr|jpg|jpeg|png|tif|tiff|bin)$/i;
const LISTING_URL = /^https:\/\/www\.fab\.com\/listings\//;

let port = null;
let appUp = false;
const log = [];
const note = (s) => { log.push(new Date().toISOString().slice(11, 19) + " " + s); if (log.length > 60) log.shift(); };

// Every handler that reads and then writes the saved state runs one after the other: parallel downloads would otherwise
// overwrite each other's changes (a lost update would, for instance, erase another request's "armed" entry).
let chain = Promise.resolve();
const serial = (fn) => { const p = chain.then(fn, fn); chain = p.catch(() => {}); return p; };

async function getState() { return (await chrome.storage.session.get("st")).st || { tabs: {}, created: {}, armed: {}, lastStart: 0, pending: {} }; }
async function setState(st) { await chrome.storage.session.set({ st }); }

function connect() {
  if (port) return port;
  try {
    port = chrome.runtime.connectNative(HOST);
  } catch (e) { note("connectNative failed: " + e); return null; }
  port.onMessage.addListener(onApp);
  port.onDisconnect.addListener(() => {
    note("host disconnected: " + (chrome.runtime.lastError ? chrome.runtime.lastError.message : ""));
    port = null; appUp = false;
  });
  return port;
}

function toApp(m) {
  const p = connect();
  if (p) { try { p.postMessage(m); } catch (e) { note("post failed: " + e); } }
}

async function bringToFront(tabId) {            // ONLY ever called for an explicit "Show in Chrome" click in FabBridge
  try { await chrome.tabs.update(tabId, { active: true }); } catch (e) { note("could not activate tab: " + e); }
}

async function openInBackground(url) {          // -> tab; never active, never focused, never a visible new window
  const wins = await chrome.windows.getAll({ windowTypes: ["normal"] });
  if (!wins.length) {                           // Chrome is running without a window: make one that stays minimized and unfocused
    const w = await chrome.windows.create({ url, focused: false, state: "minimized" });
    return w.tabs[0];
  }
  const target = wins.find((w) => w.focused) || wins[0];
  return chrome.tabs.create({ windowId: target.id, url, active: false });
}

async function ensureContentScript(tabId) {     // the tab may predate the extension, or the script may not have loaded yet
  try {
    await chrome.tabs.sendMessage(tabId, { cmd: "ping" });
  } catch (e) {
    try { await chrome.scripting.executeScript({ target: { tabId }, files: ["fabpage.js", "content.js"] }); note("injected content script"); }
    catch (e2) { note("inject failed: " + e2); }
  }
}

function browserName() {                        // which browser is this extension running in? (reported to FabBridge)
  if (/Firefox\//.test(navigator.userAgent)) return "firefox";
  const brands = ((navigator.userAgentData && navigator.userAgentData.brands) || []).map((b) => b.brand);
  if (brands.includes("Microsoft Edge")) return "edge";
  if (brands.includes("Google Chrome")) return "chrome";
  return "chromium";
}
function browserVersion() {
  const f = /Firefox\/([\d.]+)/.exec(navigator.userAgent);
  if (f) return f[1];
  const b = ((navigator.userAgentData && navigator.userAgentData.brands) || []).find((x) => /Chrome|Edge/.test(x.brand) && !/Not/.test(x.brand));
  return b ? b.version : "";
}
function sayHello() {
  toApp({ type: "hello", browser: browserName(), browser_version: browserVersion(), extension_version: chrome.runtime.getManifest().version });
}

// "Test connection > Fab login": is the user signed in to Fab in this browser? Opens an inactive tab on fab.com, asks the page
// whether it shows a Sign in button (never reads cookies or tokens), and closes the tab again.
async function checkLogin(requestId) {
  let tab = null, result = { type: "login_state", request_id: requestId, signed_in: null, why: "" };
  try {
    tab = await openInBackground("https://www.fab.com/");
    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 500));
      const t = await chrome.tabs.get(tab.id);
      if (t.status === "complete") break;
    }
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["fabpage.js"] });
    for (let i = 0; i < 40 && result.signed_in === null; i++) {          // Fab renders client-side: wait for its header
      await new Promise((r) => setTimeout(r, 500));
      const [{ result: r }] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => {
        const nav = document.querySelector('nav, [role="navigation"], header');
        if (!nav) return null;
        const btns = Array.from(document.querySelectorAll('button, a, [role="button"]')).map((b) => (b.textContent || "").replace(/\s+/g, " ").trim());
        if (btns.some((t) => /^sign in$/i.test(t))) return false;
        return btns.length > 3 ? true : null;
      } });
      if (r !== null && r !== undefined) result.signed_in = r;
    }
    if (result.signed_in === null) result.why = "The Fab page did not finish loading.";
  } catch (e) { result.why = String(e); }
  finally { if (tab) chrome.tabs.remove(tab.id).catch(() => {}); }
  toApp(result);
}

// ---- "My Fab library": the list of assets the signed-in account owns --------------------------------------------------
// Read-only. The pages come from fab.com's own library search (the call the Library page itself makes), fetched with the
// browser's existing sign-in; no cookie or token is read or sent anywhere. Only a compact record per asset goes to FabBridge.
const LIB_URL = "https://www.fab.com/i/library/search?count=100&sort_by=-createdAt&source=acquired";
function libraryItem(r) {
  const l = (r && r.listing) || {};
  const imgs = ((l.thumbnails && l.thumbnails[0] && l.thumbnails[0].images) || []).filter((i) => i && i.url);
  const pick = (w) => { const s = imgs.slice().sort((a, b) => (a.width || 0) - (b.width || 0)); return (s.find((i) => (i.width || 0) >= w) || s[s.length - 1] || {}).url || ""; };
  const lic = ((r.entitlement && r.entitlement.licenses) || []).map((x) => (x.group && x.group.name ? x.group.name + " · " : "") + (x.name || "")).filter(Boolean);
  return {
    uid: l.uid || r.uid, title: l.title || "", type: l.listingType || l.productType || "", seller: (l.publisher && l.publisher.sellerName) || "",
    seller_id: (l.publisher && l.publisher.sellerId) || "", thumb: pick(320), large: pick(960), created: r.createdAt || "", licenses: lic,
    formats: (l.assetFormats || []).map((f) => f.assetFormatType && f.assetFormatType.name).filter(Boolean),
  };
}
// One page of the library. First from here with the browser's sign-in; if Fab does not accept that (cookies are not attached to
// extension requests in every setup) the same read-only request is made from inside a background fab.com tab instead.
async function libraryPage(url, tabRef) {
  try {
    const resp = await fetch(url, { credentials: "include", headers: { Accept: "application/json" } });
    if (resp.ok) { const d = await resp.json(); if (d && Array.isArray(d.results)) return { d }; }
  } catch (e) { /* fall through to the tab */ }
  if (!tabRef.tab) {
    tabRef.tab = await openInBackground("https://www.fab.com/library");
    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 500));
      const t = await chrome.tabs.get(tabRef.tab.id);
      if (t.status === "complete") break;
    }
  }
  const [{ result }] = await chrome.scripting.executeScript({ target: { tabId: tabRef.tab.id }, args: [url], func: async (u) => {
    try {
      const r = await fetch(u, { credentials: "include", headers: { Accept: "application/json" } });
      if (!r.ok) return { status: r.status };
      return { d: await r.json() };
    } catch (e) { return { error: String(e) }; }
  } });
  return result || { error: "no answer" };
}

async function syncLibrary(requestId) {
  const fail = (reason, message) => toApp({ type: "library_failed", request_id: requestId, reason, message });
  const tabRef = { tab: null };
  let cursor = null, total = 0, pages = 0;
  try {
    for (; pages < 200; pages++) {
      const res = await libraryPage(LIB_URL + (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""), tabRef);
      const d = res.d;
      if (!d || !Array.isArray(d.results)) {
        const st = res.status;
        return fail(st && st !== 401 && st !== 403 ? "http_" + st : "login_required",
          st && st !== 401 && st !== 403 ? "Fab answered HTTP " + st + "." : "Fab did not return your library. Check that you are signed in to Fab in this browser.");
      }
      const items = d.results.map(libraryItem).filter((i) => i.uid);
      total += items.length;
      toApp({ type: "library_page", request_id: requestId, page: pages, items, first: pages === 0 });
      cursor = d.cursors && d.cursors.next;
      if (!cursor || !d.results.length) break;
      await new Promise((r) => setTimeout(r, 250));                 // polite pace
    }
    toApp({ type: "library_done", request_id: requestId, count: total });
  } catch (e) { fail("error", "Reading the library failed: " + e); }
  finally { if (tabRef.tab) chrome.tabs.remove(tabRef.tab.id).catch(() => {}); }
}

async function onApp(m) {
  if (!m || typeof m.type !== "string") return;
  note("app: " + m.type);
  if (m.type === "sync_library") { syncLibrary(m.request_id); return; }
  if (m.type === "app_connected") { appUp = true; sayHello(); return; }
  if (m.type === "hello_request") { sayHello(); return; }
  if (m.type === "check_login") { checkLogin(m.request_id); return; }
  if (m.type === "disconnect") { try { port && port.disconnect(); } catch (e) {} port = null; appUp = false; return; }
  if (m.type === "app_disconnected" || m.type === "app_unavailable") { appUp = false; return; }
  return serial(() => onAppState(m));
}

async function onAppState(m) {
  const st = await getState();
  if (m.type === "open_listing" && LISTING_URL.test(m.url || "")) {
    st.pending = st.pending || {};
    st.pending[m.uid] = { request_id: m.request_id, uid: m.uid };
    await setState(st);
    toApp({ type: "progress", request_id: m.request_id, uid: m.uid, stage: "opening" });
    const tabs = await chrome.tabs.query({ url: "https://www.fab.com/listings/" + m.uid + "*" });
    if (tabs.length) {                                              // already open: use it as it is, without switching to it
      await ensureContentScript(tabs[0].id);
      chrome.tabs.sendMessage(tabs[0].id, { cmd: "snapshot" }).catch(() => {});
    } else {
      const tab = await openInBackground(m.url);                                 // background tab: you keep working in FabBridge
      st.created[m.uid] = tab.id;
      st.tabs[m.uid] = tab.id;
      await setState(st);
    }
  } else if (m.type === "read_options") {
    const tabId = st.tabs[m.uid];
    if (!tabId) { toApp({ type: "options_failed", request_id: m.request_id, reason: "no_tab", message: "The Fab tab is gone." }); return; }
    await ensureContentScript(tabId);
    chrome.tabs.sendMessage(tabId, { cmd: "read_options", request_id: m.request_id }).catch((e) => note("tab message failed: " + e));
  } else if (m.type === "plan") {
    const tabId = st.tabs[m.uid];
    if (!tabId) return;
    const slot = Math.max(Date.now(), st.lastStart + MIN_GAP_MS);        // reserve a start slot now so parallel plans queue up in order
    st.lastStart = slot; await setState(st);
    const wait = slot - Date.now();
    setTimeout(async () => {
      await ensureContentScript(tabId);
      chrome.tabs.sendMessage(tabId, { cmd: "start", plan: m }).catch((e) => note("tab message failed: " + e));
    }, wait);
  } else if (m.type === "focus_tab") {
    const tabId = st.tabs[m.uid];
    if (tabId) {
      await bringToFront(tabId);
      try { const t = await chrome.tabs.get(tabId); await chrome.windows.update(t.windowId, { focused: true }); } catch (e) {}
    }
  } else if (m.type === "cancel") {
    if (st.armed) delete st.armed[m.request_id];
    await setState(st);
    const tabId = m.uid && st.created[m.uid];
    if (tabId) chrome.tabs.remove(tabId).catch(() => {});
  }
}

chrome.runtime.onMessage.addListener((m, sender, reply) => {
  serial(async () => {
    const st = await getState();
    if (m.cmd === "status") { reply({ appUp, log, hostConnected: !!port, armed: Object.keys(st.armed || {}).length }); return; }
    if (m.cmd === "arm") {
      st.armed = st.armed || {};
      st.armed[m.request_id] = { request_id: m.request_id, uid: m.uid, since: Date.now(), download_id: null, expect: m.expect || "", size: m.size || 0 }; await setState(st);
      setTimeout(async () => {                                      // Chrome may be waiting for the user to allow the download
        const s2 = await getState();
        const w = s2.armed && s2.armed[m.request_id];
        if (w && !w.download_id && s2.tabs[m.uid]) {
          toApp({ type: "needs_user", request_id: m.request_id, uid: m.uid, reason: "no_download_started",
                  message: "Chrome did not start a download. The Fab tab may be asking to allow downloads from fab.com, or the page needs a click. Press “Show in Chrome” to look." });
        }
      }, NO_DOWNLOAD_MS);
      reply({}); return;
    }
    if (sender.tab && m.uid) {                                     // from the listing page: remember which tab shows which listing
      st.tabs[m.uid] = sender.tab.id;
      const { cmd, ...rest } = m;
      const pend = st.pending && st.pending[m.uid];
      if (pend) rest.request_id = rest.request_id || pend.request_id;
      rest.tab_visible = sender.tab.active === true;
      await setState(st);
      toApp(rest);
    }
    reply({});
  });
  return true;
});

// The chosen option's filename, as Fab's panel showed it, against what Chrome actually saved ("(1)" suffixes and .crdownload ignored).
const baseName = (p) => (p || "").split(/[\\/]/).pop().replace(/\.crdownload$/i, "").replace(/ \(\d+\)(?=\.[^.]+$)/, "").toLowerCase();
// A download is the CHOSEN one when its filename matches the one Fab's panel showed, or (if the names differ, e.g. Fab renames on the
// fly) its size matches the chosen option within 2%. It is WRONG only if the name is known and differs and the size does not vouch for it.
const sizeMatches = (a, total) => !!a.size && !!total && total > 0 && Math.abs(total - a.size) / a.size < 0.02;
const isWrong = (a, got, total) => !!a.expect && !!got && /\.[a-z0-9]{2,5}$/i.test(baseName(got)) && baseName(got) !== baseName(a.expect) && !sizeMatches(a, total);
async function wrongFile(a, id, got) {
  chrome.downloads.cancel(id).catch(() => {});
  const st = await getState(); if (st.armed) delete st.armed[a.request_id]; await setState(st);
  toApp({ type: "download_failed", request_id: a.request_id, uid: a.uid, reason: "wrong_file",
          message: `Chrome started downloading “${baseName(got)}” but you chose “${a.expect}”. It was cancelled: only the option you selected is downloaded.` });
}

// ---- download detection: only while a download that FabBridge asked for is armed --------------------------------------
async function onCreated(item) {
  const st = await getState();
  const live = Object.values(st.armed || {}).filter((x) => Date.now() - x.since < ARM_WINDOW_MS);
  if (!live.length) return;
  const name = (item.filename || item.finalUrl || item.url || "").split(/[\\/]/).pop().split("?")[0];
  const waiting = live.filter((x) => !x.download_id);
  if (!waiting.length) {                                                    // every chosen option is already in flight: this one is extra
    chrome.downloads.cancel(item.id).catch(() => {});
    note("cancelled an extra download " + item.id + " (only the chosen options are wanted)");
    return;
  }
  if (!DOWNLOAD_EXTS.test(name) && !/application\/(zip|octet-stream|x-zip)/.test(item.mime || "")) return;
  // Which request is this download for? Chrome does not say, so match what Fab's panel promised (file name, then size).
  const a = waiting.find((x) => !isWrong(x, name, item.totalBytes) && x.expect && baseName(name) === baseName(x.expect))
    || waiting.find((x) => !isWrong(x, name, item.totalBytes) && sizeMatches(x, item.totalBytes))
    || (waiting.length === 1 && !isWrong(waiting[0], name, item.totalBytes) ? waiting[0] : null);
  if (!a) {
    if (waiting.length === 1) { await wrongFile(waiting[0], item.id, name); return; }
    chrome.downloads.cancel(item.id).catch(() => {});                      // several waiting and none matches: not ours, leave them waiting
    note("cancelled a download that matches none of the chosen options: " + name);
    return;
  }
  st.armed[a.request_id].download_id = item.id; await setState(st);
  let host = ""; try { host = new URL(item.finalUrl || item.url).hostname; } catch (e) {}
  note("tracking download " + item.id + " from " + host);
  toApp({ type: "download_started", request_id: a.request_id, uid: a.uid, name, host });
}
chrome.downloads.onCreated.addListener((item) => serial(() => onCreated(item)));

async function onChanged(delta) {
  const st = await getState();
  const a = Object.values(st.armed || {}).find((x) => x.download_id === delta.id);
  if (!a) return;
  const clear = () => { delete st.armed[a.request_id]; };
  if ((delta.filename || delta.totalBytes) && !delta.state) {
    const [cur] = await chrome.downloads.search({ id: delta.id });
    if (cur && isWrong(a, cur.filename || (delta.filename && delta.filename.current), cur.totalBytes)) { await wrongFile(a, delta.id, cur.filename); return; }
  }
  if (delta.state && delta.state.current === "complete") {
    const [item] = await chrome.downloads.search({ id: delta.id });
    if (item && isWrong(a, item.filename, item.fileSize || item.totalBytes)) { await wrongFile(a, delta.id, item.filename); return; }
    clear();
    const created = st.created[a.uid];
    if (created) { delete st.created[a.uid]; chrome.tabs.remove(created).catch(() => {}); }    // tidy up the tab we opened
    await setState(st);
    if (item) toApp({ type: "download_complete", request_id: a.request_id, uid: a.uid, path: item.filename, bytes: item.fileSize || item.totalBytes || 0, mime: item.mime || "" });
  } else if (delta.state && delta.state.current === "interrupted") {
    clear(); await setState(st);
    toApp({ type: "download_failed", request_id: a.request_id, uid: a.uid, reason: (delta.error && delta.error.current) || "interrupted", message: "Chrome reported the download was interrupted." });
  } else if (delta.bytesReceived || delta.totalBytes) {
    const [item] = await chrome.downloads.search({ id: delta.id });
    if (item) toApp({ type: "progress", request_id: a.request_id, uid: a.uid, stage: "downloading", received: item.bytesReceived, total: item.totalBytes });
  }
}
chrome.downloads.onChanged.addListener((delta) => serial(() => onChanged(delta)));

// Keep the link to FabBridge alive. A service worker is stopped when idle; this alarm wakes it at least every 30 s and
// reconnects the native host, so FabBridge finds the extension connected instead of having to start Chrome to reach it.
chrome.alarms.create("fabbridge-keepalive", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "fabbridge-keepalive") connect(); });
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();
