// Run-screen station controls (lead, night of 2026-11-23): automatic trigger on part placement and part
// identification among a test set of programs (white / black arch liner). Mounted by page-run.js into #rb-extras;
// page-run.js forwards every station status (it carries auto_trigger and test_set) to update().
import { el, api, toast, progNo, progRev } from "/static/js/common.js";
import { confirmBox } from "/static/js/ui.js";

const RANK = { operator: 0, technician: 1, engineer: 2, quality: 3, admin: 4 };
function role() {
  const m = document.cookie.match(/(?:^|;\s*)clcv_user=([^;]*)/);
  if (!m) return "operator";
  const v = decodeURIComponent(m[1]).replace(/^"|"$/g, "");
  return (v.split("|")[1] || "operator").toLowerCase();
}
const atLeast = (r) => (RANK[role()] ?? 0) >= (RANK[r] ?? 9);

const STATE_TEXT = {
  off: "Off",
  no_reference: "Teach the empty holder",
  empty: "Waiting for a part",
  settling: "Part placed - hold still",
  inspecting: "Inspecting...",
  waiting_removal: "Take the part out",
  paused: "Paused",
  error: "Camera problem",
};
const STATE_KIND = { empty: "ok", settling: "warn", inspecting: "info", waiting_removal: "info", error: "ng",
  no_reference: "warn" };

function injectStyle() {
  if (document.getElementById("rx-style")) return;
  const css = [
    // own row under the Trigger: next to it the controls squeezed the Trigger to a sliver at 1366 px (night 2)
    ".run-bar .rb-trig { flex-wrap: wrap; } .run-bar #rb-extras { flex: 1 1 100%; }",
    ".rx { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; width: 100%; }",
    ".rx-auto { display: inline-flex; align-items: center; gap: 8px; border: 1px solid var(--line); border-radius: var(--radius);",
    "  padding: 4px 6px 4px 4px; background: var(--panel-2); }",
    ".rx-switch { min-width: 74px; font-weight: 700; white-space: nowrap; }",
    ".rx-auto .btn.small { white-space: nowrap; }",
    ".rx-switch[aria-pressed='true'] { background: var(--accent); color: #fff; border-color: var(--accent); }",
    ".rx-dot { width: 10px; height: 10px; border-radius: 50%; background: var(--idle); flex: none; }",
    ".rx-dot.ok { background: var(--ok); } .rx-dot.warn { background: var(--warn); }",
    ".rx-dot.info { background: var(--info); animation: rx-pulse 1s infinite; } .rx-dot.ng { background: var(--ng); }",
    "@keyframes rx-pulse { 50% { opacity: .35; } }",
    ".rx-state { font-size: 13px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; flex: 1 1 auto; }",
    ".rx-auto { flex: 1 1 auto; min-width: 0; }",
    ".rx-ident { border: 1px solid var(--line); border-radius: var(--radius); padding: 6px 10px; background: var(--panel-2);",
    "  color: var(--text); cursor: pointer; font-size: 13px; white-space: nowrap; }",
    ".rx-ident.on { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }",
    "dialog.rx-dlg { border: 1px solid var(--line); border-radius: var(--radius); background: var(--panel); color: var(--text);",
    "  min-width: 360px; max-width: 520px; padding: 16px; }",
    "dialog.rx-dlg::backdrop { background: rgba(0,0,0,.5); }",
    ".rx-dlg h3 { margin: 0 0 8px; } .rx-dlg label { display: flex; gap: 8px; align-items: center; padding: 6px 0; }",
    ".rx-dlg .rx-row { display: flex; gap: 8px; justify-content: flex-end; margin-top: 12px; }",
  ].join("\n");
  document.head.appendChild(el("style", { id: "rx-style" }, css));
}

function locked(btn, why) {
  btn.setAttribute("aria-disabled", "true");
  btn.classList.add("locked");
  btn.title = why;
  btn.addEventListener("click", (e) => { e.preventDefault(); toast(why, "warn"); });
  return btn;
}

async function call(method, url, body, ok) {
  try {
    const r = await api(method, url, body);
    if (ok) toast(ok, "ok");
    return r;
  } catch (err) {
    toast((err && (err.message || err.detail)) || String(err), "ng");
    return null;
  }
}

export function mountRunExtras(slot, { onChange } = {}) {
  if (!slot) return { update() {} };
  injectStyle();
  let last = { auto: null, set: null, mode: "test", busy: false };
  let programs = null;

  async function loadPrograms() {
    try { programs = (await api("GET", "/api/programs", undefined, { quiet: true })).items || []; } catch (_) { programs = []; }
    return programs;
  }

  function autoBlock(a, mode, busy) {
    if (!a || !a.available) return null;
    const on = !!a.enabled;
    const tech = atLeast("technician");
    const sw = el("button", { type: "button", class: "btn rx-switch", "aria-pressed": String(on),
      title: "Inspect automatically when a part is put in the holder and is still (Test mode)" }, on ? "Auto ON" : "Auto");
    if (!tech) locked(sw, "Sign in as Technician to switch the automatic trigger.");
    else if (mode !== "test") locked(sw, "The automatic trigger works in Test mode only; in Production the PLC triggers.");
    else sw.addEventListener("click", async () => {
      if (!on && !a.reference) { toast("Teach the empty holder first: take the part out, then press 'Teach empty'.", "warn"); return; }
      const r = await call("POST", "/api/station/auto-trigger", { enabled: !on });
      if (r) { last.auto = r; render(); if (onChange) onChange(); }
    });
    const teach = el("button", { type: "button", class: "btn small", title: "Take a picture of the empty holder: it tells 'part' from 'no part'" }, "Teach empty");
    if (!tech) locked(teach, "Sign in as Technician to teach the empty holder.");
    else if (busy) locked(teach, "An inspection is running.");
    else teach.addEventListener("click", async () => {
      const go = await confirmBox("Teach the empty holder", "Take the part out of the holder and keep hands out of the " +
        "picture, then press Teach.", "Teach", "Cancel");
      if (!go) return;
      const r = await call("POST", "/api/station/auto-trigger/reference", undefined, "Empty holder taught.");
      if (r) { last.auto = r; render(); }
    });
    const state = on ? a.state : (a.reference ? "off" : "no_reference");
    const text = (a.message && (a.state === "error" || !on)) ? a.message : (STATE_TEXT[state] || state);
    return el("div", { class: "rx-auto", title: a.reference_at ? "Empty holder taught " + a.reference_at : "" },
      sw, el("span", { class: "rx-dot " + (on ? (STATE_KIND[a.state] || "") : ""), "aria-hidden": "true" }),
      el("span", { class: "rx-state", id: "rx-state" }, text + (on && a.inspections ? "  (" + a.inspections + ")" : "")),
      teach);
  }

  function identBlock(s, mode) {
    if (!s) return null;
    const on = !!s.enabled && (s.programs || []).length >= 2;
    const names = (s.programs || []).map((p) => progNo(p.number)).join(" + ");
    const b = el("button", { type: "button", class: "rx-ident" + (on ? " on" : ""),
      title: "Tell the parts apart: each part is judged by the program that recognises it (Test mode)" },
      on ? "Identify: " + names : "Identify part: off");
    if (!atLeast("engineer")) return locked(b, "Sign in as Engineer to choose the programs to tell apart.");
    if (mode !== "test") return locked(b, "Telling parts apart works in Test mode only.");
    b.addEventListener("click", () => openDialog(s));
    return b;
  }

  async function openDialog(s) {
    const list = programs || await loadPrograms();
    const chosen = new Map((s.programs || []).map((p) => [p.number, p.revision]));
    const dlg = el("dialog", { class: "rx-dlg" });
    const enabled = el("input", { type: "checkbox" });
    enabled.checked = !!s.enabled;
    const rows = list.filter((p) => p.state !== "retired").map((p) => {
      const cb = el("input", { type: "checkbox", value: String(p.number) });
      cb.checked = chosen.has(p.number);
      cb.dataset.revision = String(chosen.get(p.number) || p.revision);
      return el("label", {}, cb, progRev(p.number, chosen.get(p.number) || p.revision) + "  " + (p.name || ""));
    });
    const save = el("button", { type: "button", class: "btn primary" }, "Save");
    const cancel = el("button", { type: "button", class: "btn" }, "Cancel");
    cancel.addEventListener("click", () => dlg.close());
    save.addEventListener("click", async () => {
      const picked = [...dlg.querySelectorAll("input[type=checkbox][value]")].filter((c) => c.checked)
        .map((c) => ({ number: Number(c.value), revision: Number(c.dataset.revision) }));
      if (enabled.checked && picked.length < 2) { toast("Pick at least two programs, e.g. the white and the black part.", "warn"); return; }
      const r = await call("PUT", "/api/station/test-set", { enabled: enabled.checked, programs: picked },
        enabled.checked ? "The station now tells these parts apart." : "Part identification is off.");
      if (r) { last.set = r; dlg.close(); render(); if (onChange) onChange(); }
    });
    dlg.append(el("h3", {}, "Tell the parts apart"),
      el("p", { class: "small muted" }, "Each part is judged by the program that recognises it. Test mode only; results stay TEST."),
      el("label", {}, enabled, el("b", {}, "On")), ...rows, el("div", { class: "rx-row" }, cancel, save));
    dlg.addEventListener("close", () => dlg.remove());
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  function render() {
    slot.replaceChildren();
    const wrap = el("div", { class: "rx" });
    const a = autoBlock(last.auto, last.mode, last.busy);
    const i = identBlock(last.set, last.mode);
    if (a) wrap.appendChild(a);
    if (i) wrap.appendChild(i);
    if (wrap.childNodes.length) slot.appendChild(wrap);
  }

  // first paint from the API (the station status may not be in yet)
  Promise.all([api("GET", "/api/station/auto-trigger", undefined, { quiet: true }).catch(() => null),
    api("GET", "/api/station/test-set", undefined, { quiet: true }).catch(() => null)]).then(([a, s]) => {
    if (a && last.auto === null) last.auto = a;
    if (s && s.available && last.set === null) last.set = s;
    render();
  });

  return {
    update(status) {
      if (!status) return;
      const a = status.auto_trigger;
      const s = status.test_set;
      const before = JSON.stringify([last.auto && [last.auto.enabled, last.auto.state, last.auto.message, last.auto.inspections, last.auto.reference],
        last.set && [last.set.enabled, (last.set.programs || []).length], last.mode, last.busy]);
      if (a) last.auto = a;
      if (s) last.set = { ...(last.set || {}), ...s, available: true };
      last.mode = status.mode || last.mode;
      last.busy = !!status.busy;
      const after = JSON.stringify([last.auto && [last.auto.enabled, last.auto.state, last.auto.message, last.auto.inspections, last.auto.reference],
        last.set && [last.set.enabled, (last.set.programs || []).length], last.mode, last.busy]);
      if (before !== after) render();
    },
  };
}

// mounted by itself once the Run screen is built (page-run.js imports this module and fires clcv:run-ready)
window.addEventListener("clcv:run-ready", () => {
  const slot = document.getElementById("rb-extras");
  if (!slot || slot.dataset.rx) return;
  slot.dataset.rx = "1";
  const extras = mountRunExtras(slot);
  window.addEventListener("clcv:station", (e) => extras.update(e.detail));   // the Run page's own answers
  window.addEventListener("clcv:status", (e) => extras.update(e.detail));    // live station status events
});
