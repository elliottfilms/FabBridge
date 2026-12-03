chrome.runtime.sendMessage({ cmd: "status" }, (r) => {
  const s = document.getElementById("s");
  if (!r) { s.textContent = "No answer from the extension."; return; }
  s.innerHTML = r.appUp ? '<span class="ok">●</span> Connected to the FabBridge app'
    : '<span class="bad">●</span> FabBridge app not connected (start it, then press a Download in FabBridge)';
  document.getElementById("l").textContent = (r.log || []).slice(-10).join("\n");
});
document.getElementById("i").onclick = async () => {
  const out = document.getElementById("r");
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  try {
    const r = await chrome.tabs.sendMessage(tab.id, { cmd: "inspect" });
    out.textContent = JSON.stringify({ state: r.state, why: r.why, price: r.price, discount: r.discount, signed_in: r.signed_in,
      formats: r.formats, buttons: r.buttons, listing_type: r.listing_type }, null, 1);
  } catch (e) { out.textContent = "Open a fab.com/listings/... page first. (" + e + ")"; }
};
