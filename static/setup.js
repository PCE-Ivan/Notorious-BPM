// ------------------------------------------------------- optional features --
// The setup step for the two optional tools (ffmpeg, Chromaprint's fpcalc):
// offered once on first launch -- after the welcome window, never on top of
// it -- and any time from Tools ▸ Optional Features… or the About box. The
// app downloads, checks and installs them into its own folder; see
// components.py for what's verified before anything runs.
let setupInstalling = false;

function renderSetupList(data) {
  const rows = (data.components || []).map((c) => {
    let state;
    if (c.installed) {
      state = `<span class="setup-state setup-ok">✓ Ready${c.source === "system" ? " (already on this Mac)" : ""}</span>`;
    } else if (c.can_install) {
      state = `<label class="setup-pick"><input type="checkbox" data-name="${escapeHtml(c.name)}" checked> Install · about ${c.approx_mb} MB</label>`;
    } else {
      state = `<span class="setup-state">Not available on this Mac</span>`;
    }
    return `<div class="setup-row">
      <div class="setup-what"><b>${escapeHtml(c.label)}</b><div class="dup-summary-note">${escapeHtml(c.features)}</div></div>
      <div class="setup-how">${state}</div>
    </div>`;
  });
  el("setup-list").innerHTML = rows.join("");
  const anyToInstall = (data.components || []).some((c) => c.can_install);
  el("setup-install").classList.toggle("hidden", !anyToInstall);
  el("setup-later").textContent = anyToInstall ? "Not now" : "Close";
}

async function openComponentsSetup({ auto = false } = {}) {
  let data;
  try {
    data = await api("/components");
  } catch (e) {
    showToast(`Couldn't check the optional features: ${e.message}`, { kind: "error" });
    return;
  }
  renderSetupList(data);
  if (!setupInstalling) el("setup-status").textContent = "";
  el("setup-backdrop").classList.remove("hidden");
  if (auto) api("/components/seen", { method: "POST" }).catch(() => {});
}

el("setup-install").addEventListener("click", async () => {
  const names = [...document.querySelectorAll("#setup-list input[type=checkbox]:checked")].map((cb) => cb.dataset.name);
  if (!names.length || setupInstalling) return;
  const btn = el("setup-install");
  const status = el("setup-status");
  setupInstalling = true;
  btn.disabled = true;
  status.textContent = "Starting…";
  try {
    const started = await api("/components/install", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ names }),
    });
    if (!started.started) {
      status.textContent = started.error === "Already running" ? "Already installing…" : started.error;
      return;
    }
    const s = await pollProgress("/components/progress", (st) => {
      const label = st.current === "fpcalc" ? "Chromaprint" : (st.current || "");
      if (st.phase === "check") status.textContent = `Checking ${label}…`;
      else if (st.total) status.textContent = `Downloading ${label}… ${(st.done / 1048576).toFixed(1)} of ${(st.total / 1048576).toFixed(1)} MB`;
      else status.textContent = label ? `Downloading ${label}…` : "Working…";
      return st.running;
    }, { intervalMs: 400 });
    renderSetupList(await api("/components"));
    if (s.cancelled) { status.textContent = "Cancelled."; return; }
    if (s.error) { status.textContent = `Setup didn't finish: ${s.error}`; return; }
    const failed = Object.values(s.result || {}).filter((r) => !r.ok);
    status.textContent = failed.length
      ? failed.map((r) => r.error).join(" ")
      : "All set — those features are ready to use.";
  } catch (e) {
    status.textContent = `Setup didn't finish: ${e.message}`;
  } finally {
    setupInstalling = false;
    btn.disabled = false;
  }
});

function closeComponentsSetup() {
  el("setup-backdrop").classList.add("hidden");  // an install in progress carries on; reopen to see it
}
el("setup-later").addEventListener("click", closeComponentsSetup);
el("setup-close").addEventListener("click", closeComponentsSetup);
el("setup-backdrop").addEventListener("click", (e) => { if (e.target.id === "setup-backdrop") closeComponentsSetup(); });
el("about-optional-features").addEventListener("click", () => {
  el("about-backdrop").classList.add("hidden");
  openComponentsSetup();
});
if (typeof makeModalAccessible === "function") makeModalAccessible(el("setup-backdrop"));

// First launch: offered once, where it can install and something's missing.
// Waits for the welcome window (or anything else open) to be closed first.
(function offerSetupOnFirstLaunch() {
  let tries = 0;
  const attempt = async () => {
    tries += 1;
    if (document.querySelector(".modal-backdrop:not(.hidden)")) {
      if (tries < 200) setTimeout(attempt, 3000);  // up to ~10 minutes
      return;
    }
    try {
      const data = await api("/components");
      if (data.prompt) openComponentsSetup({ auto: true });
    } catch (e) { /* not now */ }
  };
  setTimeout(attempt, 2500);
})();
