// Reports page (lane REPORTS, 2026-11-25; Casey's item 8): period + filters, KPI tiles, NG causes (Pareto), Cp / Cpk
// per measured value (click: histogram with limits + trend), parts per hour, worst NG pictures, CSV / PDF export and
// the automatic shift reports. Technician and above; shift settings engineer and above (the server enforces both).
import { el, api, toast, fmtNum, empty, errorBox, mount, table, button, dialog, can, lockButton, helpTip, kv } from "/static/js/ui.js";
import { svgEl, progNo, progRev } from "/static/js/common.js";

const root = document.getElementById("root");
const actions = document.getElementById("page-actions");
const qs = new URLSearchParams(location.search);
const state = {
  q: { period: qs.get("period") || "this_shift", since: qs.get("since") || "", until: qs.get("until") || "",
       program: qs.get("program") || "", revision: qs.get("revision") || "", flag: qs.get("flag") || "production",
       camera: qs.get("camera") || "" },
  cfg: null, rep: null, saved: null, allValues: false, seq: 0,
};
const FLAG_LABELS = { production: "Production", test: "Test", challenge: "Challenge parts", all: "All results" };
const TOTAL_WORDS = { NG: "NG", NOT_EVALUATED: "not judged", TIMEOUT: "timeout", ABORTED: "aborted", NONE: "no checks", TEST: "test", CHALLENGE_FAIL: "challenge failed" };


// QA3: "2026-11-25 14:00 to 22:00" (the ISO offset "-05:00" read like a time range: "14:00-05:00")
export function localSpan(a, b) {
  const clean = (s) => String(s || "").replace("T", " ").replace(/(:\d\d)(\.\d+)?([+-]\d\d:\d\d|Z)$/, "$1").replace(/^(\d{4}-\d\d-\d\d \d\d:\d\d):00$/, "$1");
  const x = clean(a), y = clean(b);
  return x.slice(0, 10) === y.slice(0, 10) && x.length > 10 ? x + " to " + y.slice(11) : x + " to " + y;
}

// FIX2: the camera filter showed the serial only ("UVC-c21475e86b (label, main, sticker)"): name first, then the serial
export function cameraLabel(c) {
  const roles = (c.roles || []).length ? " (" + c.roles.join(", ") + ")" : "";
  return (c.name && c.name !== c.serial ? c.name + " - " + c.serial : c.serial) + roles;
}

// FIX2: a wrong custom range offered "Retry" and kept the old subtitle: say what is wrong before asking the station
export function rangeProblem(since, until) {
  if (!since && !until) return "Pick a From and a To time.";
  if (!since) return "Pick a From time.";
  if (!until) return "Pick a To time.";
  const a = new Date(since), b = new Date(until);
  if (isNaN(a) || isNaN(b)) return "From or To is not a date and time.";
  if (b <= a) return "To (" + String(until).replace("T", " ") + ") is not after From (" + String(since).replace("T", " ") + "): pick a To time after the From time.";
  if (b - a > 400 * 86400000) return "The range is longer than 400 days: pick a shorter range.";
  return "";
}

function setSub(text, bad) {
  const sub = document.getElementById("rp-sub");
  if (!sub) return;
  sub.textContent = text;
  sub.classList.toggle("rp-sub-bad", !!bad);
}

function query(extra) {
  const p = new URLSearchParams();
  const q = state.q;
  p.set("period", q.period);
  if (q.period === "custom") { if (q.since) p.set("since", q.since); if (q.until) p.set("until", q.until); }
  if (q.program !== "") p.set("program", q.program);
  if (q.revision !== "") p.set("revision", q.revision);
  p.set("flag", q.flag);
  if (q.camera) p.set("camera", q.camera);
  for (const [k, v] of Object.entries(extra || {})) p.set(k, v);
  return p.toString();
}

const pct = (v, d) => (v === null || v === undefined ? "-" : fmtNum(v, d === undefined ? 1 : d) + " %");
const ms = (v) => (v === null || v === undefined ? "-" : Math.round(v) + " ms");
const localTime = (iso) => { const d = new Date(iso); return isNaN(d) ? iso : d.toLocaleString(undefined, { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }); };
const limits = (v) => {
  const u = v.unit ? " " + v.unit : "";
  if (v.lo !== null && v.lo !== undefined && v.hi !== null && v.hi !== undefined) return fmtNum(v.lo, 3) + " .. " + fmtNum(v.hi, 3) + u;
  if (v.lo !== null && v.lo !== undefined) return ">= " + fmtNum(v.lo, 3) + u;
  if (v.hi !== null && v.hi !== undefined) return "<= " + fmtNum(v.hi, 3) + u;
  return "no limits";
};
const bandChip = (value, band, note, sided) => {
  if (value === null || value === undefined) return el("span", { class: "rp-chip rp-band-" + (band || "none"), title: note || "" }, note || "-");
  return el("span", { class: "rp-chip rp-band-" + band, title: (sided === "lower" || sided === "upper") ? "one-sided (only a " + sided + " limit)" : "" },
    fmtNum(value, 2) + ((sided === "lower" || sided === "upper") ? " *" : ""));
};

// ------------------------------------------------------------------------------------------------ page actions
function renderActions() {
  const bShifts = button("Shifts and automatic reports", () => shiftDialog());
  if (!can("engineer")) lockButton(bShifts, "engineer", "Requires engineer or above to change the shifts (switch user, top right).");
  actions.replaceChildren(
    helpTip("About these numbers",
      el("p", {}, "NG counts every judgement that is not OK (NG, not judged, timeout, aborted). Yield = OK / parts."),
      el("p", {}, "Cp = (upper - lower limit) / 6 sigma. Cpk = distance of the mean to the nearer limit / 3 sigma; with one limit only that side (marked *). Sample sigma (n - 1). Below 25 values: not enough data."),
      el("p", {}, "Colours: Cpk below 1.00 red, 1.00 to 1.33 yellow, 1.33 and above green.")),
    bShifts, button("Refresh", () => load()));
}

// ------------------------------------------------------------------------------------------------ filter bar
function filterBar(opts) {
  const q = state.q;
  const sel = (label, value, items, onchange, aria) => {
    const s = el("select", { "aria-label": aria || label }, items.map(([v, t]) => { const o = el("option", { value: v }, t); if (String(v) === String(value)) o.selected = true; return o; }));
    s.addEventListener("change", () => onchange(s.value));
    return el("label", { class: "f" }, label, s);
  };
  const periods = (state.cfg ? state.cfg.periods : []).map((p) => [p.key, p.label]);
  const progs = [["", "All programs"]].concat((opts.programs || []).map((p) => [p.program + ":" + p.revision, progRev(p.program, p.revision) + "  (" + p.count + ")"]));
  const progVal = q.program === "" ? "" : q.program + ":" + q.revision;
  if (progVal && !progs.some((p) => p[0] === progVal)) progs.push([progVal, progRev(q.program, q.revision === "" ? null : q.revision) + "  (0)"]);
  const cams = [["", "All cameras"]].concat((opts.cameras || []).map((c) => [c.serial, cameraLabel(c)]));
  if (q.camera && !cams.some((c) => c[0] === q.camera)) cams.push([q.camera, q.camera]);
  const since = el("input", { type: "datetime-local", value: q.since, "aria-label": "From" });
  const until = el("input", { type: "datetime-local", value: q.until, "aria-label": "To" });
  const rangeMsg = el("div", { class: "rp-range-err", role: "alert", hidden: true });
  const custom = el("div", { class: "rp-custom", hidden: q.period !== "custom" },
    el("label", { class: "f" }, "From", since), el("label", { class: "f" }, "To", until),
    button("Show", () => {
      const bad = rangeProblem(since.value, until.value);
      rangeMsg.textContent = bad; rangeMsg.hidden = !bad;
      [since, until].forEach((x) => x.setAttribute("aria-invalid", bad ? "true" : "false"));
      if (bad) { setSub("Custom range not valid: " + bad, true); return; }
      q.since = since.value; q.until = until.value; load();
    }, { kind: "primary" }), rangeMsg);
  const exp = el("div", { class: "rp-exports" },
    el("a", { class: "btn", href: "/api/reports/results.csv?" + query(), download: "", title: "One row per result with every measured value" }, "Results CSV"),
    el("a", { class: "btn", href: "/api/reports/summary.csv?" + query(), download: "", title: "KPI, NG causes, Cp / Cpk table and hours" }, "Summary CSV"),
    el("a", { class: "btn", href: "/api/reports/report.html?" + query({ print: 1 }), target: "_blank", rel: "noopener", title: "Printable report; use Print -> Save as PDF" }, "Print"),
    button("PDF", (e, b) => downloadPdf(b), { title: state.cfg && state.cfg.pdf_available ? "PDF made on the station" : "No PDF printer on the station: opens the printable report" }));
  return el("div", { class: "rp-bar", role: "group", "aria-label": "Report period and filters" },
    sel("Period", q.period, periods, (v) => { q.period = v; if (v === "custom") { custom.hidden = false; if (!q.since) { since.focus(); return; } } load(); }),
    custom,
    sel("Program", progVal, progs, (v) => { const [p, r] = v ? v.split(":") : ["", ""]; q.program = p; q.revision = r; load(); }),
    sel("Results", q.flag, Object.entries(FLAG_LABELS), (v) => { q.flag = v; load(); }),
    sel("Camera", q.camera, cams, (v) => { q.camera = v; load(); }),
    exp);
}

async function downloadPdf(b) {
  b.disabled = true;
  const old = b.textContent;
  b.textContent = "Making the PDF (up to 20 s)...";   // QA4 (QA4-B p1): a week of results takes a while; say so
  try {
    const res = await fetch("/api/reports/report.pdf?" + query());
    if (!res.ok) {
      let msg = "PDF printing is not available.";
      try { const j = await res.json(); msg = j.message || msg; } catch (err) { /* not JSON */ }
      toast(msg + " Opening the printable report: use Print -> Save as PDF.", "warn");
      window.open("/api/reports/report.html?" + query({ print: 1 }), "_blank", "noopener");
      return;
    }
    const blob = await res.blob();
    const cd = res.headers.get("Content-Disposition") || "";
    const name = cd.includes('filename="') ? cd.split('filename="')[1].split('"')[0] : "report.pdf";
    const a = el("a", { href: URL.createObjectURL(blob), download: name || "report.pdf" });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  } catch (err) {
    toast("PDF download failed: " + err.message, "error");
  } finally { b.disabled = false; b.textContent = old; }
}

// ------------------------------------------------------------------------------------------------ KPI
function kpis(r) {
  const k = r.kpi, c = r.cycle;
  const split = Object.entries(k.ng_split || {}).map(([n, v]) => v + " " + (TOTAL_WORDS[n] || n.toLowerCase())).join(", ");
  const tile = (label, value, cls, sub) => el("div", { class: "rp-kpi" + (cls ? " " + cls : "") }, el("small", {}, label), el("b", {}, value), sub ? el("div", { class: "rp-sub", title: sub }, sub) : null);
  return el("section", { class: "rp-kpis", "aria-label": "Key figures" },
    tile("Parts", String(k.parts), "", r.programs.length > 1 ? r.programs.length + " programs" : (r.programs[0] ? progRev(r.programs[0].program, r.programs[0].revision) : "no parts")),
    tile("OK", String(k.ok), "ok", ""),
    tile("NG", String(k.ng), k.ng ? "ng" : "", split),
    tile("Yield", pct(k.yield_pct, 2), "", ""),
    tile("NG rate", pct(k.ng_rate_pct, 2), "", ""),
    tile("Cycle time (mean)", ms(c.mean), "", c.mean === null ? "" : "p95 " + ms(c.p95) + ", max " + ms(c.max)));
}

// ------------------------------------------------------------------------------------------------ charts
function paretoChart(causes) {
  const items = causes.slice(0, 10);
  if (!items.length) return el("div", { class: "rp-none" }, "No NG in this period.");
  const W = 560, H = 220, L = 36, R = 40, T = 12, B = 60, pw = W - L - R, ph = H - T - B;
  const mx = Math.max(...items.map((g) => g.count));
  const bw = pw / items.length;
  const svg = svgEl("svg", { class: "rp-chart", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "NG causes, largest first, with the cumulative share" });
  for (let i = 0; i <= 4; i++) {
    const y = T + ph * i / 4;
    svg.append(svgEl("line", { class: "rp-grid", x1: L, x2: L + pw, y1: y, y2: y }),
      svgEl("text", { class: "rp-axis", x: L - 4, y: y + 4, "text-anchor": "end" }, String(Math.round(mx * (4 - i) / 4))),
      svgEl("text", { class: "rp-axis", x: L + pw + 4, y: y + 4 }, (100 - 25 * i) + "%"));
  }
  const pts = [];
  items.forEach((g, i) => {
    const h = ph * g.count / mx, x = L + i * bw;
    svg.append(svgEl("rect", { class: "rp-bar-ng", x: x + bw * 0.15, y: T + ph - h, width: bw * 0.7, height: h }, svgEl("title", {}, g.cause + ": " + g.count)),
      svgEl("text", { class: "rp-val", x: x + bw / 2, y: T + ph - h - 3, "text-anchor": "middle" }, String(g.count)),
      svgEl("text", { class: "rp-axis", transform: "translate(" + (x + bw / 2) + "," + (T + ph + 10) + ") rotate(30)" }, (g.tool_no || g.label).slice(0, 14)));
    pts.push((x + bw / 2).toFixed(1) + "," + (T + ph * (1 - g.cum_pct / 100)).toFixed(1));
  });
  svg.append(svgEl("polyline", { class: "rp-cum", points: pts.join(" ") }));
  return svg;
}

function hourlyChart(hours) {
  if (!hours.length || !hours.some((h) => h.parts)) return el("div", { class: "rp-none" }, "No parts in this period.");
  const W = 560, H = 220, L = 40, R = 40, T = 12, B = 30, pw = W - L - R, ph = H - T - B;
  const mx = Math.max(1, ...hours.map((h) => h.parts));
  const rmax = Math.max(5, ...hours.map((h) => h.ng_rate_pct || 0));
  const bw = pw / hours.length;
  const svg = svgEl("svg", { class: "rp-chart", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Parts per hour: OK and NG bars, NG rate line" });
  for (let i = 0; i <= 4; i++) {
    const y = T + ph * i / 4;
    svg.append(svgEl("line", { class: "rp-grid", x1: L, x2: L + pw, y1: y, y2: y }),
      svgEl("text", { class: "rp-axis", x: L - 4, y: y + 4, "text-anchor": "end" }, String(Math.round(mx * (4 - i) / 4))));
  }
  svg.append(svgEl("text", { class: "rp-axis", x: L + pw + 4, y: T + 4 }, Math.round(rmax) + "%"));
  const step = Math.max(1, Math.ceil(hours.length / 12));
  const pts = [];
  hours.forEach((h, i) => {
    const x = L + i * bw, hok = ph * h.ok / mx, hng = ph * h.ng / mx;
    const tip = h.day + " " + h.label + ": " + h.parts + " parts, " + h.ng + " NG" + (h.ng_rate_pct === null ? "" : " (" + fmtNum(h.ng_rate_pct, 1) + " %)");
    svg.append(svgEl("rect", { class: "rp-bar-ok", x: x + bw * 0.12, y: T + ph - hok, width: bw * 0.76, height: hok }, svgEl("title", {}, tip)));
    if (hng) svg.append(svgEl("rect", { class: "rp-bar-ng", x: x + bw * 0.12, y: T + ph - hok - hng, width: bw * 0.76, height: hng }, svgEl("title", {}, tip)));
    if (h.ng_rate_pct !== null) pts.push((x + bw / 2).toFixed(1) + "," + (T + ph * (1 - h.ng_rate_pct / rmax)).toFixed(1));
    if (i % step === 0) svg.append(svgEl("text", { class: "rp-axis", x: x + bw / 2, y: T + ph + 14, "text-anchor": "middle" }, h.label));
  });
  if (pts.length > 1) svg.append(svgEl("polyline", { class: "rp-rate", points: pts.join(" ") }));
  return svg;
}

function paretoBlock(r) {
  const list = r.pareto.slice(0, 8);
  return el("section", { class: "rp-block" }, el("h2", {}, "NG causes", el("span", { class: "rp-hint" }, r.pareto.length ? r.kpi.ng + " NG, " + r.pareto.length + (r.pareto.length === 1 ? " cause" : " causes") : "")),
    paretoChart(r.pareto),
    list.length ? el("div", { class: "rp-pareto-list rp-scroll" }, table([
      { label: "#", cls: "num", render: (g) => String(r.pareto.indexOf(g) + 1) },
      { label: "Cause", cls: "wrap", render: (g) => g.cause },
      { label: "Count", cls: "num", render: (g) => String(g.count) },
      { label: "%", cls: "num", render: (g) => fmtNum(g.pct, 1) },
      { label: "Last", render: (g) => el("a", { href: "/results/" + g.example_id, title: "Newest result with this cause" }, "#" + g.example_id) },
    ], list)) : null);
}

function hourlyBlock(r) {
  return el("section", { class: "rp-block" }, el("h2", {}, "Parts per hour", el("span", { class: "rp-legend rp-hint" }, "green OK, red NG, dashed NG rate")), hourlyChart(r.hourly));
}

// ------------------------------------------------------------------------------------------------ Cp / Cpk
function valuesBlock(r) {
  const multi = new Set(r.values.map((v) => v.program + ":" + v.revision)).size > 1;
  const rows = r.values.filter((v) => state.allValues || v.limited);
  const hidden = r.values.length - r.values.filter((v) => v.limited).length;
  const toggle = hidden ? button(state.allValues ? "Only values with limits" : "Also values without limits (" + hidden + ")", () => { state.allValues = !state.allValues; render(); }) : null;
  const cols = [];
  if (multi) cols.push({ label: "Program", render: (v) => progRev(v.program, v.revision) });
  cols.push({ label: "Tool", render: (v) => (v.tool_no ? v.tool_no + " " : "") + v.tool_name },
    { label: "Value", render: (v) => v.key + (v.judged ? "" : "") },
    { label: "Limits", cls: "num", render: (v) => limits(v) },
    { label: "n", cls: "num", render: (v) => String(v.n) },
    { label: "Mean", cls: "num", render: (v) => fmtNum(v.mean, 4) },
    { label: "Sigma", cls: "num", render: (v) => fmtNum(v.sigma, 4) },
    { label: "Min", cls: "num", render: (v) => fmtNum(v.min, 4) },
    { label: "Max", cls: "num", render: (v) => fmtNum(v.max, 4) },
    { label: "Cp", cls: "num", render: (v) => v.cp === null ? (v.limited && v.sided !== "two" && v.band !== "grey" ? "one-sided" : "-") : fmtNum(v.cp, 2) },
    { label: "Cpk", cls: "num", render: (v) => v.limited ? bandChip(v.cpk, v.band, v.note, v.sided) : el("span", { class: "muted" }, "no limits") },
    { label: "NG", cls: "num", render: (v) => v.ng ? el("span", { class: "ng-text" }, String(v.ng)) : "0" });
  return el("section", { class: "rp-block" },
    el("h2", {}, "Measured values: Cp / Cpk",
      el("span", { class: "rp-legend rp-hint" }, el("span", { class: "rp-chip rp-band-red" }, "< 1.00"), el("span", { class: "rp-chip rp-band-yellow" }, "1.00 - 1.33"),
        el("span", { class: "rp-chip rp-band-green" }, ">= 1.33"), el("span", { class: "rp-chip rp-band-grey" }, "n < " + r.min_n), "* one-sided. Click a row for its histogram and trend.")),
    rows.length ? el("div", { class: "rp-scroll" }, table(cols, rows, { onRow: (v) => valueDialog(v) })) : el("div", { class: "rp-none" }, r.values.length ? "No values with limits in this period." : "No measured values in this period."),
    toggle ? el("div", { style: { marginTop: "6px" } }, toggle) : null);
}

function histogramChart(d) {
  const hg = d.histogram;
  if (!hg.counts.length) return el("div", { class: "rp-none" }, "No values.");
  const W = 520, H = 230, L = 36, R = 12, T = 14, B = 34, pw = W - L - R, ph = H - T - B;
  const a = hg.edges[0], b = hg.edges[hg.edges.length - 1];
  const X = (v) => L + pw * (v - a) / (b - a || 1);
  const mx = Math.max(...hg.counts, 1);
  const svg = svgEl("svg", { class: "rp-chart", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Histogram of " + d.key + " with its limits" });
  if (d.lo !== null && d.hi !== null) svg.append(svgEl("rect", { class: "rp-band-area", x: X(d.lo), y: T, width: Math.max(0, X(d.hi) - X(d.lo)), height: ph }));
  for (let i = 0; i <= 4; i++) { const y = T + ph * i / 4; svg.append(svgEl("line", { class: "rp-grid", x1: L, x2: L + pw, y1: y, y2: y }), svgEl("text", { class: "rp-axis", x: L - 4, y: y + 4, "text-anchor": "end" }, String(Math.round(mx * (4 - i) / 4)))); }
  hg.counts.forEach((c, i) => {
    const x0 = X(hg.edges[i]), x1 = X(hg.edges[i + 1]), h = ph * c / mx;
    const outside = (d.lo !== null && hg.edges[i + 1] <= d.lo) || (d.hi !== null && hg.edges[i] >= d.hi);
    svg.append(svgEl("rect", { class: outside ? "rp-bar-ng" : "rp-bar-h", x: x0 + 0.5, y: T + ph - h, width: Math.max(0.5, x1 - x0 - 1), height: h }, svgEl("title", {}, fmtNum(hg.edges[i], 4) + " .. " + fmtNum(hg.edges[i + 1], 4) + ": " + c)));
  });
  const vline = (v, cls, label) => { if (v === null || v === undefined) return; svg.append(svgEl("line", { class: cls, x1: X(v), x2: X(v), y1: T - 4, y2: T + ph }), svgEl("text", { class: "rp-axis", x: X(v), y: T + ph + 26, "text-anchor": "middle" }, label + " " + fmtNum(v, 3))); };
  vline(d.lo, "rp-lim", "LSL"); vline(d.hi, "rp-lim", "USL");
  if (d.mean !== null && d.mean !== undefined) svg.append(svgEl("line", { class: "rp-mean", x1: X(d.mean), x2: X(d.mean), y1: T, y2: T + ph }), svgEl("text", { class: "rp-axis", x: X(d.mean) + 3, y: T + 8 }, "mean " + fmtNum(d.mean, 3)));
  [a, b].forEach((v, i) => svg.append(svgEl("text", { class: "rp-axis", x: i ? L + pw : L, y: T + ph + 12, "text-anchor": i ? "end" : "start" }, fmtNum(v, 3))));
  return svg;
}

function trendChart(d) {
  const pts = d.trend;
  if (!pts.length) return el("div", { class: "rp-none" }, "No values.");
  const W = 520, H = 230, L = 50, R = 12, T = 14, B = 30, pw = W - L - R, ph = H - T - B;
  const ys = pts.flatMap((p) => [p[3], p[4]]).concat([d.lo, d.hi].filter((v) => v !== null && v !== undefined));
  let lo = Math.min(...ys), hi = Math.max(...ys);
  const pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.01 || 1;
  lo -= pad; hi += pad;
  const X = (i) => L + (pts.length === 1 ? pw / 2 : pw * i / (pts.length - 1));
  const Y = (v) => T + ph * (1 - (v - lo) / (hi - lo || 1));
  const svg = svgEl("svg", { class: "rp-chart", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Trend of " + d.key + " in time order" });
  for (let i = 0; i <= 4; i++) { const v = hi - (hi - lo) * i / 4, y = Y(v); svg.append(svgEl("line", { class: "rp-grid", x1: L, x2: L + pw, y1: y, y2: y }), svgEl("text", { class: "rp-axis", x: L - 4, y: y + 4, "text-anchor": "end" }, fmtNum(v, 3))); }
  if (d.trend_grouped) {
    const top = pts.map((p, i) => X(i).toFixed(1) + "," + Y(p[4]).toFixed(1));
    const bot = pts.map((p, i) => X(i).toFixed(1) + "," + Y(p[3]).toFixed(1)).reverse();
    svg.append(svgEl("polygon", { class: "rp-range", points: top.concat(bot).join(" ") }));
    svg.append(svgEl("polyline", { class: "rp-line", points: pts.map((p, i) => X(i).toFixed(1) + "," + Y(p[2]).toFixed(1)).join(" ") }));
  } else {
    svg.append(svgEl("polyline", { class: "rp-line", points: pts.map((p, i) => X(i).toFixed(1) + "," + Y(p[2]).toFixed(1)).join(" ") }));
    pts.forEach((p, i) => svg.append(svgEl("circle", { class: "rp-pt" + (p[6] ? " ng" : ""), cx: X(i), cy: Y(p[2]), r: 2.5 }, svgEl("title", {}, "#" + p[0] + " " + localTime(p[1]) + ": " + fmtNum(p[2], 4)))));
  }
  [[d.lo, "LSL"], [d.hi, "USL"]].forEach(([v, n]) => { if (v !== null && v !== undefined) svg.append(svgEl("line", { class: "rp-lim", x1: L, x2: L + pw, y1: Y(v), y2: Y(v) }), svgEl("text", { class: "rp-axis", x: L + pw - 2, y: Y(v) - 3, "text-anchor": "end" }, n)); });
  if (d.mean !== null) svg.append(svgEl("line", { class: "rp-mean", x1: L, x2: L + pw, y1: Y(d.mean), y2: Y(d.mean) }));
  svg.append(svgEl("text", { class: "rp-axis", x: L, y: T + ph + 16 }, localTime(pts[0][1])), svgEl("text", { class: "rp-axis", x: L + pw, y: T + ph + 16, "text-anchor": "end" }, localTime(pts[pts.length - 1][1])));
  return svg;
}

async function valueDialog(v) {
  const body = el("div", { class: "rp-detail" }, el("div", { class: "loading" }, el("span", { class: "spinner" }), "Loading..."));
  const dlg = dialog((v.tool_no ? v.tool_no + " " : "") + v.tool_name + ": " + v.key + (v.unit ? " [" + v.unit + "]" : ""), body, []);
  dlg.style.maxWidth = "1140px"; dlg.style.width = "96vw";
  try {
    const d = await api("GET", "/api/reports/value?" + query({ vprogram: v.program, vrevision: v.revision, tool: v.tool_id, key: v.key }), undefined, { quiet: true });
    mount(body,
      el("div", { class: "rp-stats" }, kv([
        ["Program", progRev(d.program, d.revision)], ["Limits", limits(d)], ["n", String(d.n)], ["Mean", fmtNum(d.mean, 4)],
        ["Sigma", fmtNum(d.sigma, 4)], ["Min / max", fmtNum(d.min, 4) + " / " + fmtNum(d.max, 4)],
        ["Cp", d.cp === null ? "-" : fmtNum(d.cp, 2)], ["Cpk", bandChip(d.cpk, d.band, d.note, d.sided)],
        ["Outside limits", d.histogram.below + " below, " + d.histogram.above + " above"]])),
      el("div", { class: "rp-block" }, el("h2", {}, "Histogram"), histogramChart(d)),
      el("div", { class: "rp-block" }, el("h2", {}, "Trend", el("span", { class: "rp-hint" }, d.trend_grouped ? "groups of results: line = mean, band = min .. max" : "every result, red = NG")), trendChart(d)));
  } catch (err) { mount(body, errorBox(err, () => { dlg.close(); valueDialog(v); })); }
}

// ------------------------------------------------------------------------------------------------ worst NG pictures
function worstBlock(r) {
  if (!r.worst.length) return null;
  return el("section", { class: "rp-block" }, el("h2", {}, "Worst NG pictures", el("span", { class: "rp-hint" }, "furthest outside the limits first; click to open")),
    el("div", { class: "rp-pics" }, r.worst.map((w) => el("figure", { class: "rp-pic" },
      el("a", { href: "/results/" + w.id, "aria-label": "Inspection " + w.id },
        w.role ? el("img", { src: "/api/results/" + w.id + "/thumb/" + encodeURIComponent(w.role) + ".jpg?w=360", loading: "lazy", decoding: "async", alt: "Inspection " + w.id,
          onerror: (e) => e.target.replaceWith(el("div", { class: "rp-noimg" }, "picture not kept")) }) : el("div", { class: "rp-noimg" }, "no picture")),
      el("figcaption", {}, el("b", {}, "#" + w.id), " " + localTime(w.ts), el("br"), w.cause, w.detail ? el("div", { class: "muted" }, w.detail) : null)))));
}

// ------------------------------------------------------------------------------------------------ saved shift reports
function savedBlock() {
  const s = state.saved;
  if (!s) return null;
  const w = s.writer || {};
  const status = !w.enabled ? "The automatic writer runs on the station only (not in this demo)." :
    !s.auto ? "Automatic shift reports are switched off." :
      "Written at the end of each shift" + (w.last_written ? "; last: " + w.last_written.day + " " + w.last_written.shift : "") + ".";
  const write = button("Save last shift now", async (e, b) => {
    b.disabled = true;
    try { const out = await api("POST", "/api/reports/saved/write", { period: "last_shift" }); toast("Saved " + out.day + " " + out.shift + (out.pdf && out.pdf.ok ? " with PDF" : " (no PDF: " + ((out.pdf && out.pdf.error) || "") + ")"), "ok"); await loadSaved(); render(); }
    catch (err) { /* toasted */ } finally { b.disabled = false; }
  });
  if (!can("engineer")) lockButton(write, "engineer", "Requires engineer or above to write a shift report by hand (switch user, top right).");
  const fileLink = (it, n) => el("a", { class: "btn", href: "/api/reports/saved/" + it.day + "/" + n, target: n.endsWith(".html") || n.endsWith(".pdf") ? "_blank" : null, rel: "noopener" }, n.split(".").pop().toUpperCase());
  return el("section", { class: "rp-block" },
    el("h2", {}, "Saved shift reports", el("span", { class: "rp-hint" }, "kept " + s.keep_days + " days in " + s.folder + (s.extra_folder ? "; copied to " + s.extra_folder : ""))),
    el("div", { class: "row wrap gap-s", style: { marginBottom: "6px", alignItems: "center" } }, el("span", { class: "small muted" }, status), write),
    w.extra_error ? el("div", { class: "banner warn", role: "status" }, w.extra_error.error + " " + (w.extra_error.action || "")) : null,
    w.last_error ? el("div", { class: "banner warn", role: "status" }, "Last error: " + w.last_error.error) : null,
    el("div", { class: "rp-scroll" }, table([
      { label: "Date", render: (it) => it.day },
      { label: "Shift", render: (it) => it.shift_name },
      { label: "Parts", cls: "num", render: (it) => it.parts === undefined ? "-" : String(it.parts) },
      { label: "NG", cls: "num", render: (it) => it.ng === undefined ? "-" : String(it.ng) },
      { label: "Yield", cls: "num", render: (it) => pct(it.yield_pct, 2) },
      { label: "Files", render: (it) => el("span", { class: "row gap-s" }, it.files.filter((n) => !n.endsWith(".json")).map((n) => fileLink(it, n))) },
    ], s.items.slice(0, 60), { empty: el("div", { class: "rp-none" }, "No saved shift reports yet. They appear here after the end of each shift.") })));
}

// ------------------------------------------------------------------------------------------------ shift settings
function shiftDialog() {
  const cfg = state.cfg.config;
  const rows = cfg.shifts.map((s) => ({ ...s }));
  const tbody = el("tbody");
  const draw = () => {
    tbody.replaceChildren(...rows.map((s, i) => {
      const name = el("input", { type: "text", value: s.name, maxlength: "40", "aria-label": "Name of shift " + (i + 1) });
      const id = el("input", { type: "text", value: s.id, maxlength: "16", "aria-label": "Short id of shift " + (i + 1), style: { width: "70px" } });
      const st = el("input", { type: "time", value: s.start, "aria-label": "Start of shift " + (i + 1) });
      const en = el("input", { type: "time", value: s.end, "aria-label": "End of shift " + (i + 1) });
      name.addEventListener("input", () => { s.name = name.value; }); id.addEventListener("input", () => { s.id = id.value; });
      st.addEventListener("input", () => { s.start = st.value; }); en.addEventListener("input", () => { s.end = en.value; });
      const del = button("Remove", () => { rows.splice(i, 1); draw(); }, { disabled: rows.length <= 1, why: "At least one shift is needed." });
      return el("tr", {}, el("td", {}, id), el("td", {}, name), el("td", {}, st), el("td", {}, en),
        el("td", { class: "small muted" }, s.end && s.start && s.end <= s.start ? "ends next day" : ""), el("td", {}, del));
    }));
  };
  draw();
  const auto = el("input", { type: "checkbox", checked: cfg.auto });
  const pdf = el("input", { type: "checkbox", checked: cfg.pdf });
  const keep = el("input", { type: "number", min: "7", max: "3650", value: String(cfg.keep_days), style: { width: "90px" } });
  const extra = el("input", { type: "text", value: cfg.extra_folder || "", placeholder: "e.g. \\\\server\\share\\vision-reports", maxlength: "260" });
  const tzIn = el("input", { type: "text", value: cfg.timezone || "", placeholder: "station time zone (" + state.cfg.timezone + ")", style: { width: "220px" } });
  const body = el("div", { class: "stack" },
    el("p", { class: "small muted" }, "Shift times are local wall-clock times. A shift that ends at or before its start runs past midnight and belongs to the day it starts. On daylight-saving days such a shift is one hour shorter or longer."),
    el("div", { class: "tbl-wrap" }, el("table", { class: "t rp-shifts" }, el("thead", {}, el("tr", {}, ["Id", "Name", "Start", "End", "", ""].map((h) => el("th", {}, h)))), tbody)),
    button("Add shift", () => { if (rows.length < 6) { rows.push({ id: "s" + (rows.length + 1), name: "Shift " + (rows.length + 1), start: "06:00", end: "14:00" }); draw(); } }),
    el("div", { class: "rp-settings" },
      el("label", { class: "row gap-s" }, auto, "Write a report at the end of every shift"),
      el("label", { class: "row gap-s" }, pdf, "Also as PDF"),
      el("label", { class: "f" }, "Keep (days)", keep),
      el("label", { class: "f" }, "Also copy to folder (optional)", extra),
      el("label", { class: "f" }, "Time zone (optional)", tzIn)));
  const save = button("Save", async (e, b) => {
    b.disabled = true;
    try {
      await api("POST", "/api/reports/config", { shifts: rows, auto: auto.checked, pdf: pdf.checked, keep_days: Number(keep.value), extra_folder: extra.value.trim(), timezone: tzIn.value.trim() });
      toast("Shifts saved.", "ok"); dlg.close(); await init();
    } catch (err) { /* api() toasted the reason */ } finally { b.disabled = false; }
  }, { kind: "primary" });
  const dlg = dialog("Shifts and automatic reports", body, [save]);
  dlg.style.maxWidth = "900px";
}

// ------------------------------------------------------------------------------------------------ render / load
function render() {
  const r = state.rep;
  if (!r) return;
  const span = localSpan(r.period.start_local, r.period.end_local);
  const said = /\d\d:\d\d/.test(r.period.label) && r.period.label.includes(span.slice(11, 16));   // shift / custom labels carry their times
  setSub(r.period.label + "  |  " + (said ? "" : span + " ") + "(" + r.timezone + ")  |  " + r.filters.flag_label, false);
  mount(root,
    filterBar(r.options || {}),
    kpis(r),
    r.kpi.parts === 0 ? el("div", { class: "rp-none" }, "No " + r.filters.flag_label.toLowerCase() + " results in this period. Pick another period or result kind.") : null,
    el("div", { class: "rp-two" }, paretoBlock(r), hourlyBlock(r)),
    valuesBlock(r),
    worstBlock(r),
    savedBlock(),
    el("div", { class: "small muted rp-noprint" }, "Made " + r.generated_local + " in " + Math.round(r.timings_ms.total + (r.timings_ms.sync || 0)) + " ms (" + r.source + ")."));
}

async function loadSaved() {
  try { state.saved = await api("GET", "/api/reports/saved?limit=200", undefined, { quiet: true }); } catch (err) { state.saved = null; }
}

async function load() {
  const my = ++state.seq;
  history.replaceState(null, "", "/reports?" + query());
  if (!state.rep) mount(root, el("div", { class: "loading" }, el("span", { class: "spinner" }), "Counting results..."));
  else root.setAttribute("aria-busy", "true");
  try {
    const [rep] = await Promise.all([api("GET", "/api/reports/summary?" + query(), undefined, { quiet: true }), loadSaved()]);
    if (my !== state.seq) return;
    state.rep = rep;
    render();
  } catch (err) {
    if (my !== state.seq) return;
    const bar = state.cfg ? filterBar((state.rep && state.rep.options) || {}) : null;
    if (err && err.code === "reports_bad_input") {   // a wrong period or filter: retrying the same request cannot help
      setSub("No report: " + err.message, true);
      mount(root, bar, el("div", { class: "err-box", role: "alert" }, el("strong", {}, err.message),
        err.action ? el("span", { class: "action" }, err.action) : null));
      return;
    }
    setSub("Report not loaded", true);
    mount(root, bar, errorBox(err, load));
  } finally { root.removeAttribute("aria-busy"); }
}

async function init() {
  if (!can("technician")) {          // operators: the shell shows the RUN-mode lock screen; ask the server nothing
    mount(root, empty("Reports need the technician role or higher.", "Switch user (top right)."));
    return;
  }
  renderActions();
  try { state.cfg = await api("GET", "/api/reports/config", undefined, { quiet: true }); }
  catch (err) { mount(root, err.status === 403 || err.code === "forbidden" ? empty("Reports need the technician role or higher.", err.action || "Switch user (top right).") : errorBox(err, init)); return; }
  await load();
}

init();
