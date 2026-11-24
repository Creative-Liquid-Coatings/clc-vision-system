// Shell: top bar (program, mode chip, station lamp, clock, theme, full screen, user), collapsible menu, bottom status
// bar (camera, trigger source, last cycle, version) and the single live event stream.
// Pages listen for window events "clcv:status" and "clcv:result" instead of opening their own streams.
// Night 2 (2026-11-23): Keyence-like shell for the Creative Liquid Coatings Vision System.
import { api, toast, fmtSig, fmtNum, statusClass } from "/static/js/common.js";
import { signIn } from "/static/js/ui.js";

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

// Mode chip: TEST amber, PRODUCTION green (Keyence: RUN / SETUP).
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
    $("tb-prog").textContent = ts.programs.map((e) => "P" + e.number).join(" / ");
    $("tb-sig").textContent = "";
    renderStatusbar(st);
  } else {
  $("tb-pnum").textContent = p ? "P" + p.number + " r" + p.revision : "P---";
  $("tb-prog").textContent = p ? (p.name || "") : "No program active";
  $("tb-sig").textContent = p ? (p.signature !== null && p.signature !== undefined ? fmtSig(p.signature) : (p.signature_hex || "")) : "";
  renderStatusbar(st);
  }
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
    camBad = !cam || cam.reachable === false;
    if (!cam) { camText = cams.length ? "No camera bound" : "No camera"; renderCamera(); return; }
    const id = cam.identity || {};
    camText = (id.model || id.serial || "Camera") + (bound.length > 1 ? " +" + (bound.length - 1) : "") +
      (cam.reachable === false ? " - NOT CONNECTED" : "");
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
