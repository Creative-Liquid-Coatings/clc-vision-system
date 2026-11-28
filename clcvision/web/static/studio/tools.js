// Tool list (add by category, reorder by drag or buttons, enable, gating) and the property form generated from
// the engine's tool_types(): parameters, judged values with limits, NG reasons, control-plan characteristic.
// Form fields commit on "change" (not per keystroke) so each edit is one undo step and one debounced run;
// run results only refresh the live cells, never the inputs the engineer may be typing in.
import { el, badge, fmtNum, toast, statusClass } from "/static/js/common.js";
import { roiToPx, roiFromPx, rectCorners, circlePoints, roundTo } from "./geometry.js";
import { S, emit, commit, toolById, selectedTool, select, typeInfo, isLocator, isLocatorType, uniqueToolId, frameFor,
  frameUsable, resultFor, canEdit, unitsFor, permission, TOOL_ID_RE } from "./store.js";
import { valueBar, statusName, barGeometry } from "./results.js";
import { confirmDialog } from "./dialogs.js";
import { withHelp } from "/static/js/help.js";      // lane HELP: "?" next to every parameter
import { toolNo, toolIcon, GROUPS, groupOf, plainText } from "./icons.js";

let menu = null;
function closeMenu() { if (menu) { menu.remove(); menu = null; } }
document.addEventListener("pointerdown", (e) => { if (menu && !menu.contains(e.target) && !e.target.closest("[data-palette-open]")) closeMenu(); });
document.addEventListener("keydown", (e) => { if (menu && e.key === "Escape") { e.preventDefault(); closeMenu(); } });

function upd(id, label, fn) {
  return commit(label, (p) => { const t = p.tools.find((x) => x.id === id); if (t) fn(t, p); });
}

// ------------------------------------------------------------------------------------------ small form helpers
function section(title, extra, body) {
  return el("div", { class: "pf-sec" }, el("h4", {}, title, el("span", { class: "sp" }), extra), body);
}
function field(label, input, hint, full) {
  return el("label", { class: "f" + (full ? " full" : "") }, label, input, hint ? el("span", { class: "hint" }, hint) : null);
}
function checkbox(label, checked, dis, key, onval, hint) {
  return el("label", { class: "pf-check", title: hint || null },
    el("input", { type: "checkbox", checked: !!checked, disabled: dis, dataset: { key }, onchange: (e) => onval(e.target.checked) }), label);
}
function sel(options, value, attrs) {
  const s = el("select", attrs, options.map(([v, l]) => el("option", { value: v }, l)));
  if (!options.some(([v]) => v === value)) s.append(el("option", { value }, String(value)));
  s.value = value;
  return s;
}
function numIn(value, onval, attrs = {}) {
  return el("input", { type: "number", step: "any", ...attrs, value: value === null || value === undefined ? "" : String(value),
    onchange: (e) => {
      const s = e.target.value.trim();
      if (s === "") { e.target.classList.remove("invalid"); onval(null); return; }
      const v = Number(s);
      if (!Number.isFinite(v)) { e.target.classList.add("invalid"); return; }
      e.target.classList.remove("invalid");
      onval(v);
    } });
}

// ------------------------------------------------------------------------------------------ tool list
// Setting navigator (controller-style pass): one row per tool in program order - T number (= PLC check number), type icon,
// name, enabled tick, G/R gating flag and the last result chip. Drag a row (or Up / Down) to change the order.
const CHIP = { OK: "OK", NG: "NG", ERROR: "ERR", NOT_EXECUTED: "--", REPORT_ONLY: "RPT", DISABLED: "OFF" };

export function addButton(cls = "btn sm primary", label = "+ Add tool") {
  const ed = canEdit();
  return el("button", { class: cls, type: "button", disabled: !ed || !S.types.length, dataset: { paletteOpen: "1" },
    title: !ed ? permission("edit").why : S.types.length ? "Add a tool: pick it from the palette by category" : "No engine tool catalogue on this server",
    onclick: (e) => (menu ? closeMenu() : openPalette(e.currentTarget)) }, label);
}

export function renderToolList(host) {
  const ed = canEdit();
  const tools = S.program ? S.program.tools : [];
  const list = el("div", { class: "tl-list", role: "listbox", "aria-label": "Tool list (program order)" });
  if (!tools.length) {
    list.append(el("div", { class: "st-empty", style: { margin: "10px" } }, ed
      ? "No tools yet. Start with position adjustment (Add tool, Position adjustment) so the checks follow the part, then add the checks."
      : "This program has no tools."));
  }
  tools.forEach((t, i) => list.append(toolRow(t, i, ed)));
  const old = host.querySelector(".tl-list");
  const scroll = old ? old.scrollTop : 0;
  host.replaceChildren(el("div", { class: "tl-head" }, el("h3", {}, "Tools ", el("span", { class: "faint" }, "(" + tools.length + ")")), addButton()), list);
  list.scrollTop = scroll;
  const cur = list.querySelector(".tl-row.sel");
  if (cur && !old) cur.scrollIntoView({ block: "nearest" });
}

function resultChip(st) {
  if (!st) return el("span", { class: "badge tl-chip s-idle", title: "Not run yet" }, "--");
  return el("span", { class: "badge tl-chip " + statusClass(st), title: "Last result: " + st.replaceAll("_", " ") }, CHIP[st] || st.slice(0, 3));
}

function toolRow(t, i, ed) {
  const res = resultFor(t.id);
  const st = statusName(res, t);
  const info = typeInfo(t.type);
  const sel = t.id === S.selected;
  const n = S.program.tools.length;
  const row = el("div", { class: "tl-row" + (sel ? " sel" : "") + (t.enabled ? "" : " off"), draggable: ed ? "true" : null, role: "option",
    "aria-selected": sel ? "true" : "false", dataset: { id: t.id, no: toolNo(i) }, onclick: () => select(t.id),
    title: toolNo(i) + " " + (t.name || t.id) + " - " + info.label + (res ? " - " + fmtNum(res.time_ms, 1) + " ms" : "") },
    el("span", { class: "tl-no mono", title: ed ? "Check number in program order - drag the row (or use the arrows) to reorder" : "Check number in program order" }, toolNo(i)),
    el("span", { class: "tl-ico" }, toolIcon(t.type, info.category, info.label)),
    el("span", { class: "tl-name" }, t.name || t.id, el("small", {}, info.label)),
    el("span", { class: "tl-right" },
      sel && ed ? el("span", { class: "tl-mv" },
        el("button", { class: "tl-mvb", type: "button", disabled: i === 0, title: "Move up (runs earlier; " + toolNo(i) + " becomes " + toolNo(i - 1) + ")",
          "aria-label": "Move up", onclick: (e) => { e.stopPropagation(); moveBy(t.id, -1); } }, "\u25b2"),
        el("button", { class: "tl-mvb", type: "button", disabled: i === n - 1, title: "Move down", "aria-label": "Move down",
          onclick: (e) => { e.stopPropagation(); moveBy(t.id, 1); } }, "\u25bc")) : null,
      el("input", { type: "checkbox", checked: t.enabled, disabled: !ed, title: t.enabled ? "Enabled (click to disable)" : "Disabled (click to enable)",
        onclick: (e) => e.stopPropagation(), onchange: (e) => upd(t.id, e.target.checked ? "enable tool" : "disable tool", (x) => { x.enabled = e.target.checked; }) }),
      el("button", { class: "tl-flag" + (t.gating ? "" : " ro"), type: "button", disabled: !ed,
        title: t.gating ? "Gating: decides OK / NG. Click for report-only." : "Report-only: measured, never fails the part. Click to make it gating.",
        onclick: (e) => { e.stopPropagation(); upd(t.id, "toggle gating", (x) => { x.gating = !x.gating; }); } }, t.gating ? "G" : "R"),
      resultChip(st)));
  if (ed) {
    row.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/plain", t.id); e.dataTransfer.effectAllowed = "move"; });
    row.addEventListener("dragover", (e) => { e.preventDefault(); row.classList.add("dragover"); });
    row.addEventListener("dragleave", () => row.classList.remove("dragover"));
    row.addEventListener("drop", (e) => { e.preventDefault(); row.classList.remove("dragover"); moveBefore(e.dataTransfer.getData("text/plain"), t.id); });
  }
  return row;
}

export function moveBefore(id, beforeId) {
  if (!id || id === beforeId) return;
  commit("reorder tools", (p) => {
    const i = p.tools.findIndex((x) => x.id === id);
    if (i < 0) return;
    const moved = p.tools.splice(i, 1)[0];
    const j = p.tools.findIndex((x) => x.id === beforeId);
    p.tools.splice(j < 0 ? p.tools.length : j, 0, moved);
  });
}

export function moveBy(id, d) {
  commit("reorder tools", (p) => {
    const i = p.tools.findIndex((x) => x.id === id), j = i + d;
    if (i < 0 || j < 0 || j >= p.tools.length) return;
    const tmp = p.tools[i]; p.tools[i] = p.tools[j]; p.tools[j] = tmp;
  });
}

// Add-tool palette: the engine catalogue grouped like a vision controller's tool menu (Position adjustment, Presence /
// Area, Measure, Read, Colour, Image quality, Defect / compare), each tool with its icon and one plain line.
export function paletteGroups(only) {
  const groups = GROUPS.map((g) => ({ ...g, types: [] }));
  const other = {};
  for (const ty of S.types) {
    const g = groupOf(ty.category);
    if (g) groups.find((x) => x.key === g.key).types.push(ty);
    else (other[ty.category] = other[ty.category] || { key: "cat-" + ty.category, label: ty.category, desc: "", types: [] }).types.push(ty);
  }
  return groups.concat(Object.values(other)).filter((g) => g.types.length && (!only || g.key === only));
}

export function paletteItem(ty, after) {
  return el("button", { class: "pal-item", type: "button", title: ty.type + (ty.description ? " - " + ty.description : ""), dataset: { type: ty.type },
    onclick: () => { closeMenu(); addTool(ty); if (after) after(ty); } },
    el("span", { class: "pal-ico" }, toolIcon(ty.type, ty.category)),
    el("span", { class: "pal-txt" }, el("b", {}, ty.label), el("small", {}, plainText(ty))));
}

export function openPalette(anchor, only) {
  closeMenu();
  const groups = paletteGroups(only);
  menu = el("div", { class: "add-palette", role: "dialog", "aria-label": "Add a tool" },
    el("div", { class: "pal-head" }, el("b", {}, "Add a tool"),
      el("span", { class: "pf-small" }, S.selected ? "inserted after " + toolNo(S.program.tools.findIndex((x) => x.id === S.selected)) : "added at the end"),
      el("span", { class: "sp" }), el("button", { class: "btn sm", type: "button", onclick: () => closeMenu(), title: "Close (Esc)" }, "Close")),
    el("div", { class: "pal-grid" }, groups.map((g) => el("section", { class: "pal-group", dataset: { group: g.key } },
      el("h4", {}, g.label), g.desc ? el("div", { class: "pal-desc" }, g.desc) : null,
      g.types.map((ty) => paletteItem(ty))))));
  document.body.appendChild(menu);
  const r = anchor.getBoundingClientRect();
  const w = menu.offsetWidth, h = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left)) + "px";
  menu.style.top = Math.max(8, Math.min(window.innerHeight - h - 8, r.bottom + 4)) + "px";
  const first = menu.querySelector(".pal-item");
  if (first) first.focus({ preventScroll: true });
}

function shapesOf(info) { return Array.isArray(info.roi_shapes) && info.roi_shapes.length ? info.roi_shapes : ["rect", "circle", "polygon"]; }

// New ROI in a shape the tool type accepts: on the part origin for fixtured tools (clean part coordinates),
// centred on the displayed image for image-frame tools.
function defaultRoi(spec, locator, shapes) {
  const dims = S.imageDims[spec.camera_role] || { w: 640, h: 480 };
  const f = frameFor(spec);
  const frac = locator ? 0.6 : 0.25;
  const atOrigin = !!spec.fixture || !frameUsable(f);
  const o = atOrigin ? f.pose.apply([[0, 0]])[0] : [(dims.w - 1) / 2, (dims.h - 1) / 2];
  const cx = o[0], cy = o[1];
  const w = dims.w * frac, h = dims.h * frac;
  let g = { shape: "rect", cx, cy, w, h, angle: 0 };
  if (!shapes.includes("rect")) {
    g = shapes.includes("circle") ? { shape: "circle", cx, cy, r: Math.min(w, h) / 2 }
      : { shape: "polygon", points: rectCorners(cx, cy, w, h, 0) };
  }
  return roiFromPx(g, f.pose);
}

function clone(v) { return JSON.parse(JSON.stringify(v)); }

// Engine defaults for a new tool: limits (normalised to {lo, hi, unit}) and the reasons the type can report.
function typeDefaults(ty) {
  const limits = {};
  if (ty.default_limits && typeof ty.default_limits === "object") {
    for (const [k, v] of Object.entries(ty.default_limits)) {
      if (!v || typeof v !== "object") continue;
      const unit = ((ty.values || []).find((x) => x.name === k) || {}).unit || "";
      limits[k] = { lo: typeof v.lo === "number" ? v.lo : null, hi: typeof v.hi === "number" ? v.hi : null, unit: v.unit || unit };
    }
  }
  const reasons = Array.isArray(ty.reasons) ? clone(ty.reasons).filter((r) => r && Number.isInteger(r.code) && r.code >= 1 && r.code <= 99)
    .map((r) => ({ code: r.code, text: String(r.text || ""), action: String(r.action || "") })) : [];
  return { limits, reasons };
}

export function addTool(ty) {
  const role = S.role;
  const locator = isLocatorType(ty);
  const fixtureTool = locator ? null : S.program.tools.find((t) => t.camera_role === role && isLocator(t));
  const params = {};
  for (const p of ty.params || []) if (p.default !== undefined && p.default !== null) params[p.name] = p.default;
  const id = uniqueToolId(locator && !toolById("locator") ? "locator" : ty.type.replace(/\./g, "_"));
  const defaults = typeDefaults(ty);
  const spec = { id, type: ty.type, name: ty.label, camera_role: role, fixture: fixtureTool ? fixtureTool.id : null,
    roi: null, params, limits: defaults.limits, gating: true, enabled: true, reasons: defaults.reasons, cp_char: null,
    impl_version: String(ty.impl_version || "1") };
  spec.roi = defaultRoi(spec, locator, shapesOf(ty));
  const added = commit("add tool", (p) => {
    const i = S.selected ? p.tools.findIndex((x) => x.id === S.selected) : -1;
    p.tools.splice(i >= 0 ? i + 1 : p.tools.length, 0, spec);
  });
  if (added) select(id);
}

export async function deleteTool(id) {
  const t = toolById(id);
  if (!t || !canEdit()) return;
  const deps = S.program.tools.filter((x) => x.fixture === id);
  const msg = "Delete tool '" + (t.name || t.id) + "'?" + (deps.length ? " " + deps.length +
    " tool(s) follow it as their fixture; they move to the image frame and keep their position on this image." : "");
  if (!(await confirmDialog("Delete tool", msg, "Delete"))) return;
  const frames = {};
  for (const d of deps) frames[d.id] = frameFor(d);
  if (S.selected === id) select(null);
  commit("delete tool", (p) => {
    p.tools = p.tools.filter((x) => x.id !== id);
    for (const x of p.tools) {
      if (x.fixture !== id) continue;
      const before = frames[x.id];
      const after = frameFor({ ...x, fixture: null });
      if (before && frameUsable(before)) x.roi = roiFromPx(roiToPx(x.roi, before.pose), after.pose);
      x.fixture = null;
    }
    for (const c of p.challenge_parts || []) if (c.expected_checks) delete c.expected_checks[id];
    for (const v of Object.values(p.resources || {})) if (v && typeof v === "object" && !Array.isArray(v)) delete v[id];
  });
}

function duplicateTool(t) {
  const copy = JSON.parse(JSON.stringify(t));
  copy.id = uniqueToolId(t.id + "_copy");
  copy.name = (t.name || t.id) + " copy";
  const ok = commit("duplicate tool", (p) => { const i = p.tools.findIndex((x) => x.id === t.id); p.tools.splice(i + 1, 0, copy); });
  if (ok) select(copy.id);
}

// Renaming updates every reference: fixtures, challenge expectations and per-tool resource catalogues.
function renameTool(oldId, raw) {
  const newId = raw.trim();
  if (newId === oldId) return true;
  if (!TOOL_ID_RE.test(newId)) { toast("Tool id: start with a letter; letters, digits, _ . - only; at most 40.", "error"); return false; }
  if (toolById(newId)) { toast("Another tool already uses id '" + newId + "'.", "error"); return false; }
  S.selected = newId;
  const ok = commit("rename tool", (p) => {
    for (const x of p.tools) { if (x.id === oldId) x.id = newId; if (x.fixture === oldId) x.fixture = newId; }
    for (const c of p.challenge_parts || []) {
      if (c.expected_checks && oldId in c.expected_checks) { c.expected_checks[newId] = c.expected_checks[oldId]; delete c.expected_checks[oldId]; }
    }
    for (const v of Object.values(p.resources || {})) {
      if (v && typeof v === "object" && !Array.isArray(v) && oldId in v) { v[newId] = v[oldId]; delete v[oldId]; }
    }
  });
  if (!ok) { S.selected = oldId; return false; }
  if (S.knownPoses[oldId]) { S.knownPoses[newId] = S.knownPoses[oldId]; delete S.knownPoses[oldId]; }
  return true;
}

// Keep the ROI where it is on screen when the frame changes (both poses known), like a vision controller's position adjustment.
function changeFixture(t, fixture) {
  const before = frameFor(t);
  const after = frameFor({ ...t, fixture });
  const keep = frameUsable(before) && frameUsable(after);
  upd(t.id, "change fixture", (x) => {
    if (keep) x.roi = roiFromPx(roiToPx(x.roi, before.pose), after.pose);
    x.fixture = fixture;
  });
  if (!keep) toast("Fixture changed; the ROI keeps its numbers in the new frame. Check its position after the next run.", "warn");
}

function fixtureCandidates(t) {
  const byId = {};
  for (const x of S.program.tools) byId[x.id] = x;
  const reaches = (start) => {            // would t become its own (indirect) fixture?
    const seen = new Set();
    let cur = start;
    while (cur && byId[cur] && !seen.has(cur)) { if (cur === t.id) return true; seen.add(cur); cur = byId[cur].fixture; }
    return cur === t.id;
  };
  return S.program.tools.filter((c) => c.id !== t.id && (c.id === t.fixture ||
    (isLocator(c) && c.camera_role === t.camera_role && !reaches(c.fixture))));
}

function frameInfo(t) {
  const f = frameFor(t);
  if (!t.fixture) return { warn: false, text: "ROI in the image frame (" + unitsFor(t.camera_role) + " from the top-left pixel centre)." };
  if (f.source === "fixture") return { warn: false, text: "ROI follows '" + t.fixture + "' (pose from the latest run)." };
  if (f.source === "stale") return { warn: true, text: "Fixture '" + t.fixture + "' did not find the part on this image: ROI shown at its previous pose; editing is locked." };
  return { warn: true, text: "Fixture '" + t.fixture + "' has no pose yet: run it on an image to place and edit this ROI." };
}

function convertShape(r, shape) {
  if (r.shape === shape) return;
  let pts = [];
  if (r.shape === "rect") pts = rectCorners(r.cx, r.cy, r.w, r.h, r.angle_deg || 0);
  else if (r.shape === "circle") pts = circlePoints(r.cx, r.cy, r.r, 12);
  else pts = r.points || [];
  const rnd = (v) => roundTo(v, 4);
  Object.assign(r, { shape, cx: 0, cy: 0, w: 0, h: 0, angle_deg: 0, r: 0, points: [] });
  if (!pts.length) return;
  const xs = pts.map((q) => q[0]), ys = pts.map((q) => q[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  if (shape === "rect") Object.assign(r, { cx: rnd((x0 + x1) / 2), cy: rnd((y0 + y1) / 2), w: rnd(x1 - x0), h: rnd(y1 - y0) });
  else if (shape === "circle") Object.assign(r, { cx: rnd((x0 + x1) / 2), cy: rnd((y0 + y1) / 2), r: rnd(Math.min(x1 - x0, y1 - y0) / 2) });
  else r.points = pts.map((q) => [rnd(q[0]), rnd(q[1])]);
}

// ------------------------------------------------------------------------------------------ property form
export function renderProps(host) {
  const active = document.activeElement;
  const keep = active && host.contains(active) && active.dataset ? active.dataset.key : null;
  const scroll = host.scrollTop;
  host.replaceChildren(...propsContent());
  host.scrollTop = scroll;
  if (keep) {
    const x = host.querySelector('[data-key="' + CSS.escape(keep) + '"]');
    if (x) x.focus({ preventScroll: true });
  }
}

// After a run: refresh measured values, bars, frame note and the last-result block only.
export function renderPropsLive(host) {
  const t = selectedTool();
  if (!t) return;
  const live = host.querySelector("#pf-live");
  if (live) live.replaceChildren(liveSection(t));
  for (const cell of host.querySelectorAll("[data-live-val]")) cell.replaceChildren(liveValue(t, cell.dataset.liveVal));
  for (const cell of host.querySelectorAll("[data-live-bar]")) cell.replaceChildren(liveBar(t, cell.dataset.liveBar));
  for (const cell of host.querySelectorAll("[data-live-lbar]")) cell.replaceWith(limitBar(t, cell.dataset.liveLbar));
  const chip = host.querySelector("[data-live-chip]");
  if (chip) chip.replaceChildren(resultChip(statusName(resultFor(t.id), t)));
  const fr = host.querySelector("[data-live-frame]");
  if (fr) { const fi = frameInfo(t); fr.textContent = fi.text; fr.className = "full pf-frame " + (fi.warn ? "banner warn" : "faint"); }
}

function propsContent() {
  if (!S.program) return [];
  const t = selectedTool();
  if (!t) {
    return [el("div", { class: "st-empty" }, S.program.tools.length
      ? "Select a tool (list above, or click its region on the image) to edit its settings."
      : "Add a tool to start: a locator first, then the checks.")];
  }
  const ed = canEdit(), dis = !ed;
  const info = typeInfo(t.type);
  const idx = S.program.tools.indexOf(t);
  const teachable = info.teachable !== false;
  const teachOk = S.boot.engine.teach && ed && teachable;
  const head = el("div", { class: "pf-head" },
    el("span", { class: "grow" }, el("input", { type: "text", value: t.name || "", placeholder: info.label, disabled: dis, dataset: { key: "name" },
      title: "Display name", onchange: (e) => upd(t.id, "rename", (x) => { x.name = e.target.value.trim(); }) })),
    el("button", { class: "btn sm", type: "button", disabled: dis || idx === 0, title: "Move up (runs earlier)", onclick: () => moveBy(t.id, -1) }, "Up"),
    el("button", { class: "btn sm", type: "button", disabled: dis || idx === S.program.tools.length - 1, title: "Move down", onclick: () => moveBy(t.id, 1) }, "Down"),
    el("button", { class: "btn sm", type: "button", disabled: dis, title: "Duplicate this tool", onclick: () => duplicateTool(t) }, "Copy"),
    el("button", { class: "btn sm danger", type: "button", disabled: dis, title: "Delete this tool (Delete key)", onclick: () => deleteTool(t.id) }, "Delete"),
    el("button", { class: "btn sm primary", type: "button", disabled: !teachOk,
      title: teachOk ? "Auto-teach parameters and limits from the OK / NG regression images" : !S.boot.engine.teach ? "No engine on this server"
        : !teachable ? "This tool type cannot be auto-taught; set its limits by hand." : permission("teach").why,
      onclick: () => emit("teach", t.id) }, "Teach..."));
  const tab = TABS.some(([k]) => k === S.propTab) ? S.propTab : "region";
  const body = { region: () => [setupSection(t, dis), roiSection(t, dis)],
    detection: () => [paramsSection(t, info, dis)],
    judgement: () => [judgeFlags(t, dis), limitBars(t, info), limitsSection(t, info, dis), el("div", { id: "pf-live" }, liveSection(t))],
    output: () => [outputSection(t, idx, dis), reasonsSection(t, dis)] }[tab]();
  return [el("div", { class: "pf-ident" }, el("span", { class: "pf-no mono" }, toolNo(idx)), toolIcon(t.type, info.category, info.label),
    el("span", { class: "pf-type" }, info.label, el("small", {}, " " + t.type + (info.unknown ? " - not in the engine catalogue" : ""))),
    el("span", { dataset: { liveChip: "1" } }, resultChip(statusName(resultFor(t.id), t)))),
  head,
  el("div", { class: "pf-tabs", role: "tablist", "aria-label": "Tool settings" }, TABS.map(([k, label, hint]) =>
    el("button", { class: "pf-tab" + (k === tab ? " active" : ""), type: "button", role: "tab", "aria-selected": k === tab ? "true" : "false",
      dataset: { tab: k }, title: hint, onclick: () => { S.propTab = k; emit("prop-tab", k); } }, label))),
  el("div", { class: "pf-tabbody", role: "tabpanel", dataset: { tab } }, body)];
}

// Tool settings tabs (setting navigator): the existing fields, grouped the way a vision controller shows them.
const TABS = [["region", "Region", "Where the tool looks: camera, position adjustment (fixture) and the window"],
  ["detection", "Detection", "How the tool detects: its parameters (and Teach)"],
  ["judgement", "Judgement", "OK / NG: gating, limits against the last value"],
  ["output", "Output", "What the PLC receives for this tool, NG reasons and the control-plan characteristic"]];

function judgeFlags(t, dis) {
  return section("Judgement", null, el("div", { class: "pf-grid" },
    checkbox("Gating (decides OK / NG)", t.gating, dis, "gating", (v) => upd(t.id, "gating", (x) => { x.gating = v; }),
      "Report-only tools are measured and logged but never fail the part."),
    checkbox("Enabled", t.enabled, dis, "enabled", (v) => upd(t.id, v ? "enable tool" : "disable tool", (x) => { x.enabled = v; })),
    el("div", { class: "full pf-small" }, t.gating ? "The part is NG when any judged value is outside its limits."
      : "Report-only: the values are recorded, the part is never NG because of this tool.")));
}

// One bar per judged limit: lower .. value .. upper (the band is the OK range, the mark is the last value).
function limitBar(t, n) {
  const lim = (t.limits || {})[n] || {};
  const res = resultFor(t.id);
  const c = (res && (res.checks || []).find((x) => x.name === n)) || { name: n, lo: lim.lo ?? null, hi: lim.hi ?? null, value: null, unit: lim.unit || "" };
  const v = res && res.values ? res.values[n] : undefined;
  const g = barGeometry(c);
  const f = (x) => (x === null || x === undefined ? "none" : fmtNum(x, 3));
  const cls = c.state === "ng" ? " ng" : c.state === "near" ? " near" : c.state === "nv" ? " ne" : "";
  return el("div", { class: "jb" + cls, dataset: { liveLbar: n } },
    el("div", { class: "jb-top" }, el("span", { class: "jb-nm" }, n),
      el("span", { class: "jb-val mono" }, typeof v === "number" ? fmtNum(v, 3) : v === undefined || v === null ? "-" : String(v), lim.unit ? " " + lim.unit : ""),
      c.state ? el("span", { class: "badge " + (c.state === "ng" ? "s-ng" : c.state === "near" ? "s-warn" : c.state === "nv" ? "s-idle" : "s-ok") },
        c.state === "ng" ? "NG" : c.state === "near" ? "NEAR" : c.state === "nv" ? "--" : "OK") : null),
    valueBar(c),
    el("div", { class: "jb-scale" },
      el("span", { style: { left: (g ? g.band0 : 0) + "%" }, title: "Lower limit" }, "lo " + f(c.lo)),
      el("span", { style: { left: (g ? g.band1 : 100) + "%" }, title: "Upper limit" }, "hi " + f(c.hi))));
}

function limitBars(t, info) {
  const names = Object.keys(t.limits || {});
  if (!names.length) return section("Limits", null, el("div", { class: "pf-small" }, "No judged values yet: tick a value below to give it limits."));
  return section("Limits", el("span", { class: "pf-small" }, "band = OK range, mark = last value"), el("div", { class: "jb-list" }, names.map((n) => limitBar(t, n))));
}

// What the PLC sees for this tool (plc/export.py check_map): check n = program position, first 32 / 16 sent.
function outputSection(t, idx, dis) {
  const n = idx + 1;
  const sent = n <= 32;
  const rows = [["Check number", toolNo(idx) + " (check " + n + ")"],
    ["Status", sent ? "Res.CheckStatus[" + (n - 1) + "]" : "not sent (beyond check 32)"],
    ["NG bit", sent ? "Res.FailMask bit " + (n - 1) : "-"],
    ["Value", n <= 16 ? "Res.CheckValue[" + (n - 1) + "] (primary value)" : "not sent (only checks 1-16 send a value)"],
    ["First NG", sent ? "Res.FirstFailCheck = " + n : "-"],
    ["Reason code", t.gating ? n * 100 + " + reason (e.g. " + (n * 100 + 1) + ")" : "none: report-only tools never fail the part"]];
  return section("Output (PLC)", null, el("div", { class: "pf-grid" },
    el("div", { class: "full kv pf-out" }, rows.map(([k, v]) => [el("span", { class: "k" }, k), el("span", { class: "mono" }, v)])),
    el("div", { class: "full pf-small" }, "Moving the tool in the list changes its check number; renaming it does not."),
    field("Control-plan characteristic", el("input", { type: "text", value: t.cp_char || "", disabled: dis, dataset: { key: "cp" },
      placeholder: "e.g. CP-104 / KCC-3", onchange: (e) => upd(t.id, "control plan", (x) => { x.cp_char = e.target.value.trim() || null; }) }),
    "the control-plan characteristic this check verifies", true)));
}

function setupSection(t, dis) {
  const roles = S.program.cameras.map((c) => c.role);
  if (!roles.includes(t.camera_role)) roles.push(t.camera_role);
  const roleSel = sel(roles.map((r) => [r, r]), t.camera_role, { disabled: dis, dataset: { key: "role" },
    onchange: (e) => upd(t.id, "camera role", (x) => { x.camera_role = e.target.value; }) });
  const fixSel = sel([["", "Image frame (no fixture)"]].concat(fixtureCandidates(t).map((c) => [c.id, (c.name || c.id) + " [" + c.id + "]"])),
    t.fixture || "", { disabled: dis, dataset: { key: "fixture" }, onchange: (e) => changeFixture(t, e.target.value || null) });
  const idIn = el("input", { type: "text", value: t.id, disabled: dis, dataset: { key: "id" },
    onchange: (e) => { if (!renameTool(t.id, e.target.value)) e.target.value = t.id; } });
  const fi = frameInfo(t);
  return section("Camera and position", null, el("div", { class: "pf-grid" },
    field("Tool id", idIn, "PLC map, fixtures and challenge expectations use it"),
    field("Camera role", roleSel),
    field("Fixture (position follows)", fixSel, null, true),
    el("div", { class: "full pf-frame " + (fi.warn ? "banner warn" : "faint"), dataset: { liveFrame: "1" } }, fi.text)));
}

function roiSection(t, dis) {
  const roi = t.roi;
  const shapes = shapesOf(typeInfo(t.type));
  const names = { rect: "Rectangle", circle: "Circle", polygon: "Polygon" };
  const u = unitsFor(t.camera_role);
  const num = (label, key, nonNegative) => field(label, numIn(roi[key], (v) => {
    if (nonNegative && v !== null && v < 0) { toast(label + " cannot be negative.", "error"); return; }
    upd(t.id, "ROI " + key, (x) => { x.roi[key] = v === null ? 0 : v; });
  }, { disabled: dis, dataset: { key: "roi." + key } }));
  const shapeSel = sel(shapes.filter((s) => names[s]).map((s) => [s, names[s]]), roi.shape, { disabled: dis, dataset: { key: "roi.shape" },
    onchange: (e) => upd(t.id, "ROI shape", (x) => convertShape(x.roi, e.target.value)) });
  const draw = el("div", { class: "full row gap-s wrap" }, shapes.filter((s) => names[s]).map((m) =>
    el("button", { class: "btn sm", type: "button", disabled: dis, title: "Draw a new " + m + " for this tool on the image", onclick: () => emit("draw", m) }, "Draw " + m)));
  const grid = el("div", { class: "pf-grid" }, field("Shape", shapeSel), el("div", { class: "pf-small", style: { alignSelf: "end" } }, "units: " + u), draw);
  if (roi.shape === "rect") {
    grid.append(num("Centre x", "cx"), num("Centre y", "cy"), num("Width", "w", true), num("Height", "h", true), num("Angle (deg, clockwise)", "angle_deg"));
  } else if (roi.shape === "circle") {
    grid.append(num("Centre x", "cx"), num("Centre y", "cy"), num("Radius", "r", true));
  } else {
    grid.append(el("div", { class: "full pf-small" }, (roi.points || []).length + " points. Drag vertices on the image, drag a mid-edge handle to add one, select a vertex and press Delete to remove it."));
  }
  return section("Region (ROI)", null, grid);
}

// lane LABEL: label.read's expected fields as a table (field / must read / last read), saved with the program like
// every other parameter (engineer or quality; the program store keeps the revision history and who saved it)
const LABEL_FIELDS = ["part_number", "hand", "colour_name", "tool", "mfg", "code_part", "code_paint", "code_plant"];
const LABEL_NOT_JUDGED = ["prod_date", "serial", "lot", "code_date", "code_serial", "code"];
function labelFieldsSection(t, dis) {
  const prm = t.params || {};
  const items = Array.isArray(prm.expected) ? prm.expected : [];
  const notJudged = new Set(Array.isArray(prm.not_judged) ? prm.not_judged : LABEL_NOT_JUDGED);
  const rows = items.map((s) => {
    const i = String(s).indexOf("=");
    return i > 0 ? [String(s).slice(0, i).trim(), String(s).slice(i + 1).trim()] : [String(s).trim(), ""];
  });
  const save = (next, what) => upd(t.id, what, (x) => {
    x.params = x.params || {};
    x.params.expected = next.filter(([k]) => k).map(([k, v]) => k + "=" + v);
  });
  const res = resultFor(t.id);
  let read = {};
  try { read = JSON.parse((res && res.values && res.values.fields) || "{}") || {}; } catch (e) { read = {}; }
  const head = el("tr", {}, el("th", {}, "Field"), el("th", {}, "Must read"), el("th", {}, "Last read"), el("th", {}, ""));
  const body = rows.map(([k, v], i) => el("tr", { dataset: { labelField: k } },
    el("td", {}, k + (notJudged.has(k) ? " (recorded, not judged)" : "")),
    el("td", {}, el("input", { type: "text", value: v, disabled: dis, dataset: { key: "label." + k },
      onchange: (e) => { const n = rows.map((r) => r.slice()); n[i][1] = e.target.value.trim(); save(n, "label field " + k); } })),
    el("td", { class: "mono" }, read[k] === undefined ? "-" : String(read[k])),
    el("td", {}, el("button", { class: "btn sm", disabled: dis,
      onclick: () => save(rows.filter((_, j) => j !== i), "label field " + k + " removed") }, "Remove"))));
  const free = LABEL_FIELDS.filter((k) => !rows.some(([x]) => x === k));
  const pick = sel(free.map((k) => [k, k]), free[0] || "", { disabled: dis || !free.length });
  const add = el("button", { class: "btn sm", disabled: dis || !free.length,
    onclick: () => { const k = pick.value; if (k) save([...rows, [k, read[k] === undefined ? "" : String(read[k])]], "label field " + k + " added"); } },
    "+ Add field");
  return section("Label fields", null, el("div", { class: "pf-label-fields" },
    el("div", { class: "pf-small" }, "What the label must read. Compare rule: capitals; spaces and - _ . / : ignored; " +
      "O=0, I=1, B=8, S=5 count as the same. Date, lot and serial are read and recorded, never judged."),
    el("table", { class: "pf-table" }, head, ...body), el("div", {}, pick, " ", add)));
}

function paramsSection(t, info, dis) {
  if (t.type === "label.read") {
    return el("div", {}, labelFieldsSection(t, dis), paramsSectionBase(t, info, dis));
  }
  return paramsSectionBase(t, info, dis);
}

function paramsSectionBase(t, info, dis) {
  const known = new Set((info.params || []).map((p) => p.name));
  const rows = (info.params || []).map((p) => withHelp(paramField(t, p, dis), "tool." + t.type, p.name));
  for (const k of Object.keys(t.params || {})) {
    if (!known.has(k)) rows.push(paramField(t, { name: k, type: "json", description: "Not in the engine catalogue for " + t.type }, dis));
  }
  return section("Detection parameters", null, rows.length ? el("div", { class: "pf-grid" }, rows) : el("div", { class: "pf-small" }, "This tool type has no parameters."));
}

// TIDYA (QA2 #29): a parameter without a catalogue label gets a readable one ("min_length_mm" -> "Min length (mm)")
const PARAM_UNIT = { mm: "mm", px: "px", pct: "%", deg: "deg", ms: "ms", s: "s", mm2: "mm²", px2: "px²" };
export function plainParam(name) {
  const parts = String(name || "").split("_").filter(Boolean);
  const unit = parts.length > 1 && PARAM_UNIT[parts[parts.length - 1]] ? PARAM_UNIT[parts.pop()] : "";
  const words = parts.join(" ");
  const s = words.charAt(0).toUpperCase() + words.slice(1);
  return unit ? s + " (" + unit + ")" : s;
}

function paramField(t, p, dis) {
  const ty = String(p.type || "").toLowerCase();
  const has = !!t.params && Object.prototype.hasOwnProperty.call(t.params, p.name);
  const cur = has ? t.params[p.name] : p.default;
  const key = "param." + p.name;
  const label = p.label || plainParam(p.name);
  const hint = p.description || null;
  const setv = (v) => upd(t.id, "parameter " + p.name, (x) => {
    x.params = x.params || {};
    if (v === undefined) delete x.params[p.name]; else x.params[p.name] = v;
  });
  let input;
  if (Array.isArray(p.choices) && p.choices.length) {
    input = sel(p.choices.map((c) => [JSON.stringify(c), String(c)]), JSON.stringify(cur === undefined ? null : cur),
      { disabled: dis, dataset: { key }, onchange: (e) => setv(JSON.parse(e.target.value)) });
  } else if (ty === "bool" || ty === "boolean") {
    return checkbox(label, !!cur, dis, key, (v) => setv(v), hint);
  } else if (["int", "integer", "float", "number", "double"].includes(ty)) {
    const isInt = ty === "int" || ty === "integer";
    input = numIn(has ? cur : null, (v) => {
      if (v === null) { setv(undefined); return; }
      if (isInt && !Number.isInteger(v)) { toast(label + " must be a whole number.", "error"); return; }
      if ((typeof p.min === "number" && v < p.min) || (typeof p.max === "number" && v > p.max)) {
        toast(label + " must be between " + (p.min ?? "-inf") + " and " + (p.max ?? "+inf") + ".", "error");
        return;
      }
      setv(v);
    }, { disabled: dis, dataset: { key }, step: isInt ? 1 : "any", min: p.min ?? null, max: p.max ?? null,
      placeholder: p.default === undefined || p.default === null ? "" : "default " + p.default });
  } else if (["str", "string", "text"].includes(ty)) {
    input = el("input", { type: "text", value: cur === undefined || cur === null ? "" : String(cur), disabled: dis, dataset: { key },
      onchange: (e) => setv(e.target.value) });
  } else {
    input = el("textarea", { rows: 2, class: "mono", disabled: dis, dataset: { key }, onchange: (e) => {
      const s = e.target.value.trim();
      if (!s) { setv(undefined); return; }
      let v;
      try { v = JSON.parse(s); } catch (err) { e.target.classList.add("invalid"); toast(label + ": not valid JSON (" + err.message + ")", "error"); return; }
      if (p.length && (!Array.isArray(v) || v.length !== p.length)) {
        e.target.classList.add("invalid");
        toast(label + ": expected a list of " + p.length + " values, e.g. " + JSON.stringify(p.default), "error");
        return;
      }
      e.target.classList.remove("invalid");
      setv(v);
    } }, cur === undefined ? "" : JSON.stringify(cur));
    return field(label, input, hint, true);
  }
  return field(label, input, hint);
}

function liveValue(t, name) {
  const res = resultFor(t.id);
  if (!res || !res.values || !(name in res.values)) return "-";
  const v = res.values[name];
  const c = (res.checks || []).find((x) => x.name === name);
  return el("span", { class: c && c.state === "ng" ? "s-ng" : c && c.state === "near" ? "s-warn" : "" },
    typeof v === "number" ? fmtNum(v, 3) : v === null ? "-" : String(v));
}

function liveBar(t, name) {
  const res = resultFor(t.id);
  const c = res && (res.checks || []).find((x) => x.name === name);
  return c ? valueBar(c) : "";
}

function limitsSection(t, info, dis) {
  const res = resultFor(t.id);
  const names = [];
  const add = (n) => { if (n && !names.includes(n)) names.push(n); };
  (info.values || []).filter((v) => v.numeric !== false).forEach((v) => add(v.name));
  Object.keys(t.limits || {}).forEach(add);
  if (res) Object.entries(res.values || {}).forEach(([k, v]) => { if (typeof v === "number") add(k); });
  if (!names.length) return section("Judged values and limits", null, el("div", { class: "pf-small" }, "This tool reports no numeric values."));
  const unitOf = (n) => { const v = (info.values || []).find((x) => x.name === n); return v ? v.unit || "" : ""; };
  const setLim = (label, fn) => upd(t.id, label, (x) => { x.limits = x.limits || {}; fn(x.limits); });
  const rows = names.map((n) => {
    const lim = (t.limits || {})[n];
    const judged = !!lim;
    return el("tr", {},
      el("td", {}, el("input", { type: "checkbox", checked: judged, disabled: dis, dataset: { key: "judge." + n },
        title: judged ? "Judged: the value must be inside the limits (click to stop judging)" : "Not judged (click to add limits)",
        onchange: (e) => setLim((e.target.checked ? "judge " : "stop judging ") + n, (L) => {
          if (e.target.checked) L[n] = { lo: null, hi: null, unit: unitOf(n) }; else delete L[n];
        }) })),
      el("td", { title: ((info.values || []).find((x) => x.name === n) || {}).description || n }, n),
      el("td", { class: "val", dataset: { liveVal: n } }, liveValue(t, n)),
      el("td", {}, numIn(lim ? lim.lo : null, (v) => setLim("limit " + n, (L) => { if (L[n]) L[n].lo = v; }),
        { disabled: dis || !judged, dataset: { key: "lo." + n }, placeholder: judged ? "none" : "" })),
      el("td", {}, numIn(lim ? lim.hi : null, (v) => setLim("limit " + n, (L) => { if (L[n]) L[n].hi = v; }),
        { disabled: dis || !judged, dataset: { key: "hi." + n }, placeholder: judged ? "none" : "" })),
      el("td", {}, el("input", { class: "unit", type: "text", value: lim ? lim.unit || "" : unitOf(n), disabled: dis || !judged, dataset: { key: "unit." + n },
        onchange: (e) => setLim("unit " + n, (L) => { if (L[n]) L[n].unit = e.target.value.trim(); }) })),
      el("td", { dataset: { liveBar: n }, style: { minWidth: "70px" } }, liveBar(t, n)));
  });
  return section("Judged values and limits", el("span", { class: "pf-small" }, "band = limits, mark = this image"),
    el("table", { class: "pf-limits" },
      el("thead", {}, el("tr", {}, el("th", {}, ""), el("th", {}, "Value"), el("th", {}, "Now"), el("th", {}, "Low"), el("th", {}, "High"), el("th", {}, "Unit"), el("th", {}, ""))),
      el("tbody", {}, rows)));
}

function reasonsSection(t, dis) {
  const reasons = t.reasons || [];
  const setR = (label, fn) => upd(t.id, label, (x) => { x.reasons = x.reasons || []; fn(x.reasons); });
  const nextCode = () => { const used = new Set(reasons.map((r) => r.code)); for (let c = 1; c <= 99; c++) if (!used.has(c)) return c; return null; };
  const rows = reasons.map((r, i) => el("tr", {},
    el("td", {}, numIn(r.code, (v) => {
      if (v === null || !Number.isInteger(v) || v < 1 || v > 99) { toast("Reason codes are whole numbers 1..99.", "error"); return; }
      setR("reason code", (R) => { R[i].code = v; });
    }, { disabled: dis, class: "code", step: 1, min: 1, max: 99, dataset: { key: "rc." + i } })),
    el("td", {}, el("input", { type: "text", value: r.text || "", disabled: dis, dataset: { key: "rt." + i }, placeholder: "What is wrong",
      onchange: (e) => setR("reason text", (R) => { R[i].text = e.target.value; }) })),
    el("td", {}, el("input", { type: "text", value: r.action || "", disabled: dis, dataset: { key: "ra." + i }, placeholder: "Corrective action for the operator",
      onchange: (e) => setR("reason action", (R) => { R[i].action = e.target.value; }) })),
    el("td", {}, el("button", { class: "btn sm", type: "button", disabled: dis, title: "Remove this reason",
      onclick: () => setR("remove reason", (R) => { R.splice(i, 1); }) }, "x"))));
  const addBtn = el("button", { class: "btn sm", type: "button", disabled: dis || nextCode() === null,
    onclick: () => setR("add reason", (R) => { R.push({ code: nextCode(), text: "", action: "" }); }) }, "+ Reason");
  return section("NG reasons", addBtn, reasons.length
    ? el("table", { class: "pf-limits pf-reasons" }, el("thead", {}, el("tr", {}, el("th", {}, "Code"), el("th", {}, "Reason"), el("th", {}, "Corrective action"), el("th", {}, ""))), el("tbody", {}, rows))
    : el("div", { class: "pf-small" }, "No reasons yet. The PLC receives check index x 100 + reason code; list what this tool can report and the action the operator should take."));
}

function liveSection(t) {
  const res = resultFor(t.id);
  if (!res) {
    return section("Last result", null, el("div", { class: "pf-small" }, !S.boot.engine.run ? "No engine on this server: results are unavailable."
      : S.images[S.role] ? "Not run yet." : "Pick an image to run."));
  }
  const kv = [el("span", { class: "k" }, "Status"), el("span", {}, badge(statusName(res, t) || res.status_name))];
  if (res.message) kv.push(el("span", { class: "k" }, "Message"), el("span", {}, res.message));
  if (res.action) kv.push(el("span", { class: "k" }, "Action"), el("span", {}, res.action));
  kv.push(el("span", { class: "k" }, "Time"), el("span", { class: "mono" }, fmtNum(res.time_ms, 2) + " ms"));
  if (res.pose) {
    kv.push(el("span", { class: "k" }, "Pose"), el("span", { class: "mono" }, "x " + fmtNum(res.pose.x, 2) + "  y " + fmtNum(res.pose.y, 2) +
      " px  " + fmtNum(res.pose.theta_deg, 2) + " deg  " + fmtNum(res.pose.px_per_mm, 3) + " px/mm"));
  }
  for (const [k, v] of Object.entries(res.values || {}).slice(0, 16)) {
    kv.push(el("span", { class: "k" }, k), el("span", { class: "mono" }, typeof v === "number" ? fmtNum(v, 4) : v === null ? "-"
      : typeof v === "object" ? JSON.stringify(v).slice(0, 120) : String(v)));
  }
  return section("Last result", null, el("div", { class: "kv" }, kv));
}
