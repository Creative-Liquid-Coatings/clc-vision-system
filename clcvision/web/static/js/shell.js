// Shell: top bar (program, mode chip, station lamp, clock, theme, full screen, user), collapsible menu, bottom status
// bar (camera, trigger source, last cycle, version) and the single live event stream.
// Pages listen for window events "clcv:status" and "clcv:result" instead of opening their own streams.
// Night 2 (2026-11-23): controller-like shell for the Creative Liquid Coatings Vision System.
// Controller pass (2026-11-25): RUN / SETUP mode buttons, program "No.012" with a number keypad (engineer+), trigger
// counter + processing time, RUN-mode lock for operators (lock screen with sign-in) and a kiosk screen.
import { api, toast, el, fmtSig, fmtNum, statusClass, pad3, progNo, triggerCount } from "/static/js/common.js";
import { signIn, lockButton, dialog, confirmBox, can } from "/static/js/ui.js";

const $ = (id) => document.getElementById(id);
const docEl = document.documentElement;
let lastState = null;
let camText = "";          // camera model from /api/cameras
let camSize = "";          // resolution: from the camera list, else from the last evidence image the Run page showed
let camBad = false;        // the main camera is not bound or not connected (status bar in red)
let camLoadedAt = 0;

function setLampState(node, text, cls) {
  node.textContent = text;
  node.className = "station-lamp " + cls;
}

// Mode chip: TEST amber, PRODUCTION green (controller: RUN / SETUP).
function setMode(mode) {
  const m = String(mode || "unknown").toLowerCase();
  const chip = $("tb-mode");
  chip.textContent = m === "production" ? "PRODUCTION" : m === "test" ? "TEST" : m.toUpperCase();
  chip.className = "chip-mode " + (m === "production" ? "m-prod" : m === "test" ? "m-test" : "m-unknown");
  chip.title = m === "production" ? "Production: only the PLC triggers; approved programs only"
    : m === "test" ? "Test mode: results are TEST and never release a part" : "Station mode";
}

export function renderTopbar(st) {
  if (!st) return;
  setMode(st.mode);
  let state = String(st.state || "UNKNOWN").toUpperCase();
  let cls = statusClass(state);
  if (state === "NOT_READY") cls = "s-ng";
  if (String(st.mode) === "test" && state === "NOT_READY") { state = st.active_program ? "CHECK SETUP" : "NO PROGRAM"; cls = "s-warn"; }
  if (st.busy && state === "READY") { state = "BUSY"; cls = "s-info"; }
  const reasons = (st.not_ready || []).filter((r) => r.bit !== 1).map((r) => r.text).join("; ");
  $("tb-state").title = reasons ? (st.mode === "production" ? "Not ready for production: " : "Needed before testing: ") + reasons : "Station state";
  const p = st.active_program;
  // night 2 QA: with "Identify part" on (Test mode) every part is judged by the program that recognises it - one
  // program number in the top bar would be wrong for every other part
  const ts = st.test_set;
  if (String(st.mode) === "test" && ts && ts.enabled && (ts.programs || []).length > 1) {
    $("tb-pnum").textContent = "IDENTIFY";
    $("tb-prog").textContent = ts.programs.map((e) => progNo(e.number)).join(" / ");
    $("tb-prev").textContent = "";
    $("tb-sig").textContent = "";
    setSetupHref(null);
    renderStatusbar(st);
  } else {
  $("tb-pnum").textContent = p ? progNo(p.number) : "No.---";
  $("tb-prog").textContent = p ? (p.name || "") : "No program active";
  $("tb-prev").textContent = p && p.revision !== null && p.revision !== undefined ? "rev " + p.revision : "";
  $("tb-sig").textContent = p ? (p.signature !== null && p.signature !== undefined ? fmtSig(p.signature) : (p.signature_hex || "")) : "";
  setSetupHref(p);
  renderStatusbar(st);
  }
  renderMeter(st);
  // A PLC cycle passes through "not ready" for a few hundred ms (result waiting for its acknowledge): show a
  // not-ready state only when it lasts, so the lamp does not flicker and no toast is raised for every part.
  const show = () => {
    setLampState($("tb-state"), state.replaceAll("_", " "), cls);
    if (lastState && lastState !== state && state !== "READY" && state !== "BUSY") {
      toast("Station " + state.replaceAll("_", " ").toLowerCase() + (reasons ? ": " + reasons : ""), "warn",
        (st.not_ready && st.not_ready[0] && st.not_ready[0].action) || "");
    }
    lastState = state;
  };
  clearTimeout(renderTopbar.hold);
  const brief = (state === "NOT_READY" || state === "CHECK SETUP") && (lastState === "READY" || lastState === "BUSY");
  if (brief) renderTopbar.hold = setTimeout(show, 1500); else show();
}

// Trigger counter (common.js: every trigger since the last counter reset, production + test, the same number as the
// Run screen's status line) and the processing time of the last part, like the status line of a vision controller.
function renderMeter(st) {
  const n = triggerCount(st);
  $("tb-count").textContent = n === null ? "-" : String(n);
  const c = (st && st.cycle_ms) || {};
  if (!renderStatusbar.cycleSet && c.last !== null && c.last !== undefined) $("tb-ms").textContent = fmtNum(c.last, 0) + " ms";
  $("tb-meter").title = "Trigger counter " + (n === null ? "-" : n) + (st && st.counters && st.counters.since ? " since " + new Date(st.counters.since).toLocaleString() : "") +
    "; processing time of the last part";
}

// SETUP opens Program Studio of the program on the station for engineers (the program list when there is none);
// technicians get the Cameras page (their setup area); operators get a locked button (wired below).
function setSetupHref(p) {
  const b = $("tb-setup");
  if (!b || b.tagName !== "A" || !can("engineer")) return;
  b.href = p && p.number !== null && p.number !== undefined ? "/programs/" + p.number + "/studio" : "/programs";
}

// ------------------------------------------------------------------------------------------------ status bar
function renderStatusbar(st) {
  const mode = String((st && st.mode) || "");
  const src = (st && (st.trigger_source || st.trigger)) || (mode === "production" ? "PLC" : mode === "test" ? "Software (F5) + PLC" : "-");
  $("sb-trigger-text").textContent = "Trigger " + src;
  const c = (st && st.cycle_ms) || {};
  if (c.last !== null && c.last !== undefined && !renderStatusbar.cycleSet) setCycle(c.last);
}

function setCycle(ms) {
  if (ms === null || ms === undefined) return;
  $("sb-cycle-text").textContent = "Cycle " + fmtNum(ms, 0) + " ms";
  $("tb-ms").textContent = fmtNum(ms, 0) + " ms";
}

function renderCamera() {
  const t = [camText || "Camera -", camBad ? "" : camSize].filter(Boolean).join("  ");
  $("sb-cam-text").textContent = t;
  $("sb-cam").classList.toggle("sb-bad", camBad);
}

function sizeOf(cam) {
  const d = cam.details || {};
  const r = cam.resolution || d.resolution || d.max_resolution || cam.max_resolution;
  if (r) return String(r).replace(/\s*x\s*/i, "x");
  const w = cam.width || d.width, h = cam.height || d.height;
  return w && h ? w + "x" + h : "";
}

async function loadCamera() {
  camLoadedAt = Date.now();
  try {
    const d = await api("GET", "/api/cameras", undefined, { quiet: true });
    const cams = (d && d.cameras) || [];
    const bound = cams.filter((c) => c.binding && c.binding.role);
    const cam = bound.find((c) => c.binding.role === "main") || bound[0] || null;
    camBad = !cam || cam.reachable === false || !!cam.held;
    if (!cam) { camText = cams.length ? "No camera bound" : "No camera"; renderCamera(); return; }
    const id = cam.identity || {};
    // another program on this PC holds the camera (HD Camera + the old app, 2026-11-25): say that, not just "BUSY"
    camText = (cam.name || id.model || id.serial || "Camera") + (bound.length > 1 ? " +" + (bound.length - 1) : "") +
      (cam.reachable === false ? " - NOT CONNECTED" : cam.held ? " - IN USE BY ANOTHER PROGRAM" : "");
    const s = sizeOf(cam);
    if (s) camSize = s;
    $("sb-cam").title = "Camera " + (cam.binding.role || "") + ": " + [id.vendor, id.model, id.serial].filter(Boolean).join(" ");
    renderCamera();
  } catch (err) { /* status bar is informative only */ }
}

// ------------------------------------------------------------------------------------------------ live stream
function setLive(ok, text) {
  const l = $("tb-live");
  l.className = "lamp" + (ok ? " on" : " bad");
  l.title = text; l.setAttribute("aria-label", text);
}

function connect() {
  if (!("EventSource" in window)) { setLive(false, "Live updates not supported by this browser"); return; }
  // Snapshot mode (set by /static/as.html?snapshot=1 for headless screenshots): no open stream, so the page settles.
  if (sessionStorage.getItem("clcv_snapshot") === "1") { setLive(false, "Snapshot mode: live updates off"); return; }
  const es = new EventSource("/api/events");
  es.addEventListener("open", () => setLive(true, "Live updates connected"));
  es.addEventListener("error", () => setLive(false, "Live updates lost: reconnecting..."));
  es.addEventListener("status", (e) => {
    const st = JSON.parse(e.data);
    window.clcvStatus = st;
    renderTopbar(st);
    if (Date.now() - camLoadedAt > 10000) loadCamera();   // a binding or a mode change shows up within seconds
    window.dispatchEvent(new CustomEvent("clcv:status", { detail: st }));
  });
  es.addEventListener("result", (e) => window.dispatchEvent(new CustomEvent("clcv:result", { detail: JSON.parse(e.data) })));
  window.addEventListener("pagehide", () => es.close());
}

// Every result (any page): last cycle in the status bar. The Run page also reports the size of the image it shows.
window.addEventListener("clcv:result", (e) => { const r = e.detail || {}; if (r.cycle_ms !== undefined) { renderStatusbar.cycleSet = true; setCycle(r.cycle_ms); } });
window.addEventListener("clcv:cycle", (e) => { renderStatusbar.cycleSet = true; setCycle(e.detail); });
// A page that got a fresh station status from its own request (Run: /api/run, trial, mode) refreshes the top bar too.
window.addEventListener("clcv:station", (e) => { if (e.detail) { window.clcvStatus = e.detail; renderTopbar(e.detail); } });
window.addEventListener("clcv:cameras", () => loadCamera());   // the Cameras page changed a binding
window.addEventListener("clcv:image-size", (e) => { if (e.detail && !camSize) { camSize = e.detail; renderCamera(); } });

// ------------------------------------------------------------------------------------------------ top bar controls
$("tb-user").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("tb-name").value.trim(), role = $("tb-role").value;
  try {
    await api("POST", "/api/me", { name, role });
    location.reload();
  } catch (err) { /* api() already showed the reason and action */ }
});
$("tb-user").title = "Who is using the station; every change is recorded with this name. Operators watch and run; technicians and engineers set up.";
$("tb-usermenu").addEventListener("toggle", () => { if ($("tb-usermenu").open) $("tb-name").focus(); });
if ((document.body.dataset.role || "operator") === "operator") {
  const b = document.createElement("button");
  b.type = "button"; b.className = "btn sm primary tb-signin"; b.textContent = "Sign in";
  b.addEventListener("click", () => signIn());
  $("tb-usermenu").after(b);
}

// ------------------------------------------------------------------------------------------------ RUN mode lock
// Operators live in RUN: SETUP is a locked button that says why and offers the sign-in; a setup page shows the lock
// screen (shell.html) with the same sign-in. The server still enforces every rule.
const SETUP_WHY = "SETUP is locked in RUN mode: setup screens need a Technician or above.";
if ($("tb-setup") && $("tb-setup").tagName === "BUTTON") lockButton($("tb-setup"), "technician", SETUP_WHY);
if ($("lock-signin")) $("lock-signin").addEventListener("click", () => signIn("technician", "This setup screen needs a Technician or above."));
if ($("nav-signin")) $("nav-signin").addEventListener("click", () => signIn("technician", "Setup screens need a Technician or above."));

// ------------------------------------------------------------------------------------------------ program keypad
// Program switch by number like a vision controller: the program number in the top bar opens a keypad (No.000-999).
// It shows the name and state of the typed program before Enter, and switches with POST /api/station/trial
// {number, revision} (latest revision; drafts run on trial in Test mode, as the Run-page program picker does).
// Lower roles see the number read-only: a tap says why and offers the sign-in.
const PICK_WHY = "Switching the program by number needs the Engineer role.";
let progList = null;          // GET /api/programs (refreshed each time the keypad opens)

export function keypadCheck(digits, list, st) {
  // -> {number, revision, name, state, text, ok}: what Enter would do for the typed digits (pure, tested with node)
  if (!digits) return { ok: false, text: "Type the program number (000-999)." };
  const number = Number(digits);
  if (!list) return { ok: false, number, text: "Loading the program list..." };
  const p = (list.items || []).find((x) => x.number === number);
  if (!p) return { ok: false, number, text: "There is no program " + progNo(number) + " on this station." };
  const base = { number, revision: p.revision, name: p.name || "", state: p.state || "" };
  const head = progNo(number) + " rev " + p.revision + (p.name ? "  " + p.name : "");
  const mode = String((st && st.mode) || "");
  const cur = st && (st.trial || st.active_program);
  if (p.state === "retired") return { ...base, ok: false, text: head + ": retired, it cannot run." };
  if (!(p.tools > 0)) return { ...base, ok: false, text: head + ": no tools yet. Open it in SETUP first." };
  if (mode !== "test") return { ...base, ok: false, text: head + ". Production mode: the PLC selects the program. Switch to Test mode on the Run screen to try another one." };
  if (st && st.busy) return { ...base, ok: false, text: head + ". An inspection is running: wait for it." };
  if (cur && cur.number === number && cur.revision === p.revision) return { ...base, ok: false, text: head + " is already on the station." };
  return { ...base, ok: true, text: head + ". Enter puts it on trial in Test mode (results are TEST and never release a part)." };
}

export function keypadType(digits, key) {
  // Controller-style entry: digits shift in from the right (1, 2 -> 012); C clears; BS deletes the last digit.
  if (key === "C") return "";
  if (key === "BS") return digits.slice(0, -1);
  if (!/^[0-9]$/.test(key)) return digits;
  return (digits + key).replace(/^0+(?=[0-9])/, "").slice(-3);
}

function openKeypad() {
  if (document.querySelector("dialog.keypad")) return;
  let digits = "";
  let sending = false;
  const num = el("b", { class: "kp-num", id: "kp-num" }, "---");
  const name = el("div", { class: "kp-name", id: "kp-name" });
  const info = el("div", { class: "kp-info", id: "kp-info", role: "status" });
  const enter = el("button", { class: "btn primary big kp-enter", type: "button", id: "kp-enter" }, "Enter");
  const cancel = el("button", { class: "btn big", type: "button", id: "kp-cancel" }, "Cancel");
  const keys = ["7", "8", "9", "4", "5", "6", "1", "2", "3", "C", "0", "BS"].map((k) =>
    el("button", { class: "kp-key" + (k.length > 1 ? " kp-fn" : ""), type: "button", dataset: { k },
      "aria-label": k === "BS" ? "Delete the last digit" : k === "C" ? "Clear" : k }, k === "BS" ? "\u232B" : k));
  const st0 = window.clcvStatus || {};
  const cur = st0.trial || st0.active_program;
  const body = el("div", { class: "kp" },
    el("div", { class: "kp-disp" }, el("span", { class: "kp-pre" }, "No."), num),
    name, info,
    el("div", { class: "kp-grid", role: "group", "aria-label": "Number keys" }, keys),
    el("div", { class: "kp-cur muted small" }, "On the station: " + (cur ? progNo(cur.number) + " rev " + cur.revision + (cur.name ? "  " + cur.name : "") : "no program")));
  const dlg = dialog("Program switch", body, [cancel, enter]);
  dlg.classList.add("keypad");
  const show = () => {
    num.textContent = digits ? pad3(digits) : "---";
    num.classList.toggle("typed", !!digits);
    const c = keypadCheck(digits, progList, window.clcvStatus || st0);
    name.replaceChildren(c.name !== undefined && c.revision !== undefined ? el("span", {}, c.name || "(no name)") : "",
      c.state ? el("span", { class: "badge " + statusClass(String(c.state).toUpperCase()) }, String(c.state).toUpperCase()) : "");
    info.textContent = c.text;
    info.className = "kp-info" + (digits && !c.ok ? " warn" : "");
    enter.disabled = !c.ok || sending;
    return c;
  };
  const press = (k) => { digits = keypadType(digits, k); show(); };
  keys.forEach((b) => b.addEventListener("click", () => press(b.dataset.k)));
  cancel.addEventListener("click", () => dlg.close());
  enter.addEventListener("click", async () => {
    const c = show();
    if (!c.ok || sending) return;
    sending = true; enter.disabled = true; enter.textContent = "Switching...";
    try {
      const st = await api("POST", "/api/station/trial", { number: c.number, revision: c.revision });
      toast(progNo(c.number) + " rev " + c.revision + " is on trial (Test mode)", "ok");
      if (st) {
        window.clcvStatus = st;
        renderTopbar(st);
        window.dispatchEvent(new CustomEvent("clcv:status", { detail: st }));   // the Run page follows at once
      }
      dlg.close();
    } catch (err) {
      info.textContent = (err && err.message) || "The switch failed.";
      info.className = "kp-info warn";
    } finally {
      sending = false; enter.textContent = "Enter"; if (dlg.open) show();
    }
  });
  dlg.addEventListener("keydown", (e) => {
    if (/^[0-9]$/.test(e.key)) press(e.key);
    else if (e.key === "Backspace") press("BS");
    else if (e.key === "Delete" || e.key.toLowerCase() === "c") press("C");
    else if (e.key === "Enter") enter.click();
    else return;
    e.preventDefault();
  });
  show();
  api("GET", "/api/programs", undefined, { quiet: true }).then((d) => { progList = d; if (dlg.open) show(); })
    .catch((err) => { info.textContent = "The program list is not available: " + ((err && err.message) || "error"); });
  return dlg;
}
window.clcvKeypad = openKeypad;   // for the DevTools check and for other pages
if ($("tb-pnum").dataset.canSwitch === "1") $("tb-pnum").addEventListener("click", () => openKeypad());
else lockButton($("tb-pnum"), "engineer", PICK_WHY);

// ------------------------------------------------------------------------------------------------ kiosk
// Kiosk: only the Run screen, no top bar / menu / status bar (shell.html applies it before the first paint and sends
// any other page back to /run). Leaving it needs a sign-in as Technician or above.
const KIOSK = "clcv_kiosk", KIOSK_EXIT = "clcv_kiosk_exit";
function setKiosk(on) {
  store(KIOSK, on ? "1" : null);
  if (on) docEl.setAttribute("data-kiosk", "1"); else docEl.removeAttribute("data-kiosk");
  window.dispatchEvent(new Event("resize"));            // the Run page refits its image
}
$("tb-kiosk").addEventListener("click", async () => {
  if (!await confirmBox("Kiosk screen", "Show only the Run screen, without menus? Leaving it needs a sign-in as Technician or above.", "Kiosk on", "Cancel")) return;
  setKiosk(true);
  if (location.pathname !== "/run") { location.href = "/run"; return; }
  if (docEl.requestFullscreen && !document.fullscreenElement) docEl.requestFullscreen().catch(() => {});
});
$("kiosk-exit").addEventListener("click", () => {
  try { sessionStorage.setItem(KIOSK_EXIT, String(Date.now())); } catch (e) { /* private mode */ }
  const d = signIn("technician", "Leaving the kiosk screen needs a Technician or above.");
  if (d) d.addEventListener("close", () => { try { sessionStorage.removeItem(KIOSK_EXIT); } catch (e) { /* private mode */ } });
});
(function kioskAfterSignIn() {
  let at = 0;
  try { at = Number(sessionStorage.getItem(KIOSK_EXIT) || 0); sessionStorage.removeItem(KIOSK_EXIT); } catch (e) { return; }
  if (!at || docEl.getAttribute("data-kiosk") !== "1" || Date.now() - at > 2 * 60 * 1000) return;   // a sign-in started in the last 2 minutes
  if (can("technician")) { setKiosk(false); toast("Kiosk screen off", "ok"); }
  else toast("The kiosk screen stays on: sign in as Technician or above to leave it.", "warn");
})();

function clock() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  const c = $("tb-clock");
  c.textContent = p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  c.title = d.toLocaleDateString(undefined, { weekday: "long", year: "numeric", month: "long", day: "numeric" });
}

function store(key, value) { try { if (value === null) localStorage.removeItem(key); else localStorage.setItem(key, value); } catch (e) { /* private mode */ } }

export function setTheme(theme) {
  const t = theme === "light" ? "light" : "dark";
  docEl.setAttribute("data-theme", t);
  store("clcv_theme", t);
  $("tb-theme").setAttribute("aria-pressed", String(t === "light"));
  window.dispatchEvent(new CustomEvent("clcv:theme", { detail: t }));
}
$("tb-theme").addEventListener("click", () => setTheme(docEl.getAttribute("data-theme") === "light" ? "dark" : "light"));
$("tb-theme").setAttribute("aria-pressed", String(docEl.getAttribute("data-theme") === "light"));

function setNav(collapsed) {
  if (collapsed) docEl.setAttribute("data-nav", "collapsed"); else docEl.removeAttribute("data-nav");
  store("clcv_nav", collapsed ? "collapsed" : null);
  $("nav-collapse").setAttribute("aria-expanded", String(!collapsed));
  window.dispatchEvent(new Event("resize"));            // the Run page refits its image
}
$("nav-collapse").addEventListener("click", () => setNav(docEl.getAttribute("data-nav") !== "collapsed"));
$("nav-collapse").setAttribute("aria-expanded", String(docEl.getAttribute("data-nav") !== "collapsed"));

// Full screen for a kiosk screen on the line (Escape or the same button leaves it).
$("tb-full").addEventListener("click", () => {
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  else if (docEl.requestFullscreen) docEl.requestFullscreen().catch(() => toast("Full screen is not allowed here.", "warn", "Press F11 instead."));
});
document.addEventListener("fullscreenchange", () => docEl.classList.toggle("is-full", !!document.fullscreenElement));

clock();
setInterval(clock, 1000);
renderCamera();
api("GET", "/api/station/status", undefined, { quiet: true }).then((st) => { window.clcvStatus = st; renderTopbar(st); })
  .catch(() => setLampState($("tb-state"), "NO STATUS", "s-fault"));
loadCamera();
// night 2 QA: 15 s (was 2 min) so an unplugged camera turns the status bar red while the station idles
setInterval(() => { if (document.visibilityState === "visible" && Date.now() - camLoadedAt > 14000) loadCamera(); }, 15000);
connect();
