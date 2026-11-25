// Insights per program: OK vs NG distributions per check (min / median / p5 / p95 + histogram), current and
// suggested limits with margins, red flags, cycle-time phases, and the auto-select-program-on-trigger setting.
import { el, api, badge, fmtNum, toast, progNo, progRev } from "/static/js/common.js";
import { empty, errorBox, mount, card, cardHead, table, kv, button, helpTipRight } from "/static/js/ui.js";

const root = document.getElementById("root");
let program = root.dataset.program && !Number.isNaN(Number(root.dataset.program)) ? Number(root.dataset.program) : null;

function num(v, unit) { return v === null || v === undefined ? "-" : fmtNum(v) + (unit ? " " + unit : ""); }
function limits(c) {
  if (c.lo !== null && c.hi !== null) return num(c.lo) + " to " + num(c.hi, c.unit);
  if (c.lo !== null) return "at least " + num(c.lo, c.unit);
  if (c.hi !== null) return "at most " + num(c.hi, c.unit);
  return "no limit";
}
function dist(s, unit) {
  if (!s) return el("span", { class: "muted" }, "none");
  return el("span", { class: "small" }, s.count + " parts: " + num(s.min) + " / " + num(s.p05) + " / " + num(s.median) + " / " + num(s.p95) + " / " + num(s.max, unit));
}

const COLOURS = { ok: "var(--ok)", ng_failed: "var(--ng)", ng_other: "var(--faint)" };

function histogram(c) {
  const h = c.histogram;
  if (!h) return null;
  const W = 260, H = 60, n = h.edges.length - 1, bw = W / n;
  const lo = h.edges[0], hi = h.edges[n];
  const max = Math.max(1, ...Object.values(h.counts).flatMap((row) => row));
  const x = (v) => (v - lo) / (hi - lo) * W;
  const bars = [];
  ["ok", "ng_other", "ng_failed"].forEach((k, j) => (h.counts[k] || []).forEach((cnt, i) => {
    if (!cnt) return;
    const bh = cnt / max * (H - 4);
    bars.push(el("rect", { svg: true, x: i * bw + j * bw / 3, y: H - bh, width: bw / 3, height: bh, fill: COLOURS[k] }));
  }));
  [c.lo, c.hi].forEach((v) => { if (v !== null && v >= lo && v <= hi) bars.push(el("line", { svg: true, x1: x(v), x2: x(v), y1: 0, y2: H, stroke: "var(--warn)", "stroke-width": 2, "stroke-dasharray": "4 2" })); });
  return el("svg", { class: "ins-hist", viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img",
    "aria-label": "Histogram: green good parts, red rejects on this check, grey other rejects, dashed limits" }, ...bars);
}

function suggestion(c) {
  const parts = Object.values(c.suggestion || {}).map((s) => {
    const side = s.side === "lo" ? "Low" : "High";
    if (!s.available) return el("div", { class: "small muted" }, side + " limit: " + s.basis);
    if (s.suggested === null || s.suggested === undefined) return el("div", { class: "small" }, side + " limit: " + s.basis);
    return el("div", { class: "small" }, side + " limit " + num(s.current, c.unit) + " -> suggested " + num(s.suggested, c.unit)
      + " (margin to good parts " + num(s.margin_to_ok) + (s.margin_to_ng !== null && s.margin_to_ng !== undefined ? ", to rejects " + num(s.margin_to_ng) : "") + ")");
  });
  return parts.length ? el("div", {}, parts) : el("span", { class: "muted small" }, "-");
}

function flags(c) {
  if (!c.flags.length) return el("span", { class: "small ok-text" }, "no red flags");
  return el("div", { class: "stack" }, c.flags.map((f) => el("div", { class: "small" },
    el("span", { class: "badge " + ({ bad: "s-ng", warn: "s-warn", info: "s-info" }[f.severity] || "s-info") }, f.severity), " ", f.text,
    f.ids && f.ids.length ? el("span", {}, " ", f.ids.slice(0, 5).map((i) => el("a", { href: "/results/" + i, style: { marginRight: "4px" } }, "#" + i))) : null)));
}

function checksTable(b) {
  return table([
    { label: "Check", cls: "wrap", render: (c) => el("div", {}, el("strong", {}, c.tool_name), el("div", { class: "small muted" }, c.name + (c.gating ? "" : " (report only)") + " - limit " + limits(c))) },
    { label: "Good parts (min / p5 / median / p95 / max)", cls: "wrap", render: (c) => dist(c.ok, c.unit) },
    { label: "Rejects on this check", cls: "wrap", render: (c) => dist(c.ng_failed, c.unit) },
    { label: "Distribution", render: (c) => histogram(c) },
    { label: "Suggested limits", cls: "wrap", render: suggestion },
    { label: "Red flags", cls: "wrap", render: flags },
  ], b.checks, { empty: empty("This program has no checks with limits.") });
}

function phases(t) {
  return el("div", {}, table([
    { label: "Phase", render: (p) => p.label },
    { label: "Median ms", cls: "num", render: (p) => fmtNum(p.median_ms, 1) },
    { label: "p90 ms", cls: "num", render: (p) => fmtNum(p.p90_ms, 1) },
    { label: "Inspections", cls: "num", render: (p) => p.count },
  ], t.phases, { empty: empty("No cycle timings on record.", "Timings are recorded with every triggered inspection.") }),
  t.notes.map((n) => el("div", { class: "small muted", style: { marginTop: "6px" } }, n)));
}

function autoSelect(s) {
  if (!s.available) return card("Automatic program identification", empty("Not available on this station."));
  const enabled = el("input", { type: "checkbox", checked: s.enabled, id: "as-enabled" });
  const conf = el("input", { type: "number", min: "0.05", max: "1", step: "0.05", value: s.min_confidence, id: "as-conf", style: { width: "80px" } });
  const prod = el("input", { type: "checkbox", checked: s.allow_in_production, id: "as-prod" });
  const save = button("Save", async () => {
    try {
      await api("POST", "/api/identify/settings", { enabled: enabled.checked, min_confidence: Number(conf.value), allow_in_production: prod.checked });
      toast("Auto-select setting saved", "ok");
    } catch (err) { toast(err.message || "Not saved", "err", err.action || ""); }
    load();
  });
  return card(cardHead("Automatic program identification", helpTipRight("What does this do?",
      "On each trigger, run every active program's locator on the image and judge the part with the best match when it is confident. Off by default; refused in Production mode unless quality allows it. Every decision is recorded in the result.")),
    el("div", { class: "row wrap" },
      el("label", { for: "as-enabled" }, enabled, " Auto-select program on trigger"),
      el("label", { for: "as-conf" }, "Minimum confidence ", conf),
      el("label", { for: "as-prod" }, prod, " Allowed in Production (quality)"), save,
      el("span", { class: "small muted" }, "Station mode: " + (s.mode || "-"))));
}

async function picker() {
  const progs = await api("GET", "/api/programs", undefined, { quiet: true });
  // GET /api/programs answers {items: [...]}; reading only .programs left this page saying "No programs yet" (night pass fix).
  const list = Array.isArray(progs) ? progs : (progs.items || progs.programs || []);
  const act = window.clcvStatus && window.clcvStatus.active_program;
  if ((program === null || !list.some((p) => p.number === program)) && list.length) {
    program = act && list.some((p) => p.number === act.number) ? act.number : list[0].number;
  }
  const sel = el("select", { "aria-label": "Program", title: "Program to analyse", onchange: (e) => { program = Number(e.target.value); history.replaceState(null, "", "/insights?program=" + program); load(); } },
    list.map((p) => el("option", { value: p.number, selected: p.number === program }, progNo(p.number) + " " + (p.name || ""))));
  mount("page-actions", sel, el("a", { class: "btn", href: "/why" }, "Latest NG"));
  return list.length;
}

async function load() {
  try {
    const count = await picker();
    if (!count) { mount(root, empty("No programs yet.", "Create one on the New part page.")); return; }
    const [b, t, s, rep] = await Promise.all([
      api("GET", "/api/insights/baselines?program=" + program, undefined, { quiet: true }),
      api("GET", "/api/insights/cycle-times?program=" + program, undefined, { quiet: true }),
      api("GET", "/api/identify/settings", undefined, { quiet: true }),
      api("GET", "/api/ai/program-report?number=" + program, undefined, { quiet: true })]);
    const c = b.counts;
    mount(root, el("div", { class: "stack" },
      card(cardHead(progRev(b.program.number, b.program.revision) + " " + (b.program.name || ""), badge(b.program.state.toUpperCase())),
        kv([["Results considered", c.results], ["OK", c.ok], ["NG", c.ng], ["Other (not judged)", c.other], ["Revisions in the record", c.revisions.join(", ")],
          ["Identification", rep.identification.text]])),
      card("Checks", checksTable(b)),
      rep.suggested_changes.length ? card("Suggested changes", el("ul", {}, rep.suggested_changes.map((x) => el("li", { class: "small" }, x.text))),
        el("div", { class: "small muted" }, rep.how_to_apply)) : null,
      card("Cycle time", phases(t)),
      autoSelect(s)));
  } catch (err) { mount(root, errorBox(err, load)); }
}
load();
