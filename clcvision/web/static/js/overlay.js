// SVG overlays drawn from ToolResult.overlays (image px, pixel-centred). SVG pixels are edge-anchored, so the
// group is shifted by half a pixel. Stroke widths are in screen pixels (non-scaling) so lines stay crisp at any zoom.
import { el, svgEl } from "/static/js/common.js";

const COLOR = { ok: "#2ecc40", ng: "#ff3b30", warn: "#ffb300", info: "#4aa3ff" };

function circleParams(p) {
  if (!p.length || p[0].length < 2) return null;
  const [cx, cy] = p[0];
  let r = null;
  if (p[0].length >= 3) r = p[0][2];
  else if (p.length >= 2 && p[1].length === 1) r = p[1][0];
  else if (p.length >= 2) r = Math.hypot(p[1][0] - cx, p[1][1] - cy);
  return r ? [cx, cy, Math.abs(r)] : null;
}

// night 2 QA: labels must not pile up (9 paint spots wrote "Midnight" on top of each other; two tools sharing a box
// corner printed one name over the other). A label moves up a line when it would cover another one; the same text
// already written right there is not written again. Returns the y to use, or null to skip the label.
function placeLabel(placed, label, x, y, scale) {
  if (!placed) return y;
  const h = 14 * scale, w = Math.max(1, String(label).length) * 7.4 * scale;
  for (let k = 0; k < 4; k++) {
    const yy = y - k * h * 1.05;
    const b = [x, yy - h, x + w, yy + 2 * scale];
    const hit = placed.find((q) => b[0] < q.b[2] && b[2] > q.b[0] && b[1] < q.b[3] && b[3] > q.b[1]);
    if (!hit) { placed.push({ b, label }); return yy; }
    if (hit.label === label) return null;
  }
  return null;
}

function drawOne(g, o, scale, placed) {
  const c = COLOR[o.style] || COLOR.info;
  const pts = o.points || [];
  const stroke = { fill: "none", stroke: c, "stroke-width": 2, "vector-effect": "non-scaling-stroke" };
  let anchor = pts.length ? pts[0] : null;
  if ((o.kind === "polygon" || o.kind === "polyline" || o.kind === "line") && pts.length >= 2) {
    g.appendChild(svgEl(o.kind === "polygon" ? "polygon" : "polyline", { ...stroke, points: pts.map((q) => q[0] + "," + q[1]).join(" ") }));
    if (o.kind !== "polygon") anchor = pts[pts.length - 1];
  } else if (o.kind === "point") {
    const a = 7 * scale;
    for (const q of pts) g.appendChild(svgEl("path", { ...stroke, d: "M" + (q[0] - a) + " " + q[1] + "h" + 2 * a + "M" + q[0] + " " + (q[1] - a) + "v" + 2 * a }));
  } else if (o.kind === "circle") {
    const cp = circleParams(pts);
    if (cp) { g.appendChild(svgEl("circle", { ...stroke, cx: cp[0], cy: cp[1], r: cp[2] })); anchor = [cp[0] - cp[2], cp[1] - cp[2]]; }
  }
  const y = o.label && anchor ? placeLabel(placed, o.label, anchor[0], anchor[1] - 5 * scale, scale) : null;
  if (y !== null) {
    g.appendChild(svgEl("text", { x: anchor[0], y, fill: c, "font-size": 13 * scale, "stroke-width": 3 * scale }, o.label));
  }
}

// Operation-screen pass (2026-11-25, lane RUN): every tool window carries its number "T001" (program order, 3 digits) in the
// tool's judgement colour: green OK, red NG, yellow not evaluated (error / not run), grey report only. The colour
// comes from the theme (CSS classes tno ok|ng|ne|ro), the number from the tool's place in the result (program order).
export const toolNo = (index) => "T" + String(index + 1).padStart(3, "0");
const TNO_CLASS = { OK: "ok", NG: "ng", ERROR: "ne", NOT_EXECUTED: "ne", REPORT_ONLY: "ro" };

// Bounding box [x0, y0, x1, y1] of one overlay (image px), or null.
function overlayBox(o) {
  const pts = o.points || [];
  if (o.kind === "circle") {
    const cp = circleParams(pts);
    return cp ? [cp[0] - cp[2], cp[1] - cp[2], cp[0] + cp[2], cp[1] + cp[2]] : null;
  }
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const q of pts) if (q.length >= 2) { x0 = Math.min(x0, q[0]); y0 = Math.min(y0, q[1]); x1 = Math.max(x1, q[0]); y1 = Math.max(y1, q[1]); }
  return Number.isFinite(x0) && Number.isFinite(y0) ? [x0, y0, x1, y1] : null;
}

// Box [x0, y0, x1, y1] of everything a tool drew (image px), or null. QA pass (2026-11-25): a tool that looks at the
// whole picture (its window is the image, e.g. a code read or a brightness check) wrote its number on the image corner,
// far from what it found. When such a tool also drew a smaller mark (the code it read), the whole-image window is left
// out, so the number sits on that mark; a tool with only the whole-image window keeps the corner (that is its window).
function toolBox(overlays, width, height) {
  const boxes = (overlays || []).map(overlayBox).filter(Boolean);
  if (!boxes.length) return null;
  const whole = (b) => width > 0 && height > 0 && b[2] - b[0] >= 0.9 * width && b[3] - b[1] >= 0.9 * height;
  const marks = boxes.filter((b) => !whole(b));
  const use = marks.length ? marks : boxes;
  return [Math.min(...use.map((b) => b[0])), Math.min(...use.map((b) => b[1])), Math.max(...use.map((b) => b[2])), Math.max(...use.map((b) => b[3]))];
}

// The number goes inside the window's top-left corner; a small window (a found code, a dot) gets it just above, so the
// number does not cover what the tool found.
function numberPos(box, scale) {
  const x = box[0] + 3 * scale;
  if (box[3] - box[1] >= 48 * scale || box[1] < 24 * scale) return [x, box[1] + 20 * scale];
  return [box[0], box[1] - 5 * scale];
}

function drawNumber(g, t, index, scale, placed, width, height) {
  const cls = TNO_CLASS[t.status_name];
  const box = cls ? toolBox(t.overlays, width, height) : null;
  if (!box) return;
  const label = toolNo(index);
  const [x, y0] = numberPos(box, scale);
  const y = placeLabel(placed, label, x, y0, scale * 1.5);
  if (y === null) return;
  g.appendChild(svgEl("text", { class: "tno " + cls, x, y, "font-size": 19 * scale, "stroke-width": 3.5 * scale }, label));
}

// tools: tool views ({tool_id, camera_role, overlays}); only overlays of tools on this camera role are drawn.
// opts.numbers: also write the tool number (T001...) on each tool window (the Run screen).
export function drawOverlays(svg, tools, role, width, height, opts = {}) {
  svg.replaceChildren();
  svg.setAttribute("viewBox", "0 0 " + width + " " + height);
  const scale = Math.max(width, height) / 900;
  const root = svgEl("g", { transform: "translate(0.5 0.5)" });
  const placed = [];
  (tools || []).forEach((t, index) => {
    if (role && t.camera_role && t.camera_role !== role) return;
    const g = svgEl("g", { class: "tool", "data-tool": t.tool_id });
    if (opts.numbers) drawNumber(g, t, index, scale, placed, width, height);   // first, so the names move instead
    for (const o of t.overlays || []) drawOne(g, o, scale, placed);
    root.appendChild(g);
  });
  svg.appendChild(root);
}

export function highlight(container, toolId) {
  container.querySelectorAll("svg.ovl").forEach((svg) => {
    svg.classList.toggle("dim", !!toolId);
    svg.querySelectorAll("g.tool").forEach((g) => g.classList.toggle("hl", g.dataset.tool === toolId));
  });
}

// QA3: a picture removed by the retention clean-up (lane OPS janitor) is routine, not a fault: say so instead of
// "missing or unreadable ... check the evidence store". The ledger answers GET /api/ops/retention/removed/{id}.
const MISSING = (role) => "Evidence image for camera '" + role + "' is missing or unreadable. The judgement record is still valid; check the evidence store (Diagnostics > disk).";
export async function missingText(url, role) {
  const m = /\/results\/(\d+)\//.exec(String(url || ""));
  if (m) {
    try {
      const r = await fetch("/api/ops/retention/removed/" + m[1]);
      if (r.ok) {
        const j = await r.json();
        if (j && j.text) return j.text + ". The result record stays; old pictures are cleared to keep the disk free (retention: Health page).";
      }
    } catch { /* fall back to the generic text */ }
  }
  return MISSING(role);
}

// One evidence image with its overlays; shows a clear message when the stored file is missing.
export function evidenceViewer(image, tools, opts = {}) {
  const svg = svgEl("svg", { class: "ovl", "aria-hidden": "true" });
  const img = el("img", { src: image.image_url, alt: "Evidence image, camera " + image.role, decoding: "async" });
  const box = el("div", { class: "viewer" + (opts.selected ? " sel" : ""), title: opts.title || null }, img, svg,
    opts.label === false ? null : el("span", { class: "vlabel" }, image.role + (image.camera_serial ? " - " + image.camera_serial : "")));
  img.addEventListener("load", () => drawOverlays(svg, tools, image.role, img.naturalWidth, img.naturalHeight));
  img.addEventListener("error", () => {
    const note = el("div", { class: "vmissing" }, MISSING(image.role));
    box.replaceChildren(note);
    missingText(image.image_url, image.role).then((t) => { note.textContent = t; });
  });
  return box;
}

// Night 2 (2026-11-23): zoomable image for the Run screen (controller style). Mouse wheel zooms around the cursor, drag
// pans, double-click (or "0") fits, "+"/"-" zoom. The image is sized in CSS pixels (not CSS-scaled), so the SVG overlay
// strokes stay crisp at any zoom. A new image is decoded off-screen and then swapped in: no blank frame between
// back-to-back results, and the zoom is kept while the image size stays the same (inspect one area part after part).
export function zoomViewer({ onZoom = null, onSize = null, numbers = false } = {}) {
  let img = el("img", { alt: "", draggable: "false" });
  const svg = svgEl("svg", { class: "ovl", "aria-hidden": "true" });
  const canvas = el("div", { class: "zv-canvas", hidden: true }, img, svg);
  const msg = el("div", { class: "zv-msg", hidden: true });
  const node = el("div", { class: "zv", tabindex: "0", role: "img",
    "aria-label": "Inspection image. Mouse wheel zooms, drag moves, double-click fits." }, canvas, msg);
  let nat = null, s = 1, tx = 0, ty = 0, fitMode = true, seq = 0;

  const fitScale = () => (nat && node.clientWidth && node.clientHeight ? Math.min(node.clientWidth / nat.w, node.clientHeight / nat.h) : 1);
  function apply() {
    if (!nat) return;
    canvas.style.width = nat.w * s + "px";
    canvas.style.height = nat.h * s + "px";
    canvas.style.transform = "translate(" + Math.round(tx) + "px, " + Math.round(ty) + "px)";
    if (onZoom) onZoom(s, fitMode);
  }
  function fit() {
    if (!nat) return;
    s = fitScale();
    tx = (node.clientWidth - nat.w * s) / 2;
    ty = (node.clientHeight - nat.h * s) / 2;
    fitMode = true;
    apply();
  }
  function zoomAt(f, cx, cy) {
    if (!nat) return;
    const fs = fitScale();
    const s2 = Math.min(Math.max(16, fs * 2), Math.max(fs * 0.5, s * f));
    tx = cx - (cx - tx) * (s2 / s);
    ty = cy - (cy - ty) * (s2 / s);
    s = s2;
    fitMode = false;
    apply();
  }
  node.addEventListener("wheel", (e) => {
    if (!nat) return;
    e.preventDefault();
    const r = node.getBoundingClientRect();
    zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });
  let drag = null;
  node.addEventListener("pointerdown", (e) => {
    if (!nat || e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, tx, ty, moved: false };
    node.setPointerCapture(e.pointerId);
  });
  node.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 4) return;
    drag.moved = true;
    tx = drag.tx + dx; ty = drag.ty + dy; fitMode = false;
    node.classList.add("panning");
    apply();
  });
  const end = () => { drag = null; node.classList.remove("panning"); };
  node.addEventListener("pointerup", end);
  node.addEventListener("pointercancel", end);
  node.addEventListener("dblclick", (e) => { e.preventDefault(); fit(); });
  node.addEventListener("keydown", (e) => {
    const cx = node.clientWidth / 2, cy = node.clientHeight / 2;
    if (e.key === "+" || e.key === "=") zoomAt(1.25, cx, cy);
    else if (e.key === "-") zoomAt(0.8, cx, cy);
    else if (e.key === "0") fit();
    else return;
    e.preventDefault();
  });
  if ("ResizeObserver" in window) new ResizeObserver(() => { if (fitMode) fit(); else apply(); }).observe(node);

  async function decode(url) {
    const my = ++seq;
    const pre = new Image();
    pre.decoding = "async";
    pre.draggable = false;
    pre.alt = "";
    pre.src = url;
    try { await pre.decode(); } catch (err) { return my === seq ? "error" : null; }
    return my === seq ? pre : null;
  }
  function swap(pre) {
    const w = pre.naturalWidth, h = pre.naturalHeight;
    const same = nat && nat.w === w && nat.h === h;
    nat = { w, h };
    canvas.replaceChild(pre, img);           // the decoded element itself: nothing to decode again, no flash
    img = pre;
    msg.hidden = true;
    canvas.hidden = false;
    if (!same || fitMode) fit(); else apply();
    if (onSize) onSize(w, h);
  }
  const api = {
    node,
    // Evidence image with its overlays. Resolves false when a newer image was asked for meanwhile.
    async show(url, tools, role) {
      const pre = await decode(url);
      if (pre === null) return false;
      if (pre === "error") {
        api.message(MISSING(role));
        const mine = seq;
        missingText(url, role).then((t) => { if (seq === mine && t !== MISSING(role)) api.message(t); });
        return false;
      }
      swap(pre);
      drawOverlays(svg, tools, role, nat.w, nat.h, { numbers });
      svg.hidden = false;
      return true;
    },
    // Live camera frame (no overlays).
    async showLive(url) {
      const pre = await decode(url);
      if (!pre || pre === "error") return false;
      swap(pre);
      svg.replaceChildren();
      svg.hidden = true;
      return true;
    },
    message(...content) {
      seq++;
      msg.replaceChildren(...content);
      msg.hidden = false;
      canvas.hidden = true;
      nat = null;
      if (onZoom) onZoom(null, true);
    },
    highlight(toolId) { highlight(node, toolId); },
    fit,
    zoomBy(f) { zoomAt(f, node.clientWidth / 2, node.clientHeight / 2); },
    size: () => nat,
  };
  return api;
}
