// Run screen, night 2 (2026-11-23): looks and works like a vision controller's run screen.
// The image is the hero (left: tool overlays, mouse-wheel zoom, drag pan, double-click fit, Live/Last). The right column
// keeps the Trigger (F5), the station extras slot (#rb-extras) and the program picker on top (sticky), then the big
// judgement with the first failing check and its action, the check list (value, limits bar, OK/NG; a click highlights
// the tool on the image), counters with the top NG reasons, and cycle time. A filmstrip of the last results runs under
// the image: a click shows that result here without touching the station; "Back to live" returns.
// Smooth back to back: the layout is static (templates/run.html) and built once; each status event updates only the
// parts whose content changed (keys), elements are reused, images load by URL (evidence is cached by the browser).
// Operation-screen pass (2026-11-25, lane RUN): an operation screen that also behaves like one.
// - Status line over the image: RUN, program "No.117" + name, trigger count, processing time, big total judgement.
// - Tool windows carry T001... labels in the judgement colour (overlay.js).
// - Right panel tabs Result | Statistics | Trend | Histogram (GET /api/stats/tools: one query over the last N = 50 /
//   200 / 1000 results; fetched once per new result and only while a statistics tab is shown; charts are plain SVG).
// - "Hold NG": a new NG freezes the main view on it until Release (Space); counters and the image history keep
//   updating. Image history filter All / NG only. Keys: F5 trigger, Space release, Left / Right step through history.
import { el, svgEl, api, fmtNum, fmtTime, badge, statusClass, triggerCount, whyLabel } from "/static/js/common.js";
import { can, needRole, errorBox, mount, cardHead, button, act, onLive, fmtAge, lockButton, helpTip, helpTipRight, signIn, confirmBox, limitsText, vbar } from "/static/js/ui.js";
import { zoomViewer, toolNo } from "/static/js/overlay.js";
import "/static/js/run-extras.js";   // automatic trigger and part identification (lead), mounted into #rb-extras
import { refreshQuality } from "/static/js/run-quality.js";
import { devicePicker } from "/static/js/device-picker.js";

const root = document.getElementById("root");
const $ = (id) => document.getElementById(id);
let data = null;
let status = null;
let running = false;      // this page's trigger is waiting for its result
let busySince = null;     // when the running inspection started (performance.now)
let tick = null;          // timer for the elapsed seconds
let progs = null;         // GET /api/programs (the program picker in the run bar); null = not loaded
let pickKey = "";         // the picker is rebuilt only when its content changes, so an open list is not closed
let pickNode = null;
let switching = false;    // a trial switch is being sent
let modeBusy = false;     // FIX2: a mode change is being sent: no software trigger until the station answers
let pickList = [];        // the choices the picker shows (number, revision, name, state)
let asking = false;       // the "Put ... on trial?" question is open
let view = "last";        // "last": follow the newest result; "live": camera image; "hist": a result picked in the filmstrip
let hist = null;          // the full result shown in "hist"
let histWant = null;      // the id being fetched for "hist"
let role = null;          // camera role shown in the image
let selTool = null;       // check selected in the list: highlighted on the image
let newWhileHist = false; // a new result arrived while an older one is shown
let cams = null;          // camera role -> serial (bound cameras), for the live image
let liveToken = 0;
const keys = {};          // last rendered content of each part; a part is rebuilt only when its key changes
const fullCache = new Map();
const filmNodes = new Map();
// operation-screen pass: hold, image history filter, tabs and statistics
const store = (k, v) => { try { if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch (err) { /* private mode */ } };
const stored = (k) => { try { return localStorage.getItem(k); } catch (err) { return null; } };
let holdOn = stored("clcv_run_hold") === "1";   // "Hold NG" switch (remembered)
let holding = false;      // the main view is frozen on an NG result (view "hist") until Release
let seenId = null;        // newest result id this page has seen (a hold only fires for results newer than the page)
let filmFilter = stored("clcv_run_film") === "ng" ? "ng" : "all";
let ngExtra = [];         // older NG results for the "NG only" image history (GET /api/results?total=NOT_OK: every result that is not OK)
let ngKey = "";
let tab = ["result", "stats", "trend", "hist"].includes(stored("clcv_run_tab")) ? stored("clcv_run_tab") : "result";
let statN = [50, 200, 1000].includes(Number(stored("clcv_run_n"))) ? Number(stored("clcv_run_n")) : 200;
let stats = null;         // last GET /api/stats/tools answer
let statsVer = 0;         // bumped once per answer: charts redraw at most once per result
let statsKey = "";        // program:revision|N|latest result id of the last request
let statsBusy = false;
let statsAgain = false;
let statsErr = null;
let subject = null;       // tool id the Trend / Histogram show
let toolNos = new Map();  // tool id -> "T001" for the shown result (program order)
const isReject = (name) => !["OK", "CHALLENGE_PASS", "TEST", "NONE"].includes(name);
const pad3 = (n) => String(n).padStart(3, "0");

const TILE = {
  OK: ["ok", "OK"], NG: ["ng", "NG"], NOT_EVALUATED: ["ne", "NOT EVALUATED"], TIMEOUT: ["ne", "NOT EVALUATED — TIMEOUT"],
  ABORTED: ["ne", "NOT EVALUATED — ABORTED"], TEST: ["warn", "TEST"], CHALLENGE_PASS: ["ok", "CHALLENGE PASS"],
  CHALLENGE_FAIL: ["ng", "CHALLENGE FAIL"], NONE: ["nr", "NO JUDGEMENT"],
};
const SHORT = { OK: "OK", NG: "NG", NOT_EVALUATED: "NE", TIMEOUT: "TO", ABORTED: "AB", TEST: "T", CHALLENGE_PASS: "CP", CHALLENGE_FAIL: "CF", NONE: "-" };
const CHIP = { OK: "OK", NG: "NG", NOT_EXECUTED: "--", ERROR: "ERR", REPORT_ONLY: "INFO", DISABLED: "OFF" };
const ms = (v) => (v === null || v === undefined ? "-" : fmtNum(v, 0) + " ms");
const sleep = (t) => new Promise((r) => setTimeout(r, t));
const has = (v) => v !== null && v !== undefined;
const filmClass = (name) => (name === "OK" || name === "CHALLENGE_PASS" ? "ok" : ["NOT_EVALUATED", "TIMEOUT", "ABORTED"].includes(name) ? "ne" : name === "TEST" ? "warn" : "ng");

// Run a part of the screen only when its content changed.
function changed(part, key) {
  if (keys[part] === key) return false;
  keys[part] = key;
  return true;
}

// ------------------------------------------------------------------------------------------------ judgement
function judgeView(st, r) {
  if (st.busy) return ["nr", "INSPECTING", "Waiting for the current result", ""];
  if (view === "hist" && r) {
    const [cls, text] = TILE[r.total_name] || ["nr", r.total_name];
    return [cls, text, whyLine(r), metaLine(r)];
  }
  if (st.mode === "production" && !st.ready) {
    return [st.state === "FAULT" ? "ne" : "nr", st.state === "FAULT" ? "FAULT" : "NOT READY", (st.not_ready[0] && st.not_ready[0].text) || "See the reasons below", ""];
  }
  if (!st.active_program) {
    return ["nr", "NO PROGRAM", st.mode === "production" ? "Load a program from the PLC or activate one" : "Set up a part to start testing", ""];
  }
  if (!r) return ["nr", "NO RESULT", st.mode === "production" ? "Waiting for the PLC trigger" : "Press Trigger (F5) or trigger from the PLC", ""];
  const [cls, text] = TILE[r.total_name] || ["nr", r.total_name];
  return [cls, text, whyLine(r), metaLine(r) + (r.is_test ? "  -  TEST: never releases a part" : "")];
}

function whyLine(r) {
  const f = r.first_fail_detail;
  if (r.total_name === "OK") return "Required checks passed";
  return f ? f.name + ": " + (f.message || String(f.status_name || "").replaceAll("_", " ")) : (r.headline || "");
}
// night 2 QA: with "Identify part" on, each part is judged by the program that recognised it - the tile names it
const metaLine = (r) => (has(r.program_number) ? "No." + String(r.program_number).padStart(3, "0") + (has(r.program_revision) ? " rev " + r.program_revision : "") + "  -  " : "") +
  "#" + r.id + "  -  part " + r.part_seq + (has(r.cycle_ms) ? "  -  " + ms(r.cycle_ms) : "");

function updateJudge(st, r) {
  const [cls, text, sub, meta] = judgeView(st, r);
  if (!changed("judge", [cls, text, sub, meta, view, holding].join("|"))) return;
  mount($("run-judge"), el("div", { class: "tile run-tile " + cls + (text.length > 9 ? " small-text" : ""), role: "status" },
    view === "hist" ? el("span", { class: "tile-tag" }, holding ? "NG HOLD" : "HISTORY") : null,
    el("span", { class: "tile-text" }, text),
    sub ? el("span", { class: "sub" }, sub) : null,
    meta ? el("span", { class: "sub2 tnum" }, meta) : null));
}

function firstFail(r) {
  if (!r || !r.first_fail_detail && (r.total_name === "OK" || !r.action)) return null;
  const f = r.first_fail_detail;
  const ne = r.total_name === "NOT_EVALUATED";
  return el("div", { class: "firstfail" + (ne ? " ne" : ""), role: "note" },
    el("div", { class: "ff-act", title: (f && f.action) || r.action || "" }, el("span", { class: "ff-label" }, "Action"), (f && f.action) || r.action || "-"),
    f?.crop_url ? el("a", { href: f.crop_url, target: "_blank", rel: "noopener", class: "ff-crop" },
      el("img", { src: f.crop_url, alt: f.name + " — recorded failure crop", loading: "lazy",
        onerror: (event) => { event.currentTarget.parentElement.hidden = true; } })) : null,
    el("div", { class: "row gap-s wrap" },
      f?.camera_role ? button("Show check on image", () => {
        if (view === "live") { view = "last"; render(); }
        selectTool(f.tool_id, f.camera_role);
      }, { kind: "sm" }) : null,
      el("a", { class: "small", href: "/results/" + r.id }, "Open evidence"),
      f && f.reason_code !== null ? el("span", { class: "ff-code muted small" }, "Reason " + f.reason_code) : null));
}

function updateFirstFail(r) {
  if (!changed("ff", r ? r.id + "|" + view : "none")) return;
  mount($("run-firstfail"), firstFail(r));
}

// ------------------------------------------------------------------------------------------------ banners
// QA pass (2026-11-25): the right column stays compact in every station state, so the judgement and the Result tab are
// in view without scrolling at 1366x768. A trial is one chip line; the not-ready reasons are one strip (first reason,
// "+N" more) whose details (every reason with its action, Diagnostics) open on click; challenge notes are one line too.
let stripOpen = false;    // the reasons strip is open (kept when the status updates)

function trialStrip(st) {
  const t = st.trial;
  const end = can("technician") ? button("End trial", async (e, b) => { if (await act(b, () => api("DELETE", "/api/station/trial"), "Trial ended")) load(); }, { kind: "sm" }) : null;
  const text = "No." + pad3(t.number) + " rev " + t.revision + "  -  " + t.state + ", not approved";
  return el("div", { class: "run-strip info", role: "status" },
    el("span", { class: "rs-chip" }, "TRIAL"),
    el("span", { class: "rs-txt tnum", title: "On trial: " + text + ". Results are TEST and never release a part." }, text),
    helpTip("", el("p", {}, el("b", {}, "What is a trial? "), "Results are flagged TEST and never release a part."),
      el("p", {}, "Production needs Quality to approve this revision, then activate it on the Programs page."),
      el("p", {}, "Engineers switch the trial program with the Program list above.")), end);
}

function reasonStrip(kind, chip, title, reasons, alert) {
  const all = reasons.map((r) => r.text + (r.action ? "  >  " + r.action : "")).join("\n");
  const d = el("details", { class: "run-strip rs-reasons " + kind, role: alert ? "alert" : null, open: stripOpen ? true : null },
    el("summary", { title: title + ":\n" + all + "\n(click for details)" },
      el("span", { class: "rs-chip" }, chip),
      el("span", { class: "rs-txt" }, reasons[0].text),
      reasons.length > 1 ? el("span", { class: "rs-more tnum", title: reasons.length + " reasons" }, "+" + (reasons.length - 1)) : null,
      el("span", { class: "rs-open", "aria-hidden": "true" })),
    el("div", { class: "rs-body" },
      el("div", { class: "b-title" }, title),
      el("ul", {}, reasons.map((r) => el("li", {}, r.text, r.action ? el("span", { class: "act" }, "  >  " + r.action) : null))),
      el("a", { class: "btn sm", href: "/diagnostics" }, "Diagnostics")));
  d.addEventListener("toggle", () => { stripOpen = d.open; });
  return d;
}

// lane PIN: something outside the station (another program on this PC, a camera app) changed the camera's exposure,
// gain, white balance ... and the station put its settings back before the inspection. Shown once: until OK is pressed
// on this screen (remembered per browser), then only the audit log keeps it.
const NOTICE_SEEN = "clcv.run.cameraNotice";
let lastBanners = null;
function noticeKey(n) { return n ? String(n.at || "") + "#" + String(n.id || "") : ""; }
function noticeSeen() { try { return localStorage.getItem(NOTICE_SEEN) || ""; } catch (e) { return ""; } }
function cameraNoticeStrip(st) {
  const n = st.camera_notice;
  if (!n || !n.text || noticeSeen() === noticeKey(n)) return null;
  const detail = Object.entries(n.changes || {}).map(([k, v]) => k + ": station " + v[0] + ", found " + v[1]).join("\n");
  const ok = button("OK", () => {
    try { localStorage.setItem(NOTICE_SEEN, noticeKey(n)); } catch (e) { /* private mode: shown until reload */ }
    if (lastBanners) { changed("banners", ""); updateBanners(...lastBanners); }
  });
  return el("div", { class: "run-strip " + (n.restored ? "info" : "warn"), role: "status" },
    el("span", { class: "rs-chip" }, "CAMERA"),
    el("span", { class: "rs-txt", title: n.text + (detail ? "\n" + detail : "") + (n.at ? "\n" + fmtTime(n.at) : "") }, n.text), ok);
}

// OPSFIX (QA4-B m1 / QA3 #19): a switch to Production ended a trial - said once on the Run screen (OK hides it in
// this browser); the audit keeps it (station.mode trial_ended + station.trial_end).
const TRIAL_ENDED_SEEN = "clcv.run.trialEnded";
function trialEndedSeen() { try { return localStorage.getItem(TRIAL_ENDED_SEEN) || ""; } catch (e) { return ""; } }
function trialEndedStrip(st) {
  const n = st.trial_ended;
  if (!n || !n.text || trialEndedSeen() === String(n.ts || "")) return null;
  const ok = button("OK", () => {
    try { localStorage.setItem(TRIAL_ENDED_SEEN, String(n.ts || "")); } catch (e) { /* private mode: shown until reload */ }
    if (lastBanners) { changed("banners", ""); updateBanners(...lastBanners); }
  }, { kind: "sm" });
  return el("div", { class: "run-strip info", role: "status", id: "run-trial-ended" },
    el("span", { class: "rs-chip" }, "TRIAL ENDED"),
    el("span", { class: "rs-txt", title: n.text + (n.ts ? "\n" + fmtTime(n.ts) : "") }, n.text), ok);
}

function banners(st, ch) {
  const out = [];
  const note = cameraNoticeStrip(st);
  if (note) out.push(note);
  // a bound camera another program on this PC holds: its name and what to do (HD Camera + the old app, 2026-11-25)
  // (the station's own not-ready reasons say it too since lane FIX: then the reasons strip below carries it alone)
  const said = new Set((st.not_ready || []).map((x) => x.text));
  const held = ((data && data.cameras_held) || []).filter((h) => !said.has(h.message));
  if (held.length) out.push(reasonStrip("fault", "CAMERA", "Camera in use by another program", held.map((h) => ({ text: h.message, action: h.action })), true));
  if (st.trial) out.push(trialStrip(st));
  const ended = trialEndedStrip(st);
  if (ended) out.push(ended);
  const reasons = (st.not_ready || []).filter((r) => r.bit !== 1);
  if (reasons.length && (st.mode === "production" || st.state === "FAULT")) {
    const fault = st.state === "FAULT";
    out.push(reasonStrip(fault ? "fault" : "warn", fault ? "FAULT" : "NOT READY",
      fault ? "Station fault" + (st.mode === "production" ? ": production is held" : "") : "Not ready: the PLC will not trigger", reasons, true));
  }
  if (ch && ch.error) {
    out.push(el("div", { class: "run-strip warn" }, el("span", { class: "rs-chip" }, "CHALLENGE"),
      el("span", { class: "rs-txt", title: ch.error + (ch.action ? "\n" + ch.action : "") }, ch.error), el("a", { class: "btn sm", href: "/challenge" }, "Challenge")));
  } else if (ch && ch.state === "DUE_SOON") {
    out.push(el("div", { class: "run-strip info" }, el("span", { class: "rs-chip" }, "CHALLENGE"),
      el("span", { class: "rs-txt", title: "Plan the red-rabbit run before " + fmtTime(ch.due_at) + "." }, "Challenge parts due " + fmtAge(ch.due_at)),
      el("a", { class: "btn sm", href: "/challenge" }, "Challenge")));
  }
  return out;
}

function linkBtn(label, href, kind, minRole) {
  if (minRole && !can(minRole)) return button(label, () => {}, { kind, disabled: true, why: needRole(minRole) });
  return el("a", { class: "btn" + (kind ? " " + kind : ""), href }, label);
}

// Test mode: what to do next, in plain words (no red banner; nothing is wrong with being in Test mode).
function nextStep(st) {
  if (st.mode === "production" || st.state === "FAULT") return null;
  if (!st.active_program) {
    return el("div", { class: "next-step" },
      el("div", { class: "grow" }, el("div", { class: "b-title" }, "Set up a part to start testing"),
        el("div", { class: "row gap-s wrap" }, "No part program is loaded yet.",
          helpTip("How?", "Set up a new part: capture pictures of a good part, let Auto-detect find the features and build the checks, then try the program here on the real camera. An engineer can also pick an existing program in the Program list above."))),
      el("div", { class: "row gap-s wrap" },
        linkBtn("Set up a new part", "/setup", "primary", "engineer"),
        el("a", { class: "btn", href: "/programs" }, "Programs"),
        el("a", { class: "btn", href: "/cameras" }, "Cameras")));
  }
  const reasons = (st.not_ready || []).filter((r) => r.bit !== 1);
  if (!reasons.length) return null;
  return reasonStrip("info", "CHECK SETUP", "Before the next test", reasons, false);   // one line; details on click
}

function updateBanners(st, ch) {
  lastBanners = [st, ch];
  const key = JSON.stringify([st.trial || null, st.not_ready || [], st.state, st.mode, !!st.active_program, ch || null, can("technician"),
    noticeKey(st.camera_notice), noticeSeen(), st.trial_ended || null, trialEndedSeen()]);
  if (!changed("banners", key)) return;
  mount($("run-banners"), ...banners(st, ch), nextStep(st));
}

// ------------------------------------------------------------------------------------------------ checks
// night 2 QA: a check without a limit showed every raw value ("count 1.00, texts 2624..., text 26..." or
// "regions 1.00, ocr_ms 168.02, ..."): show what an operator reads - the code text, the date, the paint - else the
// first two values.
const PRIMARY = ["text", "latest", "date", "paint", "paint_name", "colour", "color", "color_name", "found", "code"];
function valueText(t) {
  const v = t.values || {};
  if (t.status_name === "NOT_EXECUTED" || t.status_name === "ERROR") return t.message || "no value";
  for (const k of PRIMARY) {
    const x = v[k];
    if (x !== undefined && x !== null && x !== "" && typeof x !== "object") return typeof x === "number" ? k + " " + fmtNum(x) : String(x);
  }
  const bits = Object.entries(v).filter(([k, x]) => !["x_px", "y_px", "angle_deg"].includes(k) && !/_ms$/.test(k) && typeof x !== "object")
    .slice(0, 2).map(([k, x]) => k + " " + (typeof x === "number" ? fmtNum(x) : x));
  return bits.join(", ") || "-";
}

// The check a row shows: the first failing one, else the first.
const mainCheck = (t) => (t.checks || []).find((c) => c.valid && !c.ok) || (t.checks || [])[0] || null;

// Operation-screen pass: one row per tool like a controller's result list - No. (T001, program order), tool, value, lower and
// upper limit, judgement. A failing row also shows its limits bar, message and action.
const limNum = (v) => (has(v) ? fmtNum(v) : "-");
function checkRow(t) {
  const bad = !["OK", "REPORT_ONLY", "DISABLED"].includes(t.status_name);
  const ran = !(t.status_name === "NOT_EXECUTED" || t.status_name === "ERROR");
  const c = ran ? mainCheck(t) : null;
  const lim = mainCheck(t);
  const value = c && c.valid ? fmtNum(c.value) + (c.unit ? " " + c.unit : "") : ran ? valueText(t) : "no value";   // the message is on the line below
  const tip = (toolNos.get(t.tool_id) || "") + " " + t.name + " (" + t.type + ")" + (t.gating ? "" : ", report only") +
    (t.checks || []).map((k) => "\n" + k.name + ": " + (k.valid ? fmtNum(k.value) + (k.unit ? " " + k.unit : "") : "no value") + "   limits " + limitsText(k)).join("") +
    "\nClick: mark it on the image and chart it (Trend / Histogram).";
  const row = el("div", { class: "ck" + (bad ? " bad" : "") + (t.gating ? "" : " ro") + (t.tool_id === selTool ? " sel" : ""), role: "button", tabindex: "0",
    "aria-pressed": String(t.tool_id === selTool), dataset: { tool: t.tool_id, role: t.camera_role || "" }, title: tip },
    el("span", { class: "ck-no tnum" }, toolNos.get(t.tool_id) || ""),
    el("span", { class: "ck-name" }, t.name, t.gating ? null : el("small", {}, " info")),
    el("span", { class: "ck-val " + (c && c.valid ? (c.ok ? "ok-text" : "ng-text") : "muted") }, value),
    el("span", { class: "ck-lim tnum" }, lim ? limNum(lim.lo) : "-"),
    el("span", { class: "ck-lim tnum" }, lim ? limNum(lim.hi) : "-"),
    el("span", { class: "ck-chip " + statusClass(t.status_name) }, CHIP[t.status_name] || t.status_name),
    bad && c && c.valid ? vbar(c) : null,
    bad && (t.message || t.action) ? el("div", { class: "ck-msg" }, t.message || "", t.action ? el("span", { class: "act" }, "  >  " + t.action) : null) : null);
  const pick = () => selectTool(selTool === t.tool_id ? null : t.tool_id, t.camera_role);
  row.addEventListener("click", pick);
  row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
  row.addEventListener("mouseenter", () => viewer.highlight(t.tool_id));
  row.addEventListener("mouseleave", () => viewer.highlight(selTool));
  return row;
}

function selectTool(id, toolRole) {
  selTool = id;
  if (id) subject = id;                         // the clicked tool is what Trend and Histogram show
  renderTab();
  document.querySelectorAll("#run-checks .ck").forEach((n) => {
    const on = n.dataset.tool === id;
    n.classList.toggle("sel", on);
    n.setAttribute("aria-pressed", String(on));
  });
  const r = shown();
  if (id && toolRole && r && toolRole !== role && (r.images || []).some((i) => i.role === toolRole)) { role = toolRole; render(); }
  viewer.highlight(selTool);
}

function updateChecks(r) {
  if (!changed("checks", r ? r.id + "|" + (r.tools || []).length : "none")) return;
  const box = $("run-checks");                  // the Result tab (the tab bar decides whether it is shown)
  if (!r) { mount(box, el("div", { class: "muted small rt-empty" }, "No result yet.")); return; }
  toolNos = new Map((r.tools || []).map((t, i) => [t.tool_id, toolNo(i)]));
  if (selTool && !(r.tools || []).some((t) => t.tool_id === selTool)) selTool = null;
  const bad = (r.tools || []).filter((t) => !["OK", "REPORT_ONLY", "DISABLED"].includes(t.status_name)).length;
  // switched-off helpers (e.g. the clip templates a quick setup teaches) are not checks for the operator
  const list = (r.tools || []).filter((t) => t.status_name !== "DISABLED");
  mount(box, cardHead(el("h2", {}, "Checks ", el("span", { class: "muted small tnum" }, list.length + (bad ? "  -  " + bad + " not OK" : ""))),
    helpTipRight("", "Click a tool to mark it on the image and to chart it on the Trend and Histogram tabs; click it again to clear the mark. Hover to see its limits.")),
  list.length ? el("div", { class: "cklist" },
    el("div", { class: "ck ck-head", "aria-hidden": "true" }, el("span", {}, "No."), el("span", {}, "Tool"), el("span", { class: "r" }, "Value"),
      el("span", { class: "r" }, "Lower"), el("span", { class: "r" }, "Upper"), el("span", { class: "c" }, "Judge")),
    list.map(checkRow)) : el("div", { class: "muted small" }, "This result carries no check results. " + (r.headline || "")));
}

// ------------------------------------------------------------------------------------------------ counters
function counter(label, value, cls) { return el("div", { class: "counter" + (cls ? " " + cls : "") }, el("div", { class: "n" }, value), el("div", { class: "l" }, label)); }

// Results of the current kind (Test mode: TEST results; Production: production parts) among the last ones.
function sameKind(test) {
  return ((data && data.recent) || []).filter((r) => (test ? r.is_test : !r.is_test && r.challenge_part === null));
}

// Test mode without station test counters: count the TEST results among the last ones.
function countRecent(list) {
  if (!list.length) return {};
  const ok = list.filter((r) => r.total_name === "OK").length;
  const ng = list.filter((r) => r.total_name !== "OK" && r.total_name !== "NOT_EVALUATED").length;
  return { total: list.length, ok, ng, not_evaluated: list.length - ok - ng, yield_pct: (100 * ok) / list.length, since: list[list.length - 1].finished_at || list[list.length - 1].started_at };
}

function cycleNow(st, test) {
  const vals = sameKind(test).map((r) => r.cycle_ms).filter((v) => typeof v === "number");
  if (vals.length) return { last: vals[0], avg: vals.reduce((a, b) => a + b, 0) / vals.length, n: vals.length };
  const c = (st.cycle_ms && has(st.cycle_ms.p50)) ? st.cycle_ms : ((data && data.cycle) || {});
  return { last: c.last, avg: has(c.mean) ? c.mean : c.p50, n: c.n || 0 };
}

function toolName(id) {
  for (const r of [data && data.result, hist]) {
    const t = r && (r.tools || []).find((x) => x.tool_id === id);
    if (t) return t.name;
  }
  return id;
}

function ngReasons(test) {
  const list = sameKind(test);
  const counts = new Map();
  for (const r of list) {
    if (r.total_name === "OK" || r.total_name === "CHALLENGE_PASS") continue;
    const k = r.first_fail ? toolName(r.first_fail) : String(r.total_name).replaceAll("_", " ");
    counts.set(k, (counts.get(k) || 0) + 1);
  }
  return { n: list.length, top: [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 3) };
}

function updateCounters(st) {
  const test = st.mode !== "production";                 // Test mode: the TEST results are what matters
  const c = (test ? st.test_counters : st.counters) || (test ? countRecent(sameKind(true)) : {});
  const cyc = cycleNow(st, test);
  const why = ngReasons(test);
  if (!changed("counters", JSON.stringify([test, c, cyc, why]))) return;
  const n = (k) => (c[k] === undefined || c[k] === null ? "-" : c[k]);
  const reset = can("technician") ? button("Reset", async (e, b) => {
    if (!await confirmBox("Reset the counters", "Reset the production counters? The audit trail records who reset them.", "Reset", "Cancel")) return;
    const s = await act(b, () => api("POST", "/api/station/reset-counters"), "Counters reset");
    if (s) { status = s; data.status = s; render(); }
  }, { title: "Reset counters (technician)", kind: "sm" }) : null;
  const yieldTxt = has(c.yield_pct) ? fmtNum(c.yield_pct, 1) + "\u00a0%" : "-";   // QA4: no wrap before the % sign at 1366
  mount($("run-counters"),
    cardHead(test ? "Test results" : "Counters", reset),
    el("div", { class: "counters" }, counter("Total", n("total")), counter("OK", n("ok"), "c-ok"), counter("NG", n("ng"), "c-ng"), counter("Yield", yieldTxt)),
    el("div", { class: "cyc" },
      el("div", { class: "cyc-item" }, el("span", { class: "l" }, "Cycle last"), el("b", { class: "tnum" }, ms(cyc.last))),
      el("div", { class: "cyc-item" }, el("span", { class: "l" }, "Average"), el("b", { class: "tnum" }, ms(cyc.avg))),
      el("div", { class: "cyc-item" }, el("span", { class: "l" }, "Not eval."), el("b", { class: "tnum" }, n("not_evaluated")))),
    el("div", { class: "reasons" },
      el("div", { class: "l" }, "NG reasons", el("span", { class: "faint" }, "  last " + why.n + (test ? " tests" : " parts"))),
      why.top.length ? el("ol", {}, why.top.map(([name, k]) => el("li", {}, el("span", { class: "rs-name" }, name), el("b", { class: "tnum" }, k))))
        : el("div", { class: "muted small" }, why.n ? "No NG in the last " + why.n : "No results yet")),
    el("div", { class: "small faint since" }, "Since " + fmtTime(c.since) + (test ? "  -  TEST results never count as production" : "")));
}

// ------------------------------------------------------------------------------------------------ status line (operation-screen pass)
// Over the image, like a controller: RUN, program number + name, trigger count, processing time, and the big total
// judgement of the result on the image (the newest one, a held NG or a history pick).
function stationCount(st) {
  const n = triggerCount(st);            // every trigger (production + test): the same number as the top bar
  if (n !== null) return n;
  const c = st.mode !== "production" ? countRecent(sameKind(true)) : {};
  return has(c.total) ? c.total : null;
}

function statusLine(st, r) {
  const prog = r && has(r.program_number) ? { number: r.program_number, revision: r.program_revision, name: (r.program && r.program.name) || "" }
    : st.active_program;
  const item = (label, value, cls) => el("span", { class: "rs-item" + (cls ? " " + cls : "") }, el("span", { class: "rs-l" }, label), el("b", { class: "tnum" }, value));
  return [
    el("span", { class: "rs-mode" }, "RUN"),
    st.mode === "test" ? el("span", { class: "rs-test", title: "Test mode: results are TEST and never release a part" }, "TEST") : null,
    prog ? el("span", { class: "rs-prog", title: "No." + pad3(prog.number) + " rev " + prog.revision + " " + (prog.name || "") },
      el("b", { class: "tnum" }, "No." + pad3(prog.number)), el("span", { class: "rs-pname" }, prog.name || ""), el("small", { class: "tnum" }, "r" + prog.revision))
      : el("span", { class: "rs-prog muted" }, "No program"),
    item("Trigger", has(stationCount(st)) ? String(stationCount(st)) : "-", "rs-count"),
    item("Time", r && has(r.cycle_ms) ? fmtNum(r.cycle_ms, 0) + " ms" : "-", "rs-time"),
  ];
}

function updateStatusLine(st, r) {
  const prog = st.active_program;
  const key = JSON.stringify([st.mode, prog && [prog.number, prog.revision, prog.name], r && [r.id, r.total_name, r.cycle_ms, r.program_number, r.program_revision],
    stationCount(st), view, holding]);
  if (!changed("sline", key)) return;
  mount($("rs-line"), statusLine(st, r));
  const [cls, text] = r && view !== "live" ? (TILE[r.total_name] || ["nr", r.total_name]) : ["nr", "---"];
  const short = text === "NOT EVALUATED" ? "N.E." : text.replace("NG - ", "");
  mount($("rs-judge"), el("div", { class: "rs-box " + cls + (short.length > 4 ? " long" : ""), title: r ? text + " - #" + r.id : "No result" },
    holding ? el("span", { class: "rs-tag" }, "HOLD") : view === "hist" ? el("span", { class: "rs-tag" }, "HISTORY") : null, short));
}

// ------------------------------------------------------------------------------------------------ hold NG (operation-screen pass)
// When "Hold NG" is on, a new NG result freezes the main view on it (newest NG) until Release (or Space). Newer
// results still update the counters, the image history and the statistics.
function checkHold() {
  const r = data && data.result;
  if (!r) return;
  if (seenId === null || r.id <= seenId) { if (seenId === null) seenId = r.id; return; }   // never freeze on what was already there
  seenId = r.id;
  if (!holdOn || !isReject(r.total_name)) return;
  liveToken++;
  fullCache.set(r.id, r);
  view = "hist"; hist = r; holding = true; newWhileHist = false; histWant = null;
  keys.viewer = "";
}

function release() {
  if (!holding) return;
  backToLive();
}

function setHold(on) {
  holdOn = on;
  store("clcv_run_hold", on ? "1" : null);
  if (!on && holding) backToLive(); else render();
}

function updateHold() {
  const box = $("rv-hold");
  if (!changed("hold", holding ? "on|" + (hist && hist.id) + "|" + newWhileHist : "off")) return;
  box.hidden = !holding;
  if (!holding) { box.replaceChildren(); return; }
  mount(box, el("span", { class: "hold-t" }, "NG HOLD"), el("span", { class: "hold-m" }, "#" + hist.id + (newWhileHist ? "  -  newer results arrived" : "") + "  -  press Release"),
    button("Release", () => release(), { kind: "sm primary hold-rel", title: "Show the newest result again (Space)" }), el("kbd", {}, "Space"));
}

// ------------------------------------------------------------------------------------------------ image history filter (operation-screen pass)
function filmList(recent) {
  const all = (recent || []).slice(0, 16);
  if (filmFilter !== "ng") return all;
  const seen = new Set();
  return [...all, ...ngExtra].sort((a, b) => b.id - a.id).filter((r) => isReject(r.total_name) && !seen.has(r.id) && seen.add(r.id)).slice(0, 16);
}

async function loadNg(force) {
  if (filmFilter !== "ng") return;
  const latest = data && data.result;
  const key = latest ? latest.id + "|" + (isReject(latest.total_name) ? "ng" : "ok") : "none";
  if (!force && (key === ngKey || (latest && !isReject(latest.total_name) && ngKey))) return;   // a new OK adds nothing
  ngKey = key;
  try {
    const d = await api("GET", "/api/results?total=NOT_OK&limit=16", undefined, { quiet: true });
    ngExtra = (d && d.items) || [];
    keys.film = "";
    render();
  } catch (err) { /* the strip still shows the NG among the last results */ }
}

function setFilmFilter(f) {
  filmFilter = f;
  store("clcv_run_film", f === "ng" ? "ng" : null);
  render();
  loadNg(true);
}

function updateFilmTools() {
  const n = filmList(data && data.recent).length;
  if (!changed("fstools", filmFilter + "|" + n + "|" + holdOn)) return;
  // "Hold NG" keeps the newest NG on the screen until it is released (remembered on this screen)
  const hb = el("button", { type: "button", class: "btn sm hold-tg" + (holdOn ? " on" : ""), "aria-pressed": String(holdOn),
    title: holdOn ? "Hold NG is on: a new NG stays on the screen until Release (Space)" : "Hold NG: keep a new NG on the screen until it is released" },
  el("i", { class: "hold-dot", "aria-hidden": "true" }), "Hold NG");
  hb.addEventListener("click", () => setHold(!holdOn));
  mount($("fs-tools"), hb, el("div", { class: "fs-filter", role: "group", "aria-label": "Image history filter" },
    ["all", "ng"].map((f) => {
      const b = el("button", { type: "button", "aria-pressed": String(filmFilter === f), title: f === "ng" ? "Show only NG results" : "Show every result" }, f === "ng" ? "NG only" : "All");
      b.addEventListener("click", () => setFilmFilter(f));
      return b;
    })), el("span", { class: "fs-n tnum", title: "Results in the strip" }, String(n)));
}

// ------------------------------------------------------------------------------------------------ keyboard (operation-screen pass)
// Space releases a held NG; Left / Right step through the image history (older / newer). Not while typing, in a
// dialog, or with a list open.
function stepHistory(dir) {
  const list = filmList(data && data.recent);
  const latest = data && data.result;
  const cur = view === "hist" && hist ? hist.id : latest ? latest.id : null;
  if (cur === null || !list.length) return;
  const target = dir < 0 ? list.find((x) => x.id < cur) : [...list].reverse().find((x) => x.id > cur);
  if (!target) { if (dir > 0 && view === "hist") backToLive(); return; }
  showHistory(target.id);
}

document.addEventListener("keydown", (e) => {
  if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
  const t = e.target;
  if (t && t.closest && t.closest("input, select, textarea, dialog, [contenteditable]")) return;
  if (e.key === " " && holding) { e.preventDefault(); release(); return; }
  if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
    if (t && t.closest && t.closest("[role=tablist]")) return;
    e.preventDefault();
    stepHistory(e.key === "ArrowLeft" ? -1 : 1);
  }
});

// ------------------------------------------------------------------------------------------------ tabs (operation-screen pass)
const TABS = { result: "run-checks", stats: "run-stats", trend: "run-trend", hist: "run-hist" };
function setTab(name) {
  tab = name;
  store("clcv_run_tab", name === "result" ? null : name);
  for (const [k, id] of Object.entries(TABS)) {
    $(id).hidden = k !== name;
    const b = $("tab-" + k);
    b.setAttribute("aria-selected", String(k === name));
    b.tabIndex = k === name ? 0 : -1;
  }
  renderTab();
  loadStats();
}
for (const k of Object.keys(TABS)) $("tab-" + k).addEventListener("click", () => setTab(k));
$("run-tabs").querySelector("[role=tablist]").addEventListener("keydown", (e) => {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  const names = Object.keys(TABS);
  const next = names[(names.indexOf(tab) + (e.key === "ArrowRight" ? 1 : names.length - 1)) % names.length];
  e.preventDefault();
  setTab(next);
  $("tab-" + next).focus();
});

// The program the statistics follow: the program of the result on the image, else the station's program.
function statsTarget() {
  const r = shown() || (data && data.result);
  if (r && has(r.program_number) && has(r.program_revision)) return [r.program_number, r.program_revision];
  const p = status && status.active_program;
  return p && has(p.number) && has(p.revision) ? [p.number, p.revision] : null;
}

// One request per new result (and per N / program change), only while a statistics tab is shown; a result that
// arrives during a request asks once more afterwards.
async function loadStats(force) {
  if (tab === "result" || !data) return;
  const t = statsTarget();
  if (!t) return;
  const key = t.join(":") + "|" + statN + "|" + (data.result ? data.result.id : 0);
  if (!force && key === statsKey) return;
  if (statsBusy) { statsAgain = true; return; }
  statsBusy = true; statsKey = key;
  try {
    stats = await api("GET", "/api/stats/tools?program=" + t[0] + "&revision=" + t[1] + "&limit=" + statN, undefined, { quiet: true });
    statsErr = null;
  } catch (err) {
    statsErr = err;
  } finally {
    statsBusy = false;
  }
  statsVer++;
  renderTab();
  if (statsAgain) { statsAgain = false; loadStats(); }
}

function setN(n) {
  statN = n;
  store("clcv_run_n", n === 200 ? null : String(n));
  loadStats(true);
  renderTab();
}

function nSeg() {
  return el("div", { class: "seg seg-s rt-n", role: "group", "aria-label": "Last N results" }, [50, 200, 1000].map((n) => {
    const b = el("button", { type: "button", "aria-pressed": String(statN === n), title: "Statistics over the last " + n + " results" }, String(n));
    b.addEventListener("click", () => setN(n));
    return b;
  }));
}

const statTool = (id) => (stats && stats.tools || []).find((t) => t.tool_id === id) || null;
// Trend / Histogram subject: the clicked tool, else the first failing tool with a value, else the first with a value.
function subjectTool() {
  const tools = (stats && stats.tools) || [];
  const chartable = (t) => t && t.key && t.n > 0;
  if (subject && statTool(subject)) return statTool(subject);
  const r = shown();
  const failing = r && r.first_fail ? statTool(r.first_fail) : null;
  return chartable(failing) ? failing : tools.find(chartable) || tools[0] || null;
}

function statsMessage() {
  if (statsErr) return el("div", { class: "rt-empty" }, el("strong", {}, statsErr.message || "Statistics are not available"), " ",
    button("Retry", () => loadStats(true), { kind: "sm" }));
  if (!stats) return el("div", { class: "loading rt-empty" }, el("span", { class: "spinner" }), "Loading statistics...");
  if (!stats.count) {
    return el("div", { class: "muted small rt-empty" }, stats.cleared && stats.cleared.at
      ? "No results since the statistics were cleared (" + fmtTime(stats.cleared.at) + (stats.cleared.by ? ", " + stats.cleared.by : "") + "). They start again with the next result."
      : "No results of this program yet.");
  }
  return null;
}

const winText = (s) => "Last " + s.count + (s.count < s.limit ? " (of " + s.limit + ")" : "") + " results of No." + pad3(s.program) + " rev " + s.revision +
  (s.window && s.window.since ? "  -  since " + fmtTime(s.window.since) : "") +
  (s.cleared && s.cleared.at ? "  -  cleared " + fmtTime(s.cleared.at) + (s.cleared.by ? " by " + s.cleared.by : "") : "");

// "Clear statistics" (engineer and above): statistics, trend and histogram start again from the next result of the
// program. Stored results and pictures are kept (POST /api/stats/clear, audited).
function clearStatsButton(s) {
  if (!s || s.program === null || s.program === undefined) return null;
  if (!can("engineer")) return button("Clear statistics", () => {}, { kind: "sm", disabled: true, why: needRole("engineer") });
  return button("Clear statistics", async (e, b) => {
    const go = await confirmBox("Clear statistics", "Start statistics, trend and histogram again from the next result of No." +
      pad3(s.program) + "? Stored results and pictures are kept.", "Clear", "Cancel");
    if (!go) return;
    if (await act(b, () => api("POST", "/api/stats/clear", { program: s.program }), "Statistics cleared")) loadStats(true);
  }, { kind: "sm" });
}

// lane TUNE: "Set limits from good results" (engineer and above): its own page for this program revision - pick the
// results of good parts (default: the last N in Test mode), preview old vs new limits, save a new DRAFT revision.
function limitsButton(s) {
  if (!s || s.program === null || s.program === undefined) return null;
  const href = "/programs/" + s.program + "/limits?rev=" + encodeURIComponent(s.revision) + "&n=" + encodeURIComponent(Math.max(5, Math.min(200, s.count || 20)));
  if (!can("engineer")) return button("Set limits from good results", () => {}, { kind: "sm", disabled: true, why: needRole("engineer") });
  return button("Set limits from good results", () => { location.href = href; }, { kind: "sm" });
}

function subjectPicker(cur) {
  const tools = (stats && stats.tools) || [];
  const sel = el("select", { class: "rt-subj", "aria-label": "Tool to chart" }, tools.map((t) =>
    el("option", { value: t.tool_id, selected: cur && t.tool_id === cur.tool_id ? true : null, disabled: t.key && t.n ? null : true },
      t.no + "  " + t.name + (t.key ? "" : "  (no value)"))));
  sel.addEventListener("change", () => { subject = sel.value; renderTab(); });
  return sel;
}

function updateStatsTab() {
  const box = $("run-statwin");
  const key = [statsVer, statN, subject].join("|");
  if (!changed("statwin", key)) return;
  const msg = statsMessage();
  const head = el("div", { class: "rt-bar" }, el("span", { class: "rt-title" }, "Statistics"), nSeg());
  if (msg) { mount(box, head, msg); return; }
  const s = stats;
  const cell = (label, value, cls) => el("div", { class: "counter" + (cls ? " " + cls : "") }, el("div", { class: "n" }, value), el("div", { class: "l" }, label));
  const rows = s.tools.map((t) => el("tr", { class: (t.ng ? "ng-row" : "") + (t.tool_id === subject ? " sel" : ""), title: t.name + (t.key ? "  -  " + t.key + (t.unit ? " (" + t.unit + ")" : "") : "  -  no measured value") },
    el("td", { class: "tnum" }, t.no), el("td", { class: "st-name" }, t.name),
    el("td", { class: "num" }, String(t.n)), el("td", { class: "num" }, fmtNum(t.min)), el("td", { class: "num" }, fmtNum(t.max)),
    el("td", { class: "num" }, fmtNum(t.mean)), el("td", { class: "num" }, fmtNum(t.sigma, 3)),
    el("td", { class: "num" + (t.ng ? " ng-text" : "") }, String(t.ng))));
  rows.forEach((tr, i) => tr.addEventListener("click", () => { const t = s.tools[i]; selectTool(t.tool_id, t.camera_role); keys.statwin = ""; updateStatsTab(); }));
  mount(box, head,
    el("div", { class: "counters st-counters" }, cell("Count", String(s.count)), cell("OK", String(s.ok), "c-ok"), cell("NG", String(s.ng + s.not_evaluated), "c-ng"),
      cell("NG rate", has(s.ng_rate_pct) ? fmtNum(s.ng_rate_pct, 1) + "\u00a0%" : "-")),
    el("div", { class: "cyc" },
      el("div", { class: "cyc-item" }, el("span", { class: "l" }, "Cycle last"), el("b", { class: "tnum" }, ms(s.cycle.last))),
      el("div", { class: "cyc-item" }, el("span", { class: "l" }, "Average"), el("b", { class: "tnum" }, ms(s.cycle.avg))),
      el("div", { class: "cyc-item" }, el("span", { class: "l" }, "Max"), el("b", { class: "tnum" }, ms(s.cycle.max)))),
    el("div", { class: "st-wrap" }, el("table", { class: "t st-tbl" },
      el("thead", {}, el("tr", {}, ["No.", "Tool", "n", "Min", "Max", "Average", "Sigma", "NG"].map((h, i) => el("th", { class: i > 1 ? "num" : null }, h)))),
      el("tbody", {}, rows))),
    el("div", { class: "small faint st-win" }, winText(s) + ".  NG includes not evaluated.",
      helpTip("", "The window is the last N stored results of this program revision (challenge parts left out), counted from the last 'Clear statistics'. Sigma is the sample standard deviation. Clearing never deletes results or pictures.")),
    el("div", { class: "st-clear" }, clearStatsButton(s), limitsButton(s)));
}

// ---- SVG charts (no library): plain elements, colours from the theme (run.css), redrawn once per new answer.
function niceTicks(a, b, n) {
  const span = b - a || 1;
  const step0 = span / Math.max(1, n);
  const mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= step0) || step0;
  const out = [];
  for (let v = Math.ceil(a / step) * step; v <= b + step * 1e-9; v += step) out.push(Math.round(v / step) * step);
  return out;
}

function valueRange(vals, lo, hi) {
  const pts = vals.concat([lo, hi].filter(has));
  let a = Math.min(...pts), b = Math.max(...pts);
  if (a === b) { const d = Math.abs(a) * 0.05 || 1; a -= d; b += d; }
  const pad = (b - a) * 0.08;
  return [a - pad, b + pad];
}

const chartWidth = (box) => Math.max(260, Math.round(box.clientWidth || ($("run-tabs").clientWidth - 24) || 360));

function trendChart(t, width) {
  const resIdx = new Map(((stats && stats.results) || []).map((x) => [x[0], x]));
  const pts = t.points;
  const vals = pts.map((p) => p[1]).filter(has);
  const H = window.innerHeight < 820 ? 160 : 210, L = 46, R = 10, T = 10, B = 22;   // fits under the judgement at 1366 x 768
  const W = width;
  const [a, b] = valueRange(vals, t.lo, t.hi);
  const n = pts.length;
  const x = (i) => L + (n > 1 ? (i * (W - L - R)) / (n - 1) : (W - L - R) / 2);
  const y = (v) => T + (H - T - B) * (1 - (v - a) / (b - a));
  const svg = svgEl("svg", { class: "chart trend", viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img",
    "aria-label": "Trend of " + t.no + " " + t.name + " over the last " + n + " results" });
  for (const v of niceTicks(a, b, 4)) {
    svg.appendChild(svgEl("line", { class: "ch-grid", x1: L, x2: W - R, y1: y(v), y2: y(v) }));
    svg.appendChild(svgEl("text", { class: "ch-ax", x: L - 4, y: y(v) + 4, "text-anchor": "end" }, fmtNum(v)));
  }
  for (const [lim, name] of [[t.hi, "upper"], [t.lo, "lower"]]) {
    if (!has(lim)) continue;
    svg.appendChild(svgEl("line", { class: "ch-lim", x1: L, x2: W - R, y1: y(lim), y2: y(lim) }));
    svg.appendChild(svgEl("text", { class: "ch-limt", x: W - R - 2, y: y(lim) - 3, "text-anchor": "end" }, name + " " + fmtNum(lim)));
  }
  let d = "", pen = false;
  pts.forEach((p, i) => { if (!has(p[1])) { pen = false; return; } d += (pen ? "L" : "M") + x(i).toFixed(1) + " " + y(p[1]).toFixed(1); pen = true; });
  svg.appendChild(svgEl("path", { class: "ch-line", d: d || "M0 0" }));
  const small = n <= 120;
  const showId = shown() && shown().id;
  pts.forEach((p, i) => {
    if (!has(p[1])) return;
    const bad = p[2] === 2 || (has(t.lo) && p[1] < t.lo) || (has(t.hi) && p[1] > t.hi);
    if (bad || small || p[0] === showId) {
      svg.appendChild(svgEl("circle", { class: "ch-pt" + (bad ? " ng" : "") + (p[0] === showId ? " cur" : ""), cx: x(i), cy: y(p[1]), r: p[0] === showId ? 4.5 : bad ? 3.2 : 2.2 }));
    }
  });
  if (n) {
    svg.appendChild(svgEl("text", { class: "ch-ax", x: L, y: H - 6 }, "#" + pts[0][0]));
    svg.appendChild(svgEl("text", { class: "ch-ax", x: W - R, y: H - 6, "text-anchor": "end" }, "#" + pts[n - 1][0]));
  }
  // hover: the nearest result; click: open it in the main view
  const cross = svgEl("line", { class: "ch-cross", x1: 0, x2: 0, y1: T, y2: H - B, visibility: "hidden" });
  const dot = svgEl("circle", { class: "ch-hov", r: 5, cx: -10, cy: -10, visibility: "hidden" });
  const hit = svgEl("rect", { class: "ch-hit", x: L, y: T, width: Math.max(1, W - L - R), height: H - T - B });
  svg.append(cross, dot, hit);
  const tip = el("div", { class: "ch-tip", hidden: true });
  const at = (e) => {
    const r = svg.getBoundingClientRect();
    const mx = ((e.clientX - r.left) * W) / (r.width || W);
    return n > 1 ? Math.max(0, Math.min(n - 1, Math.round(((mx - L) * (n - 1)) / (W - L - R)))) : 0;
  };
  hit.addEventListener("mousemove", (e) => {
    if (!n) return;
    const i = at(e), p = pts[i], meta = resIdx.get(p[0]);
    cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
    if (has(p[1])) { dot.setAttribute("cx", x(i)); dot.setAttribute("cy", y(p[1])); dot.setAttribute("visibility", "visible"); } else dot.setAttribute("visibility", "hidden");
    tip.hidden = false;
    tip.replaceChildren(el("b", { class: "tnum" }, "#" + p[0]), "  ", has(p[1]) ? fmtNum(p[1]) + (t.unit ? " " + t.unit : "") : "no value",
      "  ", el("span", { class: p[2] === 2 ? "ng-text" : p[2] === 1 ? "ok-text" : "muted" }, CHIP[["NOT_EXECUTED", "OK", "NG", "ERROR", "REPORT_ONLY", "DISABLED"][p[2]]] || ""),
      meta ? el("span", { class: "muted" }, "  " + fmtTime(meta[1])) : null);
    const sw = svg.clientWidth || W;
    tip.style.left = Math.max(0, Math.min((x(i) * sw) / W - tip.offsetWidth / 2, sw - tip.offsetWidth)) + "px";
    hit.dataset.id = String(p[0]);
  });
  hit.addEventListener("mouseleave", () => { cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true; });
  hit.addEventListener("click", (e) => { if (!n) return; showHistory(pts[at(e)][0]); });
  return el("div", { class: "ch-box" }, svg, tip);
}

function histChart(t, width) {
  const vals = t.points.map((p) => p[1]).filter(has);
  const H = window.innerHeight < 820 ? 150 : 200, L = 34, R = 10, T = 16, B = 22;
  const W = width;
  const svg = svgEl("svg", { class: "chart histo", viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img",
    "aria-label": "Histogram of " + t.no + " " + t.name + " over " + vals.length + " values" });
  if (!vals.length) return svg;
  // Range: around the limits (like a controller's histogram), else the 1st..99th percentile; values beyond the range
  // are counted in the end bars (marked in their tooltip), so one wild outlier does not squeeze the bars into one.
  let a, b;
  if (has(t.lo) && has(t.hi) && t.hi > t.lo) {
    const span = t.hi - t.lo;
    a = t.lo - 0.3 * span;
    b = t.hi + 0.3 * span;
  } else {
    const s = [...vals].sort((p, q) => p - q);
    [a, b] = valueRange([s[Math.floor(0.01 * (s.length - 1))], s[Math.ceil(0.99 * (s.length - 1))]], t.lo, t.hi);
  }
  const k = vals.length >= 50 ? 24 : Math.max(8, Math.ceil(Math.sqrt(vals.length)) + 2);
  const below = vals.filter((v) => v < a).length, above = vals.filter((v) => v > b).length;
  const w = (b - a) / k;
  const bins = new Array(k).fill(0);
  for (const v of vals) bins[Math.min(k - 1, Math.max(0, Math.floor((v - a) / w)))]++;
  const top = Math.max(...bins);
  const x = (v) => L + ((v - a) * (W - L - R)) / (b - a);
  const y = (c) => T + (H - T - B) * (1 - c / (top || 1));
  for (const c of niceTicks(0, top, 3)) {
    svg.appendChild(svgEl("line", { class: "ch-grid", x1: L, x2: W - R, y1: y(c), y2: y(c) }));
    svg.appendChild(svgEl("text", { class: "ch-ax", x: L - 4, y: y(c) + 4, "text-anchor": "end" }, String(c)));
  }
  bins.forEach((c, i) => {
    if (!c) return;
    const mid = a + (i + 0.5) * w;
    const out = (has(t.lo) && mid < t.lo) || (has(t.hi) && mid > t.hi);
    const extra = i === 0 && below ? " (" + below + " below the range)" : i === k - 1 && above ? " (" + above + " above the range)" : "";
    svg.appendChild(svgEl("rect", { class: "ch-bar" + (out ? " ng" : ""), x: x(a + i * w) + 0.5, y: y(c), width: Math.max(1, x(a + (i + 1) * w) - x(a + i * w) - 1), height: H - B - y(c) },
      svgEl("title", {}, fmtNum(a + i * w) + " .. " + fmtNum(a + (i + 1) * w) + ": " + c + extra)));
  });
  for (const [lim, name] of [[t.lo, "lower"], [t.hi, "upper"]]) {
    if (!has(lim)) continue;
    svg.appendChild(svgEl("line", { class: "ch-lim", x1: x(lim), x2: x(lim), y1: T - 6, y2: H - B }));
    svg.appendChild(svgEl("text", { class: "ch-limt", x: x(lim) + (name === "lower" ? 3 : -3), y: T - 6 + 8, "text-anchor": name === "lower" ? "start" : "end" }, fmtNum(lim)));
  }
  if (has(t.mean)) {
    svg.appendChild(svgEl("line", { class: "ch-mean", x1: x(t.mean), x2: x(t.mean), y1: T, y2: H - B }));
    if (has(t.sigma)) for (const s of [-3, 3]) {
      const v = t.mean + s * t.sigma;
      if (v > a && v < b) svg.appendChild(svgEl("line", { class: "ch-sig", x1: x(v), x2: x(v), y1: T, y2: H - B }));
    }
  }
  svg.appendChild(svgEl("text", { class: "ch-ax", x: L, y: H - 6 }, (below ? "< " : "") + fmtNum(a)));
  svg.appendChild(svgEl("text", { class: "ch-ax", x: W - R, y: H - 6, "text-anchor": "end" }, (above ? "> " : "") + fmtNum(b)));
  return svg;
}

function chartFacts(t) {
  const u = t.unit ? " " + t.unit : "";
  const f = (label, v, cls) => el("span", { class: "cf" + (cls ? " " + cls : "") }, el("span", { class: "l" }, label), el("b", { class: "tnum" }, v));
  return el("div", { class: "ch-facts" }, f("n", String(t.n)), f("Average", fmtNum(t.mean) + u), f("Sigma", fmtNum(t.sigma, 3)),
    f("Min", fmtNum(t.min)), f("Max", fmtNum(t.max)), f("Lower", has(t.lo) ? fmtNum(t.lo) : "-"), f("Upper", has(t.hi) ? fmtNum(t.hi) : "-"),
    f("Cpk", has(t.cpk) ? fmtNum(t.cpk, 2) : "-", has(t.cpk) && t.cpk < 1.33 ? "warn" : ""), f("NG", String(t.ng), t.ng ? "ng" : ""));
}

function updateChart(kind) {
  const box = $(kind === "trend" ? "run-trend" : "run-hist");
  const t = stats ? subjectTool() : null;
  const width = chartWidth(box);
  const sid = kind === "trend" && shown() ? shown().id : "";
  if (!changed(kind, [statsVer, t && t.tool_id, width, sid, statN].join("|"))) return;
  const head = el("div", { class: "rt-bar" }, t ? subjectPicker(t) : el("span", { class: "rt-title" }, kind === "trend" ? "Trend" : "Histogram"), nSeg());
  const msg = statsMessage();
  if (msg) { mount(box, head, msg); return; }
  if (!t || !t.key || !t.n) {
    mount(box, head, el("div", { class: "muted small rt-empty" }, t ? t.no + " " + t.name + " has no measured value to chart. Pick another tool." : "No tool to chart."));
    return;
  }
  const legend = el("div", { class: "ch-legend small" }, el("span", { class: "lg lim" }, "limits"),
    kind === "trend" ? el("span", { class: "lg ng" }, "NG") : el("span", { class: "lg mean" }, "average"),
    kind === "trend" ? el("span", { class: "muted" }, "hover: result, click: open it") : el("span", { class: "lg sig" }, "+/- 3 sigma"),
    el("span", { class: "muted tnum" }, t.key + (t.unit ? " (" + t.unit + ")" : "")));
  mount(box, head, kind === "trend" ? trendChart(t, width - 2) : histChart(t, width - 2), legend, chartFacts(t),
    el("div", { class: "small faint st-win" }, winText(stats)));
}

// The visible tab only; each part keeps its own key, so a status event or a hover changes nothing here.
function renderTab() {
  if (!data) return;
  if (tab === "stats") updateStatsTab();
  else if (tab === "trend") updateChart("trend");
  else if (tab === "hist") updateChart("hist");
}
if ("ResizeObserver" in window) {
  let rw = 0;
  new ResizeObserver(() => { const w = $("run-tabs").clientWidth; if (Math.abs(w - rw) > 8) { rw = w; renderTab(); } }).observe($("run-tabs"));
}

// ------------------------------------------------------------------------------------------------ run bar (top of the right column)
// Casey, 2026-11-22: "I have to scroll all the way down to take a photo? Put it up top." The trigger, the program and
// the station mode stay at the top of the right column (sticky), above the judgement and the checks.
function modeSeg(st) {
  const tech = can("technician");
  const NAMES = { test: "Test", production: "Production" };
  const TIPS = {
    test: "Set up and try parts on the real camera (USB cameras too). PLC and software triggers work; every result is flagged TEST and never releases a part.",
    production: "Production: only the PLC triggers; only an approved program on a verified industrial camera passes parts.",
  };
  return el("div", { class: "seg", role: "group", "aria-label": "Station mode" }, ["test", "production"].map((m) => {
    const b = el("button", { type: "button", "aria-pressed": String(st.mode === m), title: TIPS[m] }, NAMES[m]);
    if (!tech) return lockButton(b, "technician", needRole("technician"));
    b.disabled = st.mode === m;
    b.addEventListener("click", () => setMode(m, b));
    return b;
  }));
}

const elapsedText = () => (busySince ? ((performance.now() - busySince) / 1000).toFixed(1) : "0.0") + " s";

// The last verdict in one line: what, why, how long.
function lastLine(r) {
  if (!r) return el("span", { class: "rb-last muted" }, "No inspection yet");
  const why = whyLine(r);
  return el("span", { class: "rb-last" }, badge(r.total_name), el("span", { class: "rb-why", title: why }, why),
    el("span", { class: "rb-meta" }, (has(r.cycle_ms) ? ms(r.cycle_ms) + "  " : "") + "#" + r.id));
}

let trigWired = false;
function updateTrigger(st, busy) {
  const b = $("btn-trigger");
  const tech = can("technician");
  if (!trigWired) {
    trigWired = true;
    if (!tech) lockButton(b, "technician", needRole("technician"));
    b.addEventListener("click", () => { if (!b.disabled && tech) doTrigger(b); });
  }
  const noProg = !st.active_program;
  const why = busy ? "An inspection is running."
    : !tech ? needRole("technician")
    : modeBusy ? "Switching the mode..."
    : noProg ? "No program loaded yet: set up a part first."
    : st.mode !== "test" ? "The software trigger works in Test mode; in Production mode the PLC triggers."
    : "";
  if (!changed("trigger", [busy, why].join("|"))) return;   // why includes modeBusy
  b.querySelector(".tg-l").textContent = busy ? "Inspecting..." : "Trigger";
  b.classList.toggle("is-busy", busy);
  if (tech) b.disabled = !!why;
  b.title = why || "Inspect the part in the nest now (F5)";
}

function updateBar(st, latest, busy) {
  updateTrigger(st, busy);
  if (changed("status", busy ? "busy" : (latest ? latest.id + "|" + latest.total_name : "none"))) {
    const line = busy
      ? el("span", { class: "rb-run" }, el("span", { class: "spinner", "aria-hidden": "true" }), "Inspecting the part... ",
        el("b", { id: "rb-elapsed" }, elapsedText()))
      : lastLine(latest);
    mount($("rb-status"), line);
  }
  const pick = programPicker(st, busy);
  const slot = $("rb-pickslot");
  if (slot.firstChild !== pick) slot.replaceChildren(pick);
  if (changed("mode", st.mode + "|" + can("technician"))) mount($("rb-modeslot"), modeSeg(st));
}

// Program picker (Casey 2026-11-22, night pass): an engineer switches the program on trial from the bar, without
// leaving the Run page. It uses POST /api/station/trial {number, revision}; lower roles see it read-only.
const progLabel = (c) => "No." + String(c.number).padStart(3, "0") + " rev " + c.revision + "  " + (c.name || "") + (c.state ? "  (" + c.state + ")" : "");

// During a trial the station reports the trial revision as its active program, so /api/programs marks that revision
// "active" too: the label uses the stored life-cycle state, and the extra "active revision" row is added only when no
// trial runs (End trial in the banner goes back to the production revision).
function pickChoices(cur, trialOn) {
  const out = [];
  const seen = new Set();
  const add = (c) => { const k = c.number + ":" + c.revision; if (!seen.has(k)) { seen.add(k); out.push(c); } };
  for (const p of (progs && progs.items) || []) {
    if (p.state === "retired" || !(p.tools > 0)) continue;
    add({ number: p.number, revision: p.revision, name: p.name, state: p.state });
    if (!trialOn && p.active_revision !== null && p.active_revision !== undefined && p.active_revision !== p.revision) {
      add({ number: p.number, revision: p.active_revision, name: p.name, state: "active" });
    }
  }
  if (cur) add({ number: cur.number, revision: cur.revision, name: cur.name, state: cur.state || "" });
  return out.sort((a, b) => a.number - b.number || b.revision - a.revision);
}

function programPicker(st, busy) {
  const cur = st.trial ? { ...(st.active_program || {}), ...st.trial } : st.active_program;
  const curKey = cur ? cur.number + ":" + cur.revision : "";
  const text = cur ? progLabel(cur) : "No program loaded";
  if (!progs) {                                   // list not loaded: plain text as before
    if (pickNode && pickKey === "text:" + text) return pickNode;
    pickKey = "text:" + text;
    pickNode = el("span", { class: "rb-prog", title: text }, text);
    return pickNode;
  }
  const eng = can("engineer");
  const choices = pickChoices(cur, !!st.trial);
  pickList = choices;
  const why = !eng ? "Changing the program needs the Engineer role."
    : busy ? "An inspection is running."
    : switching ? "Switching..."
    : st.mode !== "test" ? "Production mode: the PLC picks the program (switch to Test to try another one)."
    : "";
  const key = [eng, curKey, why, choices.map((c) => c.number + ":" + c.revision + ":" + c.state).join(",")].join("|");
  if (key === pickKey && pickNode) return pickNode;
  const sel = el("select", { id: "rb-program", class: "rb-pick", "aria-label": "Program on the station" },
    curKey ? null : el("option", { value: "" }, "No program loaded - pick one"),
    choices.map((c) => el("option", { value: c.number + ":" + c.revision, selected: c.number + ":" + c.revision === curKey ? true : null }, progLabel(c))));
  sel.title = why || "Pick a program: it runs on trial in Test mode (results are TEST and never release a part).";
  if (!eng) {
    // Read-only, but it says why and offers to switch user (same behaviour as the locked buttons).
    sel.classList.add("locked");
    sel.setAttribute("aria-disabled", "true");
    const deny = (e) => { e.preventDefault(); signIn("engineer"); };
    sel.addEventListener("mousedown", deny);
    sel.addEventListener("keydown", (e) => { if (e.key !== "Tab") deny(e); });
  } else if (why) {
    sel.disabled = true;
  } else {
    sel.addEventListener("change", () => switchProgram(sel));
  }
  pickNode = el("div", { class: "rb-progrow" }, el("label", { class: "rb-plabel", for: "rb-program" }, "Program"), sel,
    why && !(eng && busy) ? el("span", { class: "rb-pickwhy" + (eng ? (st.mode !== "test" && !switching ? " short" : "") : " lock"), title: why }, eng ? (st.mode !== "test" && !switching ? "by PLC" : why) : "Engineer") : null);
  pickKey = key;
  return pickNode;
}

// Night UI2: switching the trial program asks once (OK/Cancel; Escape cancels) before POST /api/station/trial.
const trialQuestion = (c) => "Put No." + String(c.number).padStart(3, "0") + " rev " + c.revision + " (" + (c.state || "?") + ") on trial?";

async function switchProgram(sel) {
  if (!sel.value || asking) return;
  const [number, revision] = sel.value.split(":").map(Number);
  const c = pickList.find((x) => x.number === number && x.revision === revision) || { number, revision, state: "" };
  asking = true;
  let ok = false;
  try {
    ok = await confirmBox("Change the trial program", el("div", {},
      el("p", { class: "confirm-q" }, trialQuestion(c)),
      el("p", { class: "small muted" }, (c.name ? c.name + ". " : "") + "Test mode: results are flagged TEST and never release a part.")), "OK", "Cancel");
  } finally {
    asking = false;
  }
  if (!ok) { pickKey = ""; render(); return; }       // rebuild the picker: it shows the program still on the station
  switching = true; render();
  try {
    const st = await act(null, () => api("POST", "/api/station/trial", { number, revision }), "No." + pad3(number) + " rev " + revision + " is on trial (Test mode)");
    if (st) { status = st; data.status = st; window.dispatchEvent(new CustomEvent("clcv:station", { detail: st })); }
  } finally {
    switching = false; pickKey = ""; render(); load();
  }
}

function syncTick(busy) {
  if (busy && !tick) {
    tick = setInterval(() => {
      const n = document.getElementById("rb-elapsed");
      if (n) n.textContent = elapsedText();
    }, 100);
  }
  if (!busy && tick) { clearInterval(tick); tick = null; }
}

// ------------------------------------------------------------------------------------------------ image (the hero)
let zoomText = "";
const viewer = zoomViewer({
  onZoom: (s, fit) => {
    zoomText = s === null ? "" : (fit ? "Fit " : "") + Math.round(s * 100) + " %";
    const z = $("rv-zoom");
    if (z) z.textContent = zoomText;
  },
  onSize: (w, h) => window.dispatchEvent(new CustomEvent("clcv:image-size", { detail: w + "x" + h })),
  numbers: true,                                // T001... on every tool window (operation-screen pass)
});
$("rv-stage").prepend(viewer.node);

const shown = () => (view === "hist" ? hist : data && data.result);

function noImageMessage(st) {
  if (!st.active_program) return [el("strong", {}, "No program on the station"), el("span", {}, st.mode === "production" ? "Load a program from the PLC or activate one." : "Set up a part, or pick a program on the right.")];
  return [el("strong", {}, "No inspection yet"), el("span", {}, st.mode === "production" ? "Waiting for the first PLC trigger." : "Put a part in the nest and press Trigger (F5).")];
}

function updateViewer(st, r) {
  if (view === "live") return;                   // the live loop owns the image
  if (!r) {
    if (changed("viewer", "none|" + !!st.active_program + "|" + st.mode)) viewer.message(...noImageMessage(st));
    return;
  }
  const imgs = r.images || [];
  if (!role || !imgs.find((i) => i.role === role)) role = imgs.length ? imgs[0].role : null;
  const img = imgs.find((i) => i.role === role);
  if (!changed("viewer", r.id + "/" + role)) return;
  if (!img) { viewer.message(el("strong", {}, "No evidence image stored for this inspection.")); return; }
  viewer.show(img.image_url, r.tools, role).then((ok) => { if (ok) viewer.highlight(selTool); });
}

function seg(items, current, label) {
  return el("div", { class: "seg seg-s", role: "group", "aria-label": label }, items.map(([value, text, onclick, opts]) => {
    const b = button(text, onclick, { ...(opts || {}) });
    b.setAttribute("aria-pressed", String(value === current));
    b.className = b.className.replace(/\bbtn\b/, "").trim();
    return b;
  }));
}

function liveWhy(st) {
  if (!can("technician")) return needRole("technician");
  if (st.mode !== "test") return "Live view works in Test mode: in Production the camera belongs to the PLC cycle.";
  return "";
}

// Image toolbar time: a result of today shows the time only and an older one "11-24 16:50", so the date no longer
// gives way (was cut to "11/25/2026, 16:..." at 1366); the full date and time stay in the tooltip.
export function barTime(iso, now = new Date()) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (isNaN(d)) return String(iso);
  const p2 = (n) => String(n).padStart(2, "0");
  const t = p2(d.getHours()) + ":" + p2(d.getMinutes()) + ":" + p2(d.getSeconds());
  if (d.toDateString() === now.toDateString()) return t;
  const day = p2(d.getMonth() + 1) + "-" + p2(d.getDate());
  return (d.getFullYear() === now.getFullYear() ? day : d.getFullYear() + "-" + day) + " " + t.slice(0, 5);
}

function updateViewBar(st, r) {
  const imgs = (r && r.images) || [];
  const lw = liveWhy(st);
  const key = JSON.stringify([view, r ? [r.id, r.total_name, r.is_test] : null, imgs.map((i) => i.role), role, lw, newWhileHist, holding]);
  if (!changed("vbar", key)) return;
  const info = [];
  if (view === "live") {
    info.push(el("span", { class: "rv-live" }, el("i", { class: "rec" }), "LIVE"), el("span", { class: "muted small", id: "rv-livemsg" }, "camera " + (role || "main")));
  } else if (r) {
    info.push(badge(r.total_name), el("a", { class: "rv-id tnum", href: "/results/" + r.id, title: "Evidence record" }, "#" + r.id),
      el("span", { class: "muted small tnum rv-time", title: fmtTime(r.finished_at || r.started_at) }, barTime(r.finished_at || r.started_at)), r.is_test ? Object.assign(badge("TEST"), { className: "badge " + statusClass("TEST") + " rv-test" }) : null);
    if (view === "hist") info.push(el("span", { class: "rv-histtag" + (holding ? " hold" : "") }, holding ? "NG HOLD" : "HISTORY"));
  } else {
    info.push(el("span", { class: "muted" }, "Last result"));
  }
  if (imgs.length > 1 && view !== "live") {
    info.push(seg(imgs.map((i) => [i.role, i.role, () => { role = i.role; render(); }]), role, "Camera"));
  }
  mount($("rv-info"), info);
  const tools = [];
  if (view === "hist") {
    tools.push(button(holding ? "Release" : newWhileHist ? "New result - back to live" : "Back to live", () => backToLive(),
      { kind: "sm primary back-live", title: holding ? "Release the held NG and show the newest result (Space)" : "Show the newest result" }));
  }
  tools.push(seg([
    ["last", "Last", () => { if (view !== "last") backToLive(); }],
    ["live", "Live", () => startLive(), lw ? { disabled: true, why: lw, explain: true } : {}],
  ], view === "hist" ? "last" : view, "Image source"));
  tools.push(el("span", { class: "rv-zoom tnum", id: "rv-zoom", title: "Zoom: mouse wheel; double-click fits" }, zoomText),
    button("Fit", () => viewer.fit(), { kind: "sm", title: "Fit the image (double-click)" }));
  if (r && view !== "live" && r.total_name !== "OK") tools.push(el("a", { class: "btn sm", href: "/why/" + r.id }, whyLabel(r.total_name)));
  mount($("rv-tools"), tools);
}

function backToLive() {
  liveToken++;
  view = "last"; hist = null; histWant = null; newWhileHist = false; holding = false;
  keys.viewer = "";
  render();
}

async function showHistory(id) {
  const latest = data && data.result;
  if (latest && id === latest.id) { backToLive(); return; }
  liveToken++;
  histWant = id;
  let r = fullCache.get(id);
  if (!r) {
    try { r = await api("GET", "/api/results/" + id); } catch (err) { histWant = null; return; }
    fullCache.set(id, r);
    if (fullCache.size > 40) fullCache.delete(fullCache.keys().next().value);
  }
  if (histWant !== id) return;                 // another item was clicked meanwhile
  view = "hist"; hist = r; newWhileHist = false; holding = false;   // picking history ends a hold
  render();
}

async function loadCams() {
  try {
    const d = await api("GET", "/api/cameras", undefined, { quiet: true });
    cams = {};
    for (const c of (d && d.cameras) || []) if (c.binding && c.binding.role && c.identity) cams[c.binding.role] = c.identity.serial;
  } catch (err) { cams = {}; }
}

// In Test mode, prefer the currently bound camera when the saved inspection is from another camera.
async function showNewCamera() {
  if (view !== "last" || liveWhy(status)) return;
  const token = liveToken;
  await loadCams();
  if (token !== liveToken || view !== "last" || liveWhy(status)) return;
  const cameraRole = role || "main";
  const previous = data?.result?.camera_serials?.[cameraRole];
  if (cams[cameraRole] && previous && previous !== cams[cameraRole]) void startLive();
}

// Live image: the newest camera frame a few times per second (same endpoint as the Cameras page live view). It pauses
// while an inspection runs or the screen is hidden, and a new result switches back to the result image.
async function startLive() {
  if (view === "live") return;
  if (!cams) await loadCams();
  const r = data && data.result;
  const serial = cams[role] || cams.main || Object.values(cams)[0] || (r && r.camera_serials && (r.camera_serials[role] || Object.values(r.camera_serials)[0]));
  if (!serial) { viewer.message(el("strong", {}, "No camera bound"), el("span", {}, "Bind a camera on the Cameras page first.")); return; }
  view = "live"; hist = null; newWhileHist = false; holding = false;
  const token = ++liveToken;
  keys.viewer = "";
  render();
  let fails = 0;
  let lastUrl = null;
  while (view === "live" && token === liveToken) {
    if (document.visibilityState !== "visible" || running || (status && status.busy)) { await sleep(300); continue; }
    try {
      const res = await fetch("/api/cameras/live/" + encodeURIComponent(serial) + ".jpg?w=1280&t=" + Date.now(), { cache: "no-store" });
      if (token !== liveToken) break;
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        viewer.message(el("strong", {}, b.message || ("No live image (HTTP " + res.status + ")")), el("span", {}, b.action || "Retrying..."));
        if (++fails > 20) { backToLive(); break; }
        await sleep(2000);
        continue;
      }
      fails = 0;
      const url = URL.createObjectURL(await res.blob());
      const ok = await viewer.showLive(url);
      if (lastUrl) URL.revokeObjectURL(lastUrl);
      lastUrl = ok ? url : (URL.revokeObjectURL(url), lastUrl);
      const m = $("rv-livemsg");
      if (m) m.textContent = "camera " + (role || "main") + "  -  " + (res.headers.get("X-Frame-Size") || "") + "  -  age " + (res.headers.get("X-Frame-Age-Ms") || "?") + " ms";
    } catch (err) {
      await sleep(1000);
    }
    await sleep(150);
  }
  if (lastUrl) setTimeout(() => URL.revokeObjectURL(lastUrl), 1000);
}

// ------------------------------------------------------------------------------------------------ filmstrip
function filmItem(r) {
  const r0 = (r.roles || [])[0];
  const b = el("button", { type: "button", class: "fs-item " + filmClass(r.total_name), role: "listitem", dataset: { id: r.id },
    title: "#" + r.id + "  " + String(r.total_name).replaceAll("_", " ") + "  -  " + fmtTime(r.finished_at || r.started_at) + (r.is_test ? "  -  TEST" : "") },
  r0 ? el("img", { src: "/api/results/" + r.id + "/overlay/" + encodeURIComponent(r0) + ".jpg", alt: "", loading: "lazy", decoding: "async", draggable: "false" })
    : el("span", { class: "fs-noimg" }, "no image"),
  el("span", { class: "fs-cap" }, el("b", {}, SHORT[r.total_name] || r.total_name), el("span", { class: "tnum" }, "#" + r.id),
    has(r.cycle_ms) ? el("span", { class: "fs-ms tnum" }, fmtNum(r.cycle_ms, 0) + " ms") : null));
  b.addEventListener("click", () => showHistory(r.id));
  return b;
}

function updateFilm(recent) {
  const list = filmList(recent);                // operation-screen pass: All / NG only
  const cur = shown();
  const onId = view === "live" ? null : cur && cur.id;
  if (!changed("film", list.map((r) => r.id + r.total_name).join(",") + "|" + onId + "|" + filmFilter)) return;
  const strip = $("filmstrip");
  if (!list.length) { strip.replaceChildren(el("div", { class: "fs-empty" }, filmFilter === "ng" ? "No NG among the last results." : "The last results appear here.")); return; }
  const ids = new Set(list.map((r) => r.id));
  for (const id of [...filmNodes.keys()]) if (!ids.has(id)) filmNodes.delete(id);
  const nodes = list.map((r) => {
    let n = filmNodes.get(r.id);
    if (!n) { n = filmItem(r); filmNodes.set(r.id, n); }
    n.classList.toggle("on", r.id === onId);
    n.setAttribute("aria-current", r.id === onId ? "true" : "false");
    return n;
  });
  // Newest on the left. Existing items are reused (their images are never fetched again); the DOM is only reordered
  // when the list changed.
  const same = nodes.length === strip.children.length && nodes.every((n, i) => strip.children[i] === n);
  if (!same) strip.replaceChildren(...nodes);
  const on = onId ? filmNodes.get(onId) : null;
  if (on && !same && strip.scrollWidth > strip.clientWidth) on.scrollIntoView({ block: "nearest", inline: "nearest" });
}

// ------------------------------------------------------------------------------------------------ actions
async function setMode(m, b) {
  if (m !== "production" && status.mode === "production" &&
      !(await confirmBox("Switch to Test mode", "Switch to Test mode? The station leaves production: every result becomes a TEST result and never releases a part, and the PLC sees Not Ready for production.", "Switch to Test"))) return;
  if (m === "production" && status.mode !== "production") {
    // QA3-B #19: Production ends a running trial; say which one before it happens
    const t = status.trial;
    // OPSFIX (QA4-B m1): say what Production runs instead - or that nothing approved is active (NOT READY)
    const pp = t ? t.production_program : null;
    const trialNote = t ? " This ends the trial of No." + pad3(t.number) + (t.revision != null ? " rev " + t.revision : "") + "." +
      (pp ? " Production then runs No." + pad3(pp.number) + " rev " + pp.revision + " (" + pp.name + ")."
          : " No approved program is active, so the station stays NOT READY in Production until one is approved and activated on the Programs page.") : "";
    if (!(await confirmBox("Switch to Production mode", "Switch to Production mode? Only the PLC triggers, and only an approved program on a verified industrial camera can pass parts." + trialNote, "Switch to Production"))) return;
  }
  modeBusy = true; render();                    // F5 during the switch must not reach the station in the old mode (409)
  let st = null;
  try { st = await act(b, () => api("POST", "/api/station/mode", { mode: m }), "Mode is now " + (m === "production" ? "Production" : "Test")); }
  finally { modeBusy = false; if (!st) render(); }
  if (st) { status = st; data.status = st; window.dispatchEvent(new CustomEvent("clcv:station", { detail: st })); if (m === "production" && view === "live") backToLive(); render(); }
}

async function doTrigger(b) {
  if (running) return;
  running = true;
  ++loadSeq; // An older status request cannot replace the result of this trigger.
  busySince = performance.now();
  if (view !== "last" && !holding) { liveToken++; view = "last"; hist = null; newWhileHist = false; keys.viewer = ""; }   // a held NG stays
  render();                                     // "Inspecting..." at once
  try {
    const r = await act(b, async () => {
      try {
        return await api("POST", "/api/station/trigger", { test: false }, { timeoutMs: 8000 });
      } catch (error) {
        if (error.name === "TimeoutError") {
          throw new Error("The station did not return a result. Checking its status; the trigger was not repeated.");
        }
        throw error;
      }
    });
    if (r) {
      if (holding) newWhileHist = true;
      data.result = r; checkHold();
      window.dispatchEvent(new CustomEvent("clcv:cycle", { detail: r.cycle_ms }));
    }
  } finally {
    running = false;
    render();
    load();                                     // counters and filmstrip
  }
}

function render() {
  if (!data) return;
  const st = status || data.status;
  const latest = data.result;
  const busy = running || !!st.busy;            // this page's trigger, the PLC or another screen
  if (busy && !busySince) busySince = performance.now();
  if (!busy) busySince = null;
  root.classList.toggle("is-busy", busy);
  const r = shown();
  updateBar(st, latest, busy);
  updateStatusLine(st, busy || view === "live" ? null : r);
  updateHold();
  updateBanners(st, data.challenge);
  updateJudge(busy ? { ...st, busy: true } : st, busy ? null : r);
  updateFirstFail(busy ? null : r);
  if (!busy) refreshQuality(latest?.id || 0);
  updateChecks(busy ? null : r);
  updateCounters(st);
  if (!busy) updateViewer(st, r);
  updateViewBar(st, view === "live" ? latest : r);
  updateFilm(data.recent);
  updateFilmTools();
  renderTab();
  loadStats();
  syncTick(busy);
}

let loadSeq = 0;          // a slower, older load() must not overwrite a newer answer (lane REVIEW F10)

async function load() {
  const seq = ++loadSeq;
  try {
    const [d, p] = await Promise.all([api("GET", "/api/run", undefined, { quiet: true }),
      api("GET", "/api/programs", undefined, { quiet: true }).catch(() => progs)]);   // the picker keeps its last list on error
    if (seq !== loadSeq) return;
    const firstLoad = !data;
    data = d; progs = p || progs;
    status = data.status;
    checkHold();
    loadNg();
    window.dispatchEvent(new CustomEvent("clcv:station", { detail: status }));   // top bar follows this answer
    // the top bar TIME shows the cycle this screen shows (it said "- ms" after a restart: lane FIX)
    if (data.result && typeof data.result.cycle_ms === "number") window.dispatchEvent(new CustomEvent("clcv:cycle", { detail: data.result.cycle_ms }));
    render();
    if (firstLoad) void showNewCamera();
  } catch (err) {
    if (!data) mount($("run-judge"), errorBox(err, load));
  }
}

document.addEventListener("keydown", (e) => {
  if (e.key !== "F5") return;
  if (running || modeBusy || (status && status.busy)) { e.preventDefault(); return; }   // never reload in the middle of an inspection or a mode switch
  const b = document.getElementById("btn-trigger");
  if (b && !b.disabled) { e.preventDefault(); b.click(); }
});
onLive("status", (st) => { status = st; if (data) { data.status = st; render(); } });
onLive("result", () => {
  if (view === "live") { liveToken++; view = "last"; keys.viewer = ""; }
  if (view === "hist") newWhileHist = true;
  load();
});
setInterval(() => { if (document.visibilityState === "visible") load(); }, 60000);
// while another screen or the PLC runs an inspection, ask every 3 s: if live updates drop, the trigger is back soon
setInterval(() => { if (document.visibilityState === "visible" && !running && status && status.busy) load(); }, 3000);
// one-click camera switcher (lane FIX item 11): the main camera as a device chip above the picture
{
  const slot = document.getElementById("rv-device");
  if (slot) slot.appendChild(devicePicker({ role: "main", mode: "bind", onSwitched: () => { cams = null; load().then(showNewCamera); } }).el);
}
window.addEventListener("clcv:cameras", () => { cams = null; });
setTab(tab);                                     // the tab used last on this screen
window.dispatchEvent(new CustomEvent("clcv:run-ready"));   // station controls (lead) may hook into #rb-extras now
load();
