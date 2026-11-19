// Auto-detect (Program Studio): a pixel-by-pixel feature scan of the current image (or a dragged region) that
// proposes inspection checks. Candidates are drawn on the canvas (own SVG layer in the canvas world, image px) and
// listed with checkbox, colour, thumbnail, name, type and score; "Add selected" asks the server to add the chosen
// proposals to the open draft (unique ids, locator taught on the scan) and applies the result as ONE commit, so a
// single Undo removes everything that was added.
import { api, el, svgEl, toast, fmtNum } from "/static/js/common.js";
import { S, on, emit, commit, canEdit, permission, select } from "./store.js";
import { imageUrl } from "./library.js";

const DEG = Math.PI / 180;

function corners(s) {
  const t = (s.angle_deg || 0) * DEG, c = Math.cos(t), n = Math.sin(t), hw = s.w / 2, hh = s.h / 2;
  return [[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]].map(([x, y]) => [s.cx + x * c - y * n, s.cy + x * n + y * c]);
}

function shapeEl(s, attrs) {
  if (s.shape === "circle") return svgEl("circle", { cx: s.cx, cy: s.cy, r: s.r, ...attrs });
  const pts = s.shape === "polygon" ? s.points : corners(s);
  return svgEl("polygon", { points: pts.map((p) => p[0].toFixed(2) + "," + p[1].toFixed(2)).join(" "), ...attrs });
}

function bboxOf(c) { const [x, y, w, h] = c.bbox; return { x, y, w: Math.max(1, w), h: Math.max(1, h) }; }
function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

class ScanPanel {
  constructor(canvas) {
    this.canvas = canvas;
    this.scan = null;
    this.region = null;
    this.picked = new Set();
    this.hover = null;
    this.showHeat = false;
    this.showCands = true;
    this.regionMode = false;
    this.drag = null;
    this.busyMsg = "";
    this.imageId = null;
    this.autoRun = null;      // deep link ?autodetect=scan[&image=id][&region=x,y,w,h]: scan once the image is shown
    this.layer = svgEl("g", { class: "scan-layer", "pointer-events": "none" });
    canvas.world.appendChild(this.layer);
    this.panel = this.build();
    this.panel.hidden = true;
    document.body.appendChild(this.panel);
    const svg = canvas.svg;
    svg.addEventListener("pointerdown", (e) => this.onDown(e), true);
    svg.addEventListener("pointermove", (e) => this.onMove(e), true);
    svg.addEventListener("pointerup", (e) => this.onUp(e), true);
    svg.addEventListener("wheel", () => requestAnimationFrame(() => this.draw()), { passive: true });
    new ResizeObserver(() => requestAnimationFrame(() => this.draw())).observe(canvas.host);
    canvas.imageEl.addEventListener("load", () => requestAnimationFrame(() => this.draw()));
    on("image", () => this.imageChanged());
    on("role", () => this.imageChanged());
    on("program", () => this.renderFooter());
  }

  // ------------------------------------------------------------------------------------------- panel
  build() {
    const b = (label, title, onclick, cls = "btn sm") => el("button", { class: cls, type: "button", title, onclick }, label);
    this.btnScan = b("Scan image", "Scan the whole image shown on the canvas (or the region)", () => this.run(), "btn sm primary");
    this.btnRegion = b("Drag region", "Drag a rectangle around the part on the canvas; it is scanned right away", () => this.toggleRegion());
    this.btnClear = b("Whole image", "Forget the region: scan the whole image", () => { this.region = null; this.draw(); this.renderStatus(); });
    this.status = el("div", { class: "scan-status faint" }, "Scan the image to find clips, holes, vents, labels, codes, colours, edges and a locator.");
    this.chkCands = el("input", { type: "checkbox", onchange: () => { this.showCands = this.chkCands.checked; this.draw(); } });
    this.chkCands.checked = true;
    this.chkHeat = el("input", { type: "checkbox", onchange: () => { this.showHeat = this.chkHeat.checked; this.draw(); } });
    this.list = el("div", { class: "scan-list" });
    this.count = el("span", { class: "faint" }, "");
    this.btnAdd = b("Add selected", "Add the ticked checks to the draft (one undo step)", () => this.add(), "btn primary");
    this.footNote = el("div", { class: "scan-foot faint" }, "");
    return el("section", { class: "scan-panel st-pane", id: "scan-panel", "aria-label": "Auto-detect" },
      el("header", { class: "scan-head" }, el("b", {}, "Auto-detect"), el("span", { class: "faint" }, " feature scan"),
        b("\u00d7", "Close (the candidates stay until the image changes)", () => this.close(), "btn sm scan-close")),
      el("div", { class: "scan-ctrls" }, this.btnScan, this.btnRegion, this.btnClear),
      this.status,
      el("div", { class: "scan-ctrls" },
        el("label", { class: "scan-chk" }, this.chkCands, " Candidates"),
        el("label", { class: "scan-chk" }, this.chkHeat, " Heat map"),
        el("span", { class: "scan-sel" }, "Select ",
          b("suggested", "The scan's suggestion", () => this.pick("suggested")),
          b("all", "Every candidate with a proposal", () => this.pick("all")),
          b("none", "Clear the selection", () => this.pick("none")))),
      this.list,
      el("footer", { class: "scan-footer" }, this.btnAdd, this.count, this.footNote));
  }

  open() { this.panel.hidden = false; this.renderStatus(); this.renderFooter(); this.draw(); }
  close() { this.panel.hidden = true; this.regionMode = false; this.draw(); }
  toggle() { if (this.panel.hidden) this.open(); else this.close(); }

  imageChanged() {
    const id = S.images[S.role] || null;
    if (this.autoRun && id) {
      const want = this.autoRun.image;
      if (want && id !== want) { S.images[S.role] = want; emit("image", want); return; }
      this.autoRun = null;
      this.imageId = id;
      this.run();
      return;
    }
    if (id === this.imageId) return;
    this.imageId = id;
    if (this.scan) { this.scan = null; this.picked.clear(); this.region = null; this.list.replaceChildren(); }
    this.renderStatus(); this.renderFooter(); this.draw();
  }

  busy(msg) {
    this.busyMsg = msg;
    for (const x of [this.btnScan, this.btnRegion, this.btnAdd]) x.disabled = true;
    this.renderStatus();
  }

  idle() { this.busyMsg = ""; this.btnScan.disabled = false; this.btnRegion.disabled = false; this.renderStatus(); this.renderFooter(); }

  renderStatus() {
    if (this.busyMsg) { this.status.replaceChildren(el("span", { class: "spin" }), " " + this.busyMsg); return; }
    if (this.regionMode) { this.status.textContent = "Drag a rectangle around the part on the canvas (Esc cancels)."; return; }
    const g = this.region;
    const r = g ? " Region " + Math.round(g.w) + " x " + Math.round(g.h) + " px at " + Math.round(g.x) + ", " + Math.round(g.y) + "." : "";
    if (!this.scan) { this.status.textContent = (S.images[S.role] ? "Ready." : "Pick an image in the library first.") + r; return; }
    const sc = this.scan, t = sc.timing_ms || {};
    const warn = (sc.warnings || []).length ? " " + sc.warnings.join(" ") : "";
    this.status.textContent = plural(sc.candidates.length, "candidate") + " in " + fmtNum((t.total || 0) / 1000, 2) + " s (" +
      plural(sc.frames, "frame") + ", noise " + fmtNum(sc.noise.single_frame, 2) + " grey)." + r + warn;
  }

  renderFooter() {
    const n = this.picked.size;
    this.count.textContent = this.scan ? " " + n + " selected" : "";
    this.btnAdd.disabled = !this.scan || !n || !!this.busyMsg || !canEdit();
    this.btnAdd.title = !canEdit() ? permission("edit").why : "Add the ticked checks to the draft (one undo step)";
    const hasLoc = !!S.program && S.program.tools.some((t) => t.type && t.type.startsWith("locate."));
    this.footNote.textContent = !this.scan ? "" : hasLoc
      ? "Checks are fixtured to the program's locator when it finds the part on this image."
      : "The part locator is added (and taught on this image) when a ticked check needs it.";
  }

  proposalFor(cid) { return this.scan ? this.scan.proposals.find((p) => p.candidate_id === cid) || null : null; }

  pick(how) {
    if (!this.scan) return;
    this.picked = new Set(this.scan.proposals.filter((p) => how === "all" || (how === "suggested" && p.select)).map((p) => p.candidate_id));
    this.renderList(); this.renderFooter(); this.draw();
  }

  thumb(c) {
    const id = S.images[S.role];
    const W = this.canvas.imgW || this.scan.image_size.w, H = this.canvas.imgH || this.scan.image_size.h;
    const b = bboxOf(c), pad = Math.max(4, 0.25 * Math.max(b.w, b.h));
    const bw = b.w + 2 * pad, bh = b.h + 2 * pad, tw = 56, th = 42;
    const z = Math.min(tw / bw, th / bh, 4);
    const ox = (tw - bw * z) / 2 - (b.x - pad) * z, oy = (th - bh * z) / 2 - (b.y - pad) * z;
    const t = el("span", { class: "scan-thumb" });
    t.style.backgroundImage = "url(\"" + imageUrl(id) + "\")";
    t.style.backgroundSize = (W * z).toFixed(1) + "px " + (H * z).toFixed(1) + "px";
    t.style.backgroundPosition = ox.toFixed(1) + "px " + oy.toFixed(1) + "px";
    return t;
  }

  renderList() {
    if (!this.scan) { this.list.replaceChildren(); return; }
    const rows = this.scan.candidates.map((c) => {
      const p = this.proposalFor(c.id);
      const cb = el("input", { type: "checkbox", onchange: () => {
        if (cb.checked) this.picked.add(c.id); else this.picked.delete(c.id);
        this.renderFooter(); this.draw();
      } });
      cb.checked = this.picked.has(c.id);
      cb.disabled = !p;
      const tip = "SNR " + fmtNum(c.snr, 1) + " | contrast " + fmtNum(c.contrast, 1) + " grey | stability " + fmtNum(c.stability, 2) +
        " | distinct " + fmtNum(c.distinct, 2) + (p ? "\nTool: " + p.tool.type + " (" + p.tool.id + ")" : "\nNo usable check (ROI outside the image)");
      const sw = el("span", { class: "scan-sw" });
      sw.style.background = c.colour;
      const bar = el("i", {});
      bar.style.width = Math.round(c.score * 100) + "%";
      return el("label", { class: "scan-row" + (p ? "" : " scan-nop"), title: tip,
        onmouseenter: () => { this.hover = c.id; this.draw(); }, onmouseleave: () => { this.hover = null; this.draw(); } },
        cb, sw, this.thumb(c),
        el("span", { class: "scan-name" }, el("b", {}, c.id.slice(1) + ". " + (p ? p.name : c.name)),
          el("span", { class: "faint" }, c.kind_label + (p ? " \u00b7 " + p.tool.type : ""))),
        el("span", { class: "scan-score" }, el("span", { class: "scan-bar" }, bar), el("span", { class: "mono" }, fmtNum(c.score, 2))));
    });
    this.list.replaceChildren(...rows);
  }

  // ------------------------------------------------------------------------------------------- canvas layer
  draw() {
    const g = this.layer;
    g.replaceChildren();
    if (this.panel.hidden && !this.scan) return;
    const z = this.canvas.zoom || 1, W = this.canvas.imgW, H = this.canvas.imgH;
    if (this.scan && this.showHeat && W && !this.panel.hidden) {
      g.appendChild(svgEl("image", { href: this.scan.heat_url, x: -0.5, y: -0.5, width: W, height: H, preserveAspectRatio: "none", opacity: 0.8 }));
    }
    const r = this.drag ? this.dragRect() : this.region;
    if (r && !this.panel.hidden) g.appendChild(svgEl("rect", { class: "scan-region", x: r.x - 0.5, y: r.y - 0.5, width: r.w, height: r.h }));
    if (!this.scan || !this.showCands || this.panel.hidden) return;
    const fs = 12 / z;
    for (const c of this.scan.candidates) {
      const on = this.picked.has(c.id), hot = this.hover === c.id;
      const grp = svgEl("g", { class: "scan-cand" + (on ? " on" : "") + (hot ? " hot" : "") });
      grp.style.setProperty("--k", c.colour);
      if (c.kind === "edge" && c.metrics.segment) {
        const [x1, y1, x2, y2] = c.metrics.segment;
        grp.appendChild(svgEl("line", { x1, y1, x2, y2 }));
      } else if (c.kind === "edge_pair" && c.metrics.segments) {
        for (const [x1, y1, x2, y2] of c.metrics.segments) grp.appendChild(svgEl("line", { x1, y1, x2, y2 }));
      } else {
        grp.appendChild(shapeEl(c.shape, {}));
      }
      const p = (on || hot) ? this.proposalFor(c.id) : null;
      if (p && p.roi_px) grp.appendChild(shapeEl(p.roi_px, { class: "scan-roi" }));
      const b = bboxOf(c);
      grp.appendChild(svgEl("text", { x: b.x, y: b.y - 3 / z, "font-size": fs }, c.id.slice(1)));
      g.appendChild(grp);
    }
  }

  dragRect() {
    const d = this.drag, W = this.canvas.imgW, H = this.canvas.imgH;
    const x0 = Math.max(0, Math.min(d.x0, d.x1)), y0 = Math.max(0, Math.min(d.y0, d.y1));
    const x1 = Math.min(W, Math.max(d.x0, d.x1)), y1 = Math.min(H, Math.max(d.y0, d.y1));
    return { x: x0, y: y0, w: Math.max(0, x1 - x0), h: Math.max(0, y1 - y0) };
  }

  toggleRegion() {
    if (!S.images[S.role]) { toast("Pick an image in the library first.", "warn"); return; }
    this.regionMode = !this.regionMode;
    this.btnRegion.classList.toggle("active", this.regionMode);
    this.renderStatus();
  }

  cancelRegion() {
    this.regionMode = false; this.drag = null;
    this.btnRegion.classList.remove("active");
    this.draw(); this.renderStatus();
  }

  pt(e) { return this.canvas.toImage(this.canvas.screenPt(e)); }

  // Show the scanned region large (the panel covers the right of the viewport, so centre it in the free part).
  zoomToRegion() {
    const c = this.canvas, r = this.region;
    if (!r || !c.imgW) return;
    const box = c.host.getBoundingClientRect();
    const free = Math.max(200, box.width - (this.panel.hidden ? 0 : Math.max(0, box.right - this.panel.getBoundingClientRect().left)));
    const z = Math.min(free / r.w, box.height / r.h) * 0.94;
    c.autoFit = false;
    c.zoom = z;
    c.ox = free / 2 - (r.x + r.w / 2 - 0.5) * z;
    c.oy = box.height / 2 - (r.y + r.h / 2 - 0.5) * z;
    c.render();
    requestAnimationFrame(() => this.draw());
  }

  onDown(e) {
    if (!this.regionMode || e.button !== 0) return;
    e.stopPropagation(); e.preventDefault();
    const [x, y] = this.pt(e);
    this.drag = { x0: x, y0: y, x1: x, y1: y };
    this.canvas.svg.setPointerCapture(e.pointerId);
    this.draw();
  }

  onMove(e) {
    if (!this.drag) return;
    e.stopPropagation();
    const [x, y] = this.pt(e);
    this.drag.x1 = x; this.drag.y1 = y;
    this.draw();
  }

  onUp(e) {
    if (!this.drag) return;
    e.stopPropagation();
    const r = this.dragRect();
    this.drag = null;
    this.regionMode = false;
    this.btnRegion.classList.remove("active");
    if (r.w >= 24 && r.h >= 24) { this.region = r; this.run(); } else { toast("The region must be at least 24 x 24 px.", "warn"); }
    this.draw(); this.renderStatus();
  }

  // ------------------------------------------------------------------------------------------- server calls
  async run() {
    const id = S.images[S.role];
    if (!id) { toast("Pick an image in the library first.", "warn"); return; }
    const body = { image_ids: [id], role: S.role, program: S.program };
    if (this.region) body.region = { x: this.region.x, y: this.region.y, w: this.region.w, h: this.region.h };
    this.busy("Scanning the image pixel by pixel...");
    try {
      const res = await api("POST", "/api/scan", body, { quiet: true });
      this.scan = res;
      this.imageId = id;
      this.picked = new Set(res.proposals.filter((p) => p.select).map((p) => p.candidate_id));
      this.renderList();
      if (this.region) this.zoomToRegion();
    } catch (err) {
      toast("Auto-detect failed: " + err.message, "error", err.action || "");
    } finally {
      this.idle(); this.draw();
    }
  }

  async add() {
    if (!this.scan || !this.picked.size) return;
    if (!canEdit()) { toast(permission("edit").why, "warn"); return; }
    const ids = [...this.picked];
    this.busy("Adding " + plural(ids.length, "check") + " (teaching the locator on the scan)...");
    try {
      const res = await api("POST", "/api/scan/" + this.scan.scan_id + "/apply",
        { program: S.program, selected: ids, role: S.role, teach: "required" }, { quiet: true });
      const rep = res.report || {};
      const added = rep.added || [];
      const changed = commit("auto-detect: add " + plural(added.length, "tool"), (p) => {
        p.tools = res.program.tools;
        p.resources = res.program.resources;
        p.cameras = res.program.cameras;
      });
      if (changed && added.length) select(added.find((a) => !a.startsWith("locator")) || added[0]);
      const dropped = (rep.dropped || []).map((d) => d.name || d.id);
      toast("Added " + plural(added.length, "check") + (dropped.length ? "; not added (did not judge the scan OK): " + dropped.join(", ") : "") +
        ". Undo removes them again.", dropped.length ? "warn" : "ok");
      this.picked.clear();
      this.renderList();
    } catch (err) {
      toast("Could not add the checks: " + err.message, "error", err.action || "");
    } finally {
      this.idle(); this.draw();
    }
  }
}

let panel = null;

// Hook used by studio.js: binds the "Auto-detect" toolbar button (#btn-autodetect).
export function initScan(canvas) {
  if (panel) return panel;
  panel = new ScanPanel(canvas);
  const btn = document.getElementById("btn-autodetect");
  if (btn) btn.addEventListener("click", () => panel.toggle());
  window.addEventListener("keydown", (e) => { if (e.key === "Escape" && panel.regionMode) panel.cancelRegion(); });
  const q = new URLSearchParams(location.search);
  const mode = q.get("autodetect");
  if (mode === "1" || mode === "scan") panel.open();
  if (mode === "scan") {
    const reg = (q.get("region") || "").split(",").map(Number);
    if (reg.length === 4 && reg.every(Number.isFinite)) panel.region = { x: reg[0], y: reg[1], w: reg[2], h: reg[3] };
    panel.autoRun = { image: q.get("image") || null };
  }
  return panel;
}
