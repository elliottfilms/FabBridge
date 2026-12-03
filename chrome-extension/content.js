// Runs on https://www.fab.com/listings/*. It only does anything for a download that FabBridge asked for.
//
// On load it tells the background worker which listing this is: its id, the formats it offers, and its STATE (signed out /
// already in your library / free but not in your library / paid / unavailable). FabBridge decides what happens next:
//   * owned            -> a plan to download; the extension presses Fab's own Download and picks the planned format.
//   * free_not_owned   -> FabBridge asks YOU first. Only after you confirm does a plan with acquire=true arrive, and only then
//                         does this script press Fab's own "Add to My Library", and only if the page proves the asset is free.
//   * paid / discounted / unknown price / unavailable -> nothing is pressed, ever. Buy, purchase, checkout, cart: never.
// It never touches cookies or tokens. When a step cannot be recognised or needs you (sign-in, a license choice, a security
// check), it stops and says so; the background worker then brings the tab forward.
(function () {
  const P = globalThis.FabPage;
  const uid = P.listingUid(location.href);
  if (!uid || globalThis.__fabbridgeLoaded) return;        // also guards against being injected a second time
  globalThis.__fabbridgeLoaded = true;
  const send = (m) => chrome.runtime.sendMessage({ ...m, uid, url: location.href }).catch(() => {});
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  let working = false, queued = null, overlay = null;

  function banner(msg, tone) {
    if (!overlay) {
      overlay = document.createElement("div");
      overlay.setAttribute("data-fabbridge", "banner");
      overlay.style.cssText = "position:fixed;z-index:2147483647;right:16px;bottom:16px;max-width:360px;padding:12px 14px;" +
        "border-radius:8px;font:13px/1.4 system-ui,sans-serif;color:#e6e8ec;background:#181a1e;border:1px solid #4c9dff;" +
        "box-shadow:0 6px 24px rgba(0,0,0,.45)";
      document.documentElement.appendChild(overlay);
    }
    overlay.style.borderColor = tone === "warn" ? "#e0a43b" : tone === "bad" ? "#e5604f" : "#4c9dff";
    overlay.textContent = "FabBridge: " + msg;
  }

  function snapshot() {
    const c = P.classify(document);
    return {
      type: "listing", title: P.title(document), seller: P.seller(document), signed_in: P.signedIn(document),
      formats: P.readFormats(document), listing_type: P.listingType(document), price: c.price,
      state: c.state, why: c.why, discount: c.discount, phase: P.pageState(document).phase,
      can_download: c.state === "owned" || c.state === "download_or_acquire", can_acquire: c.state === "free_not_owned",
      purchase_only: c.state === "paid_not_owned" || c.state === "discounted",
    };
  }

  async function settle(maxMs) {            // Fab renders client-side: wait until the action buttons exist
    const start = Date.now(), end = start + maxMs;
    while (Date.now() < end) {
      const a = P.findActions(document);
      if (a.download || a.acquire || a.purchase || !P.signedIn(document) || P.savedInLibrary(document)) return true;
      // a listing that has fully rendered (title and format chips) but offers no action: report it instead of waiting out the clock
      if (Date.now() - start > 6000 && document.querySelector("h1") && P.readFormats(document).length) return true;
      await sleep(250);
    }
    return false;
  }

  async function announce() {
    await send({ type: "progress", stage: "loading" });
    // A background tab renders more slowly (timers are throttled), so be patient before asking the user for anything.
    const ready = await settle(30000);
    if (!ready) {
      banner("The Fab page did not finish loading its buttons. Open this tab and check that it loaded.", "warn");
      await send({ type: "needs_user", reason: "page_not_ready", message: "The Fab listing did not finish loading in the background tab." });
      return;
    }
    await send({ type: "progress", stage: "identifying" });
    await send({ ...snapshot(), visibility: document.visibilityState });
  }

  // Add to My Library: only for a FREE listing, only after FabBridge relayed the user's confirmation, only after re-checking now.
  async function acquire(plan) {
    if (!P.safeToAcquire(document)) {
      const c = P.classify(document);
      banner("Not adding this: the page does not clearly show a free asset.", "bad");
      await send({ type: "download_failed", request_id: plan.request_id, reason: "not_safe_to_acquire",
                   message: `Not added: ${c.why} (state: ${c.state}).` });
      return false;
    }
    const a = P.findActions(document);
    banner("Adding the free asset to your Fab library (you confirmed this in FabBridge)…");
    await send({ type: "progress", request_id: plan.request_id, stage: "acquiring" });
    a.acquire.click();
    // Fab may ask something (a license choice). That is the user's decision, not ours: stop and show it.
    for (let i = 0; i < 40; i++) {                                    // up to ~20 s
      await sleep(500);
      const dlg = P.findDialog(document);
      if (dlg && !/download/i.test(P.text(dlg).slice(0, 40))) {
        const t = P.text(dlg).slice(0, 160);
        if (P.NEVER_CLICK.test(t)) {
          await send({ type: "download_failed", request_id: plan.request_id, reason: "payment_dialog",
                       message: "Paid asset — purchase not supported by FabBridge" });
          return false;
        }
        banner("Fab is asking you something (for example a license). Please answer it in this tab.", "warn");
        await send({ type: "needs_user", request_id: plan.request_id, reason: "acquire_dialog", message: "Fab asks for a choice while adding to your library: " + t });
        for (let j = 0; j < 240 && P.findDialog(document); j++) await sleep(500);      // wait for the user to finish it
      }
      const c = P.classify(document);
      const gone = !P.findActions(document).acquire;
      const saysSo = /(in|added to) (my |your )?library/i.test(P.text(P.panel(document)));
      if (c.state === "owned" || gone || saysSo) {                      // Fab itself shows the asset is now in the library
        await send({ type: "progress", request_id: plan.request_id, stage: "acquired" });
        return true;
      }
    }
    await send({ type: "needs_user", request_id: plan.request_id, reason: "acquire_unconfirmed",
                 message: "Fab did not confirm that the asset was added to your library. Check the Fab tab." });
    return false;
  }


  // ---- the download panel ---------------------------------------------------------------------------------------------------
  const sizeEls = () => new Set(P.leafTexts(document.body).filter((x) => P.SIZE_RE.test(x.t) && x.t.length < 24).map((x) => x.el));
  function commonAncestor(els) {
    let a = els[0];
    while (a && !els.every((e) => a.contains(e))) a = a.parentElement;
    return a || document.body;
  }
  const looksLikeDownloadPanel = (el) => /download|format|quality|loading|raw|fbx|usd|gltf|glb|obj/i.test(P.text(el));

  // Press the page's own Download button ONCE and find what opened. Never presses anything inside the panel.
  async function openPanel() {
    // Fab lists the files right in the listing column (one row, with its own button, per format and quality): when they are already
    // on the page there is nothing to open, and nothing is pressed.
    const here = Array.from(sizeEls());
    if (here.length) {
      const root = commonAncestor(here);
      if (P.readOptions(root).some((o) => o.control && o.filename)) return { root, inline: true };
    }
    const a = P.findActions(document);
    if (!a.download) return { error: "no_download_button", message: "The Fab page has no Download button for this listing." };
    const before = sizeEls();
    a.download.click();
    for (let i = 0; i < 32; i++) {                                        // up to ~8 s for the panel to appear
      await sleep(250);
      const dlg = P.findDialog(document);
      if (dlg && looksLikeDownloadPanel(dlg)) return { root: dlg };
      const fresh = Array.from(sizeEls()).filter((e) => !before.has(e));
      if (fresh.length) return { root: commonAncestor(fresh) };           // a panel that is not marked up as a dialog
    }
    return { error: "panel_not_found", message: "Fab did not open a download panel after pressing Download." };
  }

  // Wait until the options stop changing (the panel fills in asynchronously), up to 30 s.
  async function waitOptions(root0) {
    let root = root0, last = "", stable = 0;
    const end = Date.now() + 30000;
    while (Date.now() < end) {
      if (!document.contains(root)) root = P.findDialog(document) || root;
      const opts = P.readOptions(root), busy = P.panelBusy(root, opts.length);
      const sig = opts.map((o) => o.key + o.availability).join("|");
      if (opts.length && !busy && sig === last) { if (++stable >= 2) return { root, opts }; } else stable = 0;
      last = sig;
      await sleep(400);
    }
    return { root, opts: P.readOptions(root), timedOut: true };
  }

  async function closePanel(root) {
    for (const t of [document.activeElement, root, document]) {
      try { t && t.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true })); } catch (e) {}
    }
    await sleep(500);
    if (document.contains(root) && P.visible(root)) {
      const x = P.buttons(root).find((b) => /^(close|dismiss|cancel|×|x)$/i.test(P.text(b)) || /close|dismiss/i.test(b.getAttribute("aria-label") || ""));
      if (x) x.click();
    }
  }

  // Wait (bounded) for Fab's client-side rendering to reach a definite state instead of judging the first, half-rendered DOM.
  // Resolves early on a definite state; "unavailable" is only reported after the whole wait with the page quiet.
  async function settleState(maxMs) {
    const end = Date.now() + maxMs;
    let last = P.pageState(document), quiet = 0, sig = "";
    while (Date.now() < end) {
      last = P.pageState(document);
      if (last.inline || ["signed_out", "in_library", "free_not_in_library", "paid"].includes(last.phase)) return last;
      const now = last.phase + "|" + last.why + "|" + document.body.getElementsByTagName("*").length;
      quiet = now === sig ? quiet + 1 : 0;
      sig = now;
      if (last.phase === "unavailable" && quiet >= 12) return last;          // ~5 s of nothing changing: really not available
      await sleep(400);
    }
    return last;
  }

  const strip = (o) => { const { control, ...rest } = o; return rest; };

  // FabBridge asked what this listing offers: open the panel, read every format x quality, report, close it again. Downloads nothing.
  async function readAndReport(requestId) {
    const fail = (reason, message) => send({ type: "options_failed", request_id: requestId, reason, message });
    const ps = await settleState(20000);
    if (!ps.inline && ps.state !== "owned" && ps.state !== "download_or_acquire") {
      await send({ type: "panel_dump", request_id: requestId, text: `phase=${ps.phase} state=${ps.state} why=${ps.why}
` + P.outline(document.body, 0, { n: 500 }) });
      return fail(ps.state, `The page is in state “${ps.state}” (${ps.why}), so there is no download panel to read.`);
    }
    banner("Reading the download options (nothing is downloaded)…");
    const opened = await openPanel();
    if (opened.error) {
      await send({ type: "panel_dump", request_id: requestId, text: P.outline(document.body, 0, { n: 500 }) });
      return fail(opened.error, opened.message);
    }
    const { root, opts, timedOut } = await waitOptions(opened.root);
    await send({ type: "panel_dump", request_id: requestId, text: P.outline(root) });
    if (!opts.length) {
      if (!opened.inline) await closePanel(root);
      return fail(timedOut ? "options_loading" : "panel_unreadable",
                  timedOut ? "The download panel opened but its options did not finish loading." : "The download panel opened, but no downloadable options could be recognised in it.");
    }
    await send({ type: "options", request_id: requestId, options: opts.map(strip), listing_type: P.listingType(document) });
    if (!opened.inline) await closePanel(root);
    banner("FabBridge has the download options. Choose the format and quality in FabBridge.");
  }

  // The user chose one option in FabBridge: find exactly that row again and press ITS control.
  async function downloadOption(plan) {
    const fail = (reason, message) => send({ type: "download_failed", request_id: plan.request_id, reason, message });
    const want = plan.option || {};
    banner(`Downloading ${want.format || ""} ${want.quality || ""} (chosen in FabBridge)…`);
    await send({ type: "progress", request_id: plan.request_id, stage: "initiating" });
    const opened = await openPanel();
    if (opened.error) return fail(opened.error, opened.message);
    const { root, opts } = await waitOptions(opened.root);
    const same = (a, b) => (a || "").toLowerCase() === (b || "").toLowerCase();
    let hit = opts.filter((o) => o.key === plan.option_key);
    if (hit.length !== 1) hit = opts.filter((o) => same(o.filename, want.filename) && same(o.size, want.size) && same(o.format, want.format));
    if (hit.length !== 1) hit = opts.filter((o) => same(o.format, want.format) && same(o.quality, want.quality) && same(o.size, want.size));
    if (hit.length !== 1) {
      if (!opened.inline) await closePanel(root);
      return fail("option_not_found", `Fab's panel no longer shows exactly one “${want.format} ${want.quality}” option (${hit.length} matched). It now offers: ` +
                  opts.map((o) => `${o.format} ${o.quality} ${o.size}`).join("; ") + ". Nothing was downloaded.");
    }
    const o = hit[0];
    if (o.availability !== "available" || !o.control) {
      if (!opened.inline) await closePanel(root);
      return fail("option_unavailable", `Fab shows “${o.format} ${o.quality}” as ${o.availability}. Nothing was downloaded.`);
    }
    await chrome.runtime.sendMessage({ cmd: "arm", request_id: plan.request_id, uid, expect: o.filename || "", size: o.size_bytes || 0 });
    o.control.click();                                                    // the one and only download press
    await send({ type: "progress", request_id: plan.request_id, stage: "format_chosen", label: `${o.format} · ${o.quality}` });
  }

  async function run(plan) {
    if (working) { queued = plan; return; }          // a newer plan (e.g. the user's "yes, add it") waits for the current step
    working = true;
    try {
      // The user picked one of the rows Fab itself lists with a Download button. Fab only offers such rows for what the account may
      // download, and downloadOption presses nothing but that row's own download control, so the page-state gate is not needed here.
      if (plan.option_key) { await downloadOption(plan); return; }
      let c = P.classify(document);
      if (c.state === "login_required") {
        banner("Please sign in to Fab in this tab (FabBridge never sees your login). It continues once you are signed in.", "warn");
        await send({ type: "needs_user", request_id: plan.request_id, reason: "sign_in", message: "Sign in to Fab in the browser tab." });
        return waitForState(plan, ["owned", "free_not_owned"]);
      }
      if (c.state === "free_not_owned") {
        if (!plan.acquire) {                                          // FabBridge has not got the user's confirmation: do nothing
          await send({ type: "progress", request_id: plan.request_id, stage: "waiting_confirmation" });
          return;
        }
        if (!(await acquire(plan))) return;
        c = { state: "owned" };
      } else if (c.state === "download_or_acquire" && plan.acquire) {      // the Download attempt did nothing; user confirmed adding
        if (!(await acquire(plan))) return;
        c = { state: "owned" };
      }
      if (plan.option_key && c.state === "unavailable") { await downloadOption(plan); return; }       // the panel itself proves what is offered
      if (c.state !== "owned" && c.state !== "download_or_acquire") {
        const paid = c.state === "paid_not_owned" || c.state === "discounted";
        banner(paid ? "Paid asset: purchasing is not supported by FabBridge." : "This listing cannot be downloaded here.", "bad");
        await send({ type: "download_failed", request_id: plan.request_id, reason: c.state,
                     message: paid ? "Paid asset — purchase not supported by FabBridge" : `Cannot download this listing (${c.why}).` });
        return;
      }
      if (plan.option_key) { await downloadOption(plan); return; }            // FabBridge's user picked one option
      if (plan.legacy_label) {                                                // (older plan: pick by label; not used by current FabBridge)
        const a = P.findActions(document);
        await send({ type: "progress", request_id: plan.request_id, stage: "initiating" });
        await chrome.runtime.sendMessage({ cmd: "arm", request_id: plan.request_id, uid });
        a.download.click();
        await chooseInDialog(plan);
        return;
      }
      await readAndReport(plan.request_id);                                   // e.g. just added to the library: now read the options
    } finally {
      working = false;
      if (queued) { const q = queued; queued = null; run(q); }
    }
  }

  async function chooseInDialog(plan) {
    let dlg = null;
    for (let i = 0; i < 16 && !dlg; i++) { await sleep(250); dlg = P.findDialog(document); }
    if (!dlg) {                                   // no dialog: Fab started the download directly
      await send({ type: "progress", request_id: plan.request_id, stage: "no_dialog" });
      return;
    }
    const opts = P.dialogOptions(dlg);
    await send({ type: "progress", request_id: plan.request_id, stage: "options", options: opts.map((o) => o.label) });
    await send({ type: "progress", request_id: plan.request_id, stage: "selecting", label: plan.label });
    const want = plan.label ? P.pickOption(opts, plan.label) : null;
    if (!want) {
      banner(`In Fab's window choose “${plan.label}” and confirm. FabBridge picks the file up when the download finishes.`, "warn");
      await send({ type: "needs_user", request_id: plan.request_id, reason: "choose_format",
                   message: `Choose ${plan.label} in Fab's download window (options seen: ${opts.map((o) => o.label).join(", ") || "none"}).` });
      return;
    }
    want.el.click();
    await sleep(400);
    const confirm = P.findConfirm(P.findDialog(document) || dlg);
    if (confirm) confirm.click();
    await send({ type: "progress", request_id: plan.request_id, stage: "format_chosen", label: want.label });
  }

  let watcher = null;
  function waitForState(plan, wanted) {         // the user signs in themselves; continue when the page reaches a usable state
    if (watcher) watcher.disconnect();
    watcher = new MutationObserver(() => {
      if (wanted.includes(P.classify(document).state)) { watcher.disconnect(); watcher = null; run(plan); }
    });
    watcher.observe(document.body, { childList: true, subtree: true, attributes: true });
  }

  chrome.runtime.onMessage.addListener((m, _sender, reply) => {
    if (m && m.cmd === "start") run(m.plan);
    if (m && m.cmd === "snapshot") announce();
    if (m && m.cmd === "read_options") { if (working) queued = null; working = true; readAndReport(m.request_id).catch((e) => send({ type: "options_failed", request_id: m.request_id, reason: "error", message: String(e) })).finally(() => { working = false; if (queued) { const q = queued; queued = null; run(q); } }); }
    if (m && m.cmd === "ping") reply({ pong: true });
    if (m && m.cmd === "inspect") {                  // read-only: what FabBridge would see on this page (used by the popup)
      reply({ ...snapshot(), buttons: P.classify(document).texts });
    }
  });
  announce();
})();
