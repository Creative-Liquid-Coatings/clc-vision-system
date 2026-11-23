// Run screen: the trigger and the last verdict on top (sticky), big judgement tile, evidence with overlays, per-check bars, first-fail action, counters.
import { el, api, fmtNum, fmtTime, badge, statusClass, fmtSig } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, cardHead, checkView, button, act, onLive, fmtAge, lockButton, helpTip, signIn, confirmBox } from "/static/js/ui.js";
import { evidenceViewer, highlight } from "/static/js/overlay.js";

const root = document.getElementById("root");
let data = null;
let status = null;
let selRole = null;
let evKey = "";
let evNode = null;
let running = false;      // this page's trigger is waiting for its result
let busySince = null;     // when the running inspection started (performance.now)
let tick = null;          // timer for the elapsed seconds
let progs = null;         // GET /api/programs (the program picker in the run bar); null = not loaded
let pickKey = "";         // the picker is rebuilt only when its content changes, so an open list is not closed
let pickNode = null;
let switching = false;    // a trial switch is being sent
let pickList = [];        // the choices the picker shows (number, revision, name, state)
let asking = false;       // the "Put ... on trial?" question is open

const TILE = {
  OK: ["ok", "OK"], NG: ["ng", "NG"], NOT_EVALUATED: ["ne", "NOT EVALUATED"], TIMEOUT: ["ng", "NG - TIMEOUT"],
  ABORTED: ["ng", "NG - ABORTED"], TEST: ["warn", "TEST"], CHALLENGE_PASS: ["ok", "CHALLENGE PASS"],
  CHALLENGE_FAIL: ["ng", "CHALLENGE FAIL"], NONE: ["nr", "NO JUDGEMENT"],
};
const SHORT = { OK: "OK", NG: "NG", NOT_EVALUATED: "NE", TIMEOUT: "TO", ABORTED: "AB", TEST: "T", CHALLENGE_PASS: "CP", CHALLENGE_FAIL: "CF", NONE: "-" };
const ms = (v) => (v === null || v === undefined ? "-" : fmtNum(v, 0) + " ms");

function tile(st, r) {
  let cls, text, sub;
  if (st.mode === "production" && !st.ready) {
    cls = st.state === "FAULT" ? "ne" : "nr"; text = st.state === "FAULT" ? "FAULT" : "NOT READY";
    sub = (st.not_ready[0] && st.not_ready[0].text) || "See the reasons above";
  } else if (!st.active_program) {
    cls = "nr"; text = "NO PROGRAM"; sub = st.mode === "production" ? "Load a program from the PLC or activate one" : "Set up a part to start testing";
  } else if (!r) {
    cls = "nr"; text = "NO RESULT"; sub = st.mode === "production" ? "Waiting for the PLC trigger" : "Press Trigger (F5) or trigger from the PLC";
  } else {
    [cls, text] = TILE[r.total_name] || ["nr", r.total_name];
    sub = "Inspection " + r.id + " - part " + r.part_seq + (r.cycle_ms !== null ? " - " + ms(r.cycle_ms) : "") +
      (r.is_test ? " - TEST: never releases a part" : "") + (st.mode !== "production" ? " - TEST MODE" : "");
  }
  return el("div", { class: "tile run-tile " + cls + (text.length > 9 ? " small-text" : ""), role: "status" }, text, el("span", { class: "sub" }, sub));
}

function banners(st, ch) {
  const out = [];
  if (st.trial) {
    const t = st.trial;
    const end = can("technician") ? button("End trial", async (e, b) => { if (await act(b, () => api("DELETE", "/api/station/trial"), "Trial ended")) load(); }) : null;
    out.push(el("div", { class: "banner info compact" }, el("div", { class: "grow row gap-s wrap" },
      el("span", { class: "b-title" }, "TRIAL: program " + t.number + " r" + t.revision + " (" + t.state + ", not approved) on the real camera"),
      helpTip("What is a trial?", el("p", {}, "Results are flagged TEST and never release a part."),
        el("p", {}, "Production needs Quality to approve this revision, then activate it on the Programs page."),
        el("p", {}, "Engineers switch the trial program with the Program list in the bar above."))), end));
  }
  const reasons = (st.not_ready || []).filter((r) => r.bit !== 1);
  if (reasons.length && (st.mode === "production" || st.state === "FAULT")) {
    out.push(el("div", { class: "banner " + (st.state === "FAULT" ? "fault" : "warn"), role: "alert" },
      el("div", { class: "grow" },
        el("div", { class: "b-title" }, st.state === "FAULT" ? "Station fault" + (st.mode === "production" ? ": production is held" : "") : "Not ready for production: the PLC will not trigger this station"),
        el("ul", {}, reasons.map((r) => el("li", {}, r.text, r.action ? el("span", { class: "act" }, "  >  " + r.action) : null)))),
      el("a", { class: "btn", href: "/diagnostics" }, "Diagnostics")));
  }
  if (ch && ch.error) {
    out.push(el("div", { class: "banner warn" }, el("div", {}, el("div", { class: "b-title" }, ch.error), ch.action || "")));
  } else if (ch && ch.state === "DUE_SOON") {
    out.push(el("div", { class: "banner info" }, el("div", { class: "grow" }, el("div", { class: "b-title" }, "Challenge parts due " + fmtAge(ch.due_at)),
      "Plan the red-rabbit run before " + fmtTime(ch.due_at) + " to avoid a production stop."), el("a", { class: "btn", href: "/challenge" }, "Challenge")));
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
        el("a", { class: "btn", href: "/programs" }, "Existing programs"),
        el("a", { class: "btn", href: "/cameras" }, "Cameras")));
  }
  const reasons = (st.not_ready || []).filter((r) => r.bit !== 1);
  if (!reasons.length) return null;
  return el("div", { class: "next-step" }, el("div", { class: "grow" }, el("div", { class: "b-title" }, "Before the next test"),
    el("ul", {}, reasons.map((r) => el("li", {}, r.text, r.action ? el("span", { class: "act" }, "  >  " + r.action) : null)))),
    el("a", { class: "btn", href: "/diagnostics" }, "Diagnostics"));
}

function evidencePanel(r, st) {
  if (!r) return card("Last inspection", empty("No inspection yet", st.mode === "production" ? "Waiting for the first PLC trigger." : "Press Trigger (F5) to inspect the part in the nest."));
  const imgs = r.images || [];
  if (!selRole || !imgs.find((i) => i.role === selRole)) selRole = imgs.length ? imgs[0].role : null;
  const key = r.id + "/" + selRole;
  if (key === evKey && evNode) return evNode;
  const main = imgs.find((i) => i.role === selRole);
  const others = imgs.filter((i) => i !== main);
  const head = cardHead(el("h2", {}, "Inspection ", el("a", { href: "/results/" + r.id }, "#" + r.id), badge(r.total_name), r.is_test ? badge("TEST") : null),
    r.total_name !== "OK" ? el("a", { class: "btn", href: "/why/" + r.id }, "Why it failed") : null,
    el("a", { class: "btn", href: "/results/" + r.id }, "Evidence record"));
  const meta = el("div", { class: "meta-line" },
    el("span", {}, "Time ", el("b", {}, fmtTime(r.finished_at || r.started_at))),
    el("span", {}, "Program ", el("b", {}, "P" + r.program_number + " r" + r.program_revision), " ", el("span", { class: "hash" }, fmtSig(r.program_signature))),
    el("span", {}, "Part ", el("b", {}, r.part_seq)), el("span", {}, "Source ", el("b", {}, r.source || "-")),
    el("span", {}, "Cycle ", el("b", {}, ms(r.cycle_ms))));
  evNode = card(head, meta,
    main ? evidenceViewer(main, r.tools) : empty("No evidence image stored for this inspection."),
    others.length ? el("div", { class: "viewer-row" }, others.map((i) => {
      const v = evidenceViewer(i, r.tools, { title: "Show camera " + i.role });
      v.tabIndex = 0;
      const pick = () => { selRole = i.role; render(); };
      v.addEventListener("click", pick);
      v.addEventListener("keydown", (e) => { if (e.key === "Enter") pick(); });
      return v;
    })) : null);
  evKey = key;
  return evNode;
}

function firstFail(r) {
  if (!r || !r.first_fail_detail && (r.total_name === "OK" || !r.action)) return null;
  const f = r.first_fail_detail;
  const ne = r.total_name === "NOT_EVALUATED";
  return el("div", { class: "firstfail" + (ne ? " ne" : ""), role: "note" },
    el("div", { class: "ff-title" }, f ? (f.name + ": " + (f.message || f.status_name.replaceAll("_", " "))) : r.headline,
      f && f.reason_code !== null ? el("span", { class: "muted small" }, "  reason " + f.reason_code) : null),
    el("div", { class: "ff-act" }, "Action: ", (f && f.action) || r.action || "-"));
}

function valueText(t) {
  const v = t.values || {};
  const bits = Object.entries(v).filter(([k]) => !["x_px", "y_px", "angle_deg"].includes(k)).map(([k, x]) => k + " " + (typeof x === "number" ? fmtNum(x) : x));
  if (t.status_name === "NOT_EXECUTED" || t.status_name === "ERROR") return t.message || "no value";
  return bits.join(", ") || "-";
}

function toolsCard(r) {
  if (!r) return null;
  if (!r.tools.length) return card("Checks", empty("This result carries no check results.", r.headline));
  const rows = r.tools.map((t) => {
    const bad = !["OK", "REPORT_ONLY", "DISABLED"].includes(t.status_name);
    const row = el("div", { class: "trow", tabindex: "0", dataset: { tool: t.tool_id } },
      el("div", {}, badge(t.status_name)),
      el("div", { class: "tname", title: t.name + " (" + t.type + ")" }, t.name, el("small", {}, t.gating ? (t.cp_char || "") : "report only")),
      el("div", {}, t.checks.length && !(t.status_name === "NOT_EXECUTED" || t.status_name === "ERROR") ? t.checks.map(checkView) : el("span", { class: "small muted" }, valueText(t))),
      bad && (t.message || t.action) ? el("div", { class: "tmsg" }, t.message || "", t.action ? el("span", { class: "act" }, "  >  " + t.action) : null) : null);
    const on = () => { row.classList.add("hl"); highlight(root, t.tool_id); };
    const off = () => { row.classList.remove("hl"); highlight(root, null); };
    row.addEventListener("mouseenter", on); row.addEventListener("mouseleave", off);
    row.addEventListener("focus", on); row.addEventListener("blur", off);
    return row;
  });
  return card(cardHead("Checks", el("span", { class: "small muted" }, "hover a check to highlight it on the image")), el("div", { class: "tools" }, rows));
}

function counter(label, value) { return el("div", { class: "counter" }, el("div", { class: "n" }, value), el("div", { class: "l" }, label)); }

function countersCard(st, cyc) {
  const test = st.mode !== "production";                 // Test mode: the TEST results are what matters
  const c = (test ? st.test_counters : st.counters) || {};
  const n = (k) => (c[k] === undefined || c[k] === null ? "-" : c[k]);
  const cycle = (st.cycle_ms && st.cycle_ms.p50 !== undefined && st.cycle_ms.p50 !== null) ? st.cycle_ms : (cyc || {});
  const reset = can("technician") ? button("Reset", async (e, b) => {
    if (!confirm("Reset the production counters? The audit trail records who reset them.")) return;
    const s = await act(b, () => api("POST", "/api/station/reset-counters"), "Counters reset");
    if (s) { status = s; render(); }
  }, { title: "Reset counters (technician)" }) : null;
  return card(cardHead(test ? "Test results" : "Counters", reset),
    el("div", { class: "counters" }, counter("Total", n("total")), counter("OK", n("ok")), counter("NG", n("ng")), counter("Not eval.", n("not_evaluated")),
      counter("Yield", c.yield_pct !== null && c.yield_pct !== undefined ? fmtNum(c.yield_pct, 1) + " %" : "-"),
      counter("Cycle last", ms(cycle.last)), counter("Cycle p50", ms(cycle.p50)), counter("Cycle p95", ms(cycle.p95))),
    el("div", { class: "small muted", style: { marginTop: "6px" } },
      "Since " + fmtTime(c.since) + "  -  max " + ms(cycle.max) + " over " + (cycle.n || 0) + " parts" + (test ? "  -  Test mode: TEST results never count as production" : "  -  test results " + ((st.test_counters || {}).total ?? "-") + ", challenge parts " + ((c.challenge_pass || 0) + (c.challenge_fail || 0)))));
}

// Casey, 2026-11-22: "I have to scroll all the way down to take a photo? Put it up top." The trigger, the last
// verdict and the station mode stay at the top of the page (sticky), above the evidence and the checks.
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

// The last verdict in one line: what, why, how long (the whole story is below).
function lastLine(r) {
  if (!r) return el("span", { class: "rb-last muted" }, "No inspection yet");
  const f = r.first_fail_detail;
  const why = r.total_name === "OK" ? "All checks passed"
    : f ? f.name + ": " + (f.message || String(f.status_name || "").replaceAll("_", " ")) : (r.headline || "");
  return el("span", { class: "rb-last" }, badge(r.total_name), el("span", { class: "rb-why", title: why }, why),
    el("span", { class: "rb-meta" }, (r.cycle_ms !== null && r.cycle_ms !== undefined ? ms(r.cycle_ms) + "  " : "") + "#" + r.id));
}

function runBar(st, r, busy) {
  const tech = can("technician");
  const noProg = !st.active_program;
  const trig = button(busy ? "Inspecting..." : "Trigger  (F5)", (e, b) => doTrigger(b), {
    kind: "primary big trigger",
    disabled: busy || !(tech && st.mode === "test") || noProg,
    why: busy ? "An inspection is running."
      : !tech ? needRole("technician")
      : noProg ? "No program loaded yet: set up a part first."
      : "The software trigger works in Test mode; in Production mode the PLC triggers.",
  });
  trig.id = "btn-trigger";
  const p = st.active_program;
  const line = busy
    ? el("span", { class: "rb-run" }, el("span", { class: "spinner", "aria-hidden": "true" }), "Inspecting the part... ",
      el("b", { id: "rb-elapsed" }, elapsedText()))
    : lastLine(r);
  return el("div", { class: "run-bar" }, trig,
    el("div", { class: "rb-status" }, line, programPicker(st, busy)),
    modeSeg(st));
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
  if (!progs) return el("span", { class: "rb-prog", title: text }, text);     // list not loaded: plain text as before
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
    why ? el("span", { class: "rb-pickwhy" + (eng ? "" : " lock"), title: why }, eng ? (st.mode !== "test" && !busy && !switching ? "PLC picks it in Production" : why) : "Engineer") : null);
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
    if (st) { status = st; data.status = st; }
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

function historyCard(recent) {
  if (!recent || !recent.length) return null;
  return card("Recent inspections", el("div", { class: "history" }, recent.map((r) =>
    el("a", { href: "/results/" + r.id, class: statusClass(r.total_name), title: "#" + r.id + " " + r.total_name + " - " + fmtTime(r.started_at) }, SHORT[r.total_name] || r.total_name))));
}

async function setMode(m, b) {
  if (m !== "production" && status.mode === "production" &&
      !confirm("Switch to Test mode? The station leaves production: every result becomes a TEST result and never releases a part, and the PLC sees Not Ready for production.")) return;
  if (m === "production" && status.mode !== "production" &&
      !confirm("Switch to Production mode? Only the PLC triggers, and only an approved program on a verified industrial camera can pass parts.")) return;
  const st = await act(b, () => api("POST", "/api/station/mode", { mode: m }), "Mode is now " + (m === "production" ? "Production" : "Test"));
  if (st) { status = st; data.status = st; render(); }
}

async function doTrigger(b) {
  if (running) return;
  running = true;
  busySince = performance.now();
  render();                                     // "Inspecting..." at once, the last result dimmed
  try {
    const r = await act(b, () => api("POST", "/api/station/trigger", { test: false }));
    if (r) data.result = r;
  } finally {
    running = false;
    render();
    load();                                     // counters and history
  }
}

function render() {
  if (!data) return;
  const st = status || data.status;
  const r = data.result;
  const busy = running || !!st.busy;            // this page's trigger, the PLC or another screen
  if (busy && !busySince) busySince = performance.now();
  if (!busy) busySince = null;
  root.classList.toggle("is-busy", busy);
  mount(root, runBar(st, r, busy), ...banners(st, data.challenge), nextStep(st),
    el("div", { class: "run-grid" },
      el("div", { class: "stack" }, evidencePanel(r, st), historyCard(data.recent)),
      el("div", { class: "stack" }, tile(st, r), firstFail(r), toolsCard(r), countersCard(st, data.cycle))));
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
    render();
  } catch (err) {
    mount(root, errorBox(err, load));
  }
}

document.addEventListener("keydown", (e) => {
  if (e.key !== "F5") return;
  if (running || (status && status.busy)) { e.preventDefault(); return; }   // never reload in the middle of an inspection
  const b = document.getElementById("btn-trigger");
  if (b && !b.disabled) { e.preventDefault(); b.click(); }
});
onLive("status", (st) => { status = st; if (data) { data.status = st; render(); } });
onLive("result", () => load());
setInterval(() => { if (document.visibilityState === "visible") load(); }, 60000);
// while another screen or the PLC runs an inspection, ask every 3 s: if live updates drop, the trigger is back soon
setInterval(() => { if (document.visibilityState === "visible" && !running && status && status.busy) load(); }, 3000);
load();
