// Run screen, night 2 (2026-11-23): looks and works like a Keyence controller run screen.
// The image is the hero (left: tool overlays, mouse-wheel zoom, drag pan, double-click fit, Live/Last). The right column
// keeps the Trigger (F5), the station extras slot (#rb-extras) and the program picker on top (sticky), then the big
// judgement with the first failing check and its action, the check list (value, limits bar, OK/NG; a click highlights
// the tool on the image), counters with the top NG reasons, and cycle time. A filmstrip of the last results runs under
// the image: a click shows that result here without touching the station; "Back to live" returns.
// Smooth back to back: the layout is static (templates/run.html) and built once; each status event updates only the
// parts whose content changed (keys), elements are reused, images load by URL (evidence is cached by the browser).
import { el, api, fmtNum, fmtTime, badge, statusClass } from "/static/js/common.js";
import { can, needRole, errorBox, mount, cardHead, button, act, onLive, fmtAge, lockButton, helpTip, signIn, confirmBox, limitsText, vbar } from "/static/js/ui.js";
import { zoomViewer } from "/static/js/overlay.js";
import "/static/js/run-extras.js";   // automatic trigger and part identification (lead), mounted into #rb-extras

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

const TILE = {
  OK: ["ok", "OK"], NG: ["ng", "NG"], NOT_EVALUATED: ["ne", "NOT EVALUATED"], TIMEOUT: ["ng", "NG - TIMEOUT"],
  ABORTED: ["ng", "NG - ABORTED"], TEST: ["warn", "TEST"], CHALLENGE_PASS: ["ok", "CHALLENGE PASS"],
  CHALLENGE_FAIL: ["ng", "CHALLENGE FAIL"], NONE: ["nr", "NO JUDGEMENT"],
};
const SHORT = { OK: "OK", NG: "NG", NOT_EVALUATED: "NE", TIMEOUT: "TO", ABORTED: "AB", TEST: "T", CHALLENGE_PASS: "CP", CHALLENGE_FAIL: "CF", NONE: "-" };
const CHIP = { OK: "OK", NG: "NG", NOT_EXECUTED: "--", ERROR: "ERR", REPORT_ONLY: "INFO", DISABLED: "OFF" };
const ms = (v) => (v === null || v === undefined ? "-" : fmtNum(v, 0) + " ms");
const sleep = (t) => new Promise((r) => setTimeout(r, t));
const has = (v) => v !== null && v !== undefined;
const filmClass = (name) => (name === "OK" || name === "CHALLENGE_PASS" ? "ok" : name === "NOT_EVALUATED" ? "ne" : name === "TEST" ? "warn" : "ng");

// Run a part of the screen only when its content changed.
function changed(part, key) {
  if (keys[part] === key) return false;
  keys[part] = key;
  return true;
}

// ------------------------------------------------------------------------------------------------ judgement
function judgeView(st, r) {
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
  if (r.total_name === "OK") return "All checks passed";
  return f ? f.name + ": " + (f.message || String(f.status_name || "").replaceAll("_", " ")) : (r.headline || "");
}
// night 2 QA: with "Identify part" on, each part is judged by the program that recognised it - the tile names it
const metaLine = (r) => (has(r.program_number) ? "P" + r.program_number + (has(r.program_revision) ? " r" + r.program_revision : "") + "  -  " : "") +
  "#" + r.id + "  -  part " + r.part_seq + (has(r.cycle_ms) ? "  -  " + ms(r.cycle_ms) : "");

function updateJudge(st, r) {
  const [cls, text, sub, meta] = judgeView(st, r);
  if (!changed("judge", [cls, text, sub, meta, view].join("|"))) return;
  mount($("run-judge"), el("div", { class: "tile run-tile " + cls + (text.length > 9 ? " small-text" : ""), role: "status" },
    view === "hist" ? el("span", { class: "tile-tag" }, "HISTORY") : null,
    el("span", { class: "tile-text" }, text),
    sub ? el("span", { class: "sub" }, sub) : null,
    meta ? el("span", { class: "sub2 tnum" }, meta) : null));
}

function firstFail(r) {
  if (!r || !r.first_fail_detail && (r.total_name === "OK" || !r.action)) return null;
  const f = r.first_fail_detail;
  const ne = r.total_name === "NOT_EVALUATED";
  return el("div", { class: "firstfail" + (ne ? " ne" : ""), role: "note" },
    el("div", { class: "ff-act" }, el("span", { class: "ff-label" }, "Action"), (f && f.action) || r.action || "-"),
    f && f.reason_code !== null ? el("div", { class: "ff-code muted small" }, "Reason code " + f.reason_code) : null);
}

function updateFirstFail(r) {
  if (!changed("ff", r ? r.id + "|" + view : "none")) return;
  mount($("run-firstfail"), firstFail(r));
}

// ------------------------------------------------------------------------------------------------ banners
function banners(st, ch) {
  const out = [];
  if (st.trial) {
    const t = st.trial;
    const end = can("technician") ? button("End trial", async (e, b) => { if (await act(b, () => api("DELETE", "/api/station/trial"), "Trial ended")) load(); }, { kind: "sm" }) : null;
    out.push(el("div", { class: "banner info compact" }, el("div", { class: "grow row gap-s wrap" },
      el("span", { class: "b-title" }, "TRIAL: P" + t.number + " r" + t.revision + " (" + t.state + ", not approved)"),
      helpTip("What is a trial?", el("p", {}, "Results are flagged TEST and never release a part."),
        el("p", {}, "Production needs Quality to approve this revision, then activate it on the Programs page."),
        el("p", {}, "Engineers switch the trial program with the Program list above."))), end));
  }
  const reasons = (st.not_ready || []).filter((r) => r.bit !== 1);
  if (reasons.length && (st.mode === "production" || st.state === "FAULT")) {
    out.push(el("div", { class: "banner " + (st.state === "FAULT" ? "fault" : "warn"), role: "alert" },
      el("div", { class: "grow" },
        el("div", { class: "b-title" }, st.state === "FAULT" ? "Station fault" + (st.mode === "production" ? ": production is held" : "") : "Not ready: the PLC will not trigger"),
        el("ul", {}, reasons.map((r) => el("li", {}, r.text, r.action ? el("span", { class: "act" }, "  >  " + r.action) : null)))),
      el("a", { class: "btn sm", href: "/diagnostics" }, "Diagnostics")));
  }
  if (ch && ch.error) {
    out.push(el("div", { class: "banner warn" }, el("div", {}, el("div", { class: "b-title" }, ch.error), ch.action || "")));
  } else if (ch && ch.state === "DUE_SOON") {
    out.push(el("div", { class: "banner info" }, el("div", { class: "grow" }, el("div", { class: "b-title" }, "Challenge parts due " + fmtAge(ch.due_at)),
      "Plan the red-rabbit run before " + fmtTime(ch.due_at) + "."), el("a", { class: "btn sm", href: "/challenge" }, "Challenge")));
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
  return el("div", { class: "next-step" }, el("div", { class: "grow" }, el("div", { class: "b-title" }, "Before the next test"),
    el("ul", {}, reasons.map((r) => el("li", {}, r.text, r.action ? el("span", { class: "act" }, "  >  " + r.action) : null)))),
    el("a", { class: "btn sm", href: "/diagnostics" }, "Diagnostics"));
}

function updateBanners(st, ch) {
  const key = JSON.stringify([st.trial || null, st.not_ready || [], st.state, st.mode, !!st.active_program, ch || null, can("technician")]);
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

function checkRow(t) {
  const bad = !["OK", "REPORT_ONLY", "DISABLED"].includes(t.status_name);
  const ran = !(t.status_name === "NOT_EXECUTED" || t.status_name === "ERROR");
  const c = ran ? mainCheck(t) : null;
  const value = c && c.valid ? fmtNum(c.value) + (c.unit ? " " + c.unit : "") : ran ? valueText(t) : "no value";   // the message is on the line below
  const tip = t.name + " (" + t.type + ")" + (t.gating ? "" : ", report only") +
    (t.checks || []).map((k) => "\n" + k.name + ": " + (k.valid ? fmtNum(k.value) + (k.unit ? " " + k.unit : "") : "no value") + "   limits " + limitsText(k)).join("");
  const row = el("div", { class: "ck" + (bad ? " bad" : "") + (t.gating ? "" : " ro") + (t.tool_id === selTool ? " sel" : ""), role: "button", tabindex: "0",
    "aria-pressed": String(t.tool_id === selTool), dataset: { tool: t.tool_id, role: t.camera_role || "" }, title: tip },
    el("span", { class: "ck-chip " + statusClass(t.status_name) }, CHIP[t.status_name] || t.status_name),
    el("span", { class: "ck-name" }, t.name, t.gating ? null : el("small", {}, " info")),
    el("span", { class: "ck-val " + (c && c.valid ? (c.ok ? "ok-text" : "ng-text") : "muted") }, value),
    c && c.valid ? vbar(c) : el("span", { class: "ck-nobar" }),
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
  const box = $("run-checks");
  if (!r) { box.hidden = true; return; }
  box.hidden = false;
  if (selTool && !(r.tools || []).some((t) => t.tool_id === selTool)) selTool = null;
  const bad = (r.tools || []).filter((t) => !["OK", "REPORT_ONLY", "DISABLED"].includes(t.status_name)).length;
  // switched-off helpers (e.g. the clip templates a quick setup teaches) are not checks for the operator
  const list = (r.tools || []).filter((t) => t.status_name !== "DISABLED");
  mount(box, cardHead(el("h2", {}, "Checks ", el("span", { class: "muted small tnum" }, list.length + (bad ? "  -  " + bad + " not OK" : ""))),
    helpTip("", "Click a check to mark it on the image; click it again to clear. Hover to see its limits.")),
  list.length ? el("div", { class: "cklist" }, list.map(checkRow)) : el("div", { class: "muted small" }, "This result carries no check results. " + (r.headline || "")));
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
  const yieldTxt = has(c.yield_pct) ? fmtNum(c.yield_pct, 1) + " %" : "-";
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
    : noProg ? "No program loaded yet: set up a part first."
    : st.mode !== "test" ? "The software trigger works in Test mode; in Production mode the PLC triggers."
    : "";
  if (!changed("trigger", [busy, why].join("|"))) return;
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
const progLabel = (c) => "P" + c.number + " r" + c.revision + "  " + (c.name || "") + (c.state ? "  (" + c.state + ")" : "");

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
    why && !(eng && busy) ? el("span", { class: "rb-pickwhy" + (eng ? "" : " lock"), title: why }, eng ? (st.mode !== "test" && !switching ? "by PLC" : why) : "Engineer") : null);
  pickKey = key;
  return pickNode;
}

// Night UI2: switching the trial program asks once (OK/Cancel; Escape cancels) before POST /api/station/trial.
const trialQuestion = (c) => "Put P" + c.number + " r" + c.revision + " (" + (c.state || "?") + ") on trial?";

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
    const st = await act(null, () => api("POST", "/api/station/trial", { number, revision }), "P" + number + " r" + revision + " is on trial (Test mode)");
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

function updateViewBar(st, r) {
  const imgs = (r && r.images) || [];
  const lw = liveWhy(st);
  const key = JSON.stringify([view, r ? [r.id, r.total_name, r.is_test] : null, imgs.map((i) => i.role), role, lw, newWhileHist]);
  if (!changed("vbar", key)) return;
  const info = [];
  if (view === "live") {
    info.push(el("span", { class: "rv-live" }, el("i", { class: "rec" }), "LIVE"), el("span", { class: "muted small", id: "rv-livemsg" }, "camera " + (role || "main")));
  } else if (r) {
    info.push(badge(r.total_name), el("a", { class: "rv-id tnum", href: "/results/" + r.id, title: "Evidence record" }, "#" + r.id),
      el("span", { class: "muted small tnum" }, fmtTime(r.finished_at || r.started_at)), r.is_test ? badge("TEST") : null);
    if (view === "hist") info.push(el("span", { class: "rv-histtag" }, "HISTORY"));
  } else {
    info.push(el("span", { class: "muted" }, "Last result"));
  }
  if (imgs.length > 1 && view !== "live") {
    info.push(seg(imgs.map((i) => [i.role, i.role, () => { role = i.role; render(); }]), role, "Camera"));
  }
  mount($("rv-info"), info);
  const tools = [];
  if (view === "hist") {
    tools.push(button(newWhileHist ? "New result - back to live" : "Back to live", () => backToLive(), { kind: "sm primary back-live" }));
  }
  tools.push(seg([
    ["last", "Last", () => { if (view !== "last") backToLive(); }],
    ["live", "Live", () => startLive(), lw ? { disabled: true, why: lw, explain: true } : {}],
  ], view === "hist" ? "last" : view, "Image source"));
  tools.push(el("span", { class: "rv-zoom tnum", id: "rv-zoom", title: "Zoom: mouse wheel; double-click fits" }, zoomText),
    button("Fit", () => viewer.fit(), { kind: "sm", title: "Fit the image (double-click)" }));
  if (r && view !== "live" && r.total_name !== "OK") tools.push(el("a", { class: "btn sm", href: "/why/" + r.id }, "Why it failed"));
  mount($("rv-tools"), tools);
}

function backToLive() {
  liveToken++;
  view = "last"; hist = null; histWant = null; newWhileHist = false;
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
  view = "hist"; hist = r; newWhileHist = false;
  render();
}

async function loadCams() {
  try {
    const d = await api("GET", "/api/cameras", undefined, { quiet: true });
    cams = {};
    for (const c of (d && d.cameras) || []) if (c.binding && c.binding.role && c.identity) cams[c.binding.role] = c.identity.serial;
  } catch (err) { cams = {}; }
}

// Live image: the newest camera frame a few times per second (same endpoint as the Cameras page live view). It pauses
// while an inspection runs or the screen is hidden, and a new result switches back to the result image.
async function startLive() {
  if (view === "live") return;
  if (!cams) await loadCams();
  const r = data && data.result;
  const serial = cams[role] || cams.main || Object.values(cams)[0] || (r && r.camera_serials && (r.camera_serials[role] || Object.values(r.camera_serials)[0]));
  if (!serial) { viewer.message(el("strong", {}, "No camera bound"), el("span", {}, "Bind a camera on the Cameras page first.")); return; }
  view = "live"; hist = null; newWhileHist = false;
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
  const list = (recent || []).slice(0, 16);
  const cur = shown();
  const onId = view === "live" ? null : cur && cur.id;
  if (!changed("film", list.map((r) => r.id + r.total_name).join(",") + "|" + onId)) return;
  const strip = $("filmstrip");
  if (!list.length) { strip.replaceChildren(el("div", { class: "fs-empty" }, "The last results appear here.")); return; }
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
}

// ------------------------------------------------------------------------------------------------ actions
async function setMode(m, b) {
  if (m !== "production" && status.mode === "production" &&
      !confirm("Switch to Test mode? The station leaves production: every result becomes a TEST result and never releases a part, and the PLC sees Not Ready for production.")) return;
  if (m === "production" && status.mode !== "production" &&
      !confirm("Switch to Production mode? Only the PLC triggers, and only an approved program on a verified industrial camera can pass parts.")) return;
  const st = await act(b, () => api("POST", "/api/station/mode", { mode: m }), "Mode is now " + (m === "production" ? "Production" : "Test"));
  if (st) { status = st; data.status = st; window.dispatchEvent(new CustomEvent("clcv:station", { detail: st })); if (m === "production" && view === "live") backToLive(); render(); }
}

async function doTrigger(b) {
  if (running) return;
  running = true;
  busySince = performance.now();
  if (view !== "last") { liveToken++; view = "last"; hist = null; newWhileHist = false; keys.viewer = ""; }
  render();                                     // "Inspecting..." at once
  try {
    const r = await act(b, () => api("POST", "/api/station/trigger", { test: false }));
    if (r) { data.result = r; window.dispatchEvent(new CustomEvent("clcv:cycle", { detail: r.cycle_ms })); }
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
  updateBanners(st, data.challenge);
  updateJudge(st, r);
  updateFirstFail(r);
  updateChecks(r);
  updateCounters(st);
  updateViewer(st, r);
  updateViewBar(st, view === "live" ? latest : r);
  updateFilm(data.recent);
  syncTick(busy);
}

let loadSeq = 0;          // a slower, older load() must not overwrite a newer answer (lane REVIEW F10)

async function load() {
  const seq = ++loadSeq;
  try {
    const [d, p] = await Promise.all([api("GET", "/api/run", undefined, { quiet: true }),
      api("GET", "/api/programs", undefined, { quiet: true }).catch(() => progs)]);   // the picker keeps its last list on error
    if (seq !== loadSeq) return;
    data = d; progs = p || progs;
    status = data.status;
    window.dispatchEvent(new CustomEvent("clcv:station", { detail: status }));   // top bar follows this answer
    render();
  } catch (err) {
    if (!data) mount($("run-judge"), errorBox(err, load));
  }
}

document.addEventListener("keydown", (e) => {
  if (e.key !== "F5") return;
  if (running || (status && status.busy)) { e.preventDefault(); return; }   // never reload in the middle of an inspection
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
window.dispatchEvent(new CustomEvent("clcv:run-ready"));   // station controls (lead) may hook into #rb-extras now
load();
