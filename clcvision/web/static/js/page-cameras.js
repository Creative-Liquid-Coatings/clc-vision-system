// Cameras: plug and play (new camera found / camera missing, polled every few seconds), drivers, network discovery,
// station bindings with life-cycle transitions, replacement wizard, snapshot preview, profile apply with read-back,
// and imaging health against the commissioning baseline.
import { el, api, badge, fmtNum, statusClass, toast, progRev } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, cardHead, table, kv, lamp, stateBadge, button, act, dialog, fmtAge, loading, confirmBox } from "/static/js/ui.js";
import { openLive, addNetworkCamera, modeText, openDiagnostics } from "/static/js/page-cameras-live.js";
import { addCameraCard, useOrMove } from "/static/js/page-cameras-add.js";
import { openPtzLink } from "/static/js/ptz-panel.js";

// PTZ cameras (lane PTZ2): their row gets "PTZ link..." (pictures from / moves with, ptz/links.json)
let ptzCams = new Set();
async function loadPtz() {
  try {
    const r = await api("GET", "/api/ptz/cameras", undefined, { quiet: true });
    const items = Array.isArray(r) ? r : (r.items || []);
    const s = new Set(items.filter((x) => x.ptz || x.can_move || x.via || x.linked).map((x) => x.serial));
    const l = await api("GET", "/api/ptz/links", undefined, { quiet: true }).catch(() => null);
    for (const [pic, lk] of Object.entries((l && l.links) || {})) { s.add(pic); if (lk && lk.controls) s.add(lk.controls); }
    const changed = s.size !== ptzCams.size || [...s].some((x) => !ptzCams.has(x));
    ptzCams = s;
    if (changed && ov) render();
  } catch (err) { /* no PTZ support on this station: no link buttons */ }
}

const root = document.getElementById("root");
const plugRoot = document.getElementById("plug");
const WATCH_MS = 3000;
let plug = null;
let plugKey = "";
let ov = null;
let discovered = null;
let health = [];
const TECH = () => can("technician");
const SOURCES = ["netcam", "insight", "folder"];       // cameras added by hand: removing them deletes their address
// "Add a camera" (Find cameras for every kind, manual add, Fix IP) on top of the page; it keeps its own state.
const addHost = addCameraCard(() => ({ bindings: (ov && ov.bindings) || [], required_roles: (ov && ov.required_roles) || [], station: ov && ov.station }), () => load());
const CAM_STATUS = { ok: ["OK", "ok"], "wrong-subnet": ["WARNING", "wrong subnet"], "in-use": ["BUSY", "in use"], "not-detected": ["FAULT", "not detected"], "weak-identity": ["WARNING", "weak identity"] };

function camStatus(s) {
  const [cls, text] = CAM_STATUS[s] || ["UNKNOWN", s || "?"];
  return el("span", { class: "badge " + statusClass(cls) }, text);
}

function cams() {
  const bySerial = new Map((ov.cameras || []).map((c) => [c.identity.serial, c]));
  for (const d of discovered || []) if (!bySerial.has(d.identity.serial)) bySerial.set(d.identity.serial, { ...d, binding: null });
  return [...bySerial.values()];
}
const camOf = (serial) => cams().find((c) => c.identity.serial === serial);
// night 2 QA: the bound camera's Live view needs the camera in the list AND connected; the reason says which
const liveOk = (serial) => !!camOf(serial) && camOf(serial).reachable !== false;
const liveWhy = (serial) => !camOf(serial) ? "Camera " + serial + " is not in the camera list: press Discover." :
  "Camera " + serial + " is not connected: plug it in (the banner above offers a new camera), or Replace...";

// QA3-B #15: the reason is asked in the app's own dialog (touch-friendly), not with window.prompt
function askReason(title, question, okLabel) {
  return new Promise((resolve) => {
    let answer = null;
    const box = el("textarea", { rows: "3", maxlength: "200", "aria-label": "Reason", placeholder: "Reason (required, recorded in the audit trail)" });
    const note = el("div", { class: "small ng-text", role: "status" });
    const ok = el("button", { class: "btn primary", type: "button" }, okLabel);
    const no = el("button", { class: "btn", type: "button" }, "Cancel");
    const dlg = dialog(title, el("div", { class: "stack" }, el("p", {}, question), box, note), [no, ok]);
    ok.addEventListener("click", () => {
      if (!box.value.trim()) { note.textContent = "Enter a reason first."; box.focus(); return; }
      answer = box.value.trim(); dlg.close();
    });
    no.addEventListener("click", () => dlg.close());
    dlg.addEventListener("close", () => resolve(answer));
    box.focus();
  });
}

async function transition(b, state, btn) {
  const reason = await askReason("Mark " + b.role + " " + state, "Change role " + b.role + " from " + b.state + " to " + state + ". Why?", "Mark " + state);
  if (reason === null) return;
  if (await act(btn, () => api("POST", "/api/cameras/binding-state", { role: b.role, state, reason }), b.role + " is now " + state)) load();
}

async function unbindRole(b, btn) {
  const reason = await askReason("Unbind " + b.role, "Free role " + b.role + " of this station (camera " + b.serial + " stays in the camera list). Why?", "Unbind");
  if (reason === null) return;
  if (await act(btn, () => api("POST", "/api/cameras/unbind", { role: b.role, reason }), "Role " + b.role + " is free")) load();
}

async function snapshot(serial, btn) {
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/cameras/snapshot/" + encodeURIComponent(serial) + ".jpg");
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      toast(body.message || ("Snapshot failed (HTTP " + res.status + ")"), "error", body.action || "");
      return;
    }
    const url = URL.createObjectURL(await res.blob());
    const dlg = dialog("Snapshot - camera " + serial, el("div", {},
      el("div", { class: "viewer" }, el("img", { src: url, alt: "Snapshot from camera " + serial })),
      el("div", { style: { marginTop: "8px" } }, kv([["Frame status", stateBadge(res.headers.get("X-Frame-Status") === "OK" ? "OK" : "WARNING")],
        ["Frame id", res.headers.get("X-Frame-Id")], ["Settings hash", el("span", { class: "hash" }, res.headers.get("X-Settings-Hash") || "-")]]))));
    dlg.addEventListener("close", () => URL.revokeObjectURL(url));
  } finally { if (btn) btn.disabled = false; }
}

async function applyProfile(b, btn) {
  const r = await act(btn, () => api("POST", "/api/cameras/apply-profile", { role: b.role }));
  if (!r) return;
  const rows = Object.keys(r.requested).map((k) => ({ k, req: r.requested[k], rb: r.read_back[k], bad: r.mismatches.some((m) => m.feature === k) }));
  dialog("Profile applied - " + b.role, el("div", { class: "stack" },
    el("div", { class: "banner " + (r.ok ? "info" : "ng") }, r.ok ? "Every feature read back as written." :
      r.mismatches.length + " feature(s) read back differently. The binding must not be verified until this is resolved (re-apply, or replace the camera: fault 2002)."),
    table([{ label: "Feature", render: (x) => el("strong", {}, x.k) }, { label: "Requested", render: (x) => String(x.req) },
      { label: "Read back", render: (x) => el("span", { class: x.bad ? "ng-text" : "" }, String(x.rb)) }, { label: "", render: (x) => x.bad ? badge("NG") : badge("OK") }], rows),
    kv([["Program", progRev(r.program.number, r.program.revision)], ["Settings SHA-256 (read back)", el("span", { class: "hash" }, r.settings_sha256)],
      ["Profile SHA-256 (requested)", el("span", { class: "hash" }, r.profile_sha256)]])));
}

function replaceWizard(b) {
  const bound = new Set(ov.bindings.map((x) => x.serial));
  const cands = cams().filter((c) => c.identity.strength === "strong" && c.reachable && c.status === "ok" && !bound.has(c.identity.serial));
  const sel = el("select", { "aria-label": "New camera" }, cands.map((c) => el("option", { value: c.identity.serial },
    c.identity.serial + "  -  " + c.identity.vendor + " " + c.identity.model + "  -  " + (c.identity.ip || ""))));
  const steps = el("div", { class: "steps" }, el("span", { class: "on" }, "1  Pick the new camera"), el("span", {}, "2  Accept"), el("span", {}, "3  Re-qualify"));
  const body = el("div", { class: "stack" }, steps,
    el("p", {}, "Role ", el("strong", {}, b.role), " is bound to ", el("span", { class: "mono" }, b.serial), " (", b.state, "). ",
      "The new camera starts PENDING: this role holds production until it is calibrated, challenged and verified."),
    cands.length ? el("label", { class: "f" }, "New camera (unbound, strong identity, reachable)", sel)
      : empty("No unbound production camera found.", "Connect the new camera, set its IP in the station subnet, then press Discover."));
  const accept = button("Accept replacement", async (e, btn) => {
    const nb = await act(btn, () => api("POST", "/api/cameras/accept-replacement", { role: b.role, serial: sel.value }), "Replacement accepted");
    if (!nb) return;
    steps.replaceChildren(el("span", {}, "1  Pick the new camera"), el("span", {}, "2  Accept"), el("span", { class: "on" }, "3  Re-qualify"));
    body.replaceChildren(steps, el("div", { class: "banner info" }, "Role " + nb.role + " is now bound to " + nb.serial + " and is " + nb.state + "."),
      el("ol", {}, el("li", {}, "Apply the program's camera profile and check the read-back."), el("li", {}, "Calibrate (scale / checkerboard), then set the binding to CALIBRATED."),
        el("li", {}, el("a", { href: "/challenge" }, "Run the challenge parts"), ", then set CHALLENGED."), el("li", {}, "Quality verifies: set VERIFIED. Production may pass again.")));
    btn.remove();
    load();
  }, { kind: "primary", disabled: !cands.length || !TECH(), why: !TECH() ? needRole("technician") : "No unbound production camera found: connect it, then press Discover.", explain: true });
  dialog("Replace camera - " + b.role, body, [accept]);
}

// ---------------------------------------------------------------------- plug and play
function plugSig(p) {
  return JSON.stringify([(p.new_cameras || []).map((c) => c.serial), (p.roles || []).map((r) => [r.role, r.serial, r.present])]);
}

async function useForStation(c, btn) {
  const current = (ov && ov.bindings || []).find((b) => b.role === "main");
  const text = "Use " + c.label + " for this station (role main)?" +
    (current && current.serial !== c.serial ? " It replaces camera " + current.serial + "." : "") +
    " The station runs in Test mode until the new camera is qualified; production stays refused.";
  if (!(await confirmBox("Use this camera", text, "Use for this station"))) return;
  const r = await act(btn, () => useOrMove(c.serial, "main", false),
    (x) => "Role main now uses " + c.label + " (" + x.state + (x.station_mode === "test" ? ", Test mode" : "") + ")");
  if (!r) return;
  window.dispatchEvent(new CustomEvent("clcv:cameras"));               // the status bar shows the new camera now
  await load();
  const cam = camOf(c.serial);
  if (cam) openLive(cam, { bindings: ov.bindings, onChange: load });     // next step: mount, frame and focus it
}

async function notThis(c, btn) {
  if (await act(btn, () => api("POST", "/api/cameras/" + encodeURIComponent(c.serial) + "/ignore"), "It will not be offered again")) watchNow(true);
}

let plugAll = false;
const PLUG_MAX = 2;          // more unused cameras than this: one line points to the Add a camera cards instead
function renderPlug() {
  if (!plugRoot) return;
  const p = plug || {};
  const rows = [];
  const fresh = p.new_cameras || [];
  const shown = plugAll || fresh.length <= PLUG_MAX + 1 ? fresh : fresh.slice(0, PLUG_MAX);
  for (const c of shown) {
    rows.push(el("div", { class: "cam-new", role: "status" },
      el("span", { class: "cam-dot" + (c.just_plugged ? " pulse" : ""), "aria-hidden": "true" }),
      el("div", { class: "grow" }, el("div", { class: "cam-title" }, c.title),
        el("div", { class: "cam-sub" }, (c.just_plugged ? "Plugged in just now" : "Connected, not used yet") + "  -  " + c.serial +
          (c.vid ? "  -  USB " + c.vid + ":" + c.pid : ""))),
      button("Use for this station", (e, b) => useForStation(c, b), { kind: "primary big", disabled: !can("engineer"), why: needRole("engineer") }),
      button("Live view", () => { const cam = camOf(c.serial); if (cam) openLive(cam, { bindings: ov.bindings, onChange: load }); }, { disabled: !TECH() || !camOf(c.serial), why: !TECH() ? needRole("technician") : "Press Discover first.", explain: true }),
      button("Not this camera", (e, b) => notThis(c, b), { disabled: !TECH(), why: needRole("technician") })));
  }
  if (shown.length < fresh.length) {
    rows.push(el("div", { class: "cam-new cam-more", role: "status" },
      el("div", { class: "grow" }, el("div", { class: "cam-sub" }, (fresh.length - shown.length) + " more connected camera(s) not used yet: " +
        fresh.slice(shown.length).map((c) => c.title.replace(/^New camera found:\s*/, "").replace(/,.*$/, "")).join(", ") + ". Their cards are under Add a camera.")),
      button("Show all", () => { plugAll = true; renderPlug(); })));
  }
  // a bound camera that another program on this PC holds (HD Camera + the old app, 2026-11-25): name it and say what to do
  for (const r of (p.roles || []).filter((x) => x.busy && !x.missing)) {
    rows.push(el("div", { class: "cam-missing cam-busy", role: "alert" },
      el("span", { class: "cam-dot", "aria-hidden": "true" }),
      el("div", { class: "grow" }, el("div", { class: "cam-title" }, r.message),
        el("div", { class: "cam-sub" }, r.action || ""), el("div", { class: "cam-sub mono" }, "role " + r.role + "  -  " + r.serial + "  -  " + r.state))));
  }
  for (const r of (p.roles || []).filter((x) => x.missing)) {
    rows.push(el("div", { class: "cam-missing", role: "alert" },
      el("span", { class: "cam-dot", "aria-hidden": "true" }),
      el("div", { class: "grow" }, el("div", { class: "cam-title" }, r.message || ("Camera missing: role " + r.role)),
        el("div", { class: "cam-sub" }, r.action || "Check the cable."), el("div", { class: "cam-sub mono" }, r.serial + "  -  " + r.state))));
  }
  mount(plugRoot, rows);
}

async function watchNow(force) {
  try {
    const p = await api("GET", "/api/cameras/watch", undefined, { quiet: true });
    const sig = plugSig(p);
    const changed = sig !== plugKey;
    plug = p; plugKey = sig;
    renderPlug();
    if (changed && !force) load();                 // a camera came or went: refresh the lists too
    else if (force) load();
  } catch (err) { /* the next poll retries; the page keeps its last state */ }
}
setInterval(() => { if (!document.hidden) watchNow(false); }, WATCH_MS);

function bindingsCard() {
  const req = new Set(ov.required_roles || []);
  return card(cardHead("Station bindings - " + ov.station, el("span", { class: "small muted" }, "Only VERIFIED bindings may pass production parts")),
    table([
      { label: "Role", render: (b) => el("div", {}, el("strong", {}, b.role), req.has(b.role) ? el("div", {}, el("span", { class: "badge s-info" }, "required")) : null) },
      { label: "Serial", render: (b) => el("span", { class: "mono" }, b.serial) },
      { label: "Camera", cls: "wrap", render: (b) => { const c = camOf(b.serial); return c ? c.identity.model + (c.reachable ? "" : " (not detected)") : "unknown"; } },
      { label: "State", render: (b) => stateBadge(b.state) },
      { label: "Reason", cls: "wrap", render: (b) => el("div", {}, b.reason || "-", el("div", { class: "small muted" }, fmtAge(b.updated_at))) },
      { label: "Actions", render: (b) => el("div", { class: "row wrap gap-s" },
          // "Mark PENDING" instead of "> PENDING": says what the button does (night pass); the reason prompt is unchanged.
          (b.transitions || []).map((s) => button("Mark " + s, (e, btn) => transition(b, s, btn), { disabled: !TECH(), why: needRole("technician"),
            title: "Change role " + b.role + " from " + b.state + " to " + s + " (asks for a reason; recorded in the audit trail)" })),
          button("Replace...", () => replaceWizard(b), { disabled: !TECH(), why: needRole("technician") }),
          button("Unbind...", (e, btn) => unbindRole(b, btn), { disabled: !TECH(), why: needRole("technician"), title: "Free role " + b.role + " (asks for a reason; recorded in the audit trail)" }),
          button("Live view", () => { const c = camOf(b.serial); if (c) openLive(c, { bindings: ov.bindings, onChange: load }); }, { kind: "primary", disabled: !TECH() || !liveOk(b.serial),
            why: !TECH() ? needRole("technician") : liveWhy(b.serial), explain: true }),
          button("Snapshot", (e, btn) => snapshot(b.serial, btn), { disabled: !TECH(), why: needRole("technician") }),
          // Night UI2: a tap on a greyed "Apply profile" says why (touch screens cannot show the tooltip).
          button("Apply profile", (e, btn) => applyProfile(b, btn), { disabled: !TECH() || !req.has(b.role),
            why: !TECH() ? needRole("technician") : "Role " + b.role + " is not used by the active program, so there is no profile to apply.", explain: true })) },
    ], ov.bindings, { empty: empty("No camera is bound to this station.", "Press Discover, then bind a camera to each role the program uses.") }));
}

async function forget(c, btn) {
  const net = SOURCES.includes(c.identity.driver_id);
  if (!(await confirmBox("Remove camera", "Remove " + (c.identity.model || c.identity.serial) + " (" + c.identity.serial + ") from the camera list? " +
    (net ? "Its network address is deleted too." : "If it is still connected it comes back at the next Discover."), "Remove"))) return;
  const path = (net ? "/api/cameras/source/" : "/api/cameras/") + encodeURIComponent(c.identity.serial);
  if (await act(btn, () => api("DELETE", path), "Camera removed from the list")) { discovered = discovered ? discovered.filter((x) => x.identity.serial !== c.identity.serial) : discovered; load(); }
}

function connection(c) {
  const d = c.details || {};
  // the device index belongs to a connected camera only (real cameras 2026-11-25: an absent camera showed "index 1")
  if (c.identity.driver_id === "uvc") return "USB" + (d.vid ? " " + d.vid + ":" + d.pid : "") +
    (c.reachable === false ? "  (not connected)" : d.index !== undefined ? "  (index " + d.index + ")" : "");
  if (c.identity.driver_id === "netcam") return d.url || c.identity.interface || "-";
  if (c.identity.driver_id === "folder") return d.path || c.identity.interface || "-";
  if (c.identity.driver_id === "insight") return (c.identity.ip || d.host || "-") + " (Native Mode)";
  return (c.identity.ip || "-") + " / " + (c.identity.mac || "-");
}

// The station default (fleet/station_defaults.py): what the station writes to this camera for a program that has no
// camera settings for its role, so one program's settings never stay on the camera for the next.
function defaultLine(c) {
  const s = c.station_default;
  // lane PIN: every bound camera gets one at its first open; the station checks the picture settings before every inspection
  const title = "The camera's station default: the picture settings (exposure, gain, white balance ...) for programs that set none of their own. The station writes them, checks them before every inspection and puts them back if another program changed them. Change it in Live view: Save as station default.";
  if (!s || s.pending || !s.count) return el("div", { class: "small muted cam-default", title }, s && s.pending ? "station default: taken at next open" : "no station default yet: taken when the station next opens the camera");
  return el("div", { class: "small muted cam-default", title: title + "\n" + (s.how ? "Station default " + s.how + ".\n" : "") + Object.entries(s.features || {}).map(([k, v]) => k + " = " + v).join("\n") },
    "default: " + s.count + " setting" + (s.count === 1 ? "" : "s") + (s.made === "automatic" ? " (automatic)" : ""));
}

function camerasCard() {
  const disc = button("Discover", async (e, btn) => {
    const r = await act(btn, () => api("POST", "/api/cameras/discover"), (x) => x.items.length + " camera(s) found" + ((x.looks || []).length ? ". " + x.looks.map((l) => l.text).join(" ") : ""));
    if (r) { discovered = r.items; render(); }
  }, { kind: "primary", disabled: !TECH(), why: needRole("technician") });
  const addNet = button("Add network camera", () => addNetworkCamera(() => load()), { disabled: !TECH(), why: needRole("technician") });
  const rows = cams();
  return card(cardHead("Cameras", el("div", { class: "row gap-s" }, addNet, disc)), table([
    { label: "Identity", render: (c) => el("span", { class: "badge " + (c.identity.strength === "strong" ? "s-ok" : "s-warn"), title: c.identity.strength === "strong" ? "GenICam serial (+ MAC)" : "No serial number: setup and trials only, never production" }, c.identity.strength) },
    { label: "Camera", cls: "wrap", render: (c) => el("div", {}, el("strong", {}, c.identity.model || "?"), el("div", { class: "small muted" }, c.identity.vendor + (c.identity.firmware ? " (" + c.identity.firmware + ")" : "")),
        el("div", { class: "small mono muted" }, c.identity.serial)) },
    { label: "Resolution", render: (c) => { const d = c.details || {}; const m = d.open_mode || d.best_mode; return d.max_resolution ? el("div", {}, d.max_resolution, el("div", { class: "small muted" }, (d.megapixels ?? "?") + " MP"),
        m ? el("div", { class: "small muted cam-mode", title: "Video mode the camera opens with" }, "opens " + modeText(m)) : null)
        // GigE / network cameras report no size when found: the size of the last picture (real Cognex 2026-11-25)
        : c.last_size ? el("div", {}, c.last_size, el("div", { class: "small muted" }, "last picture")) : "-"; } },
    { label: "Connection", cls: "wrap", render: (c) => el("span", { class: "small mono" }, connection(c)) },
    { label: "Driver", render: (c) => c.identity.driver_id },
    { label: "Status", cls: "wrap", render: (c) => c.held ? el("div", {}, el("span", { class: "badge s-warn", title: c.held.action || "" }, "in use by another program"),
        el("div", { class: "small cam-held" }, c.held.message)) : camStatus(c.status) },
    { label: "Bound", cls: "wrap", render: (c) => c.binding ? el("span", {}, c.binding.role, el("div", { class: "small muted" }, c.binding.state || ""), defaultLine(c)) : el("span", { class: "muted" }, "unbound") },
    { label: "", render: (c) => el("div", { class: "row gap-s" },
        button("Live view", () => openLive(c, { bindings: ov.bindings, onChange: load }), { kind: "primary", disabled: !TECH() || c.reachable === false, why: !TECH() ? needRole("technician") : "Camera not reachable: check its cable and power, then press Discover.", explain: true }),
        button("Snapshot", (e, btn) => snapshot(c.identity.serial, btn), { disabled: !TECH() || !c.reachable, why: !TECH() ? needRole("technician") : "Camera not reachable: check its cable and power, then press Discover.", explain: true }),
        button("Diagnostics", () => openDiagnostics(c.identity.serial, c.identity.model || c.identity.serial), { disabled: !TECH(), why: needRole("technician") }),
        ptzCams.has(c.identity.serial) ? button("PTZ link...", () => openPtzLink(c.identity.serial, c.identity.model || c.identity.serial, () => loadPtz()),
          { disabled: !can("engineer"), why: needRole("engineer"), title: "Pictures from / Moves with: take this pan/tilt camera's picture from one camera and move it through another (engineer)" }) : null,
        c.binding ? null : button("Remove", (e, btn) => forget(c, btn), { disabled: !TECH(), why: needRole("technician") })) },
  ], rows, { empty: empty("No cameras known yet.", "Press Discover to look for USB, network and industrial cameras.") }));
}

function healthCard() {
  const rows = [];
  for (const s of health) {
    const role = s.binding_key.split("/").pop();
    const base = (cams().find((c) => c.binding && c.binding.role === role) || {}).baseline || {};
    const metrics = Object.entries(s.metrics || {});
    if (!metrics.length) rows.push({ role, k: "-", v: null, b: null, notes: [...s.faults, ...s.warnings], bad: s.faults.length > 0 });
    metrics.forEach(([k, v], i) => rows.push({ role: i ? "" : role, k, v, b: base[k], notes: i ? [] : [...s.faults, ...s.warnings], bad: s.faults.length > 0, warn: s.warnings.length > 0 }));
  }
  return card(cardHead("Imaging health vs baseline", el("span", { class: "small muted" }, "Drift here explains marginal judgements before they become escapes")), table([
    { label: "Role", render: (r) => el("strong", {}, r.role) }, { label: "Metric", render: (r) => r.k },
    { label: "Value", cls: "num", render: (r) => r.v === null || r.v === undefined ? "-" : fmtNum(r.v) },
    { label: "Baseline", cls: "num", render: (r) => r.b === null || r.b === undefined ? "-" : fmtNum(r.b) },
    { label: "Delta", cls: "num", render: (r) => (r.b && r.v !== null && r.v !== undefined) ? el("span", { class: Math.abs((r.v - r.b) / r.b) > 0.1 ? "warn-text" : "" }, fmtNum(100 * (r.v - r.b) / r.b, 1) + " %") : "-" },
    { label: "Findings", cls: "wrap", render: (r) => r.notes.length ? el("span", { class: r.bad ? "ng-text" : "warn-text" }, r.notes.join(" ")) : "" },
  ], rows, { empty: empty("No health samples yet.", "Samples are taken on each bound camera during production.") }));
}

function driversCard() {
  return card("Drivers", table([
    { label: "Driver", render: (d) => el("div", {}, el("strong", {}, d.label), el("div", { class: "small muted mono" }, d.driver_id)) },
    { label: "Installed", render: (d) => lamp(d.installed, !d.installed) }, { label: "Ready", render: (d) => lamp(d.ready, d.installed && !d.ready) },
    { label: "Version", render: (d) => d.version }, { label: "Production", render: (d) => d.production ? "yes" : el("span", { class: "warn-text" }, "no (development)") },
    { label: "Notes", cls: "wrap", render: (d) => d.notes }], ov.drivers, { empty: empty("No camera drivers are registered.") }));
}

function render() {
  mount(root, el("div", { class: "stack" }, addHost, bindingsCard(), camerasCard(), el("div", { class: "grid-2 collapse-md cam-lower" }, healthCard(), driversCard())));
}

async function load() {
  try {
    const [o, h] = await Promise.all([api("GET", "/api/cameras", undefined, { quiet: true }), api("GET", "/api/cameras/health", undefined, { quiet: true })]);
    ov = o; health = h.items || [];
    if (o.plug) { plug = o.plug; plugKey = plugSig(o.plug); renderPlug(); }
    render();
    loadPtz();
    const want = new URLSearchParams(location.search).get("live");      // deep link: /cameras?live=<serial>
    if (want && !load.opened && can("technician")) {   // QA3: operators got the Live view (and PTZ) over the lock
      const c = camOf(want);
      if (c) { load.opened = true; openLive(c, { bindings: ov.bindings, onChange: load }); }
    }
  } catch (err) { mount(root, errorBox(err, load)); }
}
mount(root, loading());
load();
