// One-click camera switcher (lane FIX item 11, Casey 2026-11-25: "make it easy to flip between devices"). A device chip
// shows the station's camera for a role (name + kind icon + live status); its menu lists every camera the station can
// use, present ones first. mode "bind": picking one switches the role through the audited replacement path
// (POST /api/cameras/switch; Test mode only, one confirm), then takes a test picture and shows it. mode "source":
// picking only tells the page (Inspect picture source, Cameras live view).
import { el, api, toast } from "/static/js/common.js";
import { can, needRole, confirmBox, dialog } from "/static/js/ui.js";

const ICON = {
  usb: '<path d="M9 3h6v5H9z"/><path d="M7 8h10v7a5 5 0 0 1-10 0z"/><path d="M12 20v2"/>',
  gige: '<rect x="3" y="6" width="18" height="12" rx="1.5"/><path d="M7 18v-4h2v-2h6v2h2v4"/>',
  ip: '<path d="M4 7h16v4a8 8 0 0 1-16 0z"/><circle cx="12" cy="11" r="2.5"/><path d="M8 21h8"/>',
  insight: '<rect x="3" y="5" width="13" height="14" rx="2"/><circle cx="9.5" cy="12" r="3"/><path d="M16 9l5-2v10l-5-2"/>',
  folder: '<path d="M3 6h6l2 2h10v11H3z"/>',
  test: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 15l3-3 2 2 3-4"/>',
  camera: '<rect x="3" y="7" width="13" height="10" rx="1.5"/><circle cx="9.5" cy="12" r="2.5"/><path d="M16 10l5-2v8l-5-2"/>',
};
const KIND_TEXT = { usb: "USB", gige: "GigE", ip: "IP", insight: "In-Sight", folder: "folder", test: "test", camera: "camera" };

function icon(kind) {
  const s = el("span", { class: "dev-ico", "aria-hidden": "true" });
  s.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + (ICON[kind] || ICON.camera) + "</svg>";
  return s;
}

let styled = false;
function style() {
  if (styled) return;
  styled = true;
  document.head.appendChild(el("style", {}, `
.dev-pick { position: relative; display: inline-flex; min-width: 0; }
.dev-chip { display: inline-flex; align-items: center; gap: 6px; max-width: 260px; min-height: 34px; padding: 3px 10px 3px 8px; border: 1px solid var(--line, #3a4350);
  border-radius: 17px; background: var(--panel-2, #222a33); color: var(--text, #e6e9ee); font: inherit; font-size: 13px; cursor: pointer; }
.dev-chip:hover { border-color: var(--accent, #3b8ee8); }
.dev-chip .dev-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }
.dev-chip .dev-caret { opacity: .7; font-size: 10px; }
.dev-dot { width: 9px; height: 9px; border-radius: 50%; flex: 0 0 auto; background: var(--muted, #8a94a3); }
.dev-dot.ready, .dev-dot.bound { background: var(--ok, #25b05a); }
.dev-dot.held { background: var(--warn, #e0a020); }
.dev-dot.absent, .dev-dot.lost, .dev-dot.offline { background: var(--ng, #e04848); }
.dev-chip.held { border-color: var(--warn, #e0a020); }
.dev-chip.lost { border-color: var(--ng, #e04848); }
.dev-chip.absent, .dev-chip.offline { border-color: var(--ng, #e04848); }
.dev-menu { position: absolute; z-index: 60; top: calc(100% + 4px); left: 0; min-width: 320px; max-width: min(460px, 92vw); max-height: 60vh; overflow: auto;
  background: var(--panel, #1b2129); border: 1px solid var(--line, #3a4350); border-radius: 8px; box-shadow: 0 8px 24px rgba(0,0,0,.45); padding: 4px; }
.dev-menu .dev-head { padding: 6px 8px; font-size: 12px; color: var(--muted, #8a94a3); }
.dev-item { display: grid; grid-template-columns: 22px 10px minmax(0, 1fr) auto; gap: 8px; align-items: center; width: 100%; min-height: 44px; padding: 6px 8px;
  border: 0; border-radius: 6px; background: transparent; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.dev-item:hover:not(:disabled) { background: var(--sel, #2a3646); }
.dev-item:disabled { opacity: .55; cursor: not-allowed; }
.dev-item.cur { outline: 1px solid var(--accent, #3b8ee8); }
.dev-item .dev-t { min-width: 0; }
.dev-item .dev-t b { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; }
.dev-item .dev-t small { display: block; color: var(--muted, #8a94a3); font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dev-item .dev-k { font-size: 11px; color: var(--muted, #8a94a3); }
.dev-menu .dev-foot { display: flex; justify-content: flex-end; padding: 6px 4px 2px; border-top: 1px solid var(--line, #3a4350); margin-top: 4px; }
.dev-dot.unchecked { background: var(--warn, #e0a020); }
.dev-shot img { display: block; max-width: min(720px, 86vw); max-height: 60vh; margin: 0 auto; }
`));
}

export function devicePicker({ role = "main", mode = "bind", serial = null, onPick = null, onSwitched = null } = {}) {
  style();
  let state = null, menu = null, selected = serial, busy = false;
  const chip = el("button", { class: "dev-chip", type: "button", "aria-haspopup": "listbox", title: "Camera - click to switch" });
  const root = el("div", { class: "dev-pick" }, chip);

  const current = () => {
    if (!state) return null;
    if (mode === "bind") {
      const r = (state.roles || []).find((x) => x.role === role);
      if (!r) return null;
      return (state.devices || []).find((d) => d.serial === r.serial) || { serial: r.serial, name: r.name || r.serial, kind: r.kind, status: r.status || "absent", status_text: r.status_text || "" };
    }
    return (state.devices || []).find((d) => d.serial === selected) || null;
  };

  function draw() {
    const c = current();
    chip.className = "dev-chip " + (c ? c.status : "absent");
    chip.title = c ? (mode === "bind" ? "Camera " + role + ": " : "Picture source: ") + c.name + " (" + c.serial + ") - " + c.status_text + ". Click to switch." : "No camera - click to pick one";
    chip.replaceChildren(icon(c ? c.kind : "camera"), el("span", { class: "dev-dot " + (c ? c.status : "absent") }),
      el("span", { class: "dev-name" }, c ? c.name : (mode === "bind" ? "No camera for " + role : "Pick a camera")), el("span", { class: "dev-caret" }, "\u25BE"));
  }

  function close() { if (menu) { menu.remove(); menu = null; document.removeEventListener("mousedown", outside, true); document.removeEventListener("keydown", esc, true); } }
  const outside = (e) => { if (menu && !root.contains(e.target)) close(); };
  const esc = (e) => { if (e.key === "Escape") { e.stopPropagation(); close(); } };

  async function open() {
    if (menu) { close(); return; }
    await refresh();
    const c = current();
    const engineer = can("engineer");
    const head = mode === "bind"
      ? (state.mode !== "test" ? "Production: switching cameras is refused. Put the station in Test mode first." : engineer ? "Camera for role " + role + " - pick one to switch (recorded in the audit trail):" : needRole("engineer"))
      : "Picture source:";
    menu = el("div", { class: "dev-menu", role: "listbox", "aria-label": "Cameras" }, el("div", { class: "dev-head" }, head),
      (state.devices || []).map((d) => {
        const why = !d.present && d.status !== "unchecked" ? "Not connected: plug it in or power it, then press Look again" : d.status === "held" ? "In use by another program on this PC: close that program first" :
          mode === "bind" && state.mode !== "test" ? "Production: switching is refused" : mode === "bind" && !engineer ? needRole("engineer") : "";
        const b = el("button", { class: "dev-item" + (c && c.serial === d.serial ? " cur" : ""), type: "button", role: "option", "aria-selected": c && c.serial === d.serial ? "true" : "false",
          title: why || d.name + " (" + d.serial + ")", disabled: why ? true : null },
          icon(d.kind), el("span", { class: "dev-dot " + d.status }),
          el("span", { class: "dev-t" }, el("b", {}, d.name), el("small", {}, d.status_text + (d.size ? "  -  " + d.size : "") + "  -  " + d.serial)),
          el("span", { class: "dev-k" }, KIND_TEXT[d.kind] || d.kind));
        b.addEventListener("click", () => { close(); pick(d); });
        return b;
      }),
      // QA4: a camera missed by an old look (or plugged in since) can be looked for again from here (about 3 s);
      // Test mode only: on the live PC a USB look has once reported the bound cameras as gone (station NOT READY 2001)
      can("technician") && state.mode === "test" ? el("div", { class: "dev-foot" }, lookAgain()) : null);
    root.appendChild(menu);
    // QA3: a column with overflow hidden (Inspect) cut the menu: place it fixed under the chip, inside the window
    const cr = chip.getBoundingClientRect();
    Object.assign(menu.style, { position: "fixed", top: Math.round(cr.bottom + 4) + "px", left: "0px" });
    const mw = menu.offsetWidth, mh = menu.offsetHeight;
    const left = Math.max(8, Math.min(cr.left, innerWidth - mw - 8));
    const top = cr.bottom + 4 + mh > innerHeight - 8 && cr.top - 4 - mh > 8 ? cr.top - 4 - mh : cr.bottom + 4;
    Object.assign(menu.style, { left: Math.round(left) + "px", top: Math.round(top) + "px" });
    document.addEventListener("mousedown", outside, true);
    document.addEventListener("keydown", esc, true);
  }

  function lookAgain() {
    const b = el("button", { class: "btn dev-look", type: "button", title: "Look for every connected camera again (about 3 s)" }, "Look again");
    b.addEventListener("click", async (e) => {
      e.stopPropagation();
      b.disabled = true; b.textContent = "Looking...";
      try { await api("POST", "/api/cameras/discover", {}); } catch (err) { /* api() showed the reason */ }
      close(); await open();
    });
    return b;
  }

  async function pick(d) {
    const c = current();
    if (mode !== "bind") { selected = d.serial; draw(); if (onPick) onPick(d); return; }
    if (c && c.serial === d.serial) return;
    if (busy) return;
    if (!(await confirmBox("Switch camera", "Use " + d.name + " for role " + role + (c ? " instead of " + c.name : "") + "? The binding starts PENDING (Test mode); the next inspection writes the program's settings or the camera's station default.", "Switch to " + d.name))) return;
    busy = true;
    chip.disabled = true;
    const t0 = performance.now();
    try {
      const r = await api("POST", "/api/cameras/switch", { serial: d.serial, role });
      window.dispatchEvent(new CustomEvent("clcv:cameras"));
      await refresh();
      toast("Role " + role + " now uses " + d.name + " (" + r.state + ")", "ok");
      if (onSwitched) onSwitched(r, d);
      await testPicture(d, performance.now() - t0);
    } catch (err) { /* api() showed the reason (Production: refused) */ }
    finally { busy = false; chip.disabled = false; }
  }

  async function testPicture(d, switchMs) {
    const t1 = performance.now();
    const res = await fetch("/api/cameras/snapshot/" + encodeURIComponent(d.serial) + ".jpg", { cache: "no-store" });
    if (!res.ok) {
      const b = await res.json().catch(() => ({}));
      toast(b.message || ("No test picture (HTTP " + res.status + ")"), "error", b.action || "");
      return;
    }
    const url = URL.createObjectURL(await res.blob());
    const dlg = dialog("Test picture - " + d.name, el("div", { class: "stack dev-shot" },
      el("img", { src: url, alt: "Test picture from " + d.name }),
      el("div", { class: "small muted" }, "Switched in " + Math.round(switchMs) + " ms, picture in " + Math.round(performance.now() - t1) + " ms  -  " +
        (res.headers.get("X-Frame-Size") || "") + "  -  " + d.serial)), []);
    dlg.addEventListener("close", () => URL.revokeObjectURL(url));
  }

  async function refresh() {
    try { state = await api("GET", "/api/cameras/devices", undefined, { quiet: true }); }
    catch (err) { state = state || { roles: [], devices: [], mode: null }; }
    if (mode === "source" && !selected) {
      const r = (state.roles || []).find((x) => x.role === role);
      const first = (state.devices || []).find((d) => d.present);
      selected = r ? r.serial : first ? first.serial : null;
      if (selected && onPick) onPick((state.devices || []).find((d) => d.serial === selected) || { serial: selected });
    }
    draw();
    return state;
  }

  chip.addEventListener("click", open);
  window.addEventListener("clcv:cameras", () => { if (!busy) refresh(); });
  draw();
  refresh();
  return { el: root, refresh, get serial() { return mode === "bind" ? (current() || {}).serial : selected; } };
}
