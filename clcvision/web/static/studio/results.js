// Live result panel: total, cycle time, NG reasons with corrective actions and per-tool value-vs-limit bars
// (controller style). Margins come from the server (routes/studio.py judge_checks); the engine status stays
// authoritative and the bars explain it.
import { el, badge, fmtNum, statusClass } from "/static/js/common.js";
import { S, emit, toolById, select } from "./store.js";

function num(v) { return typeof v === "number" && Number.isFinite(v) ? v : null; }

export function statusName(res, t) {
  if (t && !t.enabled) return "DISABLED";
  return res ? res.status_name : null;
}

// Bar range: the limit band with half a band of context either side (one-sided limits use |limit|), widened
// to include the value. Positions are percentages of the bar width.
export function barGeometry(c) {
  const lo = num(c.lo), hi = num(c.hi), v = num(c.value);
  let min, max;
  if (lo !== null && hi !== null) { const span = hi - lo || Math.abs(hi) || 1; min = lo - span * 0.5; max = hi + span * 0.5; }
  else if (lo !== null) { const s = Math.abs(lo) || 1; min = lo - s * 0.5; max = lo + s; }
  else if (hi !== null) { const s = Math.abs(hi) || 1; min = hi - s; max = hi + s * 0.5; }
  else if (v !== null) { const s = Math.abs(v) || 1; min = v - s; max = v + s; }
  else return null;
  if (v !== null) {
    const pad = (max - min) * 0.04;
    if (v < min) min = v - pad;
    if (v > max) max = v + pad;
  }
  const pos = (x) => Math.min(100, Math.max(0, ((x - min) / (max - min)) * 100));
  const none = lo === null && hi === null;
  return { band0: none ? 0 : lo !== null ? pos(lo) : 0, band1: none ? 0 : hi !== null ? pos(hi) : 100, mark: v !== null ? pos(v) : null };
}

export function checkTitle(c) {
  const lim = (c.lo === null ? "-inf" : fmtNum(c.lo, 3)) + " .. " + (c.hi === null ? "+inf" : fmtNum(c.hi, 3));
  let s = c.name + " = " + (typeof c.value === "number" ? fmtNum(c.value, 3) : c.value === null ? "not valid" : String(c.value));
  s += " " + (c.unit || "") + "  (limits " + lim + ")";
  if (num(c.margin) !== null) s += "  margin " + fmtNum(c.margin, 3) + (num(c.margin_frac) !== null ? " (" + Math.round(c.margin_frac * 100) + "% of scale)" : "");
  if (c.state === "near") s += "  NEAR THRESHOLD";
  return s;
}

export function valueBar(c) {
  const cls = "vbar" + (c.state === "ng" ? " ng" : c.state === "nv" ? " ne" : c.state === "near" ? " near" : "");
  const bar = el("div", { class: cls, title: checkTitle(c) });
  const g = barGeometry(c);
  if (!g) return bar;
  if (g.band1 > g.band0) bar.append(el("div", { class: "band", style: { left: g.band0 + "%", width: g.band1 - g.band0 + "%" } }));
  if (g.mark !== null) bar.append(el("div", { class: "mark", style: { left: "calc(" + g.mark + "% - 1px)" } }));
  return bar;
}

export function checkRows(checks) {
  return el("div", { class: "chk" }, checks.map((c) => [
    el("span", { class: "nm" }, c.name),
    valueBar(c),
    el("span", { class: "val", title: checkTitle(c) }, typeof c.value === "number" ? fmtNum(c.value, 3) : c.value === null ? "-" : String(c.value), c.unit ? " " + c.unit : ""),
  ]));
}

function reasonOf(res, t) {
  const spec = t && (t.reasons || []).find((r) => r.code === res.reason);
  return { text: res.message || (spec && spec.text) || "", action: res.action || (spec && spec.action) || "" };
}

function cycleBar(run) {
  const ms = num(run.cycle_ms), max = num(run.max_cycle_ms);
  if (ms === null) return null;
  const c = { name: "cycle", value: ms, lo: null, hi: max, unit: "ms", state: max !== null && ms > max ? "ng" : "ok" };
  return el("span", { class: "res-cycle", title: "Inspection time on this PC vs the program's max cycle time" },
    "cycle " + fmtNum(ms, 1) + " ms", valueBar(c), max !== null ? "max " + max + " ms" : null);
}

export function renderResults(host) {
  host.replaceChildren();
  const head = el("div", { class: "res-head" });
  host.append(head);
  if (!S.boot.engine.run) {
    head.append(el("span", { class: "muted" }, "No inspection engine on this server: results are not available. Tools can still be edited and saved."));
    return;
  }
  const run = S.run;
  if (S.running) head.append(el("span", { class: "spin", title: "Running" }));
  head.append(el("button", { class: "btn sm", type: "button", title: "Run the current (unsaved) program on the image now", onclick: () => emit("run-now") }, "Run"));
  if (S.runError) {
    host.append(el("div", { class: "banner ng" }, el("div", {}, el("b", {}, "Run failed: "), S.runError.message,
      S.runError.action ? el("div", { class: "small" }, S.runError.action) : null)));
    return;
  }
  if (!run) {
    head.append(el("span", { class: "muted" }, S.images[S.role] ? "Waiting for the first run..." : "Pick an image to see live results."));
    return;
  }
  const total = run.total_name;
  head.append(el("span", { class: "badge res-total " + statusClass(total) }, total.replaceAll("_", " ")), cycleBar(run));
  if (run.first_fail) head.append(el("span", { class: "res-meta" }, "first fail: ", el("b", {}, run.first_fail_name || run.first_fail),
    run.reason_code !== null && run.reason_code !== undefined ? "  (reason code " + run.reason_code + ")" : ""));
  const img = run.images && run.images[S.role];
  if (img) head.append(el("span", { class: "res-meta faint" }, img.width + " x " + img.height + (img.channels === 1 ? " mono" : " colour")));

  const probs = run.problems || { errors: [], warnings: [] };
  for (const m of probs.errors || []) host.append(el("div", { class: "banner ng small" }, m));
  for (const m of probs.warnings || []) host.append(el("div", { class: "banner warn small" }, m));

  const bad = run.tools.filter((r) => r.gating && ["NG", "ERROR", "NOT_EXECUTED"].includes(r.status_name));
  if (bad.length) {
    host.append(el("div", { class: "res-reasons" }, bad.map((r) => {
      const t = toolById(r.tool_id);
      const why = reasonOf(r, t);
      return el("div", { class: "res-reason" }, el("b", {}, (r.name || r.tool_id) + " - " + r.status_name.replaceAll("_", " ")),
        why.text ? ": " + why.text : r.status_name === "NOT_EXECUTED" ? ": its fixture did not find the part" : "",
        why.action ? el("div", { class: "act" }, "Action: " + why.action) : null);
    })));
  }

  const rows = run.tools.map((r, i) => {
    const t = toolById(r.tool_id);
    const name = statusName(r, t) || r.status_name;
    return el("tr", { class: r.tool_id === S.selected ? "sel" : "", style: { cursor: "pointer" }, onclick: () => select(r.tool_id) },
      el("td", { class: "num" }, String(i + 1)),
      el("td", {}, r.name || r.tool_id, r.gating ? null : el("span", { class: "faint" }, " (report)")),
      el("td", {}, badge(name)),
      el("td", {}, r.checks && r.checks.length ? checkRows(r.checks) : el("span", { class: "faint small" }, otherValues(r))),
      el("td", { class: "num" }, fmtNum(r.time_ms, 1)));
  });
  host.append(el("table", { class: "t compact res-tools" },
    el("thead", {}, el("tr", {}, el("th", {}, "#"), el("th", {}, "Tool"), el("th", {}, "Status"), el("th", {}, "Judged values"), el("th", { class: "num" }, "ms"))),
    el("tbody", {}, rows)));
}

function otherValues(r) {
  const parts = Object.entries(r.values || {}).filter(([, v]) => v !== null && typeof v !== "object").slice(0, 4)
    .map(([k, v]) => k + " " + (typeof v === "number" ? fmtNum(v, 3) : String(v)));
  return parts.length ? parts.join(", ") : "no judged values";
}
