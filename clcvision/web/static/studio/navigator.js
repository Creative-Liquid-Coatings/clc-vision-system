// Setting navigator (controller-style pass, lane SETUP, 2026-11-25): the Program Studio laid out like a vision controller's
// setting screen. A step bar across the top - 1 Image capture, 2 Master image, 3 Position adjustment, 4 Tool settings,
// 5 Judgement / output, 6 Test run - is NAVIGATION, never a wizard lock: every step is one click (or Alt+1..6) away and
// every Studio function keeps working in every step. A step only chooses what the side panels show:
//   left  : tool list T001... (Images tab in step 2)
//   centre: the image with the selected tool's window; under it live results (1-4), the judgement table (5) or the
//           test run over stored images (6)
//   right : the step's own panel, then the selected tool's settings (tabs Region | Detection | Judgement | Output).
// No new server endpoint: test runs use POST /api/studio/run per image (stores nothing), the master image is the
// first image of the program's OK regression set (saved and versioned with the program).
import { api, el, fmtNum, statusClass } from "/static/js/common.js";
import { S, on, emit, commit, select, toolById, toolIndex, isLocator, typeInfo, resultFor, regression, sampleId, canEdit,
  permission, canonical } from "./store.js";
import { toolNo, toolIcon } from "./icons.js";
import { addButton, paletteGroups, paletteItem } from "./tools.js";
import { checkRows, statusName } from "./results.js";
import { thumbUrl } from "./library.js";
import { settingsDialog } from "./dialogs.js";

export const STEPS = [
  { n: 1, label: "Image capture", hint: "Camera settings of each camera role of this program" },
  { n: 2, label: "Master image", hint: "Choose and register the reference picture of a good part" },
  { n: 3, label: "Position adjustment", hint: "The locator that finds the part; the other tools follow it", short: "Position adj." },
  { n: 4, label: "Tool settings", hint: "Window, detection and limits of every tool" },
  { n: 5, label: "Judgement / output", hint: "Limits, gating, NG reasons and what the PLC receives", short: "Judge / output" },
  { n: 6, label: "Test run", hint: "Run the program on stored pictures: OK / NG per picture, first failing tool" },
];
const LEFT_TAB = { 1: "tools", 2: "library", 3: "tools", 4: "tools", 5: "tools", 6: "tools" };
const $ = (id) => document.getElementById(id);

let library = null;

// ------------------------------------------------------------------------------------------ left tabs
export function leftTab(name) {
  for (const b of document.querySelectorAll(".st-tab")) {
    const on_ = b.dataset.tab === name;
    b.classList.toggle("active", on_);
    b.setAttribute("aria-selected", on_ ? "true" : "false");
  }
  $("st-tools").hidden = name !== "tools";
  $("tab-library").hidden = name !== "library";
  $("tab-regression").hidden = name !== "regression";
}

// ------------------------------------------------------------------------------------------ step state
function masterId() { const r = regression(); return r.ok.length ? sampleId(r.ok[0]) : ""; }
function locators() { return S.program ? S.program.tools.filter((t) => isLocator(t)) : []; }
function imgName(id) { const m = S.libraryById[id]; return m ? m.filename || id : id; }

function stepState(n) {
  const p = S.program;
  if (!p) return { text: "", cls: "" };
  if (n === 1) {
    const feats = p.cameras.reduce((a, c) => a + Object.keys(c.features || {}).length, 0);
    return { text: p.cameras.length + " camera" + (p.cameras.length === 1 ? "" : "s") + (feats ? ", " + feats + " settings" : ""), cls: p.cameras.length ? "done" : "warn" };
  }
  if (n === 2) { const m = masterId(); return m ? { text: imgName(m), cls: "done" } : { text: "not registered", cls: "warn" }; }
  if (n === 3) {
    const locs = locators().filter((t) => t.enabled);
    if (!locs.length) return { text: "none", cls: p.tools.length ? "warn" : "" };
    const r = resultFor(locs[0].id);
    if (!r) return { text: toolNo(toolIndex(locs[0].id)) + " not run", cls: "" };
    return r.status_name === "OK" ? { text: toolNo(toolIndex(locs[0].id)) + " found", cls: "done" } : { text: toolNo(toolIndex(locs[0].id)) + " " + r.status_name.replaceAll("_", " ").toLowerCase(), cls: "bad" };
  }
  if (n === 4) {
    const on_ = p.tools.filter((t) => t.enabled).length;
    return { text: p.tools.length + " tool" + (p.tools.length === 1 ? "" : "s") + (on_ < p.tools.length ? ", " + (p.tools.length - on_) + " off" : ""), cls: p.tools.length ? "done" : "warn" };
  }
  if (n === 5) {
    const g = p.tools.filter((t) => t.enabled && t.gating).length;
    if (!S.run) return { text: g + " gating", cls: g ? "done" : "warn" };
    return { text: S.run.total_name.replaceAll("_", " ") + (S.run.first_fail ? " - " + toolNo(toolIndex(S.run.first_fail)) : ""), cls: S.run.total_name === "OK" ? "done" : "bad" };
  }
  const tr = S.testRun;
  if (tr.running) return { text: "running " + tr.rows.filter((r) => r.done).length + "/" + tr.rows.length, cls: "" };
  if (!tr.rows.length) return { text: "not run", cls: "" };
  const s = summary(tr.rows);
  if (!s.withExpected) return { text: s.ok + " OK / " + s.ng + " NG", cls: s.errors ? "bad" : "done" };
  return { text: s.expectedOk + "/" + s.withExpected + " as expected", cls: s.mismatch || s.errors ? "bad" : "done" };
}

export function renderSteps(host) {
  host.replaceChildren(el("ol", { class: "st-steps-list" }, STEPS.map((s) => {
    const st = stepState(s.n);
    const cur = s.n === S.step;
    return el("li", { class: (cur ? "current " : "") + st.cls },
      el("button", { class: "st-step", type: "button", dataset: { step: String(s.n) }, "aria-current": cur ? "step" : null,
        title: s.hint + " (Alt+" + s.n + ")", onclick: () => setStep(s.n) },
        el("span", { class: "st-step-n" }, String(s.n)),
        // FIX2: below 1500 px the long labels were cut ("Position adjust...", "Judgement / o..."): a short label then
        el("span", { class: "st-step-t" }, el("b", {}, el("span", { class: "st-lbl-l" }, s.label), el("span", { class: "st-lbl-s" }, s.short || s.label)),
          el("small", {}, st.text || "\u00a0"))));
  })));
}

export function setStep(n, { quiet = false } = {}) {
  n = Math.max(1, Math.min(6, Number(n) || 4));
  S.step = n;
  $("studio").dataset.step = String(n);
  leftTab(LEFT_TAB[n]);
  if (n === 3) {
    const locs = locators();
    if (locs.length && !(S.selected && isLocator(toolById(S.selected) || {}))) select(locs[0].id);
    S.propTab = "region";
  }
  if (n === 5) S.propTab = "judgement";
  if (n === 4 && !S.selected && S.program && S.program.tools.length) select(S.program.tools[0].id);
  const u = new URL(location.href);
  u.searchParams.set("step", String(n));
  history.replaceState(null, "", u.pathname + u.search);
  if (!quiet) emit("step", n);
}

// ------------------------------------------------------------------------------------------ right: step panel
function head(n, extra) {
  const s = STEPS[n - 1];
  return el("div", { class: "sp-head" }, el("span", { class: "st-step-n" }, String(n)), el("b", {}, s.label), el("span", { class: "sp" }), extra || null);
}

export function renderStepPanel(host) {
  if (!S.program) { host.replaceChildren(); return; }
  const n = S.step;
  const body = { 1: capturePanel, 2: masterPanel, 3: positionPanel, 4: toolsPanel, 5: judgePanel, 6: testPanel }[n]();
  // QA3: replaceChildren() writes a null entry as the text "null" (seen under Test run and Position adjustment)
  host.replaceChildren(head(n), ...body.filter((x) => x !== null && x !== undefined && x !== false));
}

function capturePanel() {
  const ed = canEdit();
  const cams = S.program.cameras.map((c) => {
    const feats = Object.entries(c.features || {});
    const strobe = Object.entries(c.strobe || {});
    return el("div", { class: "sp-card" + (c.role === S.role ? " cur" : "") },
      el("div", { class: "sp-card-h" }, el("span", { class: "badge s-info" }, c.role), el("b", {}, c.imaging_class || "camera"),
        el("span", { class: "sp" }), c.role !== S.role ? el("button", { class: "btn sm", type: "button", title: "Show this camera's picture",
          onclick: () => { S.role = c.role; emit("role", c.role); } }, "Show") : el("span", { class: "pf-small" }, "shown")),
      el("div", { class: "kv" },
        el("span", { class: "k" }, "Scale"), el("span", { class: "mono" }, c.nominal_mm_per_px ? fmtNum(c.nominal_mm_per_px, 4) + " mm/px (" + fmtNum(1 / c.nominal_mm_per_px, 2) + " px/mm)" : "pixels (no mm scale)"),
        feats.length ? feats.map(([k, v]) => [el("span", { class: "k" }, k), el("span", { class: "mono" }, String(v))])
          : [el("span", { class: "k" }, "Camera"), el("span", {}, "camera's own current settings")],
        strobe.length ? [el("span", { class: "k" }, "Strobe"), el("span", { class: "mono" }, strobe.map(([k, v]) => k + " " + v).join(", "))] : null,
        c.aim ? [el("span", { class: "k" }, "Aim"), el("span", { class: "mono" }, JSON.stringify(c.aim).slice(0, 80))] : null));
  });
  const dims = S.imageDims[S.role];
  const img = S.images[S.role];
  return [el("p", { class: "sp-text" }, "What each camera of this program captures. The station applies these settings before every picture."),
    el("div", { class: "sp-cards" }, cams),
    img ? el("div", { class: "pf-small" }, "Picture shown: " + imgName(img) + (dims ? " (" + dims.w + " x " + dims.h + ")" : "")) : null,
    el("div", { class: "row gap-s wrap" },
      el("button", { class: "btn primary", type: "button", disabled: !ed, title: ed ? "Camera roles, scale, settings and program details" : permission("edit").why,
        onclick: () => settingsDialog() }, "Camera settings..."),
      el("a", { class: "btn", href: "/cameras", title: "Live view, focus meter and the camera's own settings" }, "Live view (Cameras)"),
      el("button", { class: "btn", type: "button", onclick: () => setStep(2) }, "Next: master image"))];
}

function masterPanel() {
  const ed = canEdit();
  const cur = S.images[S.role] || "";
  const master = masterId();
  const r = regression();
  const isMaster = cur && cur === master;
  const register = () => commit("register master image", (p) => {
    p.resources = p.resources || {};
    const reg = p.resources.regression && typeof p.resources.regression === "object" ? p.resources.regression : {};
    const ok = (Array.isArray(reg.ok) ? reg.ok : []).filter((s) => sampleId(s) !== cur);
    const ng = (Array.isArray(reg.ng) ? reg.ng : []).filter((s) => sampleId(s) !== cur);
    p.resources.regression = { ...reg, ok: [cur, ...ok], ng };
  }, { rerun: false });
  const pic = (id, label) => el("figure", { class: "sp-pic" + (id ? "" : " empty"), title: id ? imgName(id) : "" },
    id ? el("img", { src: thumbUrl(id), alt: "", loading: "lazy" }) : el("div", { class: "sp-pic-ph" }, "none"),
    el("figcaption", {}, el("b", {}, label), " ", id ? imgName(id) : ""));
  const regBtn = el("button", { class: "btn primary", type: "button", disabled: !ed || !cur || isMaster, dataset: { act: "register-master" },
    title: !ed ? permission("edit").why : !cur ? "Pick a picture on the left first" : isMaster ? "This picture is the master" : "Make the picture shown the master (first image of the OK set)",
    onclick: () => register() }, isMaster ? "This is the master" : "Register as master");
  return [el("p", { class: "sp-text" }, "Pick a picture of a good part in the Images list (left), check it on the image, then register it. The master opens first; teaching and Verify use the OK and NG sets."),
    el("div", { class: "sp-pics" }, pic(cur, "Shown"), pic(master, "Master")),
    el("div", { class: "row gap-s wrap" }, regBtn,
      el("button", { class: "btn", type: "button", disabled: !master || master === cur, onclick: () => library && library.pick(master) }, "Show master")),
    el("div", { class: "pf-small" }, "OK set " + r.ok.length + " (must pass), NG set " + r.ng.length + " (must fail). Mark pictures with the OK / NG buttons on the thumbnails."),
    el("div", { class: "sp-reglist" }, r.ok.slice(0, 8).map((s, i) => el("button", { class: "sp-reg" + (sampleId(s) === cur ? " cur" : ""), type: "button",
      title: imgName(sampleId(s)), onclick: () => library && library.pick(sampleId(s)) },
      el("img", { src: thumbUrl(sampleId(s)), alt: "", loading: "lazy" }), el("span", { class: "badge " + (i === 0 ? "s-info" : "s-ok") }, i === 0 ? "MASTER" : "OK")))),
    el("div", { class: "row gap-s wrap" }, el("button", { class: "btn", type: "button", onclick: () => setStep(3) }, "Next: position adjustment"))];
}

function poseText(r) { return r && r.pose ? "x " + fmtNum(r.pose.x, 1) + "  y " + fmtNum(r.pose.y, 1) + " px  " + fmtNum(r.pose.theta_deg, 2) + " deg" : ""; }

function positionPanel() {
  const locs = locators();
  if (!locs.length) {
    const groups = paletteGroups("position");
    return [el("p", { class: "sp-text" }, "No position adjustment yet. Add one first: it finds the part on every picture and the other tools follow it, so a part that sits a little differently is still checked in the right places."),
      el("div", { class: "pal-inline" }, groups.length ? groups[0].types.map((ty) => paletteItem(ty, () => setStep(3))) : el("div", { class: "pf-small" }, "No locator types in the engine catalogue.")),
      canEdit() ? null : el("div", { class: "pf-small" }, permission("edit").why)];
  }
  return [el("p", { class: "sp-text" }, "The locator finds the part; tools whose Fixture is the locator move with it. Set the search window and the taught pattern on the Region and Detection tabs."),
    el("div", { class: "sp-locs" }, locs.map((t) => {
      const i = toolIndex(t.id);
      const r = resultFor(t.id);
      const st = statusName(r, t);
      const followers = S.program.tools.filter((x) => x.fixture === t.id);
      return el("button", { class: "sp-loc" + (t.id === S.selected ? " sel" : ""), type: "button", onclick: () => select(t.id) },
        el("span", { class: "tl-no mono" }, toolNo(i)), toolIcon(t.type, typeInfo(t.type).category),
        el("span", { class: "sp-loc-t" }, el("b", {}, t.name || t.id),
          el("small", {}, followers.length ? followers.length + " tool" + (followers.length === 1 ? "" : "s") + " follow: " + followers.map((x) => toolNo(toolIndex(x.id))).join(" ") : "no tool follows it yet"),
          r && r.pose ? el("small", { class: "mono" }, poseText(r)) : null),
        st ? el("span", { class: "badge " + statusClass(st) }, st.replaceAll("_", " ")) : el("span", { class: "badge s-idle" }, "--"));
    })),
    el("div", { class: "row gap-s wrap" }, addButton("btn sm", "+ Add tool"), el("button", { class: "btn sm", type: "button", onclick: () => setStep(4) }, "Next: tool settings"))];
}

function toolsPanel() {
  return [el("p", { class: "sp-text" }, "Pick a tool in the list (or click its window on the image). Move and size the window on the image; the settings are on the right."),
    el("div", { class: "row gap-s wrap" }, addButton("btn primary", "+ Add tool"), el("button", { class: "btn sm", type: "button", onclick: () => setStep(5) }, "Next: judgement"))];
}

function judgePanel() {
  const p = S.program;
  const g = p.tools.filter((t) => t.enabled && t.gating).length;
  const run = S.run;
  return [el("p", { class: "sp-text" }, "OK when every enabled gating tool is OK; the first NG tool in list order is the reason the PLC gets (check x 100 + reason)."),
    el("div", { class: "kv" },
      el("span", { class: "k" }, "Gating tools"), el("span", {}, g + " of " + p.tools.length),
      el("span", { class: "k" }, "Max cycle"), el("span", { class: "mono" }, p.max_cycle_ms + " ms"),
      Object.keys(p.expressions || {}).length ? [el("span", { class: "k" }, "Expressions"), el("span", {}, String(Object.keys(p.expressions).length))] : null,
      run ? [el("span", { class: "k" }, "This picture"), el("span", {}, el("span", { class: "badge " + statusClass(run.total_name) }, run.total_name.replaceAll("_", " ")),
        run.first_fail ? " first NG " + toolNo(toolIndex(run.first_fail)) + (run.reason_code !== null && run.reason_code !== undefined ? ", reason code " + run.reason_code : "") : "")] : null),
    el("div", { class: "row gap-s wrap" }, el("button", { class: "btn sm", type: "button", onclick: () => setStep(6) }, "Next: test run"))];
}

function testPanel() {
  const tr = S.testRun;
  const s = summary(tr.rows);
  return [el("p", { class: "sp-text" }, "Runs the program as it is now (unsaved edits included) on stored pictures; nothing is saved. Click a picture to see it with its windows."),
    tr.rows.length ? el("div", { class: "kv" },
      el("span", { class: "k" }, "Pictures"), el("span", {}, String(tr.rows.length)),
      el("span", { class: "k" }, "OK / NG"), el("span", {}, s.ok + " / " + s.ng + (s.errors ? ", " + s.errors + " not evaluated" : "")),
      el("span", { class: "k" }, "As expected"), el("span", {}, s.withExpected ? s.expectedOk + " of " + s.withExpected : "no expected labels")) : null];
}

// ------------------------------------------------------------------------------------------ centre: judgement table
export function renderJudge(host) {
  if (!S.program) { host.replaceChildren(); return; }
  const rows = S.program.tools.map((t, i) => {
    const r = resultFor(t.id);
    const st = statusName(r, t);
    const lims = Object.entries(t.limits || {});
    const checks = r && r.checks && r.checks.length ? r.checks : lims.map(([n, l]) => ({ name: n, lo: l.lo, hi: l.hi, value: null, unit: l.unit || "" }));
    return el("tr", { class: (t.id === S.selected ? "sel" : "") + (t.enabled ? "" : " off"), style: { cursor: "pointer" }, onclick: () => select(t.id) },
      el("td", { class: "mono" }, toolNo(i)),
      el("td", {}, el("span", { class: "jt-name" }, toolIcon(t.type, typeInfo(t.type).category), t.name || t.id)),
      el("td", {}, el("span", { class: "tl-flag" + (t.gating ? "" : " ro"), title: t.gating ? "Gating" : "Report-only" }, t.gating ? "G" : "R")),
      el("td", {}, checks.length ? checkRows(checks) : el("span", { class: "faint small" }, "no limits")),
      el("td", {}, st ? el("span", { class: "badge " + statusClass(st) }, st.replaceAll("_", " ")) : el("span", { class: "faint" }, "-")),
      el("td", { class: "mono small", title: "Res.CheckStatus[" + i + "], FailMask bit " + i + (i < 16 ? ", CheckValue[" + i + "]" : "") },
        i < 32 ? "bit " + i + (t.gating ? " / " + ((i + 1) * 100) + "+" : "") : "-"));
  });
  const run = S.run;
  host.replaceChildren(el("div", { class: "res-head" }, el("b", {}, "Judgement"),
    run ? el("span", { class: "badge res-total " + statusClass(run.total_name) }, run.total_name.replaceAll("_", " ")) : el("span", { class: "muted" }, "not run on this picture yet"),
    run && run.first_fail ? el("span", { class: "res-meta" }, "first NG ", el("b", {}, toolNo(toolIndex(run.first_fail)) + " " + (run.first_fail_name || run.first_fail)),
      run.reason_code !== null && run.reason_code !== undefined ? "  reason code " + run.reason_code : "") : null,
    el("span", { class: "res-meta faint" }, "PLC: check n = T number; NG bit n-1; reason = n x 100 + code")),
  el("table", { class: "t compact res-tools jt" },
    el("thead", {}, el("tr", {}, el("th", {}, "No."), el("th", {}, "Tool"), el("th", {}, "G/R"), el("th", {}, "Limits (band) and value (mark)"), el("th", {}, "Result"), el("th", {}, "PLC"))),
    el("tbody", {}, rows)));
}

// ------------------------------------------------------------------------------------------ centre: test run
function summary(rows) {
  const done = rows.filter((r) => r.done);
  const ok = done.filter((r) => r.total === "OK").length;
  const ng = done.filter((r) => r.total === "NG").length;
  const errors = done.filter((r) => r.error || (r.total !== "OK" && r.total !== "NG")).length;
  const withExpected = done.filter((r) => r.expected).length;
  const expectedOk = done.filter((r) => r.expected && r.expected.toUpperCase() === r.total).length;
  return { ok, ng, errors, withExpected, expectedOk, mismatch: withExpected - expectedOk };
}

function testSources() {
  const r = regression();
  const sets = r.ok.map((s) => ({ sample: s, expected: "ok" })).concat(r.ng.map((s) => ({ sample: s, expected: "ng" })));
  const col = library ? library.visible().map((m) => ({ sample: m.id, expected: r.ok.some((s) => sampleId(s) === m.id) ? "ok" : r.ng.some((s) => sampleId(s) === m.id) ? "ng" : "" })) : [];
  return { sets, collection: col };
}

async function runTest() {
  const tr = S.testRun;
  if (tr.running) { tr.stop = true; return; }
  const list = testSources()[tr.source] || [];
  if (!list.length) return;
  tr.running = true;
  tr.stop = false;
  tr.canon = canonical(S.program);
  tr.rows = list.slice(0, 60).map((x) => ({ id: sampleId(x.sample), sample: x.sample, expected: x.expected, done: false }));
  emit("testrun");
  const program = JSON.parse(JSON.stringify(S.program));
  for (const row of tr.rows) {
    if (tr.stop) break;
    row.running = true;
    emit("testrun");
    const images = typeof row.sample === "string" ? { [S.role]: row.sample } : row.sample;
    try {
      const res = await api("POST", "/api/studio/run", { program, images }, { quiet: true });
      Object.assign(row, { total: res.total_name, first_fail: res.first_fail, first_fail_name: res.first_fail_name, reason_code: res.reason_code,
        ms: res.cycle_ms, reason: firstReason(res) });
    } catch (err) {
      Object.assign(row, { total: "ERROR", error: err.message || String(err) });
    }
    row.running = false;
    row.done = true;
    emit("testrun");
  }
  tr.running = false;
  tr.stop = false;
  emit("testrun");
}

function firstReason(res) {
  const r = res.first_fail ? (res.tools || []).find((x) => x.tool_id === res.first_fail) : null;
  return r ? r.message || "" : "";
}

export function renderTestRun(host) {
  const tr = S.testRun;
  const src = testSources();
  const n = (src[tr.source] || []).length;
  const sel = el("select", { title: "Which stored pictures to run", disabled: tr.running, onchange: (e) => { tr.source = e.target.value; emit("testrun"); } },
    el("option", { value: "sets" }, "OK + NG sets of this program (" + src.sets.length + ")"),
    el("option", { value: "collection" }, "Pictures in the Images list (" + src.collection.length + ")"));
  sel.value = tr.source;
  const btn = el("button", { class: "btn primary", type: "button", id: "btn-testrun", disabled: !S.boot.engine.run || (!n && !tr.running),
    // QA4 (QA4-C p7): while it is off, say why and what to do
    title: !S.boot.engine.run ? "No inspection engine on this server"
      : !n && !tr.running ? (tr.source === "sets" ? "No OK / NG pictures in this program's sets yet: add some in Images (label them OK or NG), or pick 'Pictures in the Images list'"
        : "No pictures in the Images list: pick a collection or upload pictures first")
      : "Run the current (unsaved) program on every picture of the list",
    onclick: () => runTest() }, tr.running ? "Stop" : "Run test");
  const s = summary(tr.rows);
  const stale = tr.rows.length && !tr.running && tr.canon !== canonical(S.program);
  const tiles = tr.rows.map((r) => {
    const i = r.first_fail ? toolIndex(r.first_fail) : -1;
    const cls = !r.done ? "" : r.total === "OK" ? "ok" : r.total === "NG" ? "ng" : "ne";
    const miss = r.done && r.expected && r.expected.toUpperCase() !== r.total;
    return el("button", { class: "tr-tile " + cls + (miss ? " miss" : "") + (S.images[S.role] === r.id ? " cur" : ""), type: "button", dataset: { id: r.id },
      title: imgName(r.id) + (r.error ? " - " + r.error : r.reason ? " - " + r.reason : ""),
      onclick: () => { if (library) library.pick(r.id); if (r.first_fail && toolById(r.first_fail)) select(r.first_fail); } },
      el("img", { src: thumbUrl(r.id), alt: "", loading: "lazy" }),
      el("span", { class: "tr-res" }, r.running ? el("span", { class: "spin" }) : r.done ? (r.total === "NOT_EVALUATED" ? "N/E" : r.total) : "..."),
      el("span", { class: "tr-nm" }, imgName(r.id)),
      el("span", { class: "tr-why" }, r.error ? "error" : r.done && r.first_fail ? toolNo(i) + " " + (r.first_fail_name || r.first_fail) : r.done ? "all tools OK" : "\u00a0"),
      el("span", { class: "tr-meta" }, r.expected ? el("span", { class: "badge " + (r.expected === "ok" ? "s-ok" : "s-ng") }, "expect " + r.expected.toUpperCase()) : null,
        miss ? el("span", { class: "badge s-warn" }, "MISMATCH") : null, r.ms ? el("span", { class: "mono faint" }, fmtNum(r.ms, 0) + " ms") : null));
  });
  host.replaceChildren(el("div", { class: "res-head" }, el("b", {}, "Test run"), sel, btn,
    tr.rows.length ? el("span", { class: "tr-sum" }, el("span", { class: "badge s-ok" }, "OK " + s.ok), el("span", { class: "badge s-ng" }, "NG " + s.ng),
      s.errors ? el("span", { class: "badge s-idle" }, "N/E " + s.errors) : null,
      s.withExpected ? el("span", { class: "badge " + (s.mismatch ? "s-warn" : "s-ok") }, s.expectedOk + "/" + s.withExpected + " as expected") : null) : null,
    stale ? el("span", { class: "pf-small s-warn" }, "The program changed since this run: run it again.") : null),
  tr.rows.length ? el("div", { class: "tr-grid" }, tiles)
    : el("div", { class: "st-empty" }, n ? "Press Run test: every picture is inspected with the program as it is now." : tr.source === "sets"
      ? "This program has no OK / NG sets yet: mark pictures with the OK / NG buttons in the Images list, or pick Pictures in the Images list."
      : "The Images list is empty."));
}

// ------------------------------------------------------------------------------------------ init
export function initNavigator(lib) {
  library = lib;
  document.addEventListener("keydown", (e) => {
    if (!e.altKey || e.ctrlKey || e.metaKey || !/^[1-6]$/.test(e.key) || $("st-dialog").open) return;
    e.preventDefault();
    setStep(Number(e.key));
  });
  on("library", () => emit("testrun"));
}

export function initialStep() {
  const q = Number(new URLSearchParams(location.search).get("step"));
  if (q >= 1 && q <= 6) return q;
  return S.program && S.program.tools.length ? 4 : 1;
}

