// Programs: latest revision per number, revisions on demand, approve (quality) and activate (engineer).
import { el, api, fmtTime, fmtSig } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, table, button, act, helpTipRight } from "/static/js/ui.js";

const root = document.getElementById("root");
let items = [];
const expanded = new Map();   // number -> revisions

function actions(p) {
  const out = [el("a", { class: "btn", href: "/programs/" + p.number + "/studio" }, "Open in Studio")];
  if (p.state === "verified") {
    out.push(button("Approve", (e, b) => approve(p, b), { kind: "primary", disabled: !can("quality"),
      why: needRole("quality") + " The author of a revision cannot approve it." }));
  }
  if (p.state === "approved") {
    out.push(button("Activate", (e, b) => activate(p, b), { disabled: !can("engineer"), why: needRole("engineer") }));
  }
  if (p.state !== "active" && p.state !== "retired" && p.tools > 0) {
    out.push(button("Trial on station", (e, b) => trial(p, b), { disabled: !can("engineer"),
      why: needRole("engineer"), title: "Run this revision on the real camera in Test mode (results are TEST)." }));
  }
  return el("div", { class: "row wrap gap-s" }, out);
}

async function trial(p, b) {
  if (!confirm("Trial program " + p.number + " r" + p.revision + " (" + p.state + ") on this station?\nThe station must be in Test mode. Results are flagged TEST and never release a part; production still needs the approved revision.")) return;
  if (await act(b, () => api("POST", "/api/station/trial", { number: p.number, revision: p.revision }), "Trial started: P" + p.number + " r" + p.revision + " - see the Run page")) load();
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

const columns = (withRevs) => [
  { label: "Active", render: activeCell },
  { label: "No.", cls: "num", render: (p) => el("strong", {}, p.number) },
  { label: "Name", cls: "wrap", render: (p) => el("div", {}, p.name, p.revision_note ? el("div", { class: "small muted" }, p.revision_note) : null) },
  { label: "Rev", cls: "num", render: (p) => "r" + p.revision },
  { label: "State", render: (p) => stateBadge(p.state) },
  { label: "Signature", render: (p) => el("span", { class: "mono", title: "SHA-256 " + p.sha256 }, fmtSig(p.signature)) },
  { label: "Author", render: (p) => p.author || "-" },
  { label: "Approved by", cls: "wrap", render: (p) => p.approved_by ? el("span", {}, p.approved_by, el("div", { class: "small muted" }, fmtTime(p.approved_at))) : "-" },
  { label: "Checks", cls: "num", render: (p) => p.tools },
  { label: "", render: (p) => el("div", { class: "row wrap gap-s" }, actions(p),
      withRevs ? button(expanded.has(p.number) ? "Hide revisions" : "Revisions", (e, b) => toggle(p.number, b)) : null) },
];

async function toggle(number, b) {
  if (expanded.has(number)) { expanded.delete(number); render(); return; }
  const res = await act(b, () => api("GET", "/api/programs/" + number + "/revisions"));
  if (res) { expanded.set(number, res.items); render(); }
}

async function approve(p, b) {
  if (!confirm("Approve program " + p.number + " r" + p.revision + " (" + p.name + ")?\nSignature " + fmtSig(p.signature) + ". Your name is recorded as approver.")) return;
  if (await act(b, () => api("POST", "/api/programs/" + p.number + "/" + p.revision + "/approve"), "Approved P" + p.number + " r" + p.revision)) load();
}

async function activate(p, b) {
  if (!confirm("Activate program " + p.number + " r" + p.revision + " on this station?\nProduction stops until the challenge parts pass (program change).")) return;
  if (await act(b, () => api("POST", "/api/programs/" + p.number + "/" + p.revision + "/activate"), "Activated P" + p.number + " r" + p.revision)) load();
}

// The page actions sit in the page head (top right), so the program table starts right under the title.
function header() {
  const add = can("engineer") ? el("a", { class: "btn primary", href: "/setup" }, "Set up a new part")
    : button("Set up a new part", () => {}, { kind: "primary", disabled: true, why: needRole("engineer") });
  const empty = can("engineer") ? el("a", { class: "btn", href: "/programs/new/studio", title: "Start from an empty program in Program Studio" }, "Empty program") : null;
  mount("page-actions", helpTipRight("How a program reaches production",
    el("p", {}, "Draft > verified > approved by Quality > active in production."),
    el("p", {}, "In Test mode any draft or verified revision can be tried on the real camera: Trial on station here, or the Program list on the Run page.")),
    empty, add);
  return null;
}

function render() {
  if (!items.length) {
    mount(root, header(), empty("No programs yet", "Create the first one with New part program, or import one from the old system."));
    return;
  }
  const blocks = [card(null, table(columns(true), items))];
  for (const [number, revs] of expanded) {
    blocks.push(card("Program " + number + " - all revisions", table(columns(false), revs)));
  }
  const active = items.find((p) => p.active || p.active_revision !== null && p.active_revision !== undefined);
  mount(root, header(), active ? null : el("div", { class: "banner info compact" }, "No program is active for production yet. To try a draft on the real camera now, use Trial on station."),
    el("div", { class: "stack" }, blocks));
}

async function load() {
  try {
    items = (await api("GET", "/api/programs", undefined, { quiet: true })).items;
    for (const n of expanded.keys()) expanded.set(n, (await api("GET", "/api/programs/" + n + "/revisions", undefined, { quiet: true })).items);
    render();
  } catch (err) { mount(root, errorBox(err, load)); }
}
load();
