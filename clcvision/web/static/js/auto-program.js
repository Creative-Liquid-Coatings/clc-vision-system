// Build a full program (lane AUTO, 2026-11-25): one overview picture of a good part -> the drawing, the sites, the
// PTZ close-ups, the taught checks and a DRAFT program, in six steps:
//   1 Camera (PTZ first; aim it with the PTZ panel, take the overview)  2 Identify (drawing outline on the picture,
//   part number + hand + side + confidence, "Not this part")  3 Sites (each can be switched off, detail, time)
//   4 Capture and teach (job with close-up tiles, Cancel)  5 Review (close-up, check, value, tolerance)
//   6 Save draft (Open in Studio / Try it now = trial in Test mode + one trigger, result on the Run screen).
// Deep link: /auto-program?capture=<id> (from Inspect) starts at step 2 with that picture.
import { el, api, toast, fmtNum } from "/static/js/common.js";
import { can, needRole, button, act, mount, helpTip } from "/static/js/ui.js";
import { mountPtzPanel } from "/static/js/ptz-panel.js";

const STEPS = [["camera", "Camera"], ["identify", "Identify"], ["sites", "Sites"], ["capture", "Capture and teach"],
  ["review", "Review"], ["save", "Save draft"]];
const qs = new URLSearchParams(location.search);
const S = { step: "camera", cams: [], cam: null, cap: null, img: null, ident: null, plan: null, build: null, saved: null,
  parts: null, job: null, tiles: [], poly: [], drawing: false, detail: "normal", off: new Set(), panel: null,
  label: null, moves: {}, pick: null,     // step 3: a clicked label {x, y}, sites moved by hand, what the next click sets
  rounds: Math.max(1, Math.min(20, Number(qs.get("rounds")) || 1)), leave: new Set() };   // TUNE: rounds; checks switched off in Review
const root = document.getElementById("root");
const $ = (id) => document.getElementById(id);
const enc = encodeURIComponent;
const prev = (id, w) => "/api/inspect/captures/" + enc(id) + "/preview.jpg?w=" + w;
const cssVar = (v, d) => getComputedStyle(document.body).getPropertyValue(v).trim() || d;
const KIND_COL = { clip: "--ok", hole: "--fault", label: "--accent" };
const secs = (s) => (s === null || s === undefined ? "-" : Number(s) < 60 ? fmtNum(s, 1) + " s" : Math.floor(s / 60) + " min " + Math.round(s % 60) + " s");
// TIDYA h2 (QA3-A #14): plain names for the values a check is judged on ("missing pct", "de" before), counts and pixel
// areas as whole numbers ("count 0.00" before), and the left-out reason without engine status words
const VAL_NAME = { missing_pct: "Missing %", extra_pct: "Extra %", largest_missing_pct: "Largest missing %", largest_extra_pct: "Largest extra %",
  out_of_view_pct: "Out of view %", area_pct: "Area %", defect_area_px: "Defect area (px)", score: "Match score", contrast: "Contrast",
  de: "Colour difference (dE)", count: "Count", text: "Text", iou: "Overlap", coverage: "Coverage", diameter_mm: "Diameter (mm)",
  diameter_px: "Diameter (px)", open_pct: "Open %", fill_pct: "Fill %", matched: "Matched", found: "Found" };
const valName = (k) => VAL_NAME[k] || (String(k).replace(/_pct$/, " %").replace(/_mm2$/, " (mm\u00b2)").replace(/_mm$/, " (mm)").replace(/_px$/, " (px)")
  .replace(/_deg$/, " (\u00b0)").replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase()));
const isWhole = (k) => /(^|_)(count|n|found|matched|clips|holes|pieces)$|^n_|_count$|_px$/.test(String(k));
const valNum = (k, x, d = 2) => (typeof x !== "number" ? String(x).slice(0, 40) : isWhole(k) || Number.isInteger(x) ? String(Math.round(x)) : fmtNum(x, d));
function plainWhy(why) {
  let s = String(why || "").trim();
  s = s.replace(/\b(ERROR|ERR|NG|NOT_EVALUATED)\s+/g, "");
  s = s.replace(/(\w[\w ]*?) out of limits: \w+ = ([\d.]+) outside <= ([\d.]+)/i, (x, what, n, hi) => +n + " found, at most " + +hi + " allowed");
  s = s.replace(/(\w[\w ]*?) out of limits: \w+ = ([\d.]+) outside >= ([\d.]+)/i, (x, what, n, lo) => +n + " found, at least " + +lo + " needed");
  s = s.replace(/\s+-\s+/g, ": ").replace(/ at the [a-z ]+ \(\d+, \d+ px\)/g, "");
  if (S.cap && !S.cap.px_per_mm) s = s.replace(/(\d) ?mm(2|\u00b2)\b/g, "$1 px\u00b2").replace(/(\d) ?mm\b/g, "$1 px");
  return s;
}

// ------------------------------------------------------------------ layout
function layout() {
  const steps = el("ol", { class: "ap-steps", id: "steps", "aria-label": "Steps" });
  mount(root, steps,
    el("section", { class: "ap-view", id: "view" }, el("canvas", { id: "cv", "aria-label": "Overview picture with the plan drawn on it" }),
      el("div", { class: "ap-empty", id: "empty" }, "Step 1: choose the camera and take an overview picture of a good part.")),
    el("section", { class: "ap-panel", id: "panel", "aria-live": "polite" }));
  wireCanvas();
  new ResizeObserver(() => draw()).observe($("view"));
}

function reached(key) {
  return { camera: true, identify: !!S.cap, sites: !!S.ident, capture: !!S.plan, review: !!S.build, save: !!S.build }[key];
}

function renderSteps() {
  const ol = $("steps");
  ol.replaceChildren(...STEPS.map(([key, label], i) => el("li", {},
    el("button", { type: "button", "aria-current": S.step === key ? "step" : null, disabled: !reached(key) || !!S.job,
      class: isDone(key) ? "done" : "", onclick: () => go(key) }, el("span", { class: "n" }, String(i + 1)), label))));
}

function isDone(key) {
  return { camera: !!S.cap, identify: !!S.ident, sites: !!S.plan, capture: !!S.build, review: !!S.saved, save: !!S.saved }[key];
}

function go(step) {
  if (step !== "camera" && S.panel) {           // stop the PTZ panel's live polling (the camera is busy in a job)
    try { S.panel.destroy(); } catch { /* gone */ }
    S.panel = null;
  }
  S.step = step;
  S.drawing = false;
  renderSteps();
  ({ camera: stepCamera, identify: stepIdentify, sites: stepSites, capture: stepCapture, review: stepReview, save: stepSave }[step])();
  draw();
}

// ------------------------------------------------------------------ picture
function setPicture(cap) {
  S.cap = cap;
  S.img = null;
  if (!cap) { draw(); return; }
  const img = new Image();
  img.onload = () => { S.img = img; draw(); };
  img.src = prev(cap.id, 1600);
  $("empty").hidden = true;
}

function fit() {
  const cv = $("cv");
  const r = $("view").getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  cv.width = Math.max(1, Math.round(r.width * dpr));
  cv.height = Math.max(1, Math.round(r.height * dpr));
  if (!S.img || !S.cap) return null;
  const W = S.cap.width || S.img.naturalWidth, H = S.cap.height || S.img.naturalHeight;
  const k = Math.min(cv.width / W, cv.height / H);
  return { k, ox: (cv.width - W * k) / 2, oy: (cv.height - H * k) / 2, W, H, dpr };
}

function draw() {
  const cv = $("cv");
  if (!cv) return;
  const f = fit();
  const g = cv.getContext("2d");
  g.clearRect(0, 0, cv.width, cv.height);
  if (!f) return;
  const P = (x, y) => [f.ox + x * f.k, f.oy + y * f.k];
  g.drawImage(S.img, f.ox, f.oy, f.W * f.k, f.H * f.k);
  const lw = 2 * f.dpr;
  const path = (pts, close = true) => { g.beginPath(); pts.forEach(([x, y], i) => { const [a, b] = P(x, y); i ? g.lineTo(a, b) : g.moveTo(a, b); }); if (close) g.closePath(); };
  if (S.poly.length) {
    g.strokeStyle = cssVar("--warn", "#f59e0b"); g.lineWidth = lw; g.setLineDash([6 * f.dpr, 4 * f.dpr]);
    path(S.poly, !S.drawing); g.stroke(); g.setLineDash([]);
  }
  if (S.ident && S.ident.outline && S.ident.outline.length) {
    g.strokeStyle = cssVar("--accent", "#3b82f6"); g.lineWidth = lw; path(S.ident.outline); g.stroke();
  }
  if (S.plan && S.step !== "identify") {
    for (const shot of S.plan.shots || []) {
      if (!shot.outline) continue;
      g.strokeStyle = "rgba(255,255,255,.55)"; g.lineWidth = 1.2 * f.dpr; path(shot.outline); g.stroke();
      const [a, b] = P(shot.outline[0][0], shot.outline[0][1]);
      g.fillStyle = "rgba(0,0,0,.6)"; g.fillRect(a, b, 26 * f.dpr, 16 * f.dpr);
      g.fillStyle = "#fff"; g.font = (11 * f.dpr) + "px sans-serif"; g.fillText(String(shot.order || ""), a + 4 * f.dpr, b + 12 * f.dpr);
    }
    for (const s of S.plan.all_sites || []) {
      const on = s.enabled && !S.off.has(s.id);
      const [x, y] = P(s.x, s.y);
      g.strokeStyle = cssVar(KIND_COL[s.kind] || "--text", "#fff"); g.lineWidth = lw;
      g.globalAlpha = on ? 1 : 0.35;
      g.beginPath(); g.arc(x, y, 9 * f.dpr, 0, Math.PI * 2); g.stroke();
      g.font = (12 * f.dpr) + "px sans-serif"; g.fillStyle = "rgba(0,0,0,.65)";
      const t = s.name; const tw = g.measureText(t).width;
      g.fillRect(x + 11 * f.dpr, y - 9 * f.dpr, tw + 6 * f.dpr, 16 * f.dpr);
      g.fillStyle = "#fff"; g.fillText(t, x + 14 * f.dpr, y + 3 * f.dpr);
      g.globalAlpha = 1;
    }
  }
}

function wireCanvas() {
  const cv = $("cv");
  const toImg = (e) => {
    const f = fit(); if (!f) return null;
    const r = cv.getBoundingClientRect();
    return [((e.clientX - r.left) * f.dpr - f.ox) / f.k, ((e.clientY - r.top) * f.dpr - f.oy) / f.k];
  };
  cv.addEventListener("click", (e) => {
    if (S.pick && S.step === "sites" && !S.job) {      // step 3: "Click the label" / "Move" a site
      const p = toImg(e); if (!p) return;
      const pt = [Math.round(p[0]), Math.round(p[1])];
      if (S.pick.kind === "label") S.label = { x: pt[0], y: pt[1] };
      else S.moves[S.pick.id] = pt;
      S.pick = null; $("view").classList.remove("draw");
      plan();
      return;
    }
    if (!S.drawing) return;
    const p = toImg(e); if (!p) return;
    S.poly.push([Math.round(p[0]), Math.round(p[1])]); draw();
  });
  cv.addEventListener("dblclick", (e) => {
    if (!S.drawing) return;
    e.preventDefault();
    if (S.poly.length >= 3) { S.drawing = false; $("view").classList.remove("draw"); toast("Area closed: press Identify again.", "ok"); stepIdentify(); draw(); }
  });
}

// ------------------------------------------------------------------ jobs
async function runJob(id, label, box, onPartial) {
  const bar = el("span");
  const txt = el("div", { class: "small", role: "status" }, label + "...");
  let since = 0;
  let failedPolls = 0;
  const started = performance.now();
  const cancel = button("Cancel", async () => { try { await api("POST", "/api/jobs/" + enc(id) + "/cancel", {}); txt.textContent = "Cancelling... (finishes the current step)"; } catch { /* shown */ } }, { kind: "sm" });
  mount(box, el("div", { class: "ap-job" }, el("strong", {}, label), el("div", { class: "ap-bar" }, bar), txt, el("div", {}, cancel)));
  S.job = id; renderSteps();
  try {
    for (;;) {
      let j;
      try {
        j = await api("GET", "/api/jobs/" + enc(id) + "?partial_since=" + since, undefined, { quiet: true, timeoutMs: 2500 });
        failedPolls = 0;
      } catch (error) {
        if (error.status !== 404 && ++failedPolls < 3) {
          txt.textContent = "Reconnecting to the capture job…";
          await sleep(750);
          continue;
        }
        txt.textContent = error.status === 404 ? "This capture job is no longer available. Check the station before starting another."
          : "The station stopped reporting capture progress. This does not cancel the job; check before starting another.";
        txt.className = "small ng-text";
        return null;
      }
      bar.style.width = Math.round((j.progress || 0) * 100) + "%";
      txt.textContent = j.cancel_requested && j.state === "running" ? "Cancelling... (finishes the current step)" : (j.text || j.state) + " · " + secs((performance.now() - started) / 1000);
      const items = j.partial || j.partials || [];
      if (items.length && onPartial) { items.forEach(onPartial); }
      if (typeof j.partial_next === "number") since = j.partial_next; else since += items.length;
      if (["done", "error", "cancelled", "failed"].includes(j.state)) {
        cancel.remove();
        if (j.state === "done") { bar.style.width = "100%"; txt.textContent = label + ": finished"; return j.result; }
        const er = j.error || {};
        txt.textContent = j.state === "cancelled" ? "Cancelled. The camera went back to where it started." : (er.message || j.state) + (er.action ? " - " + er.action : "");
        txt.className = "small ng-text";
        return null;
      }
      await sleep(400);
    }
  } finally { S.job = null; renderSteps(); }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ------------------------------------------------------------------ step 1: camera
async function stepCamera() {
  const panel = $("panel");
  const list = el("div", { class: "ap-cams", role: "radiogroup", "aria-label": "Camera" });
  const ptzBox = el("div", { class: "ap-ptz" });
  const take = button("Take the overview picture", (e, b) => takeOverview(b), { kind: "primary",
    disabled: !can("technician"), why: needRole("technician") });
  mount(panel,
    el("div", { class: "ap-card" }, el("h2", {}, "1  Camera"),
      el("p", { class: "ap-note" }, "Put a GOOD part in view. PTZ cameras come first: aim at the whole part (wide), then take the overview picture."),
      list),
    el("div", { class: "ap-card" }, el("h2", {}, "Aim"), ptzBox),
    el("div", { class: "ap-card" }, el("div", { class: "ap-row ap-actions" }, take,
      S.cap ? button("Use the last picture", () => go("identify")) : null)));
  if (!S.cams.length) {
    try { S.cams = await api("GET", "/api/auto/cameras"); } catch { S.cams = []; }
  }
  if (!S.cam && S.cams.length) S.cam = S.cams[0].serial;
  const paint = () => {
    list.replaceChildren(...(S.cams.length ? S.cams.map((c) => el("div", { class: "ap-cam" + (c.serial === S.cam ? " sel" : ""), role: "radio",
      tabindex: "0", "aria-checked": String(c.serial === S.cam), onclick: () => pick(c.serial), onkeydown: (e) => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); pick(c.serial); } } },
    el("strong", {}, c.name || c.serial), el("span", { class: "ap-tag" + (c.ptz ? " ptz" : "") }, c.ptz ? "PTZ" : "fixed"),
    el("span", { class: "muted small" }, c.serial), c.ptz && !c.calibrated ? el("span", { class: "ap-tag" }, "not calibrated") : null))
      : [el("div", { class: "muted" }, "No camera is connected to this station.")]));
  };
  const pick = (serial) => { S.cam = serial; paint(); mountPanel(); };
  const mountPanel = () => {
    if (S.panel) { try { S.panel.destroy(); } catch { /* gone */ } S.panel = null; }
    const c = S.cams.find((x) => x.serial === S.cam);
    if (c && c.ptz) S.panel = mountPtzPanel(ptzBox, c.serial, { live: true, compact: true });
    else mount(ptzBox, el("div", { class: "ap-note" }, c ? "Fixed camera: every check runs on the overview picture; the plan says which checks need more detail (lens or distance)." : ""));
  };
  paint(); mountPanel();
}

async function takeOverview(b) {
  if (!S.cam) { toast("Choose a camera first.", "error"); return; }
  const cap = await act(b, () => api("POST", "/api/auto/overview", { serial: S.cam }));
  if (!cap) return;
  resetFrom("identify");
  setPicture(cap);
  history.replaceState(null, "", "/auto-program?capture=" + enc(cap.id));
  go("identify");
  identify();
}

function resetFrom(step) {
  const order = STEPS.map((s) => s[0]);
  const i = order.indexOf(step);
  if (i <= 1) { S.ident = null; S.poly = []; }
  if (i <= 2) { S.plan = null; S.off = new Set(); S.label = null; S.moves = {}; S.pick = null; }
  if (i <= 3) { S.build = null; S.tiles = []; }
  S.saved = null;
}

// ------------------------------------------------------------------ step 2: identify
function stepIdentify() {
  const panel = $("panel");
  const out = el("div", { id: "ident-out" });
  const box = el("div");
  const idBtn = button(S.ident ? "Identify again" : "Identify", () => identify(), { kind: S.ident ? null : "primary",
    disabled: !can("technician"), why: needRole("technician") });
  const drawBtn = button(S.drawing ? "Drawing... (double-click to close)" : (S.poly.length ? "Draw the area again" : "Draw the area"), () => {
    S.poly = []; S.drawing = true; $("view").classList.add("draw"); toast("Click round the part; double-click to close the area.", "info"); stepIdentify(); draw();
  });
  const clear = S.poly.length ? button("Whole picture", () => { S.poly = []; S.drawing = false; stepIdentify(); draw(); }, { kind: "sm" }) : null;
  mount(panel, el("div", { class: "ap-card" }, el("h2", {}, "2  Identify"),
    el("p", { class: "ap-note" }, "The station lines up every drawing of the CAD library with the part, then decides the hand (LH / RH) and which side faces the camera."),
    el("div", { class: "ap-row" }, idBtn, drawBtn, clear), box), out);
  if (S.ident) showIdent(out);
  S.identBox = box;
}

async function identify(partNumber) {
  if (!S.cap) return;
  if (S.step !== "identify") go("identify");
  // the old answer goes before the new one is asked for (it stayed on screen under the running job: LIVE2 P4)
  const had = S.ident;
  S.ident = null; stepIdentify(); draw();
  const r = await act(null, () => api("POST", "/api/auto/identify", { capture_id: S.cap.id, part_number: partNumber || null,
    polygon: S.poly.length >= 3 && !S.drawing ? S.poly : null }));
  if (!r) { if (had && !S.ident) { S.ident = had; stepIdentify(); draw(); } return; }
  resetFrom("sites");
  const res = await runJob(r.job_id, "Identifying the part", S.identBox);
  if (res) { S.ident = res; draw(); stepIdentify(); renderSteps(); return; }
  // lane CADFIX: on the whole picture the station would not name a part it is not sure of - go straight to drawing
  if (!S.poly.length && S.identBox && /Draw the area round the part/.test(S.identBox.textContent || "")) {
    S.drawing = true; $("view").classList.add("draw");
    toast("Click round the part; double-click to close the area, then press Identify.", "info");
    // QA4: keep only the reason (the box also holds the job title: "Identifying the partDraw the area..." on live)
    const st = S.identBox.querySelector("[role=status]");
    const msg = (st || S.identBox).textContent; stepIdentify(); S.identBox.replaceChildren(el("div", { class: "small ng-text", role: "status" }, msg)); draw();
  }
}

function showIdent(out) {
  const d = S.ident;
  const conf = Math.round((d.confidence || 0) * 100);
  const sel = el("select", { "aria-label": "Pick the part" }, el("option", { value: "" }, "Pick the part..."));
  const fill = (parts) => { for (const p of parts) sel.append(el("option", { value: p.part_number }, p.part_number + (p.hand ? " " + p.hand : "") + " (" + p.clips + " clips, " + p.holes + " holes)")); };
  if (S.parts) fill(S.parts); else api("GET", "/api/auto/parts").then((p) => { S.parts = p; fill(p); }).catch(() => {});
  mount(out, el("div", { class: "ap-card" },
    el("div", { class: "ap-big" }, d.part_number + " " + (d.hand || "")),
    el("div", { class: "muted small" }, "Seen from side " + (d.side || "?") + (d.side === "B" ? " (back, clip towers)" : d.side === "A" ? " (show face)" : "") + " - decided by " + ({ structure: "the inside of the part", label: "the label", outline: "the outline", single: "the only drawing", none: "nothing", pick: "your pick" }[d.decided_by] || d.decided_by)),
    d.picked ? el("div", { class: "small" }, "Picked by " + (d.user || d.picked_by || "hand") + (d.station && d.station.part_number && d.station.part_number !== d.part_number ? " - the station on its own would have said " + d.station.part_number + " " + (d.station.hand || "") + (d.station.confident ? "" : " (not sure)") : "")) : null,
    el("div", { class: "ap-row", style: "margin-top:6px" }, el("span", { class: "small" }, "Confidence " + conf + " %"),
      el("div", { class: "ap-conf" + (conf < 60 ? " low" : ""), style: "flex:1", role: "meter", "aria-valuenow": String(conf), "aria-valuemin": "0", "aria-valuemax": "100", "aria-label": "Confidence" }, el("span", { style: "width:" + conf + "%" }))),
    el("ul", { class: "ap-ev" }, ...(d.evidence || []).map((t) => el("li", {}, t))),
    !d.confident ? el("div", { class: "ap-warn" }, "Not sure about the hand: pick the part below if it is wrong.") : null,
    el("div", { class: "ap-row", style: "margin-top:8px" }, el("span", { class: "small" }, "Not this part?"), sel,
      button("Use it", () => { if (sel.value) identify(sel.value); else toast("Pick a part first.", "error"); }, { kind: "sm" })),
    el("div", { class: "ap-row ap-actions", style: "margin-top:8px" }, button("Next: plan the sites", () => { go("sites"); plan(); }, { kind: "primary" }))));
}

// ------------------------------------------------------------------ step 3: sites
function stepSites() {
  const panel = $("panel");
  const detail = el("select", { "aria-label": "Detail" }, ...[["quick", "Quick (less zoom)"], ["normal", "Normal"], ["fine", "Fine (more zoom)"]].map(([v, t]) => el("option", { value: v, selected: v === S.detail }, t)));
  detail.addEventListener("change", () => { S.detail = detail.value; plan(); });
  const body = el("div", { id: "plan-body" }, S.plan ? planView() : el("div", { class: "muted" }, "Planning..."));
  mount(panel, el("div", { class: "ap-card" }, el("h2", {}, "3  Sites"),
    el("p", { class: "ap-note" }, "Every clip, mounting hole and the label the drawing knows, where the camera can see them. Switch off what you do not want checked."),
    el("label", { class: "ap-field" }, "Detail", detail)), body);
}

async function plan() {
  if (!S.cap || !S.ident) return;
  const r = await act(null, () => api("POST", "/api/auto/plan", { capture_id: S.cap.id, detail: S.detail, off: [...S.off], serial: S.cam,
    label: S.label, moves: S.moves }));
  if (!r) return;
  S.plan = r; S.build = null; S.saved = null;
  if (S.label && r.label && r.label.source === "clicked") {
    toast(r.label.found ? "Label found where you clicked." : "No label edge found there: a label-sized box is centred on your click.", r.label.found ? "ok" : "info");
  }
  if (S.step === "sites") { const b = $("plan-body"); if (b) mount(b, planView()); }
  renderSteps(); draw();
}

// lane CADFIX: the next click on the picture places the label ("Click the label") or moves one site ("Move")
function startPick(pick) {
  if (!S.plan || S.job) return;
  S.pick = pick; S.drawing = false; $("view").classList.add("draw");
  toast(pick.kind === "label" ? "Click on the label in the picture." : "Click on the picture where " + pick.name + " really is.", "info");
  const b = $("plan-body"); if (b) mount(b, planView());
}

function planView() {
  const p = S.plan;
  const rows = (p.all_sites || []).map((s) => {
    const cb = el("input", { type: "checkbox", checked: s.visible && !S.off.has(s.id), disabled: !s.visible, "aria-label": "Check " + s.name });
    cb.addEventListener("change", () => { if (cb.checked) S.off.delete(s.id); else S.off.add(s.id); plan(); });
    const shot = (p.shots || []).find((x) => x.sites.includes(s.id));
    const move = button(S.pick && S.pick.id === s.id ? "Click on it..." : "Move", () => startPick({ kind: "move", id: s.id, name: s.name }),
      { kind: "sm", title: "Click on the picture where " + s.name + " really is" });
    return el("tr", { class: s.enabled ? "" : "off" }, el("td", {}, cb), el("td", {}, s.name, s.moved ? el("span", { class: "ap-tag" }, "moved") : null, " ", move),
      el("td", { class: "small" }, s.check), el("td", { class: "ap-num" }, fmtNum(s.need_px_per_mm, 1) + " px/mm"),
      el("td", { class: "ap-num small" }, shot ? "shot " + shot.order + (shot.detail_ok ? "" : " (max zoom)") : (s.why_off || (p.camera === "fixed" ? (s.detail_ok === false ? "too little detail" : "overview") : "-"))));
  });
  const head = el("tr", {}, el("th", {}, ""), el("th", {}, "Site"), el("th", {}, "Check"), el("th", {}, "Needs"), el("th", {}, "Shot"));
  const est = p.camera === "ptz"
    ? el("div", {}, el("div", { class: "ap-big" }, secs(p.estimate_s) + " a part"),
      el("div", { class: "small muted" }, (p.shots || []).length + " close-ups; moves " + secs(p.moves_s) + ", focus and grab " + secs(p.focus_s) +
        (p.naive_order_s > p.estimate_s + 0.05 ? "; route order saves " + secs(p.naive_order_s - p.estimate_s) : "")),
      p.model && !p.model.calibrated ? el("div", { class: "ap-warn" }, "The camera is not calibrated: the time and the aim are estimates. Calibrate it on the Cameras page for a closer plan.") : null)
    : el("div", { class: "ap-note" }, p.note || "Fixed camera.");
  const lab = p.label;
  const labelLine = el("div", { class: "ap-row" },
    button(S.pick && S.pick.kind === "label" ? "Click on the label..." : (lab ? "Click the label again" : "Click the label"),
      () => startPick({ kind: "label" }), { kind: lab ? "sm" : null, title: "Click on the label in the picture: its close-up and code check are planned there" }),
    el("span", { class: "small muted" }, lab ? "Label at " + Math.round(lab.x) + ", " + Math.round(lab.y) + (lab.source === "clicked" ? " (clicked)" : " (found)") : "No label found: click it on the picture."),
    Object.keys(S.moves).length ? button("Put the sites back", () => { S.moves = {}; plan(); }, { kind: "sm" }) : null);
  const hint = S.pick ? el("div", { class: "ap-warn", role: "status" }, S.pick.kind === "label" ? "Click on the label in the picture." : "Click on the picture where " + S.pick.name + " really is.",
    " ", button("Cancel", () => { S.pick = null; $("view").classList.remove("draw"); mount($("plan-body"), planView()); }, { kind: "sm" })) : null;
  return el("div", {}, el("div", { class: "ap-card" }, est),
    el("div", { class: "ap-card" }, labelLine, hint),
    el("div", { class: "ap-card" }, el("table", { class: "ap-sites" }, el("thead", {}, head), el("tbody", {}, ...rows))),
    el("div", { class: "ap-card" }, el("h2", {}, "On the overview picture"),
      el("ul", { class: "ap-ev" }, ...(p.overview_checks || []).map((c) => el("li", {}, c.name + ": " + c.check)))),
    el("div", { class: "ap-row ap-actions" }, button("Next: capture and teach", () => go("capture"), { kind: "primary" })));
}

// ------------------------------------------------------------------ step 4: capture and teach
function stepCapture() {
  const panel = $("panel");
  const tiles = el("div", { class: "ap-tiles", id: "tiles" });
  const box = el("div", { id: "cap-job" });
  const n = (S.plan && S.plan.shots ? S.plan.shots.length : 0);
  const start = button(S.build ? "Capture and teach again" : "Capture and teach", (e, b) => capture(b), { kind: S.build ? null : "primary",
    disabled: !can("technician"), why: needRole("technician") });
  // lane TUNE: rounds of the good part - every close-up and the overview again, back to the overview pose in between,
  // so the limits come from the spread of the good values (aim and focus repeatability included), not from one picture
  const rounds = el("input", { type: "number", min: "1", max: "20", step: "1", value: String(S.rounds), class: "ap-rounds", "aria-label": "Rounds of pictures of the good part" });
  const est = el("span", { class: "small muted", id: "cap-est" });
  const showEst = () => { const k = Math.max(1, Math.min(20, Number(rounds.value) || 1)); est.textContent = n ? "about " + secs(k * (S.plan.estimate_s || 0) + 3 * (k - 1)) + " with the good part in view" : k + " overview pictures"; };
  rounds.addEventListener("input", () => { S.rounds = Math.max(1, Math.min(20, Number(rounds.value) || 1)); showEst(); });
  showEst();
  mount(panel, el("div", { class: "ap-card" }, el("h2", {}, "4  Capture and teach"),
    el("p", { class: "ap-note" }, n ? "The camera visits " + n + " close-ups (about " + secs(S.plan.estimate_s) + " a round), focuses, takes each picture and goes back to the overview. It does this for every round on the same GOOD part, then teaches every check and sets each limit from the spread of all rounds." : "Every check is taught on the overview picture; each round takes a new overview picture of the good part."),
    el("div", { class: "ap-row" }, el("label", { class: "ap-field ap-inline" }, "Rounds", rounds), est,
      helpTip("", "One round for a quick draft; use multiple rounds to check repeatability before approval. Keep the same good part in view and do not touch it. More rounds show more of the real spread (aim, focus, light): a limit taught on one picture can raise NG on a good part. Checks whose good values spread too much are flagged 'unstable here' in the Review step.")),
    el("div", { class: "ap-row ap-actions" }, start), box), el("div", { class: "ap-card" }, el("h2", {}, "Close-ups"), tiles));
  paintTiles();
  if (S.build) mount(box, el("div", { class: "small" }, "Draft built: verification " + ((S.build.verification || {}).total || "-") + ". ", button("Review", () => go("review"), { kind: "sm primary" })));
}

function paintTiles() {
  const t = $("tiles");
  if (!t) return;
  const shots = (S.plan && S.plan.shots) || [];
  t.replaceChildren(...shots.map((s) => {
    const got = S.tiles.findLast((x) => x.shot === s.id);    // the latest round's picture
    return el("figure", { class: "ap-tile" + (got ? "" : " wait"), style: "margin:0" },
      got ? el("img", { src: prev(got.capture_id, 480), alt: "Close-up " + s.order }) : el("div", { class: "ph", "aria-hidden": "true" }),
      el("figcaption", { class: "cap" }, el("strong", {}, String(s.order) + " "), (s.names || []).join(", "),
        got ? el("div", { class: "muted" }, (got.rounds > 1 ? "round " + got.round + " of " + got.rounds + ", " : "") + "settled " + Math.round(got.settle_ms) + " ms" + (got.sharpness ? ", sharpness " + Math.round(got.sharpness) : "")) : el("div", { class: "muted" }, "zoom " + s.zoom)));
  }));
}

async function capture(b) {
  const r = await act(b, () => api("POST", "/api/auto/build", { capture_id: S.cap.id, serial: S.cam, rounds: S.rounds }));
  if (!r) return;
  S.tiles = []; S.build = null; S.saved = null; paintTiles();
  const res = await runJob(r.job_id, "Capture and teach", $("cap-job"), (item) => {
    if (item.overview && item.capture_id) {
      const thumb = new Image();
      thumb.onload = () => { if (S.step === "capture") { S.img = thumb; draw(); } };
      thumb.src = prev(item.capture_id, 1600);
    }
    if (item.shot) { S.tiles.push(item); paintTiles(); }
  });
  if (!res) { offerFoundPart(); return; }
  try { const st = await api("GET", "/api/auto/captures/" + enc(S.cap.id)); S.build = st.build; } catch { return; }
  S.leave = new Set(((S.build && S.build.tune) || {}).off_default || []);
  toast("Draft built: " + res.tools + " checks from " + (res.rounds || 1) + " round" + ((res.rounds || 1) > 1 ? "s" : "") + ", verification " + res.verification +
    (res.unstable ? ", " + res.unstable + " unstable here" : "") + ".", res.verification === "OK" ? "ok" : "error");
  go("review");
}

// QA4 (live, RH arch panel): Identify named the mirror twin (PT01356768 LH, 36 %, "not sure about the hand") and the
// build then stopped with "Wrong part or wrong hand: found PT01356769 RH, expected PT01356768": the locator knows the
// part, so offer it in one click (identify as that part, plan the sites again) instead of a dead end.
function offerFoundPart() {
  const box = $("cap-job");
  const st = box && box.querySelector("[role=status]");
  const m = st && /Wrong part or wrong hand: found (\S+?)(?: (LH|RH))?, expected (\S+?)\)/.exec(st.textContent || "");
  if (!m || !can("technician")) return;
  const found = m[1], hand = m[2] ? " " + m[2] : "";
  box.append(el("div", { class: "ap-row", style: "margin-top:6px" }, button("It is " + found + hand + ": use it and plan again", async (e, b) => {
    b.disabled = true;
    await identify(found);
    if (S.ident && S.ident.part_number === found) {
      go("sites"); await plan();
      toast("Now " + found + hand + ": check the sites, then Capture and teach.", "ok");
    } else b.disabled = false;
  }, { kind: "primary" })));
}

// ------------------------------------------------------------------ step 5: review
function lim(l) {
  if (!l) return "";
  return Object.entries(l).map(([k, v]) => valName(k) + (v.lo !== null && v.lo !== undefined ? " >= " + valNum(k, v.lo) : "") + (v.hi !== null && v.hi !== undefined ? " <= " + valNum(k, v.hi) : "")).join("; ");
}

// the value the check is judged on: the limited value that fails (LIVE2: the outline check failed on 'extra' while
// 'missing' was shown), else the first limited value, else the usual headline value
function val(row) {
  const v = row.values || {};
  const L = row.limits || {};
  const out = (k) => { const x = v[k], l = L[k]; return typeof x === "number" && l && ((l.lo !== null && l.lo !== undefined && x < l.lo) || (l.hi !== null && l.hi !== undefined && x > l.hi)); };
  const keys = Object.keys(L).filter((k) => v[k] !== undefined);
  const judged = keys.find(out) || keys[0];
  if (judged) return valName(judged) + " " + valNum(judged, v[judged]);
  for (const k of ["text", "area_pct", "defect_area_px", "score", "missing_pct", "de", "count"]) {
    if (v[k] !== undefined) return valName(k) + " " + valNum(k, v[k]);
  }
  return "";
}

function stepReview() {
  const b = S.build;
  const panel = $("panel");
  if (!b) { mount(panel, el("div", { class: "muted" }, "Capture and teach first.")); return; }
  const v = b.verification || {};
  const tune = b.tune || null;
  const capOf = (r, rnd) => (b.round_captures && b.round_captures[String(rnd)] && b.round_captures[String(rnd)][r.shot]) || null;
  // lane TUNE: per check the spread over the rounds (min / mean / max), the limit and the margin to the nearest good value;
  // "unstable here" with the reason and a suggestion; "Use" switches a check off before saving
  const limOf = (c) => (c.lo !== null && c.lo !== undefined ? ">= " + valNum(c.value, c.lo, 3) : "") + (c.hi !== null && c.hi !== undefined ? (c.lo !== null && c.lo !== undefined ? " " : "") + "<= " + valNum(c.value, c.hi, 3) : "");
  const spread = (r) => (r.stats || []).filter((c) => c.n).map((c) => el("div", { class: "ap-spread" + (c.unstable ? " warn" : "") },
    el("span", {}, valName(c.value) + ": " + valNum(c.value, c.min) + " / " + valNum(c.value, c.mean) + " / " + valNum(c.value, c.max)),
    el("span", { class: "muted" }, "  limit " + limOf(c) + (c.margin !== null && c.margin !== undefined ? ", margin " + valNum(c.value, c.margin) : ""))));
  // each check: its row (close-up, check, value, result, Use) and - after a multi-round build - a full-width row under it
  // with min / mean / max over the rounds, the limit, the margin, and why it is unstable here
  const rows = (b.rows || []).flatMap((r) => {
    const t = r.tool || r.id;
    const use = tune && r.status !== "left out" && t !== "locator" ? el("input", { type: "checkbox", checked: S.leave.has(t) ? null : true, "aria-label": "Use " + r.name }) : null;
    const worst = (r.stats || []).map((c) => c.worst_round).find((x) => x);
    const wcap = r.unstable && worst ? capOf(r, worst) : null;
    const cls = (r.unstable ? "ap-unstable" : "") + (S.leave.has(t) ? " ap-off" : "");
    const tr = el("tr", { class: cls + (tune && (r.stats || []).length ? " ap-has-sub" : "") },
      el("td", {}, r.capture_id ? el("img", { src: prev(r.capture_id, 240), alt: "Close-up of " + r.name, loading: "lazy" }) : el("span", { class: "muted small" }, "overview")),
      el("td", {}, el("div", {}, r.name), el("div", { class: "muted" }, r.check), r.unstable ? el("div", {}, el("span", { class: "ap-flag" }, "unstable here")) : null),
      el("td", { class: "ap-num" }, el("div", { class: "ap-val" }, val(r)), !tune && r.limits ? el("div", { class: "small muted ap-tol" }, ...lim(r.limits).split("; ").filter(Boolean).map((t) => el("div", {}, t))) : null),
      el("td", {}, el("span", { class: "ap-st " + (r.status === "left out" ? "left" : r.status) }, r.status || "-")),
      tune ? el("td", {}, use) : null);
    const sub = tune && ((r.stats || []).length || (r.reasons || []).length) ? el("tr", { class: "ap-sub " + cls },
      el("td", { colspan: "5" }, el("div", { class: "small ap-tol" }, ...spread(r)),
        ...((r.reasons || []).map((x) => el("div", { class: "ap-why" }, x))),
        r.unstable && r.suggestion ? el("div", { class: "ap-sug" }, "Suggestion: " + r.suggestion) : null,
        wcap ? el("a", { class: "small", href: prev(wcap, 1280), target: "_blank", rel: "noopener" }, "picture of round " + worst + " (nearest the limit)") : null)) : null;
    if (use) use.addEventListener("change", () => { if (use.checked) S.leave.delete(t); else S.leave.add(t); for (const x of [tr, sub]) if (x) x.classList.toggle("ap-off", !use.checked); });
    return sub ? [tr, sub] : [tr];
  });
  const okRounds = tune ? tune.verdicts.filter((x) => x.total === "OK").length : null;
  mount(panel,
    el("div", { class: "ap-card" }, el("h2", {}, "5  Review"),
      el("div", { class: "ap-row" }, el("span", {}, "On the good part:"), el("span", { class: "ap-st " + (v.ok ? "OK" : "NG") }, v.total || "-"),
        el("span", { class: "muted small" }, (b.tools || []).length + " checks, " + ((b.roles || []).length - 1) + " aimed close-ups")),
      tune ? el("div", { class: "small" }, "Limits from " + tune.rounds + " rounds of the good part: OK on " + okRounds + " of " + tune.rounds + " rounds" +
        (tune.unstable.length ? "; " + tune.unstable.length + " check" + (tune.unstable.length > 1 ? "s" : "") + " unstable here." : "."),
        helpTip("", "Each limit comes from all rounds (rules " + tune.rules + "): an 'at least' limit = smallest good value minus max(3 x sigma, a relative margin), never below a floor that still catches the fault (a blocked hole about 0 %, a missing clip, a missing label); 'at most' is the mirror. Min / mean / max are over the rounds; the margin is the distance from the limit to the nearest good value. Untick 'Use' to leave a check out of the saved draft."))
        : el("div", { class: "small ap-warn" }, "Limits taught on one picture: use 3 or more rounds, or 'Set limits from good results' after test runs, before approval."),
      b.capture && b.capture.elapsed_s ? el("div", { class: "small muted" }, (tune ? "Pictures" : "Close-ups") + " took " + secs(b.capture.elapsed_s) + " (plan " + secs(b.estimate_s) + (tune ? " a round" : "") + ").") : null),
    el("div", { class: "ap-card" }, el("table", { class: "ap-review" + (tune ? " tuned" : "") }, el("colgroup", {}, el("col", { class: "c-img" }), el("col", {}), el("col", { class: "c-val" }), el("col", { class: "c-st" }), tune ? el("col", { class: "c-use" }) : null),
      el("thead", {}, el("tr", {}, el("th", {}, "Close-up"), el("th", {}, "Check"), el("th", {}, tune ? "Value" : "Value / tolerance"), el("th", { "aria-label": "Result" }, ""), tune ? el("th", {}, "Use") : null)), el("tbody", {}, ...rows))),
    (b.dropped || []).length ? el("div", { class: "ap-card" }, el("h2", {}, "Left out"), el("ul", { class: "ap-ev" }, ...b.dropped.map((d) => el("li", { title: String(d.why || "") }, (d.name || d.id) + ": " + plainWhy(d.why))))) : null,
    (b.notes || []).length ? el("div", { class: "ap-card" }, el("ul", { class: "ap-ev" }, ...b.notes.map((n) => el("li", {}, n)))) : null,
    el("div", { class: "ap-row ap-actions" }, button("Next: save the draft", () => go("save"), { kind: "primary" })));
}

// ------------------------------------------------------------------ step 6: save
function stepSave() {
  const panel = $("panel");
  const name = el("input", { type: "text", maxlength: "80", value: (S.build && S.build.name) || "", "aria-label": "Program name" });
  const num = el("input", { type: "number", min: "1", max: "9999", placeholder: "next free", "aria-label": "Program number" });
  const out = el("div", { id: "save-out" });
  // QA4 (QA4-C p6): an emptied name went in as "" and the server saved its own default without a word; put the
  // default back in the box so the user sees the name it is saved under
  const save = button("Save draft", (e, b) => {
    if (!name.value.trim() && S.build && S.build.name) { name.value = S.build.name; toast("No name typed: saved as '" + S.build.name + "'", "info"); }
    return doSave(b, name.value.trim(), num.value);
  }, { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  mount(panel, el("div", { class: "ap-card" }, el("h2", {}, "6  Save draft"),
    el("p", { class: "ap-note" }, "Saved as a DRAFT: nothing is approved or activated. Open it in Program Studio, or try it once now in Test mode."),
    el("label", { class: "ap-field" }, "Name", name), el("label", { class: "ap-field" }, "Number", num),
    el("div", { class: "ap-row ap-actions", style: "margin-top:8px" }, save)), out);
  if (S.saved) savedView();
}

async function doSave(b, name, number) {
  const r = await act(b, () => api("POST", "/api/auto/save", { capture_id: S.cap.id, name: name || "", number: number ? Number(number) : null, off: [...S.leave] }),
    (x) => "Saved program No." + String(x.number).padStart(3, "0") + " rev " + x.revision + " (draft)");
  if (!r) return;
  S.saved = r; renderSteps(); savedView();
}

function savedView() {
  const r = S.saved;
  const tryBtn = button("Try it now", (e, b) => tryNow(b), { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  mount($("save-out"), el("div", { class: "ap-card" }, el("div", { class: "ap-big" }, "Program No." + String(r.number).padStart(3, "0") + " rev " + r.revision + " (draft)"),
    el("div", { class: "ap-row", style: "margin-top:8px" }, el("a", { class: "btn", href: r.url }, "Open in Studio"), tryBtn),
    el("p", { class: "ap-note" }, "Try it now loads the draft as a Test-mode trial on this station and triggers it once; the result opens on the Run screen.")));
}

async function tryNow(b) {
  const r = S.saved;
  const ok = await act(b, async () => {
    await api("POST", "/api/station/trial", { number: r.number, revision: r.revision });
    return api("POST", "/api/station/trigger", { test: true });
  });
  if (ok) location.href = "/run";
}

// ------------------------------------------------------------------ start
async function start() {
  layout();
  const cid = qs.get("capture");
  if (cid) {
    try {
      const st = await api("GET", "/api/auto/captures/" + enc(cid));
      setPicture(st.capture);
      S.cam = (st.capture.source || {}).camera || null;
      S.ident = st.identify || null;
      S.plan = st.identify ? st.plan || null : null;
      if (S.plan) { S.detail = S.plan.detail || "normal"; S.off = new Set(S.plan.off || []); }
      S.build = st.build || null;
      go(S.build ? "review" : S.plan ? "sites" : "identify");
      if (!S.ident) identify();
      return;
    } catch { /* fall through to step 1 */ }
  }
  go("camera");
}

start();
