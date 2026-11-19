// Challenge (red-rabbit) parts: status, catalogue for the active program, live or image-based runs, records.
import { el, api, badge, fmtTime, fmtSig, statusClass, toast } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, cardHead, table, kv, button, act, onLive, fmtAge } from "/static/js/ui.js";

const root = document.getElementById("root");
const STATE = { REQUIRED: "NG", DUE_SOON: "WARNING", PASSED: "OK", NO_PROGRAM: "NONE" };

function statusCard(s, prog) {
  const cls = statusClass(STATE[s.state] || "NONE");
  return card(el("h2", {}, "Status", el("span", { class: "badge " + cls }, String(s.state || "?").replaceAll("_", " "))),
    s.required ? el("div", { class: "banner ng", role: "alert" }, el("div", {}, el("div", { class: "b-title" }, "Challenge required: production is blocked"), s.why || "")) : null,
    el("div", { class: "grid-2 collapse-md" },
      kv([["Program", prog ? "P" + prog.number + " r" + prog.revision : "none active"],
        ["Last full pass", s.last_pass_at ? fmtTime(s.last_pass_at) + " by " + (s.last_pass_by || "?") : "never"],
        ["Next due", s.due_at ? fmtTime(s.due_at) + " (" + fmtAge(s.due_at) + ")" : "-"], ["Interval", s.interval_h ? s.interval_h + " h" : "-"]]),
      el("div", {}, el("div", { class: "small muted" }, "Parts passed in this window"),
        el("div", { class: "pill-row", style: { marginTop: "4px" } }, (s.parts || []).map((p) =>
          el("span", { class: "badge " + (p.passed ? "s-ok" : "s-idle"), title: p.description }, (p.passed ? "PASSED " : "") + p.id))))),
    el("p", { class: "small muted", style: { marginBottom: 0 } },
      "IATF 16949 clause 10.2.4 (error-proofing) requires error-proofing devices to be tested for failure or simulated failure at the frequency " +
      "in the control plan, with records kept and a reaction plan when a test fails. Each challenge part below is a known-defect (or golden) part " +
      "from red-rabbit storage; the station must judge it exactly as expected. " + (s.reaction_plan || "")));
}

async function run(part, imageId, btn) {
  const label = imageId ? "image " + imageId : "the part in the nest";
  if (!confirm("Run challenge part " + part.id + " (" + part.description + ") on " + label + "?")) return;
  const r = await act(btn, () => api("POST", "/api/challenge/run", { part_id: part.id, image_id: imageId || null }));
  if (!r) return;
  const rec = r.record || {};
  toast(part.id + (r.passed ? " PASSED: judged as expected" : " FAILED: not judged as expected"), r.passed ? "ok" : "error",
    r.passed ? "" : "Reaction plan: contain parts since the last pass; call Quality and Engineering.");
  if (rec.mismatches && rec.mismatches.length) toast(rec.mismatches.map((m) => m.check + ": expected " + m.expected + ", got " + m.actual).join("; "), "warn");
  load();
}

function catalogueCard(items, prog) {
  if (!prog) return card("Catalogue", empty("No program is active.", "Open Programs and activate one; its challenge-part catalogue appears here.", el("a", { class: "btn", href: "/programs" }, "Programs")));
  const tech = can("technician");
  return card(cardHead("Catalogue - P" + prog.number + " r" + prog.revision, el("span", { class: "small muted" }, "Load the part, then Run")), table([
    { label: "Part", cls: "wrap", render: (p) => el("div", {}, el("strong", {}, p.id), el("div", { class: "small" }, p.description)) },
    { label: "Storage", cls: "wrap", render: (p) => p.storage },
    { label: "Expected", cls: "wrap", render: (p) => el("div", {}, badge(p.expected_total_name || "?"),
        (p.expected_checks || []).map((c) => el("div", { class: "small" }, c.name + ": " + c.expected))) },
    { label: "Last run", render: (p) => p.last_result ? el("div", {}, badge(p.last_result === "PASS" ? "CHALLENGE_PASS" : "CHALLENGE_FAIL"), el("div", { class: "small muted" }, fmtAge(p.last_run_at))) : "never" },
    { label: "Run", render: (p) => el("div", { class: "row wrap gap-s" },
        button("Run live", (e, b) => run(p, null, b), { kind: "primary", disabled: !tech, why: needRole("technician") }),
        p.library_image ? button("Run on image", (e, b) => run(p, p.library_image, b), { disabled: !tech, why: needRole("technician") }) : null) },
  ], items, { empty: empty("This program has no challenge parts defined.", "Engineering defines them in Program Studio at launch (control plan).") }));
}

function recordsCard(recs) {
  return card("Records", table([
    { label: "Time", cls: "nowrap", render: (r) => fmtTime(r.at) }, { label: "Part", render: (r) => el("strong", {}, r.part_id) },
    { label: "User", render: (r) => r.user }, { label: "Program", cls: "nowrap", render: (r) => "P" + r.program_number + " r" + r.program_revision + " " + (r.signature_hex || "") },
    { label: "Expected", render: (r) => r.expected }, { label: "Actual", render: (r) => r.actual },
    { label: "Result", render: (r) => badge(r.passed ? "CHALLENGE_PASS" : "CHALLENGE_FAIL") },
    { label: "Mismatches", cls: "wrap", render: (r) => (r.mismatches || []).map((m) => m.check + ": expected " + m.expected + ", got " + m.actual).join("; ") },
    { label: "Evidence", render: (r) => r.inspection_id ? el("a", { href: "/results/" + r.inspection_id }, "#" + r.inspection_id) : "" },
  ], recs, { empty: empty("No challenge runs recorded yet.") }));
}

async function load() {
  try {
    const d = await api("GET", "/api/challenge", undefined, { quiet: true });
    mount(root, el("div", { class: "stack" }, statusCard(d.status || {}, d.program), catalogueCard(d.catalogue || [], d.program), recordsCard(d.records || [])));
  } catch (err) { mount(root, errorBox(err, load)); }
}
let timer = null;
onLive("result", () => { clearTimeout(timer); timer = setTimeout(load, 300); });
load();
