// Challenge (red-rabbit) parts: status, catalogue for the active program, live or image-based runs, records.
import { el, api, badge, fmtTime, fmtSig, statusClass, toast, progRev } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, cardHead, table, kv, button, act, onLive, fmtAge, helpTipRight, confirmBox } from "/static/js/ui.js";

// The runtime reports expected_checks as {check_id: "NG"} and the last run as p.last {ts, outcome};
// accept that shape as well as the list form this page was first written against.
const TOTAL_NAMES = { 0: "NONE", 1: "OK", 2: "NG", 3: "NOT_EVALUATED", 4: "TIMEOUT", 5: "ABORTED", 6: "TEST", 7: "CHALLENGE_PASS", 8: "CHALLENGE_FAIL" };
const TOOL_NAMES = { 0: "NOT_EXECUTED", 1: "OK", 2: "NG", 3: "ERROR", 4: "REPORT_ONLY", 5: "DISABLED" };
function checksOf(p) {
  const x = p.expected_checks;
  if (Array.isArray(x)) return x;
  return Object.entries(x || {}).map(([name, v]) => ({ name, expected: typeof v === "number" ? (TOOL_NAMES[v] || String(v)) : v }));
}
const expectedName = (p) => p.expected_total_name || p.expected_name || TOTAL_NAMES[p.expected_total] || "?";
const lastResult = (p) => p.last_result || (p.last && p.last.outcome) || null;
const lastRunAt = (p) => p.last_run_at || (p.last && p.last.ts) || null;
const partPassed = (p) => p.passed !== undefined ? p.passed : !!p.passed_in_window;
function whyList(why) {
  if (!why) return "";
  if (typeof why === "string") return why;
  const items = (Array.isArray(why) ? why : [why]).map((w) => typeof w === "string" ? w : (w.text || w.reason || ""));
  return el("ul", { class: "why" }, items.filter(Boolean).map((t) => el("li", {}, t)));
}
// Challenge records: the runtime stores {ts, program, revision, expected_total, actual_total, outcome, ...}.
function recordView(r) {
  const total = (v) => typeof v === "number" ? (TOTAL_NAMES[v] || String(v)) : (v || "-");
  return {
    ...r,
    at: r.at || r.ts,
    program_number: r.program_number !== undefined ? r.program_number : r.program,
    program_revision: r.program_revision !== undefined ? r.program_revision : r.revision,
    expected: r.expected !== undefined ? r.expected : total(r.expected_total),
    actual: r.actual !== undefined ? r.actual : total(r.actual_total),
    passed: r.passed !== undefined ? r.passed : r.outcome === "PASS",
    practice: r.counts === false,
  };
}

const root = document.getElementById("root");
const STATE = { REQUIRED: "NG", DUE_SOON: "WARNING", PASSED: "OK", NO_PROGRAM: "NONE" };

function statusCard(s, prog) {
  const cls = statusClass(STATE[s.state] || "NONE");
  // The IATF explanation sits behind "?" so the catalogue (the Run buttons) starts higher on the screen.
  const why = helpTipRight("Why challenge parts?", el("p", {},
      "IATF 16949 clause 10.2.4 (error-proofing) requires error-proofing devices to be tested for failure or simulated failure at the frequency " +
      "in the control plan, with records kept and a reaction plan when a test fails."),
    el("p", {}, "Each challenge part below is a known-defect (or golden) part from red-rabbit storage; the station must judge it exactly as expected."),
    s.reaction_plan ? el("p", {}, el("b", {}, "Reaction plan: "), s.reaction_plan) : null);
  return card(cardHead(el("h2", {}, "Status", el("span", { class: "badge " + cls }, String(s.state || "?").replaceAll("_", " "))), why),
    s.required ? el("div", { class: "banner ng", role: "alert" }, el("div", {}, el("div", { class: "b-title" }, "Challenge required: production is blocked"), whyList(s.why),
      s.reaction_plan ? el("div", {}, el("b", {}, "Reaction plan: "), s.reaction_plan) : null)) : null,
    el("div", { class: "grid-2 collapse-md" },
      kv([["Program", prog ? progRev(prog.number, prog.revision) : "none active"],
        ["Last full pass", s.last_pass_at ? fmtTime(s.last_pass_at) + " by " + (s.last_pass_by || "?") : "never"],
        ["Next due", s.due_at ? fmtTime(s.due_at) + " (" + fmtAge(s.due_at) + ")" : "-"], ["Interval", s.interval_h ? s.interval_h + " h" : "-"]]),
      el("div", {}, el("div", { class: "small muted" }, "Parts passed in this window"),
        el("div", { class: "pill-row", style: { marginTop: "4px" } }, (s.parts || []).map((p) =>
          el("span", { class: "badge " + (partPassed(p) ? "s-ok" : "s-idle"), title: p.description }, (partPassed(p) ? "PASSED " : "") + p.id))))));
}

async function run(part, imageId, btn) {
  const label = imageId ? "image " + imageId : "the part in the nest";
  if (!(await confirmBox("Run challenge part", "Run challenge part " + part.id + " (" + part.description + ") on " + label + "?", "Run"))) return;   // TIDYA: app confirm box
  let r = await act(btn, () => api("POST", "/api/challenge/run", { part_id: part.id, image_id: imageId || null }));
  if (!r) return;
  const rec = recordView(r.record || r || {});
  r = { ...r, passed: r.passed !== undefined ? r.passed : rec.passed };
  toast(part.id + (r.passed ? " PASSED: judged as expected" : " FAILED: not judged as expected"), r.passed ? "ok" : "error",
    r.passed ? "" : "Reaction plan: contain parts since the last pass; call Quality and Engineering.");
  if (rec.mismatches && rec.mismatches.length) toast(rec.mismatches.map((m) => m.check + ": expected " + m.expected + ", got " + m.actual).join("; "), "warn");
  load();
}

function catalogueCard(items, prog) {
  if (!prog) return card("Catalogue", empty("No program is active.", "Open Programs and activate one; its challenge-part catalogue appears here.", el("a", { class: "btn", href: "/programs" }, "Programs")));
  const tech = can("technician");
  return card(cardHead("Catalogue - " + progRev(prog.number, prog.revision), el("span", { class: "small muted" }, "Load the part, then Run")), table([
    { label: "Part", cls: "wrap", render: (p) => el("div", {}, el("strong", {}, p.id), el("div", { class: "small" }, p.description)) },
    { label: "Storage", cls: "wrap", render: (p) => p.storage },
    { label: "Expected", cls: "wrap", render: (p) => el("div", {}, badge(expectedName(p)),
        checksOf(p).map((c) => el("div", { class: "small" }, c.name + ": " + c.expected))) },
    { label: "Last run", render: (p) => lastResult(p) ? el("div", {}, badge(lastResult(p) === "PASS" ? "CHALLENGE_PASS" : "CHALLENGE_FAIL"), el("div", { class: "small muted" }, fmtAge(lastRunAt(p)), p.last && p.last.counts === false ? " - practice" : "")) : "never" },
    { label: "Run", render: (p) => el("div", { class: "row wrap gap-s" },
        button("Run live", (e, b) => run(p, null, b), { kind: "primary", disabled: !tech, why: needRole("technician") }),
        p.library_image ? button("Run on image", (e, b) => run(p, p.library_image, b), { disabled: !tech, why: needRole("technician") }) : null) },
  ], items, { empty: empty("This program has no challenge parts defined.", "Engineering defines them in Program Studio at launch (control plan).") }));
}

function recordsCard(recs) {
  return card("Records", table([
    { label: "Time", cls: "nowrap", render: (r) => fmtTime(r.at) }, { label: "Part", render: (r) => el("strong", {}, r.part_id) },
    { label: "User", render: (r) => r.user }, { label: "Program", cls: "nowrap", render: (r) => progRev(r.program_number, r.program_revision) + " " + (r.signature_hex || "") },
    { label: "Expected", render: (r) => r.expected }, { label: "Actual", render: (r) => r.actual },
    { label: "Result", render: (r) => el("span", {}, badge(r.passed ? "CHALLENGE_PASS" : "CHALLENGE_FAIL"), r.practice ? el("span", { class: "small muted" }, " practice") : null) },
    { label: "Mismatches", cls: "wrap", render: (r) => (r.mismatches || []).map((m) => m.check + ": expected " + m.expected + ", got " + m.actual).join("; ") },
    { label: "Evidence", render: (r) => r.inspection_id ? el("a", { href: "/results/" + r.inspection_id }, "#" + r.inspection_id) : "" },
  ], recs, { empty: empty("No challenge runs recorded yet.") }));
}

async function load() {
  try {
    const d = await api("GET", "/api/challenge", undefined, { quiet: true });
    mount(root, el("div", { class: "stack" }, statusCard(d.status || {}, d.program), catalogueCard(d.catalogue || [], d.program), recordsCard((d.records || []).map(recordView))));
  } catch (err) { mount(root, errorBox(err, load)); }
}
let timer = null;
onLive("result", () => { clearTimeout(timer); timer = setTimeout(load, 300); });
load();
