// Image canvas: zoom (wheel), pan (drag empty space, middle button or Space+drag), fit, pixel-accurate SVG
// overlays and ROI editing (draw / move / resize / rotate rect, circle, polygon) in image pixels.
// The image and every overlay share ONE SVG coordinate system in pixel-centred image coordinates: the
// <image> sits at (-0.5, -0.5), so overlay point (i, j) is exactly the centre of pixel (i, j) at any zoom.
// Edits are converted to part millimetres through the tool's fixture pose (store.frameFor) on release.
import { el, svgEl, toast } from "/static/js/common.js";
import { DEG, roiToPx, roiFromPx, pxOutline, toRectLocal, fromRectLocal, pointInShape, normAngle } from "./geometry.js";
import { S, on, emit, commit, toolById, selectedTool, select, frameFor, frameUsable, resultFor, canEdit, unitsFor } from "./store.js";
import { toolNo } from "./icons.js";

const MIN_SIZE = 2;          // smallest ROI edge / radius, image px
const HANDLE = 5;            // handle radius, screen px
const ROT_OFFSET = 26;       // rotate handle distance above a rect, screen px
const STYLES = ["ok", "ng", "warn", "info"];

function moved(g, dx, dy) {
  if (g.shape === "polygon") return { shape: "polygon", points: g.points.map((q) => [q[0] + dx, q[1] + dy]) };
  return { ...g, cx: g.cx + dx, cy: g.cy + dy };
}

// Corner (sx, sy = +-1) or edge (one of them 0) drag; the opposite corner / edge stays fixed.
function resized(g0, sx, sy, p, keepAspect) {
  const l = toRectLocal(g0, p);
  const fx = -sx * g0.w / 2, fy = -sy * g0.h / 2;
  let w = g0.w, h = g0.h;
  if (sx !== 0) w = Math.max(MIN_SIZE, sx * (l[0] - fx));
  if (sy !== 0) h = Math.max(MIN_SIZE, sy * (l[1] - fy));
  if (keepAspect && sx !== 0 && sy !== 0 && g0.w > 0 && g0.h > 0) {
    const k = Math.max(w / g0.w, h / g0.h);
    w = g0.w * k; h = g0.h * k;
  }
  const c = fromRectLocal(g0, [sx !== 0 ? fx + sx * w / 2 : 0, sy !== 0 ? fy + sy * h / 2 : 0]);
  return { shape: "rect", cx: c[0], cy: c[1], w, h, angle: g0.angle };
}

// The rotate handle sits on the rect's local -y axis, so angle = atan2(dx, -dy) (clockwise-positive).
function rotated(g0, p, snap) {
  let a = Math.atan2(p[0] - g0.cx, -(p[1] - g0.cy)) / DEG;
  if (snap) a = Math.round(a / 15) * 15;
  return { ...g0, angle: normAngle(a) };
}

function hasArea(g) {
  if (g.shape === "circle") return g.r > 0;
  if (g.shape === "polygon") return g.points.length >= 3;
  return g.w > 0 && g.h > 0;
}

function ptsAttr(list) { return list.map((q) => Number(q[0]).toFixed(3) + "," + Number(q[1]).toFixed(3)).join(" "); }

function statusCls(t, res) {
  if (!t.enabled) return "off";
  if (!res) return "";
  if (res.status_name === "OK") return "ok";
  if (res.status_name === "NG") return "ng";
  if (res.status_name === "REPORT_ONLY") return res.values && res.values.judgement === "NG" ? "ng" : "ok";
  if (res.status_name === "DISABLED") return "off";
  return "ne";
}

export class StudioCanvas {
  constructor(host, bar) {
    this.host = host;
    this.bar = bar;
    this.zoom = 1; this.ox = 0; this.oy = 0;
    this.imgW = 0; this.imgH = 0; this.imageId = null;
    this.autoFit = true;
    this.mode = "select";
    this.op = null;            // active pointer operation
    this.live = null;          // {id, g}: geometry being edited, image px
    this.drawPts = [];         // polygon being drawn, image px
    this.hover = null;
    this.selVertex = -1;
    this.showOverlays = true;
    this.spaceDown = false;
    this.raf = 0;
    this.svg = svgEl("svg", { class: "st-svg" });
    this.world = svgEl("g");
    this.imageEl = svgEl("image", { x: -0.5, y: -0.5, width: 0, height: 0, preserveAspectRatio: "none", "pointer-events": "none" });
    this.layerOv = svgEl("g", { "pointer-events": "none" });
    this.layerRoi = svgEl("g", { "pointer-events": "none" });
    this.layerEdit = svgEl("g");
    this.world.append(this.imageEl, this.layerOv, this.layerRoi, this.layerEdit);
    this.svg.appendChild(this.world);
    this.msg = el("div", { class: "st-vpmsg" }, "Pick an image in the library (left) to start.");
    host.append(this.svg, this.msg);
    this.buildBar();
    this.bindEvents();
    new ResizeObserver(() => (this.autoFit ? this.fit() : this.render())).observe(host);
    on("program", () => { this.refreshRoles(); this.render(); });
    on("select", () => { this.selVertex = -1; this.live = null; this.render(); });
    on("run", () => this.render());
  }

  buildBar() {
    this.btns = {};
    const b = (label, title, onclick, key) => {
      const x = el("button", { class: "btn", type: "button", title, onclick }, label);
      if (key) this.btns[key] = x;
      return x;
    };
    this.roleSel = el("select", { title: "Camera role shown on the canvas", onchange: () => { S.role = this.roleSel.value; emit("role", S.role); } });
    this.roleGrp = el("span", { class: "grp" }, "Camera ", this.roleSel);
    this.zoomLabel = el("span", { class: "mono faint" }, "-");
    this.readout = el("span", { class: "readout" }, "");
    this.bar.append(
      el("span", { class: "grp" },
        b("Select", "Select, move, resize and rotate (S). Arrow keys nudge the ROI (Shift = 10 px).", () => this.setMode("select"), "select"),
        b("Rect", "Draw a rectangle ROI for the selected tool (R)", () => this.setMode("rect"), "rect"),
        b("Circle", "Draw a circle ROI: drag from the centre (C)", () => this.setMode("circle"), "circle"),
        b("Polygon", "Draw a polygon ROI: click points; double-click, Enter or click the first point to close (P)", () => this.setMode("polygon"), "polygon")),
      el("span", { class: "grp" },
        b("Fit", "Fit the image (F)", () => this.fit()),
        b("1:1", "Actual pixels (1)", () => this.zoomTo(1)),
        b("+", "Zoom in (wheel)", () => this.zoomBy(1.25)),
        b("-", "Zoom out (wheel)", () => this.zoomBy(0.8)),
        this.zoomLabel),
      el("span", { class: "grp" }, b("Graphics", "Show or hide the result graphics of the last run (G)", () => this.toggleOverlays(), "ov")),
      this.roleGrp,
      this.readout);
    this.setMode("select");
    this.btns.ov.classList.add("on");
  }

  refreshRoles() {
    if (!S.program) return;
    const roles = S.program.cameras.map((c) => c.role);
    this.roleSel.replaceChildren(...roles.map((r) => el("option", { value: r }, r)));
    this.roleSel.value = S.role;
    this.roleGrp.hidden = roles.length < 2;
  }

  toggleOverlays() {
    this.showOverlays = !this.showOverlays;
    this.btns.ov.classList.toggle("on", this.showOverlays);
    this.render();
  }

  setMode(mode) {
    this.mode = mode;
    this.drawPts = [];
    this.op = null;
    for (const k of ["select", "rect", "circle", "polygon"]) if (this.btns[k]) this.btns[k].classList.toggle("on", k === mode);
    this.host.classList.toggle("mode-draw", mode !== "select");
    this.render();
  }

  bindEvents() {
    const svg = this.svg;
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const sp = this.screenPt(e);
      this.zoomAt(sp[0], sp[1], e.deltaY < 0 ? 1.2 : 1 / 1.2);
    }, { passive: false });
    svg.addEventListener("pointerdown", (e) => this.onDown(e));
    svg.addEventListener("pointermove", (e) => this.onMove(e));
    svg.addEventListener("pointerup", (e) => this.onUp(e));
    svg.addEventListener("pointercancel", () => this.cancel());
    svg.addEventListener("dblclick", (e) => this.onDouble(e));
    svg.addEventListener("contextmenu", (e) => e.preventDefault());
    svg.addEventListener("pointerleave", () => { this.hover = null; this.readout.textContent = ""; });
    window.addEventListener("keyup", (e) => { if (e.code === "Space") this.spaceDown = false; });
    window.addEventListener("blur", () => { this.spaceDown = false; });
  }

  screenPt(e) {
    const r = this.svg.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  }
  toImage(sp) { return [(sp[0] - this.ox) / this.zoom, (sp[1] - this.oy) / this.zoom]; }

  // ---------------------------------------------------------------- image + view
  setImage(imageId, url) {
    if (imageId === this.imageId) return;
    this.imageId = imageId;
    this.live = null;
    if (!imageId) {
      this.imgW = 0; this.imgH = 0;
      this.imageEl.setAttribute("href", "");
      this.msg.textContent = "Pick an image in the library (left) to start.";
      this.msg.hidden = false;
      this.render();
      return;
    }
    this.msg.textContent = "Loading image...";
    this.msg.hidden = false;
    const img = new Image();
    img.onload = () => {
      if (this.imageId !== imageId) return;
      const changed = img.naturalWidth !== this.imgW || img.naturalHeight !== this.imgH;
      this.imgW = img.naturalWidth;
      this.imgH = img.naturalHeight;
      S.imageDims[S.role] = { w: this.imgW, h: this.imgH };
      this.imageEl.setAttribute("width", this.imgW);
      this.imageEl.setAttribute("height", this.imgH);
      this.imageEl.setAttribute("href", url);
      this.msg.hidden = true;
      if (changed || this.autoFit) this.fit(); else this.render();
    };
    img.onerror = () => {
      if (this.imageId !== imageId) return;
      this.msg.textContent = "The image could not be loaded. Check the Library page.";
      this.msg.hidden = false;
    };
    img.src = url;
  }

  fit() {
    if (!this.imgW) { this.render(); return; }
    const r = this.host.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const z = Math.min(r.width / this.imgW, r.height / this.imgH) * 0.98;
    this.zoom = z;
    this.ox = (r.width - this.imgW * z) / 2 + 0.5 * z;
    this.oy = (r.height - this.imgH * z) / 2 + 0.5 * z;
    this.autoFit = true;
    this.render();
  }

  zoomAt(sx, sy, factor) {
    if (!this.imgW) return;
    const z = Math.min(64, Math.max(0.02, this.zoom * factor));
    const ux = (sx - this.ox) / this.zoom, uy = (sy - this.oy) / this.zoom;
    this.zoom = z;
    this.ox = sx - ux * z;
    this.oy = sy - uy * z;
    this.autoFit = false;
    this.render();
  }
  zoomBy(f) { const r = this.host.getBoundingClientRect(); this.zoomAt(r.width / 2, r.height / 2, f); }
  zoomTo(z) { this.zoomBy(z / this.zoom); }

  // ---------------------------------------------------------------- pointer handling
  capture(e) { try { this.svg.setPointerCapture(e.pointerId); } catch (err) { /* pointer already released */ } }

  geomOf(t) {
    if (this.live && this.live.id === t.id) return this.live.g;
    return roiToPx(t.roi, frameFor(t).pose);
  }

  // The selected tool if its ROI may be edited now; explains why not otherwise (fail closed: never convert
  // an edit through a fixture pose that does not belong to the displayed image).
  editTarget() {
    const t = selectedTool();
    if (!canEdit()) { toast("Read-only: your role cannot edit programs.", "warn"); return null; }
    if (!t) { toast("Select a tool on the right first, then draw its region.", "warn"); return null; }
    if (t.camera_role !== S.role) { toast("This tool inspects camera '" + t.camera_role + "'; switch the camera first.", "warn"); return null; }
    const f = frameFor(t);
    if (!frameUsable(f)) {
      toast("Fixture '" + t.fixture + "' has no pose on this image yet.", "warn",
        "Wait for the run to finish, or pick an image where the locator finds the part.");
      return null;
    }
    return t;
  }

  hitTool(p) {
    if (!S.program) return null;
    const sel = selectedTool();
    const order = S.program.tools.filter((t) => t.camera_role === S.role).reverse();
    if (sel) order.unshift(sel);
    for (const t of order) {
      if (t.camera_role !== S.role) continue;
      const g = this.geomOf(t);
      if (hasArea(g) && pointInShape(g, p)) return t;
    }
    return null;
  }

  startPan(e, sp) {
    this.op = { kind: "pan", sx: sp[0], sy: sp[1], ox: this.ox, oy: this.oy };
    this.host.classList.add("panning");
    this.capture(e);
  }

  onDown(e) {
    if (!this.imgW) return;
    this.host.focus({ preventScroll: true });
    const sp = this.screenPt(e), p = this.toImage(sp);
    if (e.button === 1 || (e.button === 0 && this.spaceDown)) { e.preventDefault(); this.startPan(e, sp); return; }
    if (e.button !== 0) return;
    if (this.mode === "rect" || this.mode === "circle") {
      if (!this.editTarget()) return;
      this.op = { kind: "draw", start: p, cur: p };
      this.capture(e);
      return;
    }
    if (this.mode === "polygon") {
      if (this.editTarget()) this.addPolyPoint(p);
      return;
    }
    const hd = e.target && e.target.dataset ? e.target.dataset.h : null;
    const t = selectedTool();
    if (hd && t) {
      if (this.editTarget()) this.startHandle(e, hd, p);
      return;
    }
    const hit = this.hitTool(p);
    if (hit && t && hit.id === t.id && canEdit()) {
      if (!this.editTarget()) return;
      this.op = { kind: "move", start: p, g0: this.geomOf(t) };
      this.capture(e);
      return;
    }
    if (hit) { select(hit.id); return; }
    this.startPan(e, sp);
  }

  startHandle(e, hd, p) {
    const t = selectedTool();
    const g0 = this.geomOf(t);
    const parts = hd.split(":");
    if (parts[0] === "m") {                       // insert a vertex on edge i -> i+1 and drag it
      const i = Number(parts[1]);
      const points = g0.points.map((q) => q.slice());
      points.splice(i + 1, 0, p);
      this.live = { id: t.id, g: { shape: "polygon", points } };
      this.selVertex = i + 1;
      this.op = { kind: "vertex", index: i + 1, g0: this.live.g, inserted: true };
    } else if (parts[0] === "v") {
      this.selVertex = Number(parts[1]);
      this.op = { kind: "vertex", index: this.selVertex, g0 };
    } else {
      this.op = { kind: parts[0], sx: Number(parts[1] || 0), sy: Number(parts[2] || 0), g0 };
    }
    this.op.start = p;
    this.capture(e);
    this.render();
  }

  onMove(e) {
    const sp = this.screenPt(e), p = this.toImage(sp);
    this.hover = p;
    this.updateReadout(p);
    const op = this.op;
    if (!op) {
      if (this.mode === "polygon" && this.drawPts.length) this.render();
      return;
    }
    if (op.kind === "pan") {
      this.ox = op.ox + (sp[0] - op.sx);
      this.oy = op.oy + (sp[1] - op.sy);
      this.autoFit = false;
      this.render();
      return;
    }
    if (op.kind === "draw") { op.cur = p; this.render(); return; }
    const t = selectedTool();
    if (!t) return;
    let g = null;
    if (op.kind === "move") g = moved(op.g0, p[0] - op.start[0], p[1] - op.start[1]);
    else if (op.kind === "c" || op.kind === "e") g = resized(op.g0, op.sx, op.sy, p, e.shiftKey);
    else if (op.kind === "rot") g = rotated(op.g0, p, e.shiftKey);
    else if (op.kind === "rad") g = { ...op.g0, r: Math.max(MIN_SIZE, Math.hypot(p[0] - op.g0.cx, p[1] - op.g0.cy)) };
    else if (op.kind === "vertex") {
      const points = op.g0.points.map((q) => q.slice());
      points[op.index] = p;
      g = { shape: "polygon", points };
    }
    if (g) {
      this.live = { id: t.id, g };
      op.changed = true;
      this.render();
    }
  }

  onUp(e) {
    const op = this.op;
    this.op = null;
    try { this.svg.releasePointerCapture(e.pointerId); } catch (err) { /* not captured */ }
    this.host.classList.remove("panning");
    if (!op || op.kind === "pan") return;
    if (op.kind === "draw") { this.finishDraw(op); return; }
    if (this.live && (op.changed || op.inserted)) this.commitLive(op.inserted ? "add vertex" : "edit ROI");
    else { this.live = null; this.render(); }
  }

  cancel() {
    this.op = null;
    this.live = null;
    this.drawPts = [];
    this.host.classList.remove("panning");
    this.render();
  }

  onDouble(e) {
    if (this.mode === "polygon") {
      e.preventDefault();
      const pts = this.drawPts;           // the double click's two presses added the same point twice
      while (pts.length > 1 && this.nearScreen(pts[pts.length - 1], pts[pts.length - 2])) pts.pop();
      this.closePolygon();
      return;
    }
    if (this.mode === "select" && !this.hitTool(this.toImage(this.screenPt(e)))) this.fit();
  }

  nearScreen(a, b) { return Math.hypot(a[0] - b[0], a[1] - b[1]) * this.zoom <= 8; }

  addPolyPoint(p) {
    const pts = this.drawPts;
    if (pts.length >= 3 && this.nearScreen(p, pts[0])) { this.closePolygon(); return; }
    pts.push(p);
    this.render();
  }

  closePolygon() {
    const t = this.editTarget();
    if (!t) return;
    if (this.drawPts.length < 3) { toast("A polygon needs at least 3 points.", "warn"); return; }
    this.live = { id: t.id, g: { shape: "polygon", points: this.drawPts.slice() } };
    this.drawPts = [];
    this.commitLive("draw polygon");
    this.setMode("select");
  }

  finishDraw(op) {
    const t = this.editTarget();
    if (!t) { this.render(); return; }
    const [x0, y0] = op.start, [x1, y1] = op.cur;
    let g;
    if (this.mode === "rect") {
      const w = Math.abs(x1 - x0), h = Math.abs(y1 - y0);
      if (w < MIN_SIZE || h < MIN_SIZE) { this.render(); return; }
      g = { shape: "rect", cx: (x0 + x1) / 2, cy: (y0 + y1) / 2, w, h, angle: 0 };
    } else {
      const r = Math.hypot(x1 - x0, y1 - y0);
      if (r < MIN_SIZE) { this.render(); return; }
      g = { shape: "circle", cx: x0, cy: y0, r };
    }
    this.live = { id: t.id, g };
    this.commitLive("draw " + g.shape);
    this.setMode("select");
  }

  commitLive(label) {
    const live = this.live;
    this.live = null;
    const t = live ? toolById(live.id) : null;
    if (!t) { this.render(); return; }
    const pose = frameFor(t).pose;
    commit(label, (p) => {
      const x = p.tools.find((q) => q.id === live.id);
      if (x) x.roi = roiFromPx(live.g, pose);
    });
    this.render();
  }

  nudge(dx, dy) {
    const t = this.editTarget();
    if (!t) return;
    this.live = { id: t.id, g: moved(this.geomOf(t), dx, dy) };
    this.commitLive("nudge ROI");
  }

  deleteVertex() {
    const t = selectedTool();
    if (!t || t.roi.shape !== "polygon" || this.selVertex < 0 || !this.editTarget()) return false;
    const g = this.geomOf(t);
    if (g.points.length <= 3) { toast("A polygon needs at least 3 points.", "warn"); return true; }
    const points = g.points.filter((q, i) => i !== this.selVertex);
    this.live = { id: t.id, g: { shape: "polygon", points } };
    this.selVertex = -1;
    this.commitLive("delete vertex");
    return true;
  }

  // Keys while focus is not in a form field. Returns true when handled.
  handleKey(e) {
    const k = e.key;
    if (k === "Escape") {
      if (this.op || this.drawPts.length || this.mode !== "select" || this.live) { this.cancel(); this.setMode("select"); return true; }
      return false;
    }
    if (this.mode === "polygon" && this.drawPts.length) {
      if (k === "Enter") { this.closePolygon(); return true; }
      if (k === "Backspace") { this.drawPts.pop(); this.render(); return true; }
    }
    if ((k === "Delete" || k === "Backspace") && this.selVertex >= 0) return this.deleteVertex();
    if (e.ctrlKey || e.metaKey || e.altKey) return false;
    const inCanvas = document.activeElement === this.host;
    if (inCanvas && k.startsWith("Arrow")) {
      const s = e.shiftKey ? 10 : 1;
      const d = { ArrowLeft: [-s, 0], ArrowRight: [s, 0], ArrowUp: [0, -s], ArrowDown: [0, s] }[k];
      if (d) { this.nudge(d[0], d[1]); return true; }
    }
    if (k === " " && inCanvas) { this.spaceDown = true; return true; }
    const keys = { s: "select", r: "rect", c: "circle", p: "polygon" };
    const lk = k.toLowerCase();
    if (keys[lk]) { this.setMode(keys[lk]); return true; }
    if (lk === "f") { this.fit(); return true; }
    if (k === "1") { this.zoomTo(1); return true; }
    if (lk === "g") { this.toggleOverlays(); return true; }
    return false;
  }

  updateReadout(p) {
    if (!this.imgW) { this.readout.textContent = ""; return; }
    let s = "x " + p[0].toFixed(1) + "  y " + p[1].toFixed(1) + " px";
    const t = selectedTool();
    if (t && t.camera_role === S.role) {
      const f = frameFor(t);
      if (frameUsable(f)) {
        const q = f.pose.inverseApply([p])[0];
        s += "  |  " + q[0].toFixed(3) + ", " + q[1].toFixed(3) + " " + unitsFor(t.camera_role) + (t.fixture ? " @" + t.fixture : "");
      }
    }
    this.readout.textContent = s;
  }

  // ---------------------------------------------------------------- drawing
  render() {
    if (this.raf) return;
    this.raf = requestAnimationFrame(() => { this.raf = 0; this.draw(); });
  }

  draw() {
    this.world.setAttribute("transform", "translate(" + this.ox + " " + this.oy + ") scale(" + this.zoom + ")");
    this.zoomLabel.textContent = this.imgW ? Math.round(this.zoom * 100) + "%" : "-";
    this.layerOv.replaceChildren();
    this.layerRoi.replaceChildren();
    this.layerEdit.replaceChildren();
    if (!this.imgW || !S.program) return;
    const fs = 12 / this.zoom;
    // QA 2026-11-25: at 1366x768 the picture is small and the names of every window and result overlapped. On a
    // small canvas the windows carry their number only (the selected one its name too; hover shows every name) and
    // result labels are shown for the selected tool and NG results only.
    const svg = this.layerRoi.ownerSVGElement;
    const compact = ((svg && svg.clientWidth) || 1000) < 760;
    const placed = [];
    if (this.showOverlays && S.run) {
      for (const r of S.run.tools) {
        const t = toolById(r.tool_id);
        if (t && t.camera_role !== S.role) continue;
        for (const ov of r.overlays || []) this.drawOverlay(ov, fs, compact && r.tool_id !== S.selected && ov.style !== "ng");
      }
    }
    // Setting navigator: every window carries its tool number (T001 = check 1); while a tool is being set up
    // (steps 3-5) the other windows are dimmed so the selected tool's window stands out.
    const dimOthers = !!S.selected && S.step >= 3 && S.step <= 5;
    for (const [ti, t] of S.program.tools.entries()) {
      if (t.camera_role !== S.role) continue;
      const fr = frameFor(t);
      const g = this.live && this.live.id === t.id ? this.live.g : roiToPx(t.roi, fr.pose);
      if (!hasArea(g)) continue;
      const sel = t.id === S.selected;
      const cls = ["roi", statusCls(t, resultFor(t.id)), sel ? "sel" : "", frameUsable(fr) ? "" : "stale", dimOthers && !sel ? "dim" : ""].join(" ");
      const outline = pxOutline(g);
      this.layerRoi.appendChild(svgEl("polygon", { class: cls, points: ptsAttr(outline) }));
      const top = outline.reduce((a, q) => (q[1] < a[1] || (q[1] === a[1] && q[0] < a[0]) ? q : a), outline[0]);
      const res = resultFor(t.id);
      const full = toolNo(ti) + " " + (t.name || t.id) + (frameUsable(fr) ? "" : " (fixture pose unknown)");
      const text = toolNo(ti) + ((dimOthers || compact) && !sel ? "" : " " + (t.name || t.id)) + (frameUsable(fr) ? "" : " (fixture pose unknown)");
      // labels that would sit on top of each other move down one line (at most three times)
      let y = top[1] - 4 / this.zoom;
      const w = text.length * fs * 0.58, h = fs * 1.1;
      for (let k = 0; k < 3 && placed.some((b) => top[0] < b.x + b.w && b.x < top[0] + w && y - h < b.y && b.y - h < y); k++) y += h;
      placed.push({ x: top[0], y, w });
      const label = svgEl("text", { x: top[0], y, "font-size": fs, "stroke-width": 3 / this.zoom,
        class: (res ? statusCls(t, res) : "") + (dimOthers && !sel ? " dim" : "") }, text);
      label.appendChild(svgEl("title", {}, full));
      this.layerRoi.appendChild(label);
    }
    const t = selectedTool();
    if (t && t.camera_role === S.role && canEdit() && this.mode === "select") this.drawHandles(t);
    this.drawDraft();
  }

  drawHandles(t) {
    const g = this.geomOf(t);
    if (!hasArea(g)) return;
    const z = this.zoom, r = HANDLE / z;
    const H = (q, h, cls = "hd", rad = r) => this.layerEdit.appendChild(svgEl("circle", { class: cls, cx: q[0], cy: q[1], r: rad, dataset: { h } }));
    if (g.shape === "rect") {
      const hw = g.w / 2, hh = g.h / 2;
      const top = fromRectLocal(g, [0, -hh]), rot = fromRectLocal(g, [0, -hh - ROT_OFFSET / z]);
      this.layerEdit.appendChild(svgEl("line", { class: "hdline", x1: top[0], y1: top[1], x2: rot[0], y2: rot[1] }));
      for (const [sx, sy] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) H(fromRectLocal(g, [sx * hw, sy * hh]), "c:" + sx + ":" + sy);
      for (const [sx, sy] of [[0, -1], [1, 0], [0, 1], [-1, 0]]) H(fromRectLocal(g, [sx * hw, sy * hh]), "e:" + sx + ":" + sy, "hd mid");
      H(rot, "rot", "hd rot");
    } else if (g.shape === "circle") {
      H([g.cx + g.r, g.cy], "rad");
    } else {
      g.points.forEach((q, i) => {
        const n = g.points[(i + 1) % g.points.length];
        H([(q[0] + n[0]) / 2, (q[1] + n[1]) / 2], "m:" + i, "hd mid", r * 0.75);
      });
      g.points.forEach((q, i) => H(q, "v:" + i, i === this.selVertex ? "hd vsel" : "hd"));
    }
  }

  drawDraft() {
    const L = this.layerEdit;
    if (this.op && this.op.kind === "draw") {
      const [x0, y0] = this.op.start, [x1, y1] = this.op.cur;
      if (this.mode === "rect") {
        L.appendChild(svgEl("rect", { class: "draft", x: Math.min(x0, x1), y: Math.min(y0, y1), width: Math.abs(x1 - x0), height: Math.abs(y1 - y0) }));
      } else {
        L.appendChild(svgEl("circle", { class: "draft", cx: x0, cy: y0, r: Math.hypot(x1 - x0, y1 - y0) }));
      }
    }
    if (this.mode === "polygon" && this.drawPts.length) {
      const pts = this.hover ? this.drawPts.concat([this.hover]) : this.drawPts;
      L.appendChild(svgEl("polyline", { class: "draft", points: ptsAttr(pts) }));
      for (const q of this.drawPts) L.appendChild(svgEl("circle", { class: "hd", cx: q[0], cy: q[1], r: 3.5 / this.zoom }));
    }
  }

  // Overlay contract (model/results.py Overlay): kind polygon | polyline | line | point | circle | text, points in
  // image px. "circle" accepts [[cx, cy, r]] or [[cx, cy], [x_on_circle, y_on_circle]].
  drawOverlay(ov, fs, noLabel = false) {
    const style = STYLES.includes(ov.style) ? ov.style : "info";
    const P = Array.isArray(ov.points) ? ov.points.filter((q) => Array.isArray(q) && q.length >= 2) : [];
    const L = this.layerOv;
    const s = 5 / this.zoom;
    if (ov.kind === "polygon" && P.length) L.appendChild(svgEl("polygon", { class: "ov " + style, points: ptsAttr(P) }));
    else if ((ov.kind === "polyline" || ov.kind === "line") && P.length) L.appendChild(svgEl("polyline", { class: "ov " + style, points: ptsAttr(P) }));
    else if (ov.kind === "circle" && P.length) {
      const c = P[0];
      const r = c.length > 2 ? c[2] : P.length > 1 ? Math.hypot(P[1][0] - c[0], P[1][1] - c[1]) : s;
      L.appendChild(svgEl("circle", { class: "ov " + style, cx: c[0], cy: c[1], r }));
    } else if (ov.kind === "point") {
      for (const q of P) {
        L.appendChild(svgEl("path", { class: "ov " + style, d: "M" + (q[0] - s) + " " + q[1] + "L" + (q[0] + s) + " " + q[1] + "M" + q[0] + " " + (q[1] - s) + "L" + q[0] + " " + (q[1] + s) }));
      }
    }
    if (ov.label && P.length && !noLabel) {
      L.appendChild(svgEl("text", { x: P[0][0] + 4 / this.zoom, y: P[0][1] + fs, "font-size": fs * 0.92, "stroke-width": 3 / this.zoom, class: style === "ng" ? "ng" : "" }, ov.label));
    }
  }
}
