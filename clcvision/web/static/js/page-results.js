// Results: filter bar, paged table, CSV export of the same filter.
import { el, api, badge, fmtTime, fmtNum, fmtSig, TOTAL_STATUS } from "/static/js/common.js";
import { empty, errorBox, mount, card, table, loading } from "/static/js/ui.js";

const root = document.getElementById("root");
const PAGE = 50;
const params = new URLSearchParams(location.search);
let offset = Number(params.get("offset") || 0) || 0;

function field(label, input) { return el("label", { class: "f" }, label, input); }
function select(name, options, value) {
  return el("select", { name }, options.map(([v, t]) => el("option", { value: v, selected: v === value ? true : null }, t)));
}

const form = el("form", { class: "toolbar card", role: "search", "aria-label": "Filter results" },
  field("Judgement", select("total", [["", "All"]].concat(Object.values(TOTAL_STATUS).map((n) => [n, n.replaceAll("_", " ")])), params.get("total") || "")),
  field("Program", el("input", { name: "program", type: "number", min: "0", max: "999", value: params.get("program") || "", style: { width: "90px" } })),
  field("Kind", select("flag", [["", "All"], ["production", "Production"], ["test", "Test"], ["challenge", "Challenge"]], params.get("flag") || "")),
  field("Source", select("source", [["", "All"], ["trigger", "trigger"], ["plc", "plc"], ["software", "software"], ["replay", "replay"], ["challenge", "challenge"], ["manual", "manual"]], params.get("source") || "")),
  field("From", el("input", { name: "since", type: "datetime-local", value: params.get("since") || "" })),
  field("To", el("input", { name: "until", type: "datetime-local", value: params.get("until") || "" })),
  el("button", { class: "btn primary", type: "submit" }, "Apply"),
  el("button", { class: "btn", type: "button", onclick: () => { form.reset(); [...form.elements].forEach((x) => { if (x.name) x.value = ""; }); offset = 0; load(); } }, "Clear"));
// Export sits in the page head (top right): the filter bar stays one row at 1366 px (night pass).
mount("page-actions", el("a", { class: "btn", id: "csv", href: "/api/results.csv", download: "", title: "Download the rows matching the filter as CSV" }, "Export CSV"));

function query(withPage) {
  const q = new URLSearchParams();
  for (const x of form.elements) if (x.name && x.value) q.set(x.name, x.value);
  if (withPage) { q.set("limit", PAGE); q.set("offset", offset); }
  return q;
}

const columns = [
  { label: "#", cls: "num", render: (r) => el("a", { href: "/results/" + r.id }, r.id) },
  { label: "", cls: "nowrap", render: (r) => r.total_name && r.total_name !== "OK" ? el("a", { href: "/why/" + r.id, class: "small", title: "Why it failed", onclick: (e) => e.stopPropagation() }, "why?") : "" },
  { label: "Time", cls: "nowrap", render: (r) => fmtTime(r.started_at) },
  { label: "Program", cls: "nowrap", render: (r) => el("span", {}, "P" + r.program_number + " r" + r.program_revision, el("div", { class: "hash" }, fmtSig(r.program_signature))) },
  { label: "Part", cls: "num", render: (r) => r.part_seq },
  { label: "Judgement", render: (r) => badge(r.total_name) },
  { label: "First fail", render: (r) => r.first_fail ? el("span", {}, r.first_fail, r.reason_code !== null ? el("span", { class: "muted small" }, " (" + r.reason_code + ")") : null) : "" },
  { label: "Source", render: (r) => r.source },
  { label: "Flags", render: (r) => el("span", { class: "pill-row" }, r.is_test ? badge("TEST") : null, r.challenge_part ? el("span", { class: "badge s-info" }, r.challenge_part) : null) },
  { label: "Cycle", cls: "num", render: (r) => r.cycle_ms === null ? "-" : fmtNum(r.cycle_ms, 0) + " ms" },
];

async function load() {
  const q = query(true);
  history.replaceState(null, "", "/results?" + q.toString());
  document.getElementById("csv").href = "/api/results.csv?" + query(false).toString();
  mount("results-body", loading());
  try {
    const res = await api("GET", "/api/results?" + q.toString(), undefined, { quiet: true });
    const pager = el("div", { class: "pager" },
      el("span", { class: "muted small" }, res.items.length ? "Rows " + (offset + 1) + "-" + (offset + res.items.length) : ""),
      el("button", { class: "btn", type: "button", disabled: offset === 0 ? true : null, onclick: () => { offset = Math.max(0, offset - PAGE); load(); } }, "Previous"),
      el("button", { class: "btn", type: "button", disabled: res.has_more ? null : true, onclick: () => { offset += PAGE; load(); } }, "Next"));
    mount("results-body", table(columns, res.items, {
      onRow: (r) => { location.href = "/results/" + r.id; },
      empty: empty("No inspections match these filters.", "Clear the filters, or widen the time range.") }), pager);
  } catch (err) { mount("results-body", errorBox(err, load)); }
}

form.addEventListener("submit", (e) => { e.preventDefault(); offset = 0; load(); });
mount(root, form, card(null, el("div", { id: "results-body" })));
load();
