// Reading and operating Fab's listing page. Everything that depends on how Fab's page is built lives HERE, as small
// pure functions over a DOM root, so a Fab redesign means editing this one file (and the tests/fixtures), nothing else.
//
// Principles: identify controls by role / aria-label / visible text (never by generated class names), try several
// strategies, and when unsure return null so the caller can hand the step to the user instead of guessing.
// It never reads cookies or tokens, and it never presses anything that costs money or adds to the library.
(function (root) {
  const NEVER_CLICK = /\b(buy|purchase|checkout|check out|add to cart|pay|subscribe|get it now)\b|[$€£]\s?\d/i;
  const ACQUIRE = /^(add to (my )?library|claim|save to library)$/i;
  const text = (el) => ((el && (el.getAttribute("aria-label") || el.textContent)) || "").replace(/\s+/g, " ").trim();
  const visible = (el) => !!el && !el.hidden && el.getAttribute("aria-hidden") !== "true";
  const enabled = (el) => !!el && !el.disabled && el.getAttribute("aria-disabled") !== "true";

  function listingUid(url) {
    const m = /\/listings\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i.exec(url || "");
    return m ? m[1].toLowerCase() : null;
  }

  // The listing's side panel ("complementary"), where the Download / Add to library buttons live. Falls back to <main>.
  function panel(doc) {
    return doc.querySelector('aside, [role="complementary"]') || doc.querySelector("main") || doc.body;
  }

  function buttons(scope) {
    return Array.from(scope.querySelectorAll('button, [role="button"], a[role="button"]')).filter(visible);
  }

  function signedIn(doc) {
    const nav = doc.querySelector('nav, [role="navigation"]') || doc;
    return !buttons(nav).some((b) => /^sign in$/i.test(text(b)));
  }

  // -> {download, acquire, purchase, price}: elements (or null). `purchase` is only ever reported, never clicked.
  // A price is "Free" or an amount with a currency; a heading that merely starts with a digit ("1 additional file") is NOT a price.
  const PRICE_RE = /^(free|(from )?[$€£]\s?\d[\d.,]*.*|\d[\d.,]*\s?(usd|eur|gbp|[$€£]))$/i;
  function findActions(doc) {
    const out = { download: null, acquire: null, purchase: null, price: "" };
    const scope = panel(doc);                                  // real listings keep these in the side column (<aside>)
    for (const h of scope.querySelectorAll("h1,h2,h3,h4,[role=heading]")) {
      if (PRICE_RE.test(text(h))) { out.price = text(h); break; }
    }
    for (const b of buttons(scope)) {
      const t = text(b);
      if (/^download\b/i.test(t) && !NEVER_CLICK.test(t)) out.download = out.download || b;
      else if (ACQUIRE.test(t)) out.acquire = out.acquire || b;
      else if (NEVER_CLICK.test(t)) out.purchase = out.purchase || b;
    }
    return out;
  }

  // Format names the listing page shows ("Listing X includes the FBX format"), plus any plain "Included formats" list.
  function readFormats(doc) {
    const found = [];
    const add = (s) => { s = (s || "").trim(); if (s && !found.some((f) => f.toLowerCase() === s.toLowerCase())) found.push(s); };
    for (const el of doc.querySelectorAll("[aria-label]")) {
      const m = /includes the (.+?) format/i.exec(el.getAttribute("aria-label"));
      if (m) add(m[1]);
    }
    if (!found.length) {
      for (const h of doc.querySelectorAll("h1,h2,h3,h4,[role=heading]")) {
        if (/included formats/i.test(text(h))) {
          let n = h.nextElementSibling;
          for (let i = 0; n && i < 12; i++, n = n.nextElementSibling) {
            const t = text(n);
            if (t && t.length < 40) add(t);
          }
        }
      }
    }
    return found;
  }

  function listingType(doc) {
    const crumbs = Array.from(doc.querySelectorAll('nav[aria-label*="breadcrumb" i] a')).map(text).join(" ").toLowerCase();
    if (/material|texture/.test(crumbs)) return "material";
    if (/decal/.test(crumbs)) return "decal";
    if (/hdri/.test(crumbs)) return "hdri";
    if (/\b3d\b/.test(crumbs)) return "3d-model";
    return "";
  }

  function title(doc) {
    const h = (panel(doc).querySelector("h1,h2") || doc.querySelector("h1"));
    return text(h);
  }

  function seller(doc) {
    const a = doc.querySelector('a[href*="/sellers/"]');
    return a ? decodeURIComponent((a.getAttribute("href").split("/sellers/")[1] || "").split("?")[0]) : "";
  }

  // ---- the download dialog / menu that appears after pressing Download -------------------------------------------------
  function findDialog(doc) {
    // The page also carries hidden dialogs (the cookie preference centre is a role=dialog): only a rendered one counts, newest last.
    const shown = Array.from(doc.querySelectorAll('[role="dialog"], [aria-modal="true"], [role="menu"], [role="listbox"]'))
      .filter((d) => d.getClientRects().length > 0 && !/privacy|cookie/i.test(d.getAttribute("aria-label") || "") && !d.closest("#onetrust-consent-sdk, #ot-sdk-container"));
    return shown.length ? shown[shown.length - 1] : null;
  }

  // Candidate choices inside a dialog: radios, options, menu items, and buttons with short labels.
  function dialogOptions(dlg) {
    const els = Array.from(dlg.querySelectorAll('[role="radio"], [role="option"], [role="menuitem"], [role="menuitemradio"], input[type=radio], label, li, button, [role="button"]'));
    const seen = new Set(), out = [];
    for (const el of els) {
      let t = text(el);
      if (el.tagName === "INPUT") { const l = el.labels && el.labels[0]; t = text(l) || el.value || ""; }
      if (!t || t.length > 40 || !visible(el)) continue;
      if (/^(cancel|close|back|learn more|more info)$/i.test(t) || NEVER_CLICK.test(t)) continue;
      const k = t.toLowerCase();
      if (seen.has(k)) continue;
      seen.add(k);
      out.push({ label: t, el });
    }
    return out;
  }

  // Pick the option for the wanted label: exact, then word match. Never an engine-specific option unless asked for by name.
  function pickOption(options, wanted) {
    const w = (wanted || "").toLowerCase();
    if (!w) return null;
    const exact = options.find((o) => o.label.toLowerCase() === w);
    if (exact) return exact;
    const re = new RegExp("(^|[^a-z0-9])" + w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "([^a-z0-9]|$)", "i");
    return options.find((o) => re.test(o.label)) || null;
  }

  function findConfirm(dlg) {
    return buttons(dlg).find((b) => enabled(b) && /^(download|start download|confirm|continue|ok|get)$/i.test(text(b)) && !NEVER_CLICK.test(text(b))) || null;
  }

  // ---- what state is this listing in? (the safety-critical part: never "free" unless Fab says so, never pay) ------------
  // Returns {state, price, discount, why, texts}. state is one of:
  //   login_required | owned | free_not_owned | download_or_acquire | paid_not_owned | discounted | unknown_price | unavailable
  // Only "free_not_owned" may ever lead to pressing "Add to My Library", and only for the exact word "Free" with no sign of a
  // discount, no purchase button, and a button whose whole text is "Add to (My) Library". "owned" = a usable Download button
  // and nothing to acquire or buy. A missing price is NOT treated as free.
  function hasDiscount(doc) {
    const scope = panel(doc);
    if (scope.querySelector("s, del, strike, [style*='line-through']")) return true;
    return /(\d+\s?%\s?off|\bsale\b|\bwas\b\s*[$€£]|\bsave\s+\d+\s?%|limited[- ]time|discount)/i.test(text(scope));
  }

  // Real Fab: an asset already in the account shows a "Saved in My Library" heading in the side column and NO Download button when the
  // account's licence only covers a UEFN reference (Fab then says "This format is not included with a UEFN - Reference only license").
  function savedInLibrary(doc) {
    return Array.from(doc.querySelectorAll("h1,h2,h3,h4,[role=heading]")).some((h) => /^saved in (my )?library$/i.test(text(h)));
  }
  function licenseNote(doc) {
    const m = /this format is not included with an? [^.\n]*?licen[cs]e/i.exec((doc.body && doc.body.innerText) || "");
    return m ? m[0] : "";
  }

  function classify(doc, opts) {
    const a = findActions(doc);
    const price = (a.price || "").trim();
    const texts = buttons(panel(doc)).map(text).filter(Boolean).slice(0, 12);
    const out = (state, why) => ({ state, price, discount: hasDiscount(doc), why, texts });
    const signed = opts && "signedIn" in opts ? opts.signedIn : signedIn(doc);       // opts: for inspecting signed-out pages
    if (!signed) return out("login_required", "Fab shows a Sign in button");
    const dl = a.download && enabled(a.download);
    if (dl && !a.acquire && !a.purchase) return out("owned", "a Download button and nothing to add or buy");
    const free = /^free$/i.test(price);
    const paidPrice = !!price && !free && /[$€£]|\d/.test(price);
    if (a.purchase || paidPrice) return out(hasDiscount(doc) && free ? "discounted" : "paid_not_owned", "price or purchase button: " + (price || text(a.purchase)));
    if (free && hasDiscount(doc)) return out("discounted", "shows Free next to discount markers: not treated as free");
    if (dl && a.acquire && free && !hasDiscount(doc))        // both buttons: owned, or Download only works after adding? unknown
      return out("download_or_acquire", "Fab shows both Download and " + text(a.acquire) + " on a free listing");
    if (a.acquire && free) {
      const exact = /^add to (my )?library$/i.test(text(a.acquire));
      return exact ? out("free_not_owned", "price is exactly Free and the button reads: " + text(a.acquire))
                   : out("unavailable", "the acquire button has unexpected text: " + text(a.acquire));
    }
    if (a.acquire && !price) return out("unknown_price", "no price shown, so it is not assumed free");
    if (dl) return out("owned", "a Download button");
    if (savedInLibrary(doc)) return out("library_no_download", licenseNote(doc) || "it is saved in your library but Fab shows no Download button for it");
    return out("unavailable", "no recognisable Download / Add to Library / price on the page");
  }

  // The page's phase in plain words, for diagnostics and the extension's own waiting logic (it never decides what to press).
  //   loading | signed_out | free_not_in_library | in_library | paid | options_loading | options_available | unavailable
  function pageState(doc) {
    const busy = !!doc.querySelector('[aria-busy="true"], [role="progressbar"]');
    const c = classify(doc);
    let inline = [];
    try { inline = readOptions(doc.body).filter((o) => o.control && o.filename); } catch (e) {}
    const phase = !doc.body ? "loading"
      : c.state === "login_required" ? "signed_out"
      : inline.length ? "options_available"
      : busy && c.state === "unavailable" ? "loading"
      : c.state === "owned" || c.state === "download_or_acquire" ? "in_library"
      : c.state === "free_not_owned" ? "free_not_in_library"
      : c.state === "paid_not_owned" || c.state === "discounted" ? "paid"
      : c.state === "library_no_download" ? "in_library_no_files"
      : c.state === "unavailable" ? (buttons(doc.body).length ? "unavailable" : "loading") : c.state;
    return { phase, state: c.state, why: c.why, price: c.price, inline: inline.length, busy };
  }

  function safeToAcquire(doc) {
    const c = classify(doc), a = findActions(doc);
    return (c.state === "free_not_owned" || c.state === "download_or_acquire") && !!a.acquire && !a.purchase && !c.discount && !NEVER_CLICK.test(text(a.acquire));
  }


  // ---- the download panel: every format x quality row Fab offers, read from the DOM -----------------------------------------
  // Nothing here assumes a layout. A row is whatever small container holds exactly one file size ("58.09 MB") and a clickable
  // control; its quality label, filename and format are found from the visible text, aria-labels and the headings above it.
  const SIZE_RE = /(\d+(?:[.,]\d+)?)\s?(B|KB|MB|GB|TB|KiB|MiB|GiB)\b/i;
  const EXT = "(?:zip|7z|rar|fbx|obj|glb|gltf|usd[zac]?|abc|exr|hdr|blend|uasset|ztl|zpr|png|jpe?g|tiff?|bin|unitypackage)";
  const FILE_WHOLE = new RegExp('^([^\\\\/:*?"<>|]+\\.' + EXT + ')$', "i");              // a text node that IS a filename (spaces allowed)
  const FILE_TOKEN = new RegExp('([^\\s\\\\/:*?"<>|]+\\.' + EXT + ')(?![\\w])', "i");     // a filename inside longer text
  const QUALITY_RE = /\b(raw|original|source|ultra|high|medium|low|preview|lod\s?\d+|\d+\s?k|\d+\s?px)\b/i;
  const FORMAT_WORDS = [["fbx", "FBX"], ["glb", "GLB"], ["gltf", "GLTF"], ["usdz", "USDZ"], ["usdc", "USDC"], ["usda", "USDA"], ["usd", "USD"],
    ["obj", "OBJ"], ["alembic", "Alembic"], ["abc", "Alembic"], ["zbrush", "ZBrush"], ["z-brush", "ZBrush"], ["unreal engine", "Unreal Engine"],
    ["unreal", "Unreal Engine"], ["unity", "Unity"], ["blender", "Blender"], ["texture set", "Texture Set"], ["textures", "Texture Set"],
    ["additional files", "Additional Files"], ["converted files", "Converted Files"], ["source", "Source"]];
  const UNITS = { b: 1, kb: 1e3, mb: 1e6, gb: 1e9, tb: 1e12, kib: 1024, mib: 1024 ** 2, gib: 1024 ** 3 };

  function sizeBytes(t) {
    const m = SIZE_RE.exec(t || "");
    return m ? Math.round(parseFloat(m[1].replace(",", ".")) * UNITS[m[2].toLowerCase()]) : 0;
  }
  function formatName(t) {
    const x = (t || "").toLowerCase().replace(/\s+/g, " ").trim();
    if (!x || x.length > 40) return "";
    for (const [w, label] of FORMAT_WORDS) if (x === w || new RegExp("(^|[^a-z0-9])" + w + "([^a-z0-9]|$)").test(x)) return label;
    return "";
  }
  const CONTROL_SEL = 'button, a[href], [role="button"], [role="menuitem"], [role="radio"], [role="option"], input[type="radio"], input[type="checkbox"]';

  function leafTexts(el) {
    const out = [], w = (el.ownerDocument || document).createTreeWalker(el, 4);   // 4 = NodeFilter.SHOW_TEXT
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const t = n.nodeValue.replace(/\s+/g, " ").trim();
      if (t && !(n.parentElement && /^(script|style)$/i.test(n.parentElement.tagName))) out.push({ t, el: n.parentElement });
    }
    return out;
  }

  function sizeCount(n) { return leafTexts(n).filter((x) => SIZE_RE.test(x.t) && x.t.length < 24).length; }

  // One row per file size shown: the lowest container holding that size AND a clickable control, widened by up to two levels while
  // it still holds only that one size and stays small (labels and filenames often sit in sibling cells of the control).
  function rowsOf(root) {
    const sizes = leafTexts(root).filter((x) => SIZE_RE.test(x.t) && x.t.length < 24).map((x) => x.el);
    const rows = [];
    for (const s of sizes) {
      let row = null;
      for (let n = s; n && root.contains(n); n = n.parentElement) {
        if (sizeCount(n) > 1) break;
        if ((n.matches && n.matches(CONTROL_SEL)) || n.querySelector(CONTROL_SEL)) { row = n; break; }
      }
      if (!row) row = s.parentElement || s;
      const item = row.closest && row.closest('li, tr, [role="row"], [role="listitem"]');      // a list item / table row IS the row when it holds one size
      if (item && root.contains(item) && sizeCount(item) === 1 && text(item).length <= 400) row = item;
      else for (let i = 0; i < 2; i++) {
        const p = row.parentElement;
        if (!p || !root.contains(p) || sizeCount(p) !== 1 || text(p).length > 200) break;
        row = p;
      }
      if (!rows.includes(row)) rows.push(row);
    }
    return rows;
  }

  function nearestFormat(row, root) {
    for (let n = row; n && n !== root.parentElement; n = n.parentElement) {
      for (let sib = n.previousElementSibling, hops = 0; sib && hops < 6; sib = sib.previousElementSibling, hops++) {
        const own = formatName(text(sib));
        if (own) return own;
        const h = sib.querySelector && sib.querySelector("h1,h2,h3,h4,h5,h6,[role=heading],summary,legend,[role=tab]");
        if (h && formatName(text(h))) return formatName(text(h));
      }
      const lab = n.getAttribute && (n.getAttribute("aria-label") || n.getAttribute("data-format") || "");
      if (lab && formatName(lab)) return formatName(lab);
    }
    const tab = root.querySelector('[role="tab"][aria-selected="true"]');
    return tab ? formatName(text(tab)) : "";
  }

  const GENERIC = new Set(["Converted Files", "Additional Files", "Source", "Unknown"]);
  const GEOMETRY_EXT = { fbx: "FBX", glb: "GLB", gltf: "GLTF", usdz: "USDZ", usdc: "USDC", usda: "USDA", usd: "USD", obj: "OBJ", abc: "Alembic" };
  const SUFFIX_QUALITY = [[/[_.-](raw|original)(?=[_.-]|$)/i, "Raw"], [/[_.-]high(?=[_.-]|$)/i, "High quality"],
    [/[_.-](mid|med|medium)(?=[_.-]|$)/i, "Medium quality"], [/[_.-]low(?=[_.-]|$)/i, "Low quality"]];

  // The format of one row, strongest evidence first: a heading inside the row, the row's own format badge, the file extension, an
  // "includes the X format" label inside the row, the download control's name, then whatever section the row sits under.
  function rowFormat(row, control, parts, filename, labelParts, root) {
    const own = row.querySelector && row.querySelector("h1,h2,h3,h4,h5,h6,[role=heading],summary,legend");
    const cands = [];
    if (own) cands.push(formatName(text(own)));
    cands.push(...parts.filter((t) => t.length <= 14).map(formatName).filter((f) => f && !GENERIC.has(f)).slice(0, 1));
    if (filename) cands.push(GEOMETRY_EXT[filename.split(".").pop().toLowerCase()] || "");
    for (const el of row.querySelectorAll("[aria-label]")) {
      const m = /includes the (.+?) form/i.exec(el.getAttribute("aria-label") || "");
      if (m) cands.push(formatName(m[1]));
    }
    if (control) cands.push(formatName((control.getAttribute("aria-label") || "").replace(/^download\s+/i, "").replace(/\s+asset$/i, "")));
    cands.push(nearestFormat(row, root), formatName(labelParts.join(" ")));
    const strong = cands.find((f) => f && !GENERIC.has(f));
    return strong || cands.find(Boolean) || "";
  }

  // -> [{key, format, quality, filename, size, size_bytes, original, availability, control}] (control is a live element, never sent)
  function readOptions(root) {
    const out = [], seen = {};
    for (const row of rowsOf(root)) {
      const parts = leafTexts(row).map((x) => x.t);
      const control = (row.matches && row.matches(CONTROL_SEL) ? row : null) || row.querySelector(CONTROL_SEL) || null;
      const rowText = parts.join(" ");
      const sizeText = (SIZE_RE.exec(rowText) || [""])[0];
      const attrs = [control && control.getAttribute("download"), control && control.getAttribute("title"), control && control.getAttribute("aria-label"),
                     row.getAttribute && row.getAttribute("title")].filter(Boolean).join(" ");
      const whole = parts.map((t) => FILE_WHOLE.exec(t)).find(Boolean);
      const fm = whole || FILE_TOKEN.exec(rowText) || FILE_TOKEN.exec(attrs);
      const filename = fm ? fm[1].trim() : "";
      const labelParts = parts.filter((t) => !SIZE_RE.test(t) && !(filename && t.includes(filename)) && !/^download$/i.test(t) && t.length < 60 && !(formatName(t) && !QUALITY_RE.test(t)));
      const qm = labelParts.map((t) => QUALITY_RE.exec(t)).find(Boolean);
      let quality = qm ? (labelParts.find((t) => QUALITY_RE.test(t)) || qm[0]) : "";
      if (!quality) {                                                       // Fab names the file _raw / _high / _mid / _low and shows no label for Raw
        const sq = SUFFIX_QUALITY.find(([re]) => re.test(filename));
        quality = sq ? sq[1] : (labelParts.filter((t) => !formatName(t))[0] || "");
      }
      let format = rowFormat(row, control, parts, filename, labelParts, root);
      if (!format) format = "Unknown";
      const disabled = !control || !enabled(control) || /unavailable|not available|expired|no longer/i.test(rowText);
      const loading = /processing|preparing|generating|queued|loading/i.test(rowText);
      let key = [format, quality, filename, sizeText].join("|").toLowerCase();
      seen[key] = (seen[key] || 0) + 1;
      if (seen[key] > 1) key += "#" + seen[key];
      out.push({ key, format, quality, filename, size: sizeText, unreal: /(^|[_.-])ue([_.-]|$)|unreal/i.test(filename), size_bytes: sizeBytes(sizeText), original: /\b(raw|original|source)\b/i.test(quality),
                 availability: loading ? "loading" : disabled ? "unavailable" : "available", control });
    }
    return out;
  }

  // Is the panel still filling in? (spinners, aria-busy, a "Loading" text and nothing readable yet)
  function panelBusy(root, optionCount) {
    if (root.querySelector('[aria-busy="true"], [role="progressbar"], progress')) return true;
    return optionCount === 0 && /loading|preparing|please wait/i.test(text(root));
  }

  // Compact structural outline of an element, for diagnosing a layout this code does not understand. No hrefs, no values.
  function outline(el, depth = 0, budget = { n: 500 }) {
    if (!el || budget.n-- <= 0 || depth > 14) return "";
    const tag = el.tagName.toLowerCase();
    if (/^(script|style|svg|path|img|picture|source)$/.test(tag)) return "  ".repeat(depth) + "<" + tag + ">\n";
    const attrs = ["role", "aria-label", "aria-selected", "aria-disabled", "aria-busy", "aria-expanded", "type", "title", "download", "data-testid"]
      .map((a) => (el.getAttribute(a) ? ` ${a}="${el.getAttribute(a).slice(0, 60)}"` : "")).join("");
    const own = Array.from(el.childNodes).filter((n) => n.nodeType === 3).map((n) => n.nodeValue.replace(/\s+/g, " ").trim()).filter(Boolean).join(" ").slice(0, 100);
    let s = "  ".repeat(depth) + "<" + tag + attrs + (el.disabled ? " disabled" : "") + ">" + (own ? " " + own : "") + "\n";
    for (const c of el.children) s += outline(c, depth + 1, budget);
    return s;
  }

  const api = { classify, pageState, savedInLibrary, licenseNote, safeToAcquire, hasDiscount, listingUid, panel, buttons, signedIn, findActions, readFormats, listingType, title, seller,
                findDialog, dialogOptions, pickOption, findConfirm, text, enabled, visible, NEVER_CLICK,
                readOptions, panelBusy, outline, sizeBytes, formatName, rowsOf, leafTexts, SIZE_RE };
  root.FabPage = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
