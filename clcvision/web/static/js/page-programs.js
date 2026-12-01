// Programs: latest revision per number, revisions on demand, approve (quality) and activate (engineer).
// controller-style pass (lane SETUP, 2026-11-25): a controller-style program list - No.000 numbers, name, state chip (with the
// ACTIVE / TRIAL marker), revision, last change, checks, signature, one main action + More (night-2 behaviour kept).
import { el, api, fmtTime, fmtSig, progRev } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, table, button, act, helpTipRight, menuButton, confirmBox, dialog } from "/static/js/ui.js";

const root = document.getElementById("root");
let items = [];
let linkedRelease = new URLSearchParams(location.search).get("release");
const expanded = new Map();   // number -> revisions

// Night UI2: one row = one line. The main action is a button; everything else sits in a small "More" menu (keyboard:
// Tab to More, Enter opens, Tab through, Escape closes). Main = the life-cycle step this user can take now, else Studio.
// Actions this role may not take stay in the menu, locked: a tap says why and offers the sign-in.
function actionItems(p, withRevs) {
  const studio = { key: "studio", node: () => el("a", { class: "btn", href: "/programs/" + p.number + "/studio?rev=" + p.revision }, "Open in Studio") };
  const out = [studio];
  if (p.state !== "retired") {
    out.push({ key: "release", ready: p.state === "verified" && can("technician"),
      node: (main) => button("Release evidence", (e, b) => releaseReview(p, b),
        { kind: main ? "primary" : null, disabled: !can("technician"), why: needRole("technician") }) });
  }
  if (p.state === "approved") {
    out.push({ key: "activate", ready: can("engineer"), node: (main) => button("Activate", (e, b) => activate(p, b), { kind: main ? "primary" : null,
      disabled: !can("engineer"), why: needRole("engineer") }) });
  }
  if (p.state !== "active" && p.state !== "retired" && p.tools > 0) {
    out.push({ key: "trial", node: () => button("Trial on station", (e, b) => trial(p, b), { disabled: !can("engineer"),
      why: needRole("engineer"), title: "Run this revision on the real camera in Test mode (results are TEST)." }) });
  }
  if (withRevs) {
    out.push({ key: "revisions", node: () => button(expanded.has(p.number) ? "Hide revisions" : "Revisions", (e, b) => toggle(p.number, b)) });
  }
  // lane OPSFIX (QA4-B m4): copy to a new number (a draft, never with the approval) and retire / bring back
  if (p.state !== "retired") {
    out.push({ key: "copy", node: () => button("Copy to No.___", (e, b) => copyTo(p, b), { disabled: !can("engineer"), why: needRole("engineer"),
      title: "Make a new DRAFT rev 1 of this revision under a free number (the approval is not copied)." }) });
  }
  if (withRevs && p.state === "retired") {
    out.push({ key: "bringback", ready: can("engineer"), node: (main) => button("Bring back", (e, b) => bringBack(p, b), { kind: main ? "primary" : null,
      disabled: !can("engineer"), why: needRole("engineer"), title: "Use this program again (an active revision comes back as approved)." }) });
  } else if (withRevs && !p.trial && !p.active && (p.active_revision === null || p.active_revision === undefined)) {
    out.push({ key: "retire", node: () => button("Retire", (e, b) => retire(p, b), { disabled: !can("engineer"), why: needRole("engineer"),
      title: "Put the program away: hidden from the keypad, trial and activate lists, kept with its results." }) });
  }
  return out;
}

function usedNumbers() { return new Set(items.map((x) => x.number)); }
function freeNumber(from) {
  const used = usedNumbers();
  for (let n = Math.max(1, from); n <= 999; n++) if (!used.has(n)) return n;
  for (let n = 1; n < from; n++) if (!used.has(n)) return n;
  return null;
}

async function copyTo(p, b) {
  const start = freeNumber(p.number + 1);
  const num = el("input", { type: "number", min: "1", max: "999", value: start ? String(start) : "", id: "copy-to-number", "aria-label": "New program number", style: { width: "90px" } });
  const name = el("input", { type: "text", maxlength: "120", value: p.name + " (copy)", id: "copy-to-name", "aria-label": "Name of the copy", style: { width: "100%" } });
  const msg = el("div", { class: "small muted", id: "copy-to-msg" });
  const check = () => { const n = Number(num.value); msg.textContent = !Number.isInteger(n) || n < 1 || n > 999 ? "Pick a number from 1 to 999." : usedNumbers().has(n) ? progNo(n) + " is already used: pick a free number." : progNo(n) + " is free."; };
  num.addEventListener("input", check); check();
  const body = el("div", { class: "stack" },
    el("p", { class: "confirm-q" }, "Copy " + progRev(p.number, p.revision) + " (" + p.name + ") to a new number. The copy is a DRAFT rev 1 authored by you: it must be verified and approved again before production. Its notes say where it came from."),
    el("label", { class: "f" }, "New number No.", num), msg, el("label", { class: "f" }, "Name", name));
  if (!(await confirmBox("Copy program", body, "Copy"))) return;
  const r = await act(b, () => api("POST", "/api/programs/" + p.number + "/" + p.revision + "/copy", { to: Number(num.value), name: name.value.trim() }), (x) => x.message || "Copied");
  if (r) load();
}

async function retire(p, b) {
  if (!(await confirmBox("Retire program", "Retire " + progNo(p.number) + " (" + p.name + ")? It disappears from the program keypad, the Run screen's program list, Trial and Activate, and the PLC cannot load it. Every revision, result and picture stays on the station; Bring back uses it again.", "Retire"))) return;
  if (await act(b, () => api("POST", "/api/programs/" + p.number + "/retire", {}), progNo(p.number) + " retired")) load();
}

async function bringBack(p, b) {
  if (!(await confirmBox("Bring back program", "Bring back " + progNo(p.number) + " (" + p.name + ")? Each revision gets its state back; a revision that was active comes back as approved and must be activated again to run in production.", "Bring back"))) return;
  if (await act(b, () => api("POST", "/api/programs/" + p.number + "/bring-back", {}), progNo(p.number) + " is back")) load();
}

function actions(p, withRevs) {
  const items = actionItems(p, withRevs);
  const main = items.find((x) => x.ready) || items[0];
  const rest = items.filter((x) => x !== main);
  return el("div", { class: "row gap-s row-actions" }, main.node(true),
    rest.length ? menuButton("More", rest.map((x) => x.node(false)), { ariaLabel: "More actions for " + progRev(p.number, p.revision),
      title: "More actions for " + progRev(p.number, p.revision) }) : null);
}

async function trial(p, b) {
  // TIDYA (QA3-B #15): the app's own confirm box instead of the browser's
  if (!(await confirmBox("Trial program", "Trial program " + progRev(p.number, p.revision) + " (" + p.state + ") on this station? The station must be in Test mode. Results are flagged TEST and never release a part; production still needs the approved revision.", "Start trial"))) return;
  if (await act(b, () => api("POST", "/api/station/trial", { number: p.number, revision: p.revision }), "Trial started: " + progRev(p.number, p.revision) + " - see the Run page")) load();
}

function activeCell(p) {
  if (p.trial) return el("span", { class: "badge s-warn", title: "On trial on this station: Test mode, not approved" }, "TRIAL");
  if (p.active) return el("span", { class: "badge s-ok", title: "Approved and active" }, "ACTIVE");
  if (p.active_revision !== null && p.active_revision !== undefined) return el("span", { class: "badge s-info", title: "An older revision is running" }, "active r" + p.active_revision);
  return "";
}

// Program life cycle: draft -> verified -> approved -> active (-> retired). Colour only marks what can run.
const PSTATE = { active: "s-ok", approved: "s-ok", verified: "s-info", draft: "s-warn", retired: "s-idle" };
const stateBadge = (s) => el("span", { class: "badge " + (PSTATE[s] || "s-idle") }, String(s || "?").toUpperCase());

const progNo = (n) => "No." + String(n).padStart(3, "0");

// Last change: the approval when there is one, else the save time if the server sends it, else who drafted it.
function lastChange(p) {
  const when = p.saved_at || p.modified_at || null;
  if (p.approved_by) return el("span", { class: "prog-when" }, fmtTime(p.approved_at), el("div", { class: "small muted" }, "approved by " + p.approved_by));
  if (when) return el("span", { class: "prog-when" }, fmtTime(when), el("div", { class: "small muted" }, "by " + (p.author || "-")));
  return el("span", { class: "prog-when muted" }, p.state + " by " + (p.author || "-"));
}

const columns = (withRevs) => [
  { label: "No.", cls: "num", render: (p) => el("strong", { class: "prog-no mono", title: "Program number " + p.number }, progNo(p.number)) },
  { label: "Name", cls: "wrap", render: (p) => el("div", { class: "prog-name" }, el("a", { href: "/programs/" + p.number + "/studio" + (withRevs ? "" : "?rev=" + p.revision),
    title: "Open in Studio" }, p.name), (p.part_numbers || []).length ? el("div", { class: "small muted" }, p.part_numbers.join(", ")) : null,
    p.revision_note ? revNote(p.revision_note) : null) },
  { label: "State", render: (p) => el("div", { class: "prog-state" }, stateBadge(p.state), activeCell(p) || null) },
  { label: "Rev", cls: "num", render: (p) => el("span", { class: "mono" }, "r" + p.revision) },
  { label: "Last change", cls: "wrap", render: lastChange },
  { label: "Checks", cls: "num", render: (p) => p.tools },
  { label: "Signature", render: (p) => el("span", { class: "mono", title: "SHA-256 " + p.sha256 }, fmtSig(p.signature)) },
  { label: "", render: (p) => actions(p, withRevs) },
];

// Night UI2: a long revision note (the live station has 10-line ones) is clamped to two lines so the row stays short;
// a tap, click or Enter on it shows the whole note (touch screens cannot show the title tooltip).
function revNote(text) {
  const n = el("div", { class: "small muted rev-note", title: text }, text);
  if (text.length <= 90) return n;
  n.classList.add("clamp");
  n.tabIndex = 0;
  n.setAttribute("role", "button");
  n.setAttribute("aria-expanded", "false");
  const flip = () => { const open = n.classList.toggle("open"); n.setAttribute("aria-expanded", String(open)); };
  n.addEventListener("click", flip);
  n.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); flip(); } });
  return n;
}

async function toggle(number, b) {
  if (expanded.has(number)) { expanded.delete(number); render(); return; }
  const res = await act(b, () => api("GET", "/api/programs/" + number + "/revisions"));
  if (res) { expanded.set(number, res.items); render(); }
}

async function releaseReview(p, b) {
  const url = "/api/programs/" + p.number + "/" + p.revision;
  const review = await act(b, () => api("GET", url + "/release"));
  if (!review) return;
  const report = review.report;
  const gaps = [...new Set([...(review.blockers || []), ...(review.evidence_gaps || [])])];
  const proof = new Set(report?.isolated_rejects || []);
  const required = review.required_checks || [];
  const checks = required.length ? el("ul", {}, required.map((check) => el("li", {},
    check.name + " — " + (proof.has(check.id) ? "isolated reject replay passed" : "no isolated reject shown here"))))
    : el("p", {}, "No locked critical checks declared for this revision; review the tool list in Studio.");
  const samples = (report?.images || []).map((sample) => el("li", {}, [
    (sample.pass ? "Matched" : "Did not match") + " · " + sample.expected + " → " + sample.actual,
    sample.first_fail ? " · " + sample.first_fail : "",
    sample.message ? " — " + sample.message : "",
    ...(sample.evidence || []).map((item) => el("span", {}, " · ",
      el("a", {href: "/api/library/images/" + encodeURIComponent(item.id) + ".png", target: "_blank", rel: "noopener"},
        item.role + " frame"))),
  ]));
  const body = el("div", { class: "stack" },
    el("p", {}, p.name + " · r" + review.revision + " · " + fmtSig(review.signature) + " · " + review.state),
    el("h3", {}, gaps.length ? "Needs attention" : review.approval_ready ? "Ready for Quality review" : "Revision evidence"),
    gaps.length ? el("ul", {}, gaps.map((gap) => el("li", {}, gap))) : null,
    report ? el("p", {}, report.passed + "/" + (report.passed + report.failed) + " replay outcomes matched (" +
      report.ok_samples + " good / " + report.ng_samples + " reject). Verified by " + report.verified_by + " · " + fmtTime(report.ts)) : null,
    el("h3", {}, "Required checks"), checks,
    samples.length ? el("details", {}, el("summary", {}, "Per-sample evidence"), el("ul", {}, samples)) : null,
    (report?.warnings || []).length ? el("details", {}, el("summary", {}, "Warnings"),
      el("ul", {}, report.warnings.map((w) => el("li", {}, w)))) : null,
    el("p", { class: "small muted" }, "Replay is not physical qualification or full cycle timing. Approval does not activate this revision."),
    p.revision > 1 ? el("p", { class: "small muted" }, "Use Studio › Compare revisions to review changes before approval.") : null);
  const actions = [el("a", { class: "btn", href: "/programs/" + p.number + "/studio?rev=" + p.revision }, "Open Studio")];
  let dlg;
  if (review.can_approve) actions.push(button("Approve revision", async (e, control) => {
    if (!(await confirmBox("Approve exact revision", "Approve " + progRev(p.number, p.revision) + " at " + fmtSig(review.signature) + "? This does not activate it.", "Approve"))) return;
    if (await act(control, () => api("POST", url + "/approve", { expected_review: review.review_token }), "Approved " + progRev(p.number, p.revision))) {
      dlg.close(); load();
    }
  }, { kind: "primary" }));
  dlg = dialog("Release evidence", body, actions);
}

async function activate(p, b) {
  if (!(await confirmBox("Activate program", "Activate program " + progRev(p.number, p.revision) + " on this station? Production stops until the challenge parts pass (program change).", "Activate"))) return;
  if (await act(b, () => api("POST", "/api/programs/" + p.number + "/" + p.revision + "/activate"), "Activated " + progRev(p.number, p.revision))) load();
}

// The page actions sit in the page head (top right), so the program table starts right under the title.
function header() {
  const add = can("engineer") ? el("a", { class: "btn primary", href: "/setup" }, "Set up a new part")
    : button("Set up a new part", () => {}, { kind: "primary", disabled: true, why: needRole("engineer") });
  const empty = can("engineer") ? el("a", { class: "btn", href: "/programs/new/studio", title: "Start from an empty program in Program Studio" }, "Empty program") : null;
  mount("page-actions", helpTipRight("How a program reaches production",
    el("p", {}, "Draft > verified > approved by Quality > active in production."),
    el("p", {}, "In Test mode any draft or verified revision can be tried on the real camera: Trial on station here, or the Program list on the Run page.")),
    empty, can("engineer") ? el("a", { class: "btn", href: "/auto-program", title: "One overview picture of a good part: the station finds its drawing, plans and takes the close-ups, teaches the checks and builds a draft" }, "New program from a part") : null, add);
  return null;
}

function render() {
  if (!items.length) {
    mount(root, header(), empty("No programs yet", "Create the first one with New part program, or import one from the old system."));
    return;
  }
  const blocks = [card(null, el("div", { class: "prog-list" }, table(columns(true), items)))];
  for (const [number, revs] of expanded) {
    blocks.push(card(progNo(number) + " - all revisions", el("div", { class: "prog-list" }, table(columns(false), revs))));
  }
  const active = items.find((p) => p.active || p.active_revision !== null && p.active_revision !== undefined);
  mount(root, header(), active ? null : el("div", { class: "banner info compact" }, "No program is active for production yet. To try a draft on the real camera now, use Trial on station."),
    el("div", { class: "stack" }, blocks));
}

async function load() {
  try {
    items = (await api("GET", "/api/programs?include_retired=1", undefined, { quiet: true })).items;
    for (const n of expanded.keys()) expanded.set(n, (await api("GET", "/api/programs/" + n + "/revisions", undefined, { quiet: true })).items);
    render();
    if (linkedRelease && /^\d+\.\d+$/.test(linkedRelease) && can("technician")) {
      const [number, revision] = linkedRelease.split(".").map(Number);
      linkedRelease = null;
      history.replaceState(null, "", "/programs");
      let row = items.find((p) => p.number === number && p.revision === revision);
      if (!row) {
        const history = await api("GET", "/api/programs/" + number + "/revisions");
        row = history.items.find((p) => p.revision === revision);
      }
      if (row) await releaseReview(row, null);
    }
  } catch (err) { mount(root, errorBox(err, load)); }
}
load();
