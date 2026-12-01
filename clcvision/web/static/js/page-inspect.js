// Inspect workspace (lane MAP, 2026-11-25): pick a picture, draw round the part, map everything on it, identify it,
// compare it with its drawing, make a draft program. Left: source. Centre: picture (wheel zoom, drag pan, polygon).
// Right: Look for | Deep inspect | Results | Identify | Drawing | Make program. Long work runs as jobs (progress, Cancel).
// Deep link: /inspect?capture=<id>&tab=results|identify|program|look|deep|drawing
import { el, api, toast, fmtNum, progNo } from "/static/js/common.js";
import { can, needRole, button, act, mount, dialog } from "/static/js/ui.js";
import { devicePicker } from "/static/js/device-picker.js";

// the picture source as the same device chip as the Run screen (lane FIX item 11): present cameras first, live status
let srcPicker = null;

const KINDS = [["codes", "Codes"], ["labels", "Labels"], ["text", "Text"], ["outline", "Outline, tabs"], ["holes", "Holes, slots"],
  ["clips", "Clips, fasteners"], ["colors", "Colours"], ["edges", "Straight edges"], ["defects", "Surface marks"]];
// TIDYA h2: short tab words so the six tabs fit one row at 1366 and 1920 ("Make program" sat alone on a second row);
// the full name is the tooltip
const TABS = [["look", "Look for"], ["deep", "Deep", "Deep inspect"], ["results", "Results"], ["identify", "Identify"], ["drawing", "Drawing"],
  ["program", "Program", "Make program"]];
// TIDYA h2 (QA3-A #16): plain words for the tool types of the Make program list (the raw type is not shown)
const TOOL_WORD = { "quality.image": "Image quality gate", "locate.pattern": "Pattern locator", "code.find": "Code / label check",
  "presence.pattern_count": "Pattern count", "presence.area": "Area check", "color.id": "Colour check", "color.delta_e": "Colour check",
  "compare.template": "Template compare", "measure.edge": "Edge measure", "ocr.read": "Text check" };
const toolWord = (t) => TOOL_WORD[t] || (String(t || "").startsWith("surface.") ? "Surface check" : "Check");
// TIDYA h2 (QA2 #22): a left-out check named in plain words, with a readable reason (no engine status words); on a
// picture without a scale the engine's "mm" values are pixels
const DROP_NAME = { clip_model: "Clip template", clip_count: "Clip count", outline: "Outline compare", surface: "Surface defects",
  locator: "Locator", quality: "Image quality gate" };
function dropName(d) {
  if (d.name) return d.name;
  const id = String(d.id || "");
  const m = id.match(/^hole_(\d+)_dia$/);
  if (m) return "Hole " + m[1] + " diameter";
  return DROP_NAME[id] || (id ? id[0].toUpperCase() + id.slice(1).replace(/_/g, " ") : "A check");
}
function plainWhy(why, scaled) {
  let s = String(why || "").trim();
  s = s.replace(/^did not pass on the source picture:\s*/i, "failed on its own picture: ");
  s = s.replace(/\b(ERROR|ERR|NG|NOT_EVALUATED)\s+/g, "");
  s = s.replace(/(\w[\w ]*?) out of limits: \w+ = ([\d.]+) outside <= ([\d.]+)/i, (x, what, n, hi) => +n + " found, at most " + +hi + " allowed");
  s = s.replace(/(\w[\w ]*?) out of limits: \w+ = ([\d.]+) outside >= ([\d.]+)/i, (x, what, n, lo) => +n + " found, at least " + +lo + " needed");
  s = s.replace(/\s+-\s+/g, ": ").replace(/ at the [a-z ]+ \(\d+, \d+ px\)/g, "");
  if (!scaled) s = s.replace(/(\d) ?mm(2|\u00b2)\b/g, "$1 px\u00b2").replace(/(\d) ?mm\b/g, "$1 px");
  return s.length > 160 ? s.slice(0, 159) + "..." : s;
}
const TYPE_VAR = { code: "--accent", label: "--text", text: "--muted", clip: "--ok", tab: "--info", fastener: "--warn", hole: "--fault",
  slot: "--fault", edge: "--link", color: "--faint", scratch: "--ng", spot: "--ng", dent: "--ng", stain: "--ng", mark: "--idle", other: "--idle",
  possible: "--idle" };
const TYPE_WORD = { code: "Codes", label: "Labels", text: "Text", clip: "Clips", tab: "Tabs", fastener: "Fasteners", hole: "Holes", slot: "Slots",
  edge: "Straight edges", color: "Colour regions", scratch: "Scratches", spot: "Spots", dent: "Dents", stain: "Stains", mark: "Other marks", other: "Other",
  possible: "Possible marks - not judged" };
const ORDER = Object.keys(TYPE_WORD);
// lane CAM2: surface marks found without a taught good-part reference are possible marks, not judged (grey, own group)
const groupOf = (f) => (f.details && f.details.judged === false ? "possible" : f.type);
const qs = new URLSearchParams(location.search);
const S = { caps: [], cameras: [], ptz: null, history: [], cap: null, img: null, imgScale: 1, poly: [], closed: false, mode: "pan",
  view: { k: 1, x: 0, y: 0 }, pm: null, sel: null, hidden: new Set(["mark", "edge", "color"]), tab: qs.get("tab") || "look",
  kinds: new Set(KINDS.map((k) => k[0])), sens: 0.5, readText: true, job: null, ident: null, plan: null, planSel: null, made: null,
  drawings: undefined, drawSel: "", compare: null, deep: { detail: "fine", est: null } };
const root = document.getElementById("root");
const $ = (id) => document.getElementById(id);
const cssVar = (v) => getComputedStyle(document.body).getPropertyValue(v).trim() || "#888";
const colourOf = (t) => cssVar(TYPE_VAR[t] || "--idle");
// QA3: pictures saved before the rename keep the internal word in their stored title ("Scour of ...")
const capTitle = (c) => String((c && (c.title || c.id)) || "").replace(/^Scour of /, "Deep inspect of ");
const prevUrl = (id, w) => "/api/inspect/captures/" + encodeURIComponent(id) + "/preview.jpg?w=" + w;
const short = (s, n) => { s = String(s || ""); return s.length > n ? s.slice(0, n - 1) + "..." : s; };

// ------------------------------------------------------------------ layout
function layout() {
  mount(root,
    el("section", { class: "ins-col", id: "left" }, el("div", { class: "ins-scroll", id: "left-body" })),
    el("section", { class: "ins-centre" },
      el("div", { class: "ins-tools", id: "tools" }),
      el("div", { class: "ins-view pan", id: "view" }, el("canvas", { id: "cv" }), el("div", { class: "ins-hint", id: "hint", hidden: true }),
        el("div", { class: "ins-empty", id: "empty" }, "Pick a picture on the left: take one with a camera, upload one, or reuse a recent one.")),
      el("div", { class: "ins-job", id: "job", hidden: true })),
    el("section", { class: "ins-col", id: "right" }, el("div", { class: "ins-tabs", id: "tabs" }), el("div", { class: "ins-scroll", id: "tab-body" })));
  wireCanvas();
  new ResizeObserver(() => draw()).observe($("view"));
}

// ------------------------------------------------------------------ left: sources
async function loadSources() {
  const [caps, cams, ptz, hist] = await Promise.allSettled([
    api("GET", "/api/inspect/captures?limit=40", undefined, { quiet: true }),
    api("GET", "/api/cameras", undefined, { quiet: true }),
    api("GET", "/api/ptz/cameras", undefined, { quiet: true }),
    api("GET", "/api/results?limit=8", undefined, { quiet: true })]);
  S.caps = caps.status === "fulfilled" ? (caps.value.items || []) : [];
  const rows = cams.status === "fulfilled" ? (cams.value.cameras || []) : [];
  S.cameras = rows.map((c) => { const idn = c.identity || c; const role = c.binding && c.binding.role;
    return { serial: idn.serial || c.id, name: (role ? role + " - " : "") + (idn.user_id || idn.name || idn.serial || "camera") }; }).filter((c) => c.serial);
  S.ptz = ptz.status === "fulfilled" ? (Array.isArray(ptz.value) ? ptz.value : ptz.value.cameras || []) : null;
  const h = hist.status === "fulfilled" ? hist.value : null;
  S.history = Array.isArray(h) ? h : (h && (h.items || h.results)) || [];
  renderLeft();
}

function renderLeft() {
  if (!srcPicker) srcPicker = devicePicker({ role: "main", mode: "source", onPick: (d) => { S.source = d.serial; } });
  const camSel = srcPicker.el;
  const take = button("Take picture", (e) => act(e.currentTarget, async () => {
    const serial = S.source || srcPicker.serial || (S.cameras[0] && S.cameras[0].serial);
    if (!serial) throw new Error("Connect a camera first (Cameras page).");
    const m = await api("POST", "/api/inspect/captures/from-camera", { serial });
    await openCapture(m.id || m.capture_id || (m.capture && m.capture.id)); loadSources();
  }), { kind: "primary", disabled: !S.cameras.length || !can("technician") });
  const ptzCams = (S.ptz || []).filter((c) => c.ptz);
  const pano = ptzCams.length ? button("PTZ panorama", (e) => panorama(e.currentTarget, ptzCams[0].serial), { disabled: !can("technician") || !!S.job }) : null;
  const file = el("input", { type: "file", accept: "image/*", id: "up", hidden: true, onchange: async (e) => {
    const f = e.target.files[0]; if (!f) return;
    const fd = new FormData(); fd.append("file", f); fd.append("title", f.name);
    try { const m = await api("POST", "/api/inspect/captures/upload", fd); await openCapture(m.id); loadSources(); } catch { /* toast shown */ }
    e.target.value = "";
  } });
  const up = button("Upload picture", () => file.click(), { disabled: !can("technician") });
  const caps = el("div", { class: "ins-caps" }, S.caps.length ? S.caps.map((c) => el("button", { class: "ins-cap" + (S.cap && S.cap.id === c.id ? " sel" : ""),
    title: capTitle(c) + " - " + c.width + " x " + c.height, onclick: () => openCapture(c.id) },
    el("img", { src: prevUrl(c.id, 200), alt: "", loading: "lazy" }), el("span", { class: "ins-cap-k" }, c.kind),
    el("span", { class: "ins-cap-t" }, capTitle(c)))) : el("div", { class: "ins-note" }, "No pictures yet."));
  const hist = S.history.slice(0, 8).map((r) => {
    const id = r.inspection_id || r.id;
    return button((r.program_number || r.program ? progNo(r.program_number || r.program) : "No.?") + " - " + short(r.total_name || r.total_status || (typeof r.total === "string" ? r.total : ""), 10) + " #" + id, (e) => act(e.currentTarget, async () => {
      const m = await api("POST", "/api/inspect/captures/from-result", { inspection_id: id });
      await openCapture(m.id); loadSources();
    }), { kind: "sm", disabled: !can("technician") });
  });
  mount($("left-body"),
    el("div", { class: "ins-sec" }, el("h3", {}, "Camera"), el("div", { class: "ins-row" }, camSel), el("div", { class: "ins-row" }, take, pano),
      ptzCams.length ? null : el("div", { class: "ins-note" }, S.ptz === null ? "PTZ panorama: not available in this build." : "No PTZ camera connected.")),
    el("div", { class: "ins-sec" }, el("h3", {}, "Upload"), el("div", { class: "ins-row" }, up, file)),
    el("div", { class: "ins-sec" }, el("h3", {}, "Recent pictures"), caps),
    el("div", { class: "ins-sec ins-hist" }, el("h3", {}, "From the image history"), hist.length ? hist : el("div", { class: "ins-note" }, "No inspections yet.")));
}

// TIDYA h2 (QA3-A #21): "PTZ panorama" always swept the whole range (70 pictures, 2-3 min) without a word. It now asks
// first: around the current view (about 3 x 3 pictures, the default) or the full range; the job line then says how many
// pictures and about how long (about 2 s a picture on this station).
const PANO_S = 2;
const aboutTime = (s) => (s < 90 ? "about " + Math.round(s) + " s" : "about " + Math.round(s / 60) + " min");
function panoramaChoice(n = {}) {
  // TIDYA: exact counts from POST .../panorama {plan_only} when the camera answers; typical counts otherwise
  const aroundText = n.around ? n.around + " pictures centred on where the camera looks now, " + aboutTime(n.around * PANO_S) + "."
    : "about 9 pictures centred on where the camera looks now, " + aboutTime(9 * PANO_S) + ".";
  const fullText = n.full ? "everything the camera can reach, " + n.full + " pictures, " + aboutTime(n.full * PANO_S) + "."
    : "everything the camera can reach, often 60 to 90 pictures, about 2 to 3 min.";
  return new Promise((resolve) => {
    let pick = null;
    const around = el("button", { class: "btn primary", type: "button" }, "Around the current view");
    const full = el("button", { class: "btn", type: "button" }, "Full range");
    const no = el("button", { class: "btn", type: "button" }, "Cancel");
    const body = el("div", { class: "ins-pano-q" },
      el("p", {}, el("strong", {}, "Around the current view: "), aroundText),
      el("p", {}, el("strong", {}, "Full range: "), fullText),
      el("p", { class: "small muted" }, "The camera moves while it runs. Cancel stops it and the camera goes back to where it started."));
    const dlg = dialog("PTZ panorama", body, [no, full, around]);
    dlg.classList.add("confirm");
    around.addEventListener("click", () => { pick = "around"; dlg.close(); });
    full.addEventListener("click", () => { pick = "full"; dlg.close(); });
    no.addEventListener("click", () => dlg.close());
    dlg.addEventListener("close", () => resolve(pick));
    around.focus();
  });
}
async function panoramaCounts(serial) {
  const url = "/api/ptz/" + encodeURIComponent(serial) + "/panorama";
  const one = (body) => api("POST", url, { ...body, plan_only: true }, { quiet: true }).then((r) => Number(r.pictures) || 0).catch(() => 0);
  const [around, full] = await Promise.all([one({ around: true }), one({})]);
  return { around, full };
}
async function panorama(btn, serial) {
  const pick = await panoramaChoice(await panoramaCounts(serial));
  if (!pick) return;
  await act(btn, async () => {
    const r = await api("POST", "/api/ptz/" + encodeURIComponent(serial) + "/panorama", pick === "around" ? { around: true } : {});
    const n = Number(r.pictures) || 0;
    const label = "Panorama" + (n ? " (" + n + " pictures, " + aboutTime(n * PANO_S) + ")" : "");
    watchJob(r.job_id || (r.job && r.job.id), label, async (res) => { if (res && res.capture_id) { await openCapture(res.capture_id); loadSources(); } });
  });
}

// ------------------------------------------------------------------ open a capture
async function openCapture(id) {
  if (!id) return;
  const meta = await api("GET", "/api/inspect/captures/" + encodeURIComponent(id));
  S.cap = meta; S.pm = null; S.sel = null; S.ident = null; S.plan = null; S.made = null; S.compare = null; S.compareFor = null; S.poly = []; S.closed = false;
  S.deep.est = null; S.tiles = []; S.tilePlan = []; S.zoomAdvice = null;
  const w = Math.min(meta.width, 2600);
  const img = new Image();
  img.onload = () => { S.img = img; S.imgScale = meta.width / img.naturalWidth; fit(); draw(); if (S.tab === "results") renderTab(); };
  img.src = prevUrl(id, w);
  history.replaceState(null, "", "/inspect?capture=" + encodeURIComponent(id) + "&tab=" + S.tab);
  try { if (!JSON.stringify(meta.artifacts || []).includes("partmap.json")) throw new Error("no part map yet");   // no 404 in the console
    S.pm = await api("GET", "/api/inspect/captures/" + encodeURIComponent(id) + "/partmap", undefined, { quiet: true });
    S.ident = S.pm.identify || null;
    if (S.pm.region) { S.poly = S.pm.region.map((p) => [p[0], p[1]]); S.closed = true; }
  } catch { S.pm = null; }
  $("empty").hidden = true;
  renderLeft(); renderTools(); renderTab(); draw();
}

// ------------------------------------------------------------------ canvas: zoom, pan, polygon
function fit() {
  if (!S.cap) return;
  const v = $("view"); const W = v.clientWidth, H = v.clientHeight;
  const k = Math.min(W / S.cap.width, H / S.cap.height) * 0.98;
  S.view = { k, x: (W - S.cap.width * k) / 2, y: (H - S.cap.height * k) / 2 };
}
const toScreen = (p) => [p[0] * S.view.k + S.view.x, p[1] * S.view.k + S.view.y];
const toImage = (x, y) => [(x - S.view.x) / S.view.k, (y - S.view.y) / S.view.k];

function draw() {
  const cv = $("cv"); if (!cv) return;
  const v = $("view"); const dpr = window.devicePixelRatio || 1;
  cv.width = v.clientWidth * dpr; cv.height = v.clientHeight * dpr;
  const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, v.clientWidth, v.clientHeight);
  if (!S.img || !S.cap) return;
  g.imageSmoothingEnabled = S.view.k < 2;
  g.drawImage(S.img, S.view.x, S.view.y, S.cap.width * S.view.k, S.cap.height * S.view.k);
  const path = (pts, close) => { g.beginPath(); pts.forEach((p, i) => { const q = toScreen(p); if (i) g.lineTo(q[0], q[1]); else g.moveTo(q[0], q[1]); }); if (close) g.closePath(); };
  if (S.pm) {
    if (S.pm.outline && !S.hidden.has("outline")) { g.lineWidth = 2; g.strokeStyle = cssVar("--warn"); g.setLineDash([6, 4]); path(S.pm.outline, true); g.stroke(); g.setLineDash([]); }
    for (const f of S.pm.features) {
      if (S.hidden.has(groupOf(f)) && S.sel !== f.id) continue;
      const sel = S.sel === f.id; g.lineWidth = sel ? 3 : (f.confidence >= 0.5 ? 2 : 1);
      g.strokeStyle = sel ? cssVar("--focus") : colourOf(groupOf(f));
      path(f.polygon, f.polygon.length > 2); g.stroke();
      if (sel || S.view.k > 0.35) { const q = toScreen(f.polygon[0]); g.font = "11px " + cssVar("--font"); g.fillStyle = g.strokeStyle; g.fillText(f.id, q[0] + 2, q[1] - 3); }
    }
    // clip sites of the identified drawing: found (ok), missing (ng), hidden / not in view (dashed)
    const radius = {}; for (const s of (S.ident && S.ident.clip_sites) || []) radius[s.id] = s.radius;
    for (const s of S.pm.clip_sites || []) {
      if (!s.center) continue;
      const q = toScreen(s.center); const r = Math.max(8, (radius[s.id] || 30) * S.view.k);
      g.lineWidth = 2; g.strokeStyle = s.status === "found" ? cssVar("--ok") : s.status === "missing" ? cssVar("--ng") : cssVar("--faint");
      g.setLineDash(s.status === "found" || s.status === "missing" ? [] : [4, 3]);
      g.beginPath(); g.arc(q[0], q[1], r, 0, 2 * Math.PI); g.stroke(); g.setLineDash([]);
      g.font = "11px " + cssVar("--font"); g.fillStyle = g.strokeStyle; g.fillText(s.id + " " + s.status, q[0] + r + 3, q[1] + 4);
    }
  }
  // deep inspect: planned tiles (faint) and the tiles taken so far (numbered), on the overview
  if (S.tilePlan && S.tilePlan.length) { g.lineWidth = 1; g.strokeStyle = "rgba(140,140,140,0.6)"; g.setLineDash([3, 3]); for (const o of S.tilePlan) { if (o && o.length > 2) { path(o, true); g.stroke(); } } g.setLineDash([]); }
  for (const t of S.tiles || []) {
    if (!t.outline || t.outline.length < 3) continue;
    g.lineWidth = 2; g.strokeStyle = cssVar("--ok"); g.fillStyle = "rgba(46,160,67,0.10)"; path(t.outline, true); g.fill(); g.stroke();
    const q = toScreen(t.outline[0]); g.font = "11px " + cssVar("--font"); g.fillStyle = cssVar("--ok"); g.fillText(String(t.tile + 1), q[0] + 3, q[1] + 12);
  }
  if (S.poly.length) {
    g.lineWidth = 2; g.strokeStyle = cssVar("--accent"); path(S.poly, S.closed); g.stroke();
    if (S.closed) { g.fillStyle = "rgba(59,143,232,0.06)"; g.fill(); }
    for (const p of S.poly) { const q = toScreen(p); g.fillStyle = cssVar("--accent"); g.fillRect(q[0] - 4, q[1] - 4, 8, 8); }
  }
}

function wireCanvas() {
  const v = $("view"); const cv = $("cv");
  let drag = null;
  cv.addEventListener("wheel", (e) => {
    if (!S.cap) return; e.preventDefault();
    const r = cv.getBoundingClientRect(); const mx = e.clientX - r.left, my = e.clientY - r.top;
    const [ix, iy] = toImage(mx, my); const f = Math.exp(-e.deltaY * 0.0015);
    S.view.k = Math.max(0.02, Math.min(16, S.view.k * f)); S.view.x = mx - ix * S.view.k; S.view.y = my - iy * S.view.k; draw();
  }, { passive: false });
  cv.addEventListener("mousedown", (e) => {
    if (!S.cap) return;
    const r = cv.getBoundingClientRect(); const mx = e.clientX - r.left, my = e.clientY - r.top;
    const corner = S.poly.findIndex((p) => { const q = toScreen(p); return Math.abs(q[0] - mx) < 7 && Math.abs(q[1] - my) < 7; });
    if (S.mode === "draw" && e.button === 0 && corner >= 0 && S.closed) { drag = { corner }; return; }
    if (S.mode === "draw" && e.button === 0 && !S.closed) { S.poly.push(toImage(mx, my).map((x) => Math.round(x))); draw(); hint(); return; }
    drag = { pan: true, sx: e.clientX, sy: e.clientY, x: S.view.x, y: S.view.y, moved: false };
  });
  window.addEventListener("mousemove", (e) => {
    if (!drag) return;
    if (drag.corner !== undefined) { const r = cv.getBoundingClientRect(); S.poly[drag.corner] = toImage(e.clientX - r.left, e.clientY - r.top).map((x) => Math.round(x)); draw(); return; }
    drag.moved = drag.moved || Math.abs(e.clientX - drag.sx) + Math.abs(e.clientY - drag.sy) > 3;
    S.view.x = drag.x + e.clientX - drag.sx; S.view.y = drag.y + e.clientY - drag.sy; draw();
  });
  window.addEventListener("mouseup", (e) => {
    if (drag && drag.pan && !drag.moved && S.pm && S.mode === "pan") {
      const r = cv.getBoundingClientRect(); const p = toImage(e.clientX - r.left, e.clientY - r.top);
      const hit = S.pm.features.filter((f) => !S.hidden.has(f.type) && f.polygon.length > 2 && inside(p, f.polygon));
      if (hit.length) { hit.sort((a, b) => area(a.polygon) - area(b.polygon)); select(hit[0].id, false); }
    }
    drag = null;
  });
  cv.addEventListener("dblclick", (e) => {
    if (S.mode !== "draw" || S.closed) return;
    if (S.poly.length > 3) S.poly.pop();    // the second click of the double-click added a point
    if (S.poly.length >= 3) { S.closed = true; setMode("pan"); }
    draw(); hint();
  });
  window.addEventListener("keydown", (e) => {
    if (e.target && ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) return;
    if (e.key === "Escape" && S.mode === "draw") { if (!S.closed) S.poly = []; setMode("pan"); draw(); }
    if (e.key === "Enter" && S.mode === "draw" && S.poly.length >= 3) { S.closed = true; setMode("pan"); draw(); }
  });
}
const inside = (p, poly) => { let c = false; for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) { const a = poly[i], b = poly[j];
  if ((a[1] > p[1]) !== (b[1] > p[1]) && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]) c = !c; } return c; };
const area = (poly) => { let s = 0; for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) s += (poly[j][0] + poly[i][0]) * (poly[j][1] - poly[i][1]); return Math.abs(s / 2); };

function setMode(m) { S.mode = m; $("view").className = "ins-view " + m; renderTools(); hint(); }
function hint() {
  const h = $("hint"); if (!h) return;
  let t = "";
  if (S.mode === "draw") t = S.closed ? "Drag a corner to move it. Esc when done." : "Click the corners round the part; double-click (or Enter) to close. Esc cancels.";
  h.hidden = !t; h.textContent = t;
}

function renderTools() {
  if (!S.cap) { mount($("tools"), el("span", { class: "muted small" }, "No picture")); return; }
  const seg = el("span", { class: "seg" },
    el("button", { class: S.mode === "pan" ? "on" : "", onclick: () => setMode("pan"), title: "Drag to move, wheel to zoom, click a feature to select it" }, "Move"),
    el("button", { class: S.mode === "draw" ? "on" : "", onclick: () => { if (S.closed) { S.poly = []; S.closed = false; } setMode("draw"); draw(); },
      title: "Draw a polygon round the part" }, "Draw area"));
  mount($("tools"), seg,
    button("Whole picture", () => { S.poly = []; S.closed = false; setMode("pan"); draw(); }, { kind: "sm" }),
    button("Fit", () => { fit(); draw(); }, { kind: "sm" }),
    el("span", { class: "grow" }),
    // TIDYA h2 (QA3-A #16): the title gives way (ellipsis, full text as tooltip) so "Analyse again" stays on the row at 1366
    el("span", { class: "muted small ins-title", title: capTitle(S.cap) + " - " + S.cap.width + " x " + S.cap.height }, capTitle(S.cap) + " - " + S.cap.width + " x " + S.cap.height + (S.cap.px_per_mm ? " - " + fmtNum(S.cap.px_per_mm, 2) + " px/mm" : "")),
    button(S.pm ? "Analyse again" : "Analyse", (e) => analyse(e.currentTarget), { kind: "primary", disabled: !can("technician") || !!S.job, title: can("technician") ? "" : needRole("technician") }));
}

// ------------------------------------------------------------------ jobs
function watchJob(id, label, onDone, onPartial) {
  if (!id) return;
  let since = 0;
  let failedPolls = 0;
  const started = performance.now();
  S.job = { id, label }; renderTools();
  const box = $("job"); box.hidden = false; box.className = "ins-job";
  const bar = el("i"); const txt = el("span", {}, label + ": starting");
  const cancel = button("Cancel", async () => { try { await api("POST", "/api/jobs/" + encodeURIComponent(id) + "/cancel", {}); txt.textContent = "Cancelling... (finishes the current step)"; } catch { /* shown */ } }, { kind: "sm" });
  mount(box, el("strong", {}, label), el("span", { class: "bar" }, bar), txt, cancel);
  const tick = async () => {
    let j;
    try {
      j = await api("GET", "/api/jobs/" + encodeURIComponent(id) + "?partial_since=" + since, undefined, { quiet: true, timeoutMs: 2500 });
      failedPolls = 0;
    } catch (error) {
      if (error.status !== 404 && ++failedPolls < 3) {
        txt.textContent = "Reconnecting to the inspection job…";
        setTimeout(tick, 750);
      } else {
        S.job = null; renderTools(); cancel.remove(); box.className = "ins-job err";
        txt.textContent = error.status === 404 ? "This job is no longer available. Check the station before retrying."
          : "The station stopped reporting progress. This does not cancel the job; check before retrying.";
      }
      return;
    }
    if (onPartial && j.partial && j.partial.length) { since = j.partial_next || since + j.partial.length; onPartial(j.partial, j); }
    bar.style.width = Math.round((j.progress || 0) * 100) + "%";
    txt.textContent = j.cancel_requested && j.state === "running" ? "Cancelling... (finishes the current step)" : (j.text || j.state) + " · " + Math.round((performance.now() - started) / 1000) + " s";
    if (["done", "error", "cancelled", "failed"].includes(j.state)) {
      S.job = null; renderTools(); cancel.remove();
      if (j.state === "done") { box.className = "ins-job done"; bar.style.width = "100%"; txt.textContent = label + " finished"; await onDone(j.result); setTimeout(() => { if (!S.job) box.hidden = true; }, 2500); }
      else if (j.state === "cancelled") { box.className = "ins-job"; txt.textContent = label + " cancelled."; setTimeout(() => { if (!S.job) box.hidden = true; }, 4000); }
      else { box.className = "ins-job err"; const er = j.error || {}; txt.textContent = (er.message || j.state) + (er.action ? " - " + er.action : ""); }
      return;
    }
    setTimeout(tick, 350);
  };
  tick();
}

async function analyse(btn) {
  if (!S.cap) return;
  if (S.mode === "draw" && !S.closed && S.poly.length) { toast("Close the area first: double-click the last corner.", "error"); return; }
  if (!S.kinds.size) { toast("Tick at least one thing to look for.", "error"); return; }   // QA3: it analysed everything without a word
  const body = { capture_id: S.cap.id, polygon: S.closed && S.poly.length >= 3 ? S.poly : null,
    options: { kinds: [...S.kinds], sensitivity: S.sens, read_text: S.readText } };
  await act(btn, async () => {
    const r = await api("POST", "/api/inspect/analyze", body);
    watchJob(r.job_id, "Analyse", async () => {
      S.pm = await api("GET", "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/partmap");
      S.ident = S.pm.identify || null; S.plan = null; S.sel = null; S.tab = "results"; renderTabs(); renderTab(); draw();
      if (!S.pm.outline) toast("No clear part outline here: press Draw area, click round the part and analyse again.", "error");
    });
  });
}

// ------------------------------------------------------------------ right tabs
function tabEnabled(t) { if (t === "program") return can("engineer"); return true; }
function renderTabs() {
  mount($("tabs"), TABS.map(([k, label, full]) => el("button", { class: S.tab === k ? "on" : "", disabled: !tabEnabled(k),
    title: tabEnabled(k) ? (full || "") : needRole("engineer"), "aria-label": full || null, onclick: () => { S.tab = k; renderTabs(); renderTab();
      if (S.cap) history.replaceState(null, "", "/inspect?capture=" + encodeURIComponent(S.cap.id) + "&tab=" + k); } }, label)));
}
function renderTab() {
  const body = $("tab-body"); if (!body) return;
  const mount = (target, ...nodes) => target.replaceChildren(el("div", {}, nodes));
  if (S.tab === "look") return mount(body, lookTab());
  if (S.tab === "deep") return mount(body, deepTab());
  if (S.tab === "results") return mount(body, resultsTab());
  if (S.tab === "identify") return mount(body, identifyTab());
  // TIDYA h2: the compare of THIS picture is looked up whenever the picture changed (a deep link to the Drawing tab, or a
  // new picture with the tab open, showed no result although the picture had one)
  if (S.tab === "drawing") { mount(body, drawingTab()); if (S.drawings === undefined || (S.cap && S.compareFor !== S.cap.id)) loadDrawings(); return; }
  if (S.tab === "program") { mount(body, programTab()); if (S.cap && S.pm && !S.plan) loadPlan(); return; }
}

function lookTab() {
  const kinds = el("div", { class: "ins-kinds" }, KINDS.map(([k, label]) => el("label", {},
    el("input", { type: "checkbox", checked: S.kinds.has(k), onchange: (e) => { if (e.target.checked) S.kinds.add(k); else S.kinds.delete(k); } }), label)));
  const sens = el("input", { type: "range", min: 0, max: 1, step: 0.05, value: S.sens, oninput: (e) => { S.sens = +e.target.value; $("sensv").textContent = fmtNum(S.sens, 2); } });
  const scale = el("input", { type: "number", min: 0, step: 0.01, value: S.cap && S.cap.px_per_mm ? S.cap.px_per_mm : "", placeholder: "px per mm", id: "ppm" });
  return [
    el("div", { class: "ins-sec" }, el("h3", {}, "What to look for"), kinds),
    el("div", { class: "ins-sec" }, el("h3", {}, "Sensitivity"), el("div", { class: "ins-row" }, sens, el("span", { id: "sensv" }, fmtNum(S.sens, 2))),
      el("div", { class: "ins-note" }, "Higher finds fainter holes, clips and marks (and more false ones).")),
    el("div", { class: "ins-sec" }, el("label", { class: "ins-check" }, el("input", { type: "checkbox", checked: S.readText, onchange: (e) => { S.readText = e.target.checked; } }), "Read the text on labels")),
    el("div", { class: "ins-sec" }, el("h3", {}, "Scale"), el("div", { class: "ins-row" }, scale,
      button("Set", (e) => act(e.currentTarget, async () => {
        if (!S.cap) throw new Error("Pick a picture first.");
        const v = parseFloat($("ppm").value); if (!(v > 0)) throw new Error("Type the scale in pixels per millimetre (for example 4.2).");
        S.cap = await api("POST", "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/update", { px_per_mm: v }); renderTools();
      }, "Scale saved: analyse again for sizes in mm"), { kind: "sm", disabled: !can("technician") })),
      el("div", { class: "ins-note" }, "With a scale every size is in millimetres; without it, in pixels.")),
    el("div", { class: "ins-sec" }, button(S.pm ? "Analyse again" : "Analyse", (e) => analyse(e.currentTarget), { kind: "primary", disabled: !S.cap || !can("technician") }),
      el("div", { class: "ins-note" }, S.closed && S.poly.length >= 3 ? "Inside the drawn area (" + S.poly.length + " corners)." : "The whole picture (draw an area for a better outline).")),
  ];
}

function deepTab() {
  const out = [el("div", { class: "ins-sec" }, el("h3", {}, "Deep inspect"),
    el("div", { class: "ins-note" }, "A PTZ camera zooms in tile by tile over the drawn area and stitches one sharp, high-detail picture; the part map then runs on it."))];
  const ptzFrame = S.cap && S.cap.source && S.cap.source.frame_meta && S.cap.source.frame_meta.ptz;
  const serial = S.cap && (S.cap.source && (S.cap.source.serial || S.cap.source.camera));
  const ptzCam = (S.ptz || []).find((c) => c.ptz && (!serial || c.serial === serial));
  let why = "";
  if (S.ptz === null) why = "Deep inspect is not available in this build.";
  else if (!S.cap) why = "Pick a picture of a PTZ camera first.";
  else if (S.cap.kind === "mosaic") why = "This is already a deep-inspect picture (a stitched mosaic): press Analyse to map it.";
  // TIDYA h2 (QA3-A #16): an uploaded picture is not "from a fixed camera"
  else if (!(ptzFrame || (S.cap.kind === "panorama")) || !ptzCam) why = S.cap.kind === "upload" || !serial
    ? "This picture was not taken with a PTZ camera: Deep inspect needs one. Analyse uses the full-resolution picture."
    : "This picture is from a fixed camera: Deep inspect needs a PTZ camera. Analyse uses the full-resolution picture.";
  else if (!(S.closed && S.poly.length >= 3)) why = "Draw the area to inspect first.";
  const detail = el("select", { onchange: (e) => { S.deep.detail = e.target.value; } },
    [["fine", "Fine (faster)"], ["finest", "Finest (slower)"]].map(([v, l]) => el("option", { value: v, selected: S.deep.detail === v }, l)));
  out.push(el("div", { class: "ins-sec" }, el("h3", {}, "Detail"), el("div", { class: "ins-row" }, detail),
    button("Start deep inspect", (e) => act(e.currentTarget, async () => {
      const r = await api("POST", "/api/inspect/scour", { serial: ptzCam.serial, capture_id: S.cap.id, polygon: S.poly, detail: S.deep.detail, overlap: 0.25, focus: "auto" });
      S.deep.est = r.estimate || null; renderTab();
      S.tiles = []; S.tilesOf = (r.estimate && r.estimate.tiles) || 0; S.tilePlan = (r.plan && r.plan.outlines) || []; draw();
      watchJob(r.job_id || (r.job && r.job.id), "Deep inspect", async (res) => {
        S.tiles = []; S.tilePlan = [];
        if (!(res && res.capture_id)) return;
        await openCapture(res.capture_id); loadSources();            // the stitched mosaic
        const poly = S.cap && S.cap.extra && S.cap.extra.polygon;
        if (poly && poly.length >= 3) { S.poly = poly.map((p) => [p[0], p[1]]); S.closed = true; draw(); }
        toast("Mosaic of " + res.tiles + " tiles ready: mapping it now", "ok");
        await analyse(null);                                       // the part map of the mosaic
      }, (items) => { for (const t of items) S.tiles.push(t); draw(); renderTab(); });
    }), { kind: "primary", disabled: !!why || !can("technician") || !!S.job }),
    why ? el("div", { class: "ins-warn" }, why) : null,
    S.deep.est ? el("div", { class: "ins-note" }, "Estimate: " + S.deep.est.tiles + " tiles, about " + Math.round(S.deep.est.seconds) + " s.") : null,
    S.tiles && S.tiles.length ? el("div", { class: "ins-tiles" }, S.tiles.map((t) => el("span", { class: "ins-tile" + (t.sharpness != null && t.sharpness < 0.5 ? " soft" : ""),
      title: "Tile " + (t.tile + 1) + ": row " + t.row + ", column " + t.col + ", sharpness " + t.sharpness + (t.retried ? ", refocused" : "") }, String(t.tile + 1)))) : null));
  return out;
}

function cropCanvas(f) {
  const c = el("canvas", { width: 88, height: 64 });
  if (!S.img || !S.cap) return c;
  const xs = f.polygon.map((p) => p[0]), ys = f.polygon.map((p) => p[1]);
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pad = Math.max(6, 0.25 * Math.max(x1 - x0, y1 - y0)); x0 -= pad; y0 -= pad; x1 += pad; y1 += pad;
  const s = 1 / S.imgScale; const g = c.getContext("2d");
  const k = Math.min(88 / (x1 - x0), 64 / (y1 - y0));
  const w = (x1 - x0) * k, h = (y1 - y0) * k;
  try { g.drawImage(S.img, x0 * s, y0 * s, (x1 - x0) * s, (y1 - y0) * s, (88 - w) / 2, (64 - h) / 2, w, h); } catch { /* outside */ }
  return c;
}

function select(id, centre) {
  S.sel = id; draw();
  document.querySelectorAll(".ins-feat").forEach((n) => n.classList.toggle("sel", n.dataset.id === id));
  const f = S.pm && S.pm.features.find((x) => x.id === id);
  if (f && centre) {
    const v = $("view"); const xs = f.polygon.map((p) => p[0]), ys = f.polygon.map((p) => p[1]);
    const w = Math.max(...xs) - Math.min(...xs) + 40, h = Math.max(...ys) - Math.min(...ys) + 40;
    S.view.k = Math.min(8, Math.max(S.view.k, Math.min(v.clientWidth / w, v.clientHeight / h) * 0.35));
    S.view.x = v.clientWidth / 2 - f.center[0] * S.view.k; S.view.y = v.clientHeight / 2 - f.center[1] * S.view.k; draw();
  }
  if (S.tab !== "results") { S.tab = "results"; renderTabs(); renderTab(); }
  else renderSelBox();
  const row = document.querySelector('.ins-feat[data-id="' + id + '"]'); if (row) row.scrollIntoView({ block: "nearest" });
}

function resultsTab() {
  if (!S.pm) return el("div", { class: "ins-note" }, S.cap ? "Not analysed yet: draw the area and press Analyse." : "Pick a picture first.");
  const s = S.pm.summary || {};
  const groups = {};
  for (const f of S.pm.features) (groups[groupOf(f)] = groups[groupOf(f)] || []).push(f);
  const t = S.pm.timings_ms || {};
  const timing = Object.entries(t).filter(([k]) => k !== "total").sort((a, b) => b[1] - a[1]).map(([k, v]) => k + " " + Math.round(v)).join(" - ");
  const selF = S.sel && S.pm.features.find((x) => x.id === S.sel);
  return [
    el("div", { class: "ins-summary" }, s.text || ""),
    el("div", { id: "selbox" }, selF && READABLE.includes(selF.type) ? zoomBlock(selF) : null),
    (s.hints || []).length || (s.notes || []).length ? el("ul", { class: "ins-hints" }, [...(s.notes || []), ...(s.hints || [])].map((h) => el("li", {}, h))) : null,
    S.pm.outline ? el("label", { class: "ins-check" }, el("input", { type: "checkbox", checked: !S.hidden.has("outline"), onchange: (e) => { toggle("outline", !e.target.checked); } }), "Part outline") : null,
    ORDER.filter((k) => groups[k]).map((k) => el("div", { class: "ins-group" },
      el("header", {}, el("input", { type: "checkbox", checked: !S.hidden.has(k), title: "Show on the picture", onchange: (e) => toggle(k, !e.target.checked) }),
        el("span", { class: "sw", style: { background: colourOf(k) } }), TYPE_WORD[k], el("span", { class: "n" }, String(groups[k].length))),
      groups[k].slice(0, 60).map((f) => el("div", { class: "ins-feat" + (S.sel === f.id ? " sel" : ""), dataset: { id: f.id }, onclick: () => select(f.id, true),
        title: JSON.stringify(f.details || {}).slice(0, 400) },
        cropCanvas(f),
        el("div", { class: "c" }, el("strong", {}, f.id + " "), f.subtype || "", f.content ? el("div", { class: "c" }, short(f.content, 60)) : null,
          f.details && f.details.note ? el("div", { class: "c ins-note" }, short(f.details.note, 80)) : null),
        el("span", { class: "p" }, (f.size_mm ? fmtNum(f.size_mm[0], 1) + " mm" : Math.round(f.size_px[0]) + " px") + " - " + Math.round(f.confidence * 100) + "%"))))),
    el("div", { class: "ins-timing" }, "Analysis " + Math.round(t.total || 0) + " ms (" + timing + ")"),
  ];
}
function toggle(k, hide) { if (hide) S.hidden.add(k); else S.hidden.delete(k); draw(); }

// ------------------------------------------------------------------ smart zoom: "Zoom in and read"
const READABLE = ["code", "label", "text"];
const NO_READ = "The close-up did not read either. Open the close-up to check it is a code; if it is, try Deep inspect (Finest) over the label.";
function unreadable(f) {
  const d = f.details || {};
  return !f.content || (d.module_px && d.module_px < 3) || (d.text_note && /too small/.test(d.text_note));
}
function renderSelBox() {
  const box = $("selbox"); if (!box || !S.pm) return;
  const f = S.sel && S.pm.features.find((x) => x.id === S.sel);
  box.replaceChildren(...(f && READABLE.includes(f.type) ? [zoomBlock(f)] : []));
}
function zoomBlock(f) {
  const d = f.details || {}; const z = d.zoom_read; const adv = S.zoomAdvice && S.zoomAdvice.id === f.id ? S.zoomAdvice : null;
  const ptzCam = (S.ptz || []).find((c) => c.ptz && S.cap && S.cap.source && c.serial === S.cap.source.camera);
  const ptzPose = S.cap && ((S.cap.extra && S.cap.extra.ptz_pose) || (S.cap.source && S.cap.source.frame_meta && S.cap.source.frame_meta.ptz));
  const canPtz = !!(ptzCam && ptzPose);
  const go = button(canPtz ? "Zoom in and read" : "How much closer?", (e) => act(e.currentTarget, async () => {
    const r = await api("POST", "/api/inspect/zoom-read", { capture_id: S.cap.id, feature_id: f.id });
    S.zoomAdvice = { id: f.id, ...r }; renderSelBox();
    if (r.job_id) watchJob(r.job_id, "Zoom in and read", async (res) => {
      S.pm = await api("GET", "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/partmap");
      S.zoomAdvice = { id: f.id, ...r, result: res }; renderTab(); draw();
      // TIDYA h2 (QA3-A #19): a failed read says what to do next
      toast(res && res.reading && res.reading.read ? "Read: " + res.reading.text : NO_READ, res && res.reading && res.reading.read ? "ok" : "error");
    });
  }), { kind: unreadable(f) ? "primary" : "sm", disabled: !S.cap || !can("technician") || !!S.job,
    title: canPtz ? "Aims the PTZ camera at it, zooms to about 4 px per module / letter stroke, takes a picture and reads it" : "This picture is from a fixed camera: says how much closer, or which lens" });
  const lines = [];
  if (adv && adv.need) lines.push("Now " + adv.need.why + "; reading needs about " + adv.need.target_px + " px - " + fmtNum(adv.need.factor, 1) + "x closer.");
  if (adv && adv.plan) lines.push("PTZ: zoom " + Math.round(adv.plan.zoom) + " gives " + fmtNum(adv.plan.factor, 1) + "x" + (adv.plan.enough ? "." : " (" + (adv.plan.limited_by || "limited") + ")."));
  if (adv && adv.advice) lines.push(adv.advice);
  if (z) lines.push("Close-up " + z.capture_id + " (" + fmtNum(z.factor, 1) + "x).");
  const read = z && z.reading && z.reading.read;
  return el("div", { class: "ins-sec ins-zoom" }, el("h3", {}, f.id + " - " + (TYPE_WORD[f.type] || f.type).replace(/s$/, "") + (f.content ? ": " + short(f.content, 40) : " (not read)")),
    el("div", { class: "ins-row" }, go, z ? el("a", { href: "/inspect?capture=" + encodeURIComponent(z.capture_id) + "&tab=results", class: "small" }, "Open the close-up") : null),
    lines.map((t) => el("div", { class: "ins-note" }, t)),
    z ? el("div", { class: read ? "ins-read" : "ins-warn", role: "status" }, read ? "Read: " + z.reading.text : NO_READ) : null);
}

function identifyTab() {
  const out = [el("div", { class: "ins-sec" }, el("h3", {}, "Which part is this?"),
    el("div", { class: "ins-note" }, "Compares the codes, part numbers, label text, colour, outline (also with the CAD drawings) and clip / hole counts with every program."),
    el("div", { class: "ins-row" }, button("Identify", (e) => act(e.currentTarget, async () => {
      const r = await api("POST", "/api/inspect/identify", { capture_id: S.cap.id });
      watchJob(r.job_id, "Identify", async (res) => {
        S.ident = res;
        try { S.pm = await api("GET", "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/partmap", undefined, { quiet: true }); } catch { /* kept */ }
        renderTab(); draw();
      });
    }), { kind: "primary", disabled: !S.pm || !can("technician") || !!S.job })))];
  if (!S.pm) out.push(el("div", { class: "ins-note" }, "Analyse the picture first."));
  const r = S.ident;
  if (r) {
    out.push(el("div", { class: r.unknown ? "ins-warn" : "ins-summary" }, r.message));
    r.candidates.forEach((c, i) => out.push(el("div", { class: "ins-cand" + (i === 0 && !r.unknown ? " best" : "") },
      el("div", {}, el("strong", {}, c.number != null ? progNo(c.number) + " " : ""), c.name || "", c.hand && !(c.name || "").includes(c.hand) ? " (" + c.hand + ")" : "",
        el("span", { class: "muted small" }, " - score " + fmtNum(c.score, 2))),
      el("div", { class: "score" }, el("i", { style: { width: Math.round(c.score * 100) + "%" } })),
      el("ul", {}, c.evidence.map((x) => el("li", {}, x)), c.against.map((x) => el("li", { class: "against" }, x))),
      c.number != null ? el("a", { href: "/programs/" + c.number + "/studio", class: "small" }, "Open in Studio") : null)));
    const reg = r.cad_registration;
    if (reg && reg.candidates) {
      const rows = Object.values(reg.candidates).sort((a, b) => b.hand_score - a.hand_score);
      out.push(el("div", { class: "ins-sec" }, el("h3", {}, "3D drawing check"),
        el("div", { class: reg.decided ? "ins-summary" : "ins-warn" }, reg.message),
        el("table", { class: "ins-reg" }, el("tr", {}, ["Drawing", "Overlap", "Holes", "Clip sites (side, clip)"].map((h) => el("th", {}, h))),
          rows.map((c) => el("tr", { class: c.part_number === reg.best && reg.decided ? "best" : "", title: "Hand score " + fmtNum(c.hand_score, 1) + "\n" + [...c.evidence, ...c.against].join("\n") },
            el("td", {}, c.part_number + " " + (c.hand || "")), el("td", {}, fmtNum(c.iou, 2)), el("td", {}, c.holes_seen + "/" + (c.holes || []).length),
            el("td", {}, (c.sites || []).map((s) => el("div", { class: s.visible === !!s.clip_seen ? "" : "against" },
              s.id + ": " + (s.visible ? "front" : "back") + (s.clip_seen ? ", clip" : ", none"))))))),
        el("div", { class: "ins-note" }, "front = the clip tower faces the camera for that drawing; a clip seen where the tower would be at the back speaks against it."),
        el("div", { class: "ins-timing" }, "3D registration " + Math.round((reg.timings_ms || {}).total_ms || 0) + " ms")));
    }
    if (S.pm && S.pm.clip_sites) out.push(el("div", { class: "ins-sec" }, el("h3", {}, "Clip sites of the drawing"),
      el("ul", {}, S.pm.clip_sites.map((s) => el("li", { class: s.status === "found" ? "" : "against" }, s.id + ": " + s.status + (s.feature ? " (" + s.feature + ")" : ""))))));
  }
  return out;
}

async function loadDrawings() {
  const [d, lib] = await Promise.allSettled([api("GET", "/api/drawings", undefined, { quiet: true }),
    api("GET", "/api/drawings/cad-library", undefined, { quiet: true })]);
  if (d.status === "fulfilled") S.drawings = Array.isArray(d.value) ? d.value : d.value.items || [];
  else S.drawings = d.reason && d.reason.status === 404 ? null : [];
  S.cadLib = lib.status === "fulfilled" ? (lib.value.part_numbers || []) : [];
  if (!S.drawSel && S.drawings && S.drawings.length) {    // pre-pick the drawing identify named, if it is loaded
    const pn = S.ident && S.ident.cad_registration && S.ident.cad_registration.best;
    const hit = pn && S.drawings.find((x) => (x.part_number || x.title || "").includes(pn));
    if (hit) S.drawSel = hit.id;
  }
  if (S.cap && (!S.compare || S.compareFor !== S.cap.id)) {
    // QA3: ask only when the picture has a compare (a 404 in the console on every Drawing tab before)
    const has = JSON.stringify(S.cap.artifacts || []).includes("drawing-compare.json");
    S.compareFor = S.cap.id;
    try { S.compare = has ? await api("GET", "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/artifact/drawing-compare.json", undefined, { quiet: true }) : null; } catch { S.compare = null; }
  }
  if (S.tab === "drawing") renderTab();
}
const areaParam = () => (S.closed && S.poly.length >= 3 ? S.poly.map((p) => Math.round(p[0]) + "," + Math.round(p[1])).join(";") : "");
function drawingTab() {
  if (S.drawings === undefined) return el("div", { class: "ins-note" }, "Loading drawings...");
  if (S.drawings === null) return el("div", { class: "ins-warn" }, "Drawing compare is not available in this build.");
  const FORMAT = { dxf: "DXF", svg: "SVG", picture: "Picture", cad3d: "3D CAD", step: "STEP (source)" };   // same words as Drawings
  const label = (d) => (d.title || d.filename || d.id) + (d.format ? " - " + (FORMAT[d.format] || d.format) : "");
  const sel = el("select", { onchange: (e) => { S.drawSel = e.target.value; renderTab(); } },
    el("option", { value: "" }, S.drawings.length ? "Pick a drawing" : "No drawings yet"),
    S.drawings.map((d) => el("option", { value: d.id, selected: d.id === S.drawSel }, label(d))));
  const file = el("input", { type: "file", hidden: true, multiple: true, accept: ".dxf,.svg,.png,.jpg,.jpeg,.step,.stp,.npz,.json", onchange: (e) => act(null, async () => {
    const fs = [...e.target.files]; if (!fs.length) return; const fd = new FormData();
    fs.forEach((f) => fd.append("file", f)); fd.append("title", fs[0].name.replace(/\.[^.]+$/, ""));
    const m = await api("POST", "/api/drawings", fd); S.drawSel = m.id; S.drawings = undefined; e.target.value = ""; loadDrawings();
  }, "Drawing added") });
  const imported = new Set(S.drawings.map((d) => d.part_number).filter(Boolean));
  const libLeft = (S.cadLib || []).filter((pn) => !imported.has(pn));
  const libSel = libLeft.length ? el("select", { id: "cadlib" }, libLeft.map((pn) => el("option", { value: pn }, pn))) : null;
  const dw = S.drawings.find((d) => d.id === S.drawSel);
  const viewer = S.cap && S.drawSel ? "/drawings?capture=" + encodeURIComponent(S.cap.id) + "&drawing=" + encodeURIComponent(S.drawSel) + (areaParam() ? "&area=" + encodeURIComponent(areaParam()) : "") : null;
  const out = [el("div", { class: "ins-sec" }, el("h3", {}, "Engineering drawing"), el("div", { class: "ins-row" }, sel),
    dw && dw.format === "cad3d" ? el("div", { class: "ins-note" }, "3D CAD drawing: the compare lines the part up in 3D and checks the hand. Run Identify first: the compare then starts from the part's pose Identify found and takes a few seconds; without it the full 3D search takes about 30-60 s.") : null,
    el("div", { class: "ins-row" },
      button("Compare", (e) => act(e.currentTarget, async () => {
        if (!S.cap) throw new Error("Pick a picture first.");
        if (!S.drawSel) throw new Error("Pick a drawing first.");
        const r = await api("POST", "/api/inspect/compare", { capture_id: S.cap.id, drawing_id: S.drawSel, polygon: S.closed && S.poly.length >= 3 ? S.poly : null, check_hand: true });
        watchJob(r.job_id || (r.job && r.job.id), "Drawing compare", async () => {
          try { S.compare = await api("GET", "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/artifact/drawing-compare.json", undefined, { quiet: true }); } catch { S.compare = null; }
          S.compareFor = S.cap.id; S.compareStamp = Date.now(); renderTab();
        });
      }), { kind: "primary", disabled: !S.cap || !S.drawSel || !can("technician") || !!S.job }),
      viewer ? el("a", { href: viewer, class: "btn sm", title: "The Drawings page compare viewer: drawing over the picture, every dimension" }, "Open in the compare viewer") : null)),
    el("div", { class: "ins-sec" }, el("h3", {}, "Add a drawing"),
      el("div", { class: "ins-row" }, button("Upload drawing", () => file.click(), { kind: "sm", disabled: !can("engineer"), title: can("engineer") ? "DXF, SVG, PNG / JPEG, STEP, or a 3D CAD archive (.npz + .json [+ sites])" : needRole("engineer") }), file),
      libSel ? el("div", { class: "ins-row" }, libSel, button("Import from the CAD library", (e) => act(e.currentTarget, async () => {
        const m = await api("POST", "/api/drawings/import-cad", { part_number: $("cadlib").value }); S.drawSel = m.id; S.drawings = undefined; loadDrawings();
      }, "Drawing imported"), { kind: "sm", disabled: !can("engineer"), title: can("engineer") ? "" : needRole("engineer") })) : null)];
  const rep = S.compare;
  if (rep && S.cap && rep.capture === S.cap.id) {
    const ok = /^(OK|PASS|MATCH)/i.test(rep.verdict || "");
    const hand = rep.hand && rep.hand.found ? "Hand: " + rep.hand.found + (rep.hand.part_number ? " (" + rep.hand.part_number + ")" : "") + (rep.hand.expected && rep.hand.expected !== rep.hand.found ? " - the drawing is " + rep.hand.expected : "") : null;
    out.push(el("div", { class: "ins-sec" }, el("h3", {}, "Result: " + (rep.drawing_title || rep.drawing)),
      el("div", { class: ok ? "ins-summary" : "ins-warn" }, (rep.verdict || "") + (rep.reasons && rep.reasons.length ? ": " + rep.reasons.join(" ") : "")),
      hand ? el("div", { class: "ins-note" }, hand) : null,
      rep.kind === "cad3d" && rep.transform ? el("div", { class: "ins-timing" }, (rep.transform.start ? "Lined up from " + rep.transform.start : "Lined up by a full 3D search (no Identify pose for this picture)") + " - " + Math.round((rep.timings_ms || {}).total_ms || 0) + " ms") : null,
      rep.summary ? el("div", { class: "ins-note", title: Object.entries(rep.summary).filter(([, v]) => typeof v !== "object").map(([k, v]) => k + " " + v).join(", ") }, compareFacts(rep)) : null,
      el("img", { src: "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/artifact/drawing-overlay.png?t=" + (S.compareStamp || 0), class: "ins-cmp-img", alt: "The drawing over the picture" })));
  }
  if (S.cap) {
    const q = !S.pm && areaParam() ? "?area=" + encodeURIComponent(areaParam()) : "";
    out.push(el("div", { class: "ins-sec" }, el("h3", {}, "Measured drawing of this part"),
      el("div", { class: "ins-note" }, S.pm ? "From the part map (outline, holes, slots)." : areaParam() ? "From the drawn area." : "Draw round the part or analyse it first for a clean outline."),
      el("div", { class: "ins-row" }, el("a", { href: "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/measured.dxf" + q, class: "btn sm" }, "Download DXF"),
        el("a", { href: "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/measured.svg" + q, class: "btn sm", target: "_blank" }, "Open SVG"))));
  }
  return out;
}

// TIDYA h2 (QA3-A #16): the compare summary as a sentence (it listed raw keys: "edges out 20 - max dev 36.862 ...")
function compareFacts(rep) {
  const s = rep.summary || {}; const u = rep.unit || "mm"; const tol = rep.tolerance;
  const n = (v) => Number(v) || 0;
  const out = [];
  if (n(s.edges)) out.push("Edges outside " + (tol != null ? "\u00b1" + fmtNum(tol, tol < 1 ? 2 : 1).replace(/\.0+$/, "") + " " + u : "the tolerance") + ": " + n(s.edges_out) + " of " + n(s.edges) +
    (s.max_dev != null ? " (worst " + fmtNum(s.max_dev, 1) + " " + u + ", mean " + fmtNum(s.mean_dev, 1) + " " + u + ")" : ""));
  if (n(s.features)) {
    const extra = [[s.missing, "missing"], [s.moved, "moved"], [s.wrong_size, "wrong size"], [s.not_seen, "not seen"], [s.out_of_view, "out of view"]]
      .filter(([v]) => n(v)).map(([v, w]) => n(v) + " " + w);
    out.push("holes and sites found " + n(s.found) + " of " + n(s.features) + (extra.length ? " (" + extra.join(", ") + ")" : ""));
  }
  if (n(s.extra)) out.push(n(s.extra) + " extra opening" + (n(s.extra) > 1 ? "s" : ""));
  const t = out.join("; ");
  return t ? t[0].toUpperCase() + t.slice(1) + "." : "";
}

async function loadPlan() {
  try { const r = await api("GET", "/api/inspect/captures/" + encodeURIComponent(S.cap.id) + "/program-plan", undefined, { quiet: true });
    S.plan = r.rows; S.planSel = new Set(r.rows.filter((x) => x.default && x.feature_id).map((x) => x.feature_id)); }
  catch { S.plan = []; }
  if (S.tab === "program") renderTab();
}
function programTab() {
  if (!can("engineer")) return el("div", { class: "ins-warn" }, needRole("engineer"));
  if (!S.pm) return el("div", { class: "ins-note" }, "Analyse the picture first.");
  if (!S.plan) return el("div", { class: "ins-note" }, "Working out the tools...");
  const best = S.ident && !S.ident.unknown && S.ident.candidates[0];
  const name = el("input", { type: "text", id: "pname", placeholder: "Program name", value: (S.pm.summary.part_numbers || [])[0] ? "Part " + S.pm.summary.part_numbers[0]
    : "Draft from " + short((S.cap && capTitle(S.cap)) || "picture", 40) });
  const num = el("input", { type: "number", id: "pnum", min: 1, placeholder: "next free" });
  const poseCheck = el("input", { type: "checkbox", checked: true });
  const rows = S.plan.map((r) => el("label", {}, el("input", { type: "checkbox", checked: r.fixed || (r.feature_id && S.planSel.has(r.feature_id)), disabled: r.fixed,
    onchange: (e) => { if (e.target.checked) S.planSel.add(r.feature_id); else S.planSel.delete(r.feature_id); } }),
    // TIDYA h2 (QA3-A #16): the raw tool type (quality.image, code.find ...) is not shown; a plain word is the tooltip
    el("span", { title: toolWord(r.tool_type) }, r.title, r.feature_id && r.feature_id.startsWith("F") ? el("span", { class: "k" }, " " + r.feature_id) : null)));
  const out = [el("div", { class: "ins-sec" }, el("h3", {}, "Draft program from this part map"),
    best ? el("div", { class: "ins-warn" }, "This looks like " + (best.number != null ? progNo(best.number) + " " : "") + (best.name || "") + ": check it is not already programmed.") : null,
    el("div", { class: "ins-row" }, name), el("div", { class: "ins-row" }, el("span", { class: "small" }, "Number"), num),
    el("div", { class: "ins-plan" }, rows),
    el("label", { class: "ins-row" }, poseCheck, "Check the training view for left/right or orientation"),
    el("div", { class: "ins-note" }, "Leave this on for handed parts. Show the whole part and its fixed mounting holes. No drawing needed."),
    el("div", { class: "ins-row", style: { marginTop: "8px" } }, button("Make draft program", (e) => act(e.currentTarget, async () => {
      const n = $("pname").value.trim(); if (!n) { $("pname").focus(); throw new Error("Type a program name first."); }   // QA3: no false "saved"
      const body = { capture_id: S.cap.id, name: n, feature_ids: [...S.planSel], verify_orientation: poseCheck.checked };
      if (S.plan.some((r) => r.feature_id === "outline")) { /* outline / surface ids travel with the features */ }
      const v = parseInt($("pnum").value, 10); if (v > 0) body.number = v;
      S.made = await api("POST", "/api/inspect/make-program", body); renderTab();
    }, "Draft program saved"), { kind: "primary" })),
    el("div", { class: "ins-note" }, "Saved as a DRAFT: nothing runs in production until it is checked in Studio and approved."))];
  if (S.made) {
    const sr = S.made.report.source_run;
    out.push(el("div", { class: "ins-made" }, "Draft " + progNo(S.made.number) + " rev " + S.made.revision + " saved. On its own picture (" + (S.cap ? S.cap.id : "") + "): " + sr.total + ". ",
      el("a", { href: S.made.url }, "Open in Studio"),
      S.made.report.orientation_training ? el("div", { class: "ins-note" },
        "Training view ready: " + S.made.report.orientation_training.landmarks.length +
        " visible mounting holes. Test with a repositioned good part and the opposite hand before release.") : null,
      // lane CAM2 opens the draft on its source picture (source_image_id); the old warning stays only when that copy failed
      S.made.source_image_id ? el("div", { class: "ins-note" }, "Studio opens on this picture.")
        : el("div", { class: "ins-note" }, "Studio opens on the station camera's picture, not this one: take a picture of this part there before judging the tool positions."),
      S.cap && !S.cap.px_per_mm ? el("div", { class: "ins-warn" }, "No scale on this picture: the draft measures in pixels, so its 'mm' values are pixels until the camera role's scale is set.") : null,
      S.made.report.dropped.length ? el("ul", { class: "ins-hints" }, S.made.report.dropped.map((d) => el("li", { title: String(d.why || "") }, dropName(d) + " left out: " + plainWhy(d.why, S.cap && S.cap.px_per_mm)))) : null));
  }
  return out;
}

// ------------------------------------------------------------------ start
layout(); renderTabs(); renderTab(); renderTools(); hint();
if (can("technician")) $("page-actions")?.append(el("a", { class: "btn", href: "/auto-program", title: "Build a full program (all clips, holes and the label with PTZ close-ups) from this picture's part", onclick: (e) => { if (S.cap) e.currentTarget.href = "/auto-program?capture=" + encodeURIComponent(S.cap.id); } }, "Build from CAD (optional)"));
loadSources().then(() => { const c = qs.get("capture"); if (c) openCapture(c).catch(() => toast("That picture is gone.", "error")); });
