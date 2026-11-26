// PTZ panel (lane PTZ, 2026-11-25): pan / tilt / zoom / focus of one camera, its extents mini-map (panorama with the
// current field of view; click to aim), calibration and panorama jobs with progress.
//
//   import { mountPtzPanel } from "/static/js/ptz-panel.js";
//   const panel = mountPtzPanel(element, serial, { live: true, liveImage: null, compact: false });
//   panel.refresh(); panel.destroy();
//
// opts.live      show the panel's own live picture (double-click it to centre a point). Default true.
// opts.liveImage an existing live <img> (Cameras page): double-click its stage to centre a point there.
// The panel hides itself for cameras that cannot pan, tilt or zoom, and stops polling when removed from the page.
import { el, api, toast } from "/static/js/common.js";
import { button, helpTip, can, needRole, dialog } from "/static/js/ui.js";

const POLL_MS = 1500;
const HOLD_MS = 260;

function ensureCss() {
  if (document.querySelector('link[href="/static/css/ptz.css"]')) return;
  document.head.appendChild(el("link", { rel: "stylesheet", href: "/static/css/ptz.css" }));
}

const num = (v, d = 1) => (v === null || v === undefined || Number.isNaN(Number(v)) ? "-" : Number(v).toFixed(d).replace(/\.0+$/, ""));

export function mountPtzPanel(root, serial, opts = {}) {
  ensureCss();
  const enc = encodeURIComponent(serial);
  const S = { desc: null, job: null, partialNext: 0, timer: null, dead: false, busy: false, holding: null,
    panoImg: null, panoId: null, liveTimer: null, sliderActive: false };
  root.classList.add("ptz-panel");
  root.replaceChildren(el("div", { class: "muted small" }, "Checking pan / tilt / zoom..."));

  // ------------------------------------------------------------------ building blocks
  const badge = el("span", { class: "ptz-badge" });
  const status = el("div", { class: "ptz-status small muted", role: "status", "aria-live": "polite" });
  const poseLine = el("div", { class: "ptz-pose mono small" });
  // QA4 (Casey: "capable of understanding camera extents"): the reach in numbers next to the pose
  const reachLine = el("div", { class: "ptz-reach small muted" });
  const map = el("canvas", { class: "ptz-map", width: 640, height: 300, tabindex: "0",
    "aria-label": "Extents map: the camera's reachable area with its current field of view. Click to aim there." });
  const mapNote = el("div", { class: "small muted" });
  const zoom = el("input", { type: "range", class: "ptz-zoom", min: "0", max: "100", step: "1", "aria-label": "Zoom" });
  const zoomText = el("span", { class: "mono small ptz-zoom-text" });
  const af = el("input", { type: "checkbox", "aria-label": "Autofocus" });
  const focus = el("input", { type: "range", class: "ptz-focus", min: "0", max: "100", step: "1", "aria-label": "Manual focus" });
  const bar = el("div", { class: "ptz-bar" }, el("span"));
  const jobText = el("div", { class: "small" });
  const jobBox = el("div", { class: "ptz-job", hidden: true }, jobText, bar);
  let live = null;

  const say = (text, kind = "") => { status.textContent = text || ""; status.className = "ptz-status small " + (kind ? kind + "-text" : "muted"); };
  // TIDYA h1 (QA2 #13): a refusal because a job runs ("A calibration is running on camera X") describes a state; it is
  // cleared by render() once that job is gone, like the busy line, instead of staying after "Calibration finished."
  const BUSY_CODES = ["ptz-job-running", "camera-busy", "station-busy"];
  const fail = (err) => {
    const text = (err && (err.message || err.code)) || String(err);
    say(text, "ng");
    if (err && BUSY_CODES.includes(err.code || err.error)) S.stateMsg = text;
  };

  async function post(path, body) {
    return api("POST", "/api/ptz/" + enc + path, body || {}, { quiet: true });
  }

  // ------------------------------------------------------------------ moving
  function stepUnits(axis) {
    const d = S.desc || {};
    const r = (d.ranges || {})[axis];
    if (!r) return 0;
    const m = d.model || {};
    const fov = axis === "pan" ? d.hfov : d.vfov;
    const dpu = Math.abs(axis === "pan" ? m.pan_deg_per_unit || 1 : m.tilt_deg_per_unit || 1);
    return Math.max(r.step || 1, Math.round(((fov || 30) * 0.08) / dpu / (r.step || 1)) * (r.step || 1));
  }

  async function nudge(dx, dy) {
    if (S.busy) return;
    S.busy = true;
    try {
      const m = (S.desc && S.desc.model) || {};
      const body = {};
      if (dx) body.dpan = dx * stepUnits("pan") * Math.sign(m.pan_deg_per_unit || 1);
      if (dy) body.dtilt = dy * stepUnits("tilt") * Math.sign(m.tilt_deg_per_unit || 1);
      const r = await post("/move", body);
      if (r && r.pose) applyPose(r.pose);
      say("");
    } catch (err) { fail(err); stopHold(); }
    finally { S.busy = false; }
  }

  function startHold(dx, dy) {
    stopHold();
    nudge(dx, dy);
    S.holding = setInterval(() => nudge(dx, dy), HOLD_MS);
  }
  function stopHold() { if (S.holding) { clearInterval(S.holding); S.holding = null; } }

  function arrow(label, dx, dy, text) {
    const b = el("button", { class: "btn ptz-arrow", type: "button", title: text, "aria-label": text }, label);
    b.addEventListener("pointerdown", (e) => { e.preventDefault(); b.setPointerCapture?.(e.pointerId); startHold(dx, dy); });
    ["pointerup", "pointercancel", "lostpointercapture", "pointerleave"].forEach((ev) => b.addEventListener(ev, stopHold));
    b.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); nudge(dx, dy); } });
    return b;
  }
  const homeBtn = el("button", { class: "btn ptz-arrow ptz-home", type: "button", title: "Home", "aria-label": "Home" }, "\u2302");
  homeBtn.addEventListener("click", async () => {
    try { const r = await post("/home", { wait: false }); if (r && r.pose) applyPose(r.pose); say("Going home."); } catch (err) { fail(err); }
  });
  const pad = el("div", { class: "ptz-pad", role: "group", "aria-label": "Pan and tilt (hold to keep moving)" },
    arrow("\u2196", -1, 1, "Up and left"), arrow("\u25B2", 0, 1, "Tilt up"), arrow("\u2197", 1, 1, "Up and right"),
    arrow("\u25C0", -1, 0, "Pan left"), homeBtn, arrow("\u25B6", 1, 0, "Pan right"),
    arrow("\u2199", -1, -1, "Down and left"), arrow("\u25BC", 0, -1, "Tilt down"), arrow("\u2198", 1, -1, "Down and right"));
  root.addEventListener("keydown", (e) => {
    if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) return;
    const k = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[e.key];
    if (k) { e.preventDefault(); nudge(k[0], k[1]); }
  });

  function zoomRange() { return ((S.desc || {}).ranges || {}).zoom; }
  function focusRange() { return ((S.desc || {}).ranges || {}).focus; }
  zoom.addEventListener("input", () => { S.sliderActive = true; showZoom(Number(zoom.value)); });
  zoom.addEventListener("change", async () => {
    S.sliderActive = false;
    try { const r = await post("/move", { zoom: Number(zoom.value) }); if (r && r.pose) applyPose(r.pose); } catch (err) { fail(err); }
  });
  const zoomStep = async (sign) => {
    const r = zoomRange(); if (!r) return;
    try { const res = await post("/move", { dzoom: sign * Math.round((r.max - r.min) * 0.08) }); if (res && res.pose) applyPose(res.pose); } catch (err) { fail(err); }
  };
  const zoomOut = el("button", { class: "btn ptz-mini", type: "button", "aria-label": "Zoom out", title: "Zoom out" }, "\u2212");
  const zoomIn = el("button", { class: "btn ptz-mini", type: "button", "aria-label": "Zoom in", title: "Zoom in" }, "+");
  zoomOut.addEventListener("click", () => zoomStep(-1));
  zoomIn.addEventListener("click", () => zoomStep(1));
  af.addEventListener("change", async () => {
    focus.disabled = af.checked;
    try { await post("/move", { autofocus: af.checked }); } catch (err) { fail(err); }
  });
  focus.addEventListener("change", async () => {
    try { await post("/move", { focus: Number(focus.value), autofocus: false }); af.checked = false; } catch (err) { fail(err); }
  });

  function magnification(z) {
    const t = (S.desc || {}).table || [];
    if (!t.length || z === null || z === undefined) return null;
    let a = t[0], b = t[t.length - 1];
    for (let i = 0; i + 1 < t.length; i += 1) if (z >= t[i].zoom && z <= t[i + 1].zoom) { a = t[i]; b = t[i + 1]; break; }
    if (b.zoom === a.zoom) return a.magnification;
    const f = (z - a.zoom) / (b.zoom - a.zoom);
    return Math.exp(Math.log(a.magnification) * (1 - f) + Math.log(b.magnification) * f);
  }
  function showZoom(z) {
    const m = magnification(z);
    zoomText.textContent = m ? num(m, 1) + "x" : num(z, 0);
  }

  function applyPose(p) {
    if (!S.desc) return;
    S.desc.pose = { ...(S.desc.pose || {}), ...p };
    const q = S.desc.pose;
    poseLine.textContent = "Pan " + num(q.pan, 1) + "   Tilt " + num(q.tilt, 1) + "   Zoom " + num(q.zoom, 0) +
      (q.focus !== null && q.focus !== undefined ? "   Focus " + num(q.focus, 0) + (q.autofocus ? " (auto)" : "") : "");
    if (!S.sliderActive && q.zoom !== null && q.zoom !== undefined) { zoom.value = String(q.zoom); showZoom(q.zoom); }
    if (q.focus !== null && q.focus !== undefined && document.activeElement !== focus) focus.value = String(q.focus);
    if (q.autofocus !== null && q.autofocus !== undefined && document.activeElement !== af) { af.checked = !!q.autofocus; focus.disabled = !!q.autofocus; }
  }

  // ------------------------------------------------------------------ extents map
  function mapGeometry() {
    const d = S.desc || {};
    if (d.panorama && S.panoImg && S.panoImg.complete && S.panoImg.naturalWidth) {
      const pw = d.panorama.width, ph = d.panorama.height;
      return { kind: "pano", w: pw, h: ph, toCanvas: (x, y, cw) => [x * cw / pw, y * cw / pw], aspect: ph / pw };
    }
    const r = d.ranges || {};
    if (!r.pan || !r.tilt) return null;
    const m = d.model || {};
    const pdu = m.pan_deg_per_unit || 1, tdu = m.tilt_deg_per_unit || 1;
    const p0 = r.pan.min * pdu, p1 = r.pan.max * pdu;
    const t0 = Math.min(r.tilt.min * tdu, r.tilt.max * tdu), t1 = Math.max(r.tilt.min * tdu, r.tilt.max * tdu);
    const span = [Math.min(p0, p1) - 30, Math.max(p0, p1) + 30, t0 - 20, t1 + 20];
    const aw = span[1] - span[0], ah = span[3] - span[2];
    return { kind: "schematic", span, pdu, tdu, aspect: ah / aw,
      toCanvas: (az, elv, cw) => [(az - span[0]) / aw * cw, (span[3] - elv) / aw * cw],
      fromCanvas: (x, y, cw) => [span[0] + x / cw * aw, span[3] - y / cw * aw] };
  }

  function drawMap() {
    const g = mapGeometry();
    const cw = map.clientWidth || 320;
    const ch = Math.max(90, Math.min(260, Math.round(cw * (g ? g.aspect : 0.45))));
    if (map.width !== cw || map.height !== ch) { map.width = cw; map.height = ch; }
    const c = map.getContext("2d");
    const css = getComputedStyle(root);
    c.clearRect(0, 0, cw, ch);
    c.fillStyle = css.getPropertyValue("--panel-2") || "#222";
    c.fillRect(0, 0, cw, ch);
    if (!g) return;
    const d = S.desc || {};
    if (g.kind === "pano") {
      c.drawImage(S.panoImg, 0, 0, cw, ch);
      const poly = (d.fov || {}).panorama;
      if (poly && poly.length) outline(c, poly.map((p) => g.toCanvas(p[0], p[1], cw)), css);
      mapNote.textContent = "Panorama of everything the camera can reach. Click to aim there.";
    } else {
      const r = d.ranges;
      const [x0, y0] = g.toCanvas(r.pan.min * g.pdu, Math.max(r.tilt.min * g.tdu, r.tilt.max * g.tdu), cw);
      const [x1, y1] = g.toCanvas(r.pan.max * g.pdu, Math.min(r.tilt.min * g.tdu, r.tilt.max * g.tdu), cw);
      c.strokeStyle = css.getPropertyValue("--line-2") || "#666";
      c.setLineDash([4, 4]);
      c.strokeRect(Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0));
      c.setLineDash([]);
      c.fillStyle = css.getPropertyValue("--muted") || "#999";
      c.font = "11px " + (css.getPropertyValue("--font") || "sans-serif");
      c.fillText("pan " + num(r.pan.min * g.pdu, 0) + "\u00B0", Math.min(x0, x1) + 4, Math.max(y0, y1) - 4);
      c.fillText(num(r.pan.max * g.pdu, 0) + "\u00B0", Math.max(x0, x1) - 34, Math.max(y0, y1) - 4);
      const fov = (d.fov || {}).az_el;
      if (fov && fov.length) outline(c, fov.map((p) => g.toCanvas(p[0], p[1], cw)), css);
      mapNote.textContent = "Reachable range (no panorama yet). Click to point there; Build panorama for a picture.";
    }
  }
  function outline(c, pts, css) {
    c.beginPath();
    pts.forEach((p, i) => (i ? c.lineTo(p[0], p[1]) : c.moveTo(p[0], p[1])));
    c.closePath();
    c.fillStyle = "rgba(255, 200, 0, 0.16)";
    c.fill();
    c.lineWidth = 2;
    c.strokeStyle = css.getPropertyValue("--warn") || "#fc0";
    c.stroke();
  }
  map.addEventListener("click", async (e) => {
    const g = mapGeometry(); if (!g) return;
    const rect = map.getBoundingClientRect();
    const x = (e.clientX - rect.left) * (map.width / rect.width), y = (e.clientY - rect.top) * (map.height / rect.height);
    try {
      let r;
      if (g.kind === "pano") {
        const s = S.desc.panorama.width / map.width;
        r = await post("/aim", { capture_id: S.desc.panorama.capture_id, x: x * s, y: y * s });
      } else {
        const [az, elv] = g.fromCanvas(x, y, map.width);
        // QA3-B #9: /move clamps silently; say so when the point is outside the camera's pan / tilt range
        const rg = (S.desc && S.desc.ranges) || {};
        let pan = az / g.pdu, tilt = elv / g.tdu, outside = false;
        const clamp = (v, rr) => { if (!rr || rr.min == null || rr.max == null) return v; const lo = Math.min(rr.min, rr.max), hi = Math.max(rr.min, rr.max); if (v < lo || v > hi) { outside = true; return Math.min(hi, Math.max(lo, v)); } return v; };
        pan = clamp(pan, rg.pan); tilt = clamp(tilt, rg.tilt);
        r = await post("/move", { pan, tilt });
        if (outside && r) r.reachable = false;
      }
      if (r && r.pose) applyPose(r.pose);
      if (r && r.reachable === false) say("That point is outside what the camera can reach; it went as far as it can.", "warn");
      else say("Aiming...");
      setTimeout(refresh, 600);
    } catch (err) { fail(err); }
  });

  // ------------------------------------------------------------------ jobs
  async function startJob(path, body, label) {
    try {
      const r = await post(path, body);
      watchJob(r.job_id, label);
    } catch (err) { fail(err); }
  }
  function watchJob(id, label) {
    S.job = { id, label };
    S.partialNext = 0;
    jobBox.hidden = false;
    jobText.textContent = label + " starting...";
    bar.firstChild.style.width = "2%";
    pollJob();
  }
  async function pollJob() {
    if (!S.job || S.dead) return;
    try {
      const j = await api("GET", "/api/jobs/" + encodeURIComponent(S.job.id) + "?partial_since=" + S.partialNext, undefined, { quiet: true });
      S.partialNext = j.partial_next || S.partialNext;
      bar.firstChild.style.width = Math.round((j.progress || 0) * 100) + "%";
      jobText.textContent = S.job.label + ": " + (j.text || j.state);
      if (j.state === "done") {
        toast(S.job.label + " finished.", "ok");
        say(S.job.label + " finished.", "ok");
        S.job = null; jobBox.hidden = true; refresh();
        return;
      }
      if (j.state === "failed" || j.state === "cancelled") {
        say(S.job.label + " " + j.state + (j.error ? ": " + j.error.message : ""), j.state === "failed" ? "ng" : "");
        S.job = null; jobBox.hidden = true; refresh();
        return;
      }
    } catch (err) {
      // a dropped request is not a failed job: keep polling. A job the station no longer knows (restart) stops here.
      if (err && err.status === 404) {
        say(S.job.label + ": the station no longer knows this job (it may have restarted).", "warn");
        S.job = null; jobBox.hidden = true; refresh();
        return;
      }
    }
    setTimeout(pollJob, 700);
  }
  const cancelBtn = button("Cancel", async () => {
    if (!S.job) return;
    try { await api("POST", "/api/jobs/" + encodeURIComponent(S.job.id) + "/cancel", {}, { quiet: true }); } catch (err) { fail(err); }
  }, { kind: "ghost" });
  jobBox.appendChild(el("div", { class: "row gap-s" }, cancelBtn));

  // QA2 #15/#16: calibration is an engineer action (the API refuses technicians): locked, with the reason on tap
  const ENG = () => can("engineer");
  const calBtn = button("Calibrate", () => startJob("/calibrate", { levels: 5 }, "Calibration"),
    { title: "Measure the field of view at several zooms, the pan and tilt scales, backlash, the delay before the camera moves and its settle time (about 2-3 minutes; the camera moves).",
      disabled: !ENG(), why: needRole("engineer"), explain: true });
  // lane PTZ request: a panorama of the whole range takes minutes; "Around the current view" covers about 3 x 3
  // pictures centred on where the camera looks now. The full range stays inside the camera's usable range (the HD
  // Camera's base hides tilt below -50).
  const panoArea = el("select", { class: "ptz-pano-area", "aria-label": "Panorama area", title: "What the panorama covers" },
    el("option", { value: "full" }, "Full range"), el("option", { value: "around" }, "Around the current view"));
  const panoBtn = button("Build panorama", () => startJob("/panorama", panoArea.value === "around" ? { around: true } : {}, "Panorama"),
    { title: "Sweep the chosen area and stitch it into one picture (the camera moves)." });
  const snapBtn = button("Capture view", async () => {
    try { const m = await post("/capture", {}); toast("Saved " + m.id + " (knows where the camera pointed).", "ok"); } catch (err) { fail(err); }
  }, { kind: "ghost", title: "Save the current picture with its pan / tilt / zoom (an overview for aiming and Inspect deeply)." });

  // ------------------------------------------------------------------ live picture (optional)
  function mountLive() {
    if (opts.live === false) return null;
    const img = el("img", { class: "ptz-live", alt: "Live picture of " + serial + " (double-click to centre a point)" });
    const tick = () => {
      if (S.dead) return;
      // QA3: a page locked for this role (operator on Build a full program) or a hidden tab does not fetch live
      // pictures, and a camera that refuses (409 in use / lost) is asked less often (1.5 s, 3 s, ... up to 10 s).
      if (document.body.dataset.locked || document.hidden) { S.liveTimer = setTimeout(tick, 2000); return; }
      const next = "/api/cameras/live/" + enc + ".jpg?w=640&q=70&t=" + Date.now();
      const pre = new Image();
      pre.onload = () => { S.liveFails = 0; img.src = pre.src; S.liveTimer = setTimeout(tick, 250); };
      pre.onerror = () => { S.liveFails = (S.liveFails || 0) + 1; S.liveTimer = setTimeout(tick, Math.min(10000, 1500 * S.liveFails)); };
      pre.src = next;
    };
    tick();
    aimOnDblClick(img, img);
    return img;
  }
  function aimOnDblClick(target, image) {
    target.addEventListener("dblclick", async (e) => {
      const rect = image.getBoundingClientRect();
      const fx = (e.clientX - rect.left) / rect.width, fy = (e.clientY - rect.top) / rect.height;
      if (fx < 0 || fx > 1 || fy < 0 || fy > 1) return;
      try { const r = await post("/aim", { fx, fy }); if (r && r.pose) applyPose(r.pose); say("Centring that point."); } catch (err) { fail(err); }
    });
  }

  // ------------------------------------------------------------------ render + poll
  function render() {
    const d = S.desc;
    if (!d || !d.ptz) {
      root.hidden = true;
      root.replaceChildren();
      return;
    }
    root.hidden = false;
    const m = d.model || {};
    badge.textContent = m.calibrated ? "Calibrated" : "Not calibrated";
    badge.className = "ptz-badge " + (m.calibrated ? "ok" : "warn");
    badge.title = m.calibrated ? "Calibrated " + m.calibrated + (m.user ? " by " + m.user : "") : (m.source || "");
    const zr = d.ranges && d.ranges.zoom, fr = d.ranges && d.ranges.focus;
    reachLine.textContent = reachText(d);
    if (zr) { zoom.min = String(zr.min); zoom.max = String(zr.max); zoom.step = String(zr.step || 1); }
    if (fr) { focus.min = String(fr.min); focus.max = String(fr.max); focus.step = String(fr.step || 1); }
    if (!root.querySelector(".ptz-head")) {
      if (!live) live = mountLive();
      root.replaceChildren(...[
        el("div", { class: "ptz-head row gap-s" }, el("strong", {}, "Pan / tilt / zoom"), badge,
          helpTip("PTZ", el("p", {}, "Hold an arrow to keep moving; the arrow keys work too. Home returns to the camera's home position."),
            el("p", {}, "The map shows everything the camera can reach (a panorama once built) and the current field of view. Click it to aim there; double-click the live picture to centre a point."),
            el("p", {}, "Calibrate measures the field of view at several zooms, the pan/tilt scale, backlash and settle time, so aiming, panoramas and Inspect deeply know exactly where each pixel is. The station puts its own program position back before every inspection."))),
        // TIDYA h1 (QA2 #7): the job bar with Cancel and the status line sit at the top of the panel (the bottom was
        // below the fold of the Live view dialog at 1366x768); in a dialog the job bar also stays in view when scrolled
        jobBox, status,
        live, map, mapNote,
        el("div", { class: "ptz-controls" }, pad,
          el("div", { class: "stack-s ptz-sliders" },
            zr ? el("label", { class: "ptz-row" }, el("span", { class: "small" }, "Zoom"), zoomOut, zoom, zoomIn, zoomText) : null,
            fr ? el("label", { class: "ptz-row" }, el("span", { class: "small" }, "Focus"), af, el("span", { class: "small" }, "auto"), focus) : null,
            poseLine, reachLine)),
        el("div", { class: "row gap-s wrap" }, calBtn, panoBtn, panoArea, snapBtn)].filter(Boolean));   // DOM replaceChildren would print "null"
    }
    const why = d.can_move === false ? (d.why_not || (d.error && d.error.message) || "") : "";
    calBtn.disabled = !!S.job || !!why || !ENG();
    panoBtn.disabled = !!S.job || !!why;
    panoArea.disabled = !!S.job || !!why;
    // QA2 #13: a "busy" / error line belongs to the state it describes: clear it when that state is gone
    const stateMsg = why || (d.error ? d.error.message : "");
    if (stateMsg) { say(stateMsg, why ? "warn" : "ng"); S.stateMsg = stateMsg; }
    else if (S.stateMsg && status.textContent === S.stateMsg) { say(""); S.stateMsg = ""; }
    if (m.tele_proven === false) badge.title += " - longest zoom not measured (finest detail unproven)";
    applyPose(d.pose || {});
    if (d.panorama && d.panorama.capture_id !== S.panoId) {
      S.panoId = d.panorama.capture_id;
      S.panoImg = new Image();
      S.panoImg.onload = drawMap;
      S.panoImg.src = "/api/inspect/captures/" + encodeURIComponent(S.panoId) + "/preview.jpg?w=1024";
    }
    if (d.job && !S.job) watchJob(d.job.id, jobLabel(d.job));
    drawMap();
  }

  async function refresh() {
    if (S.dead) return;
    if (!root.isConnected && S.desc) { destroy(); return; }
    try {
      S.desc = await api("GET", "/api/ptz/" + enc, undefined, { quiet: true });
      S.fails = 0;
      render();
    } catch (err) {
      // TIDYA h1 (QA1 #15): a camera the station does not know (404) is not asked again every 1.5 s (one red console
      // line per poll); other failures are asked less often (1.5 s, 3 s ... up to 12 s)
      S.fails = (S.fails || 0) + 1;
      if (err && err.status === 404) S.gone = true;
      if (!S.desc) { root.hidden = true; root.replaceChildren(); }
    }
  }
  function loop() {
    if (S.dead || S.gone) return;
    const wait = S.fails ? Math.min(12000, POLL_MS * 2 ** S.fails) : POLL_MS;
    S.timer = setTimeout(async () => { if (!S.holding && !S.sliderActive && document.visibilityState !== "hidden") await refresh(); loop(); }, wait);
  }
  function destroy() {
    S.dead = true;
    stopHold();
    clearTimeout(S.timer);
    clearTimeout(S.liveTimer);
    window.removeEventListener("resize", drawMap);
  }
  window.addEventListener("resize", drawMap);
  if (opts.liveImage) aimOnDblClick(opts.liveImage.parentElement || opts.liveImage, opts.liveImage);
  refresh().then(loop);
  return { el: root, refresh, destroy };
}

// A job kind in words for the job bar ("Calibration: picture 3 of 20"); the server sends its own label for other kinds.
const JOB_LABELS = { "ptz-calibrate": "Calibration", "ptz-panorama": "Panorama", scour: "Deep inspection", "zoom-read": "Close-up read",
  "auto-build": "Program build", "ptz-link-test": "Link test" };
export function jobLabel(job) {
  const k = (job && job.kind) || "";
  if (JOB_LABELS[k]) return JOB_LABELS[k];
  const t = String((job && job.label) || k.replace(/^ptz-/, "").replace(/[-_]/g, " ") || "Camera job");
  return t[0].toUpperCase() + t.slice(1);
}

// ---------------------------------------------------------------------------------------------- split link dialog
// "Pictures from / Moves with" for one camera (lane PTZ2): the picture can come from any camera (a relay, a network
// copy, the camera itself) while the motors are moved through a USB camera's DirectShow controls (they work while
// another program streams that camera), another camera's controls or a VISCA head. Stored in ptz/links.json by
// POST /api/ptz/<serial>/link (engineer and above, audited). Test moves a little, checks that the picture follows and
// moves back; nothing is saved by Test.
//   openPtzLink(serial, name, onSaved)
export async function openPtzLink(serial, name, onSaved) {
  ensureCss();
  const enc = encodeURIComponent(serial);
  let info;
  try { info = await api("GET", "/api/ptz/links", undefined, { quiet: true }); }
  catch (err) { toast((err && err.message) || "Links could not be read.", "error"); return null; }
  const cams = info.cameras || [];
  const links = info.links || {};
  // the link this card already takes part in: as the picture camera, or as the camera that moves another picture
  const asPicture = links[serial] ? serial : null;
  const movedPicture = Object.keys(links).find((p) => (links[p] || {}).controls === serial && p !== serial) || null;
  const pic0 = movedPicture || asPicture || serial;
  const cur = links[pic0] || null;
  const label = (c) => (c.name || c.serial) + "  -  " + c.serial + (c.present === false ? " (not connected)" : "");
  const picSel = el("select", { "aria-label": "Pictures from", class: "ptz-link-sel" },
    cams.map((c) => el("option", { value: c.serial, selected: c.serial === pic0 ? "selected" : null },
      c.serial === serial ? "This camera (" + label(c) + ")" : label(c))));
  const moveOpts = [el("option", { value: "own|", selected: !cur ? "selected" : null }, "Its own controls (no link)")];
  for (const c of cams.filter((x) => x.usb)) {
    moveOpts.push(el("option", { value: "dshow|" + c.serial, selected: cur && cur.via !== "visca" && cur.via !== "camera" && cur.controls === c.serial ? "selected" : null },
      "USB controls of " + label(c)));
  }
  // QA3-B #16: only cameras that can pan or tilt move another camera's picture (not a folder, an In-Sight or RTSP)
  for (const c of cams.filter((x) => !x.usb && (x.ptz || (cur && cur.via === "camera" && cur.controls === x.serial)))) {
    moveOpts.push(el("option", { value: "camera|" + c.serial, selected: cur && cur.via === "camera" && cur.controls === c.serial ? "selected" : null },
      "Controls of " + label(c)));
  }
  moveOpts.push(el("option", { value: "visca|", selected: cur && cur.via === "visca" ? "selected" : null }, "VISCA head on a serial port"));
  const moveSel = el("select", { "aria-label": "Moves with", class: "ptz-link-sel" }, moveOpts);
  const port = el("input", { type: "text", value: (cur && cur.port) || "", placeholder: "COM6", "aria-label": "VISCA port", class: "ptz-link-port" });
  const portRow = el("label", { class: "f" }, "VISCA serial port", port);
  const settle = el("input", { type: "number", min: "0", max: "5", step: "0.05", value: cur && cur.settle_s != null ? String(cur.settle_s) : "0.9", "aria-label": "Wait after a move (s)" });
  const reason = el("input", { type: "text", value: "", placeholder: "e.g. pictures from the relay while the other program streams", "aria-label": "Reason" });
  const result = el("div", { class: "ptz-link-result", role: "status", "aria-live": "polite" });
  // .f labels set display, which beats the hidden attribute: hide the VISCA row with a style
  const syncPort = () => { const v = moveSel.value.startsWith("visca|"); portRow.hidden = !v; portRow.style.display = v ? "" : "none"; };
  moveSel.addEventListener("change", syncPort); syncPort();
  const body = () => {
    const [via, ctl] = moveSel.value.split("|");
    return { picture: picSel.value, via, controls: via === "visca" ? (port.value || "").trim() : ctl, port: via === "visca" ? (port.value || "").trim() : null,
      settle_s: settle.value === "" ? null : Number(settle.value), reason: reason.value };
  };
  const curText = cur ? "Now: pictures from " + pic0 + ", moved by " + (cur.via === "visca" ? "VISCA " + (cur.port || "") : (cur.via === "camera" ? "the controls of " : "the USB controls of ") + cur.controls) +
    (cur.settle_s != null ? ", waits " + cur.settle_s + " s after a move" : "") + "." : "Now: no link - this camera's picture and its own controls.";
  const ENG = can("engineer");
  const testBtn = button("Test", async (e, b) => {
    b.disabled = true;
    result.replaceChildren(el("div", { class: "small muted" }, "Moving a little and back..."));
    try {
      const r = await api("POST", "/api/ptz/" + enc + "/link/test", { ...body(), step: 3 }, { quiet: true });
      const pic = (src, cap) => el("figure", { class: "ptz-link-fig" }, el("img", { src, alt: cap }), el("figcaption", { class: "small muted" }, cap));
      result.replaceChildren(
        el("div", { class: "banner " + (r.verdict === "ok" ? "ok" : r.verdict === "ng" ? "ng" : "warn") }, r.text),
        el("div", { class: "ptz-link-figs" }, pic(r.before, "Before"), pic(r.after, "After moving " + r.axis + " " + r.from + " to " + r.to), pic(r.back, "Back")),
        el("div", { class: "small muted mono" }, "shift " + r.shift_px.join(", ") + " px, match " + r.response + ", back " + r.back_px + " px, " + r.seconds + " s"));
    } catch (err) {
      result.replaceChildren(el("div", { class: "banner ng" }, (err && err.message) || String(err), err && err.action ? el("div", { class: "small" }, err.action) : null));
    } finally { b.disabled = false; }
  }, { disabled: !ENG, why: needRole("engineer"), title: "Move a little, check that the picture follows, move back (nothing is saved)." });
  let dlg = null;
  const saveBtn = button("Save link", async (e, b) => {
    b.disabled = true;
    try {
      const r = await api("POST", "/api/ptz/" + enc + "/link", body(), { quiet: true });
      toast(r.link ? "Link saved: pictures from " + r.picture + "." : "Link removed: " + r.picture + " uses its own controls.", "ok");
      if (dlg) dlg.close();
      if (onSaved) onSaved(r);
    } catch (err) { result.replaceChildren(el("div", { class: "banner ng" }, (err && err.message) || String(err), err && err.action ? el("div", { class: "small" }, err.action) : null)); }
    finally { b.disabled = false; }
  }, { kind: "primary", disabled: !ENG, why: needRole("engineer") });
  const content = el("div", { class: "stack ptz-link" },
    el("p", { class: "small" }, "A pan/tilt/zoom camera can take its picture from one place and be moved through another: for example the picture from a relay or network copy, and the motors through the USB camera's own controls, which keep working while another program streams it."),
    el("div", { class: "small muted" }, curText),
    el("label", { class: "f" }, "Pictures from", picSel),
    el("label", { class: "f" }, "Moves with", moveSel),
    portRow,
    el("label", { class: "f" }, "Wait after a move (s): frames taken earlier never count as settled", settle),
    el("label", { class: "f" }, "Reason (audit trail)", reason),
    result);
  dlg = dialog("PTZ link - " + (name || serial), content, [testBtn, saveBtn]);
  dlg.classList.add("ptz-link-dlg");
  return dlg;
}

// QA4: "Reach: pan -170 to 170 deg, tilt -90 to 90 deg, zoom 1x to 13.3x" (degrees through the calibrated scale)
export function reachText(d) {
  const r = (d && d.ranges) || {}, m = (d && d.model) || {};
  const deg = (v, k) => Math.round(v * (k || 1));
  const parts = [];
  if (r.pan) parts.push("pan " + deg(r.pan.min, m.pan_deg_per_unit) + " to " + deg(r.pan.max, m.pan_deg_per_unit) + " deg");
  if (r.tilt) parts.push("tilt " + deg(Math.min(r.tilt.min, r.tilt.max), m.tilt_deg_per_unit) + " to " + deg(Math.max(r.tilt.min, r.tilt.max), m.tilt_deg_per_unit) + " deg");
  if (r.zoom) parts.push(m.zoom_ratio ? "zoom 1x to " + (Math.round(m.zoom_ratio * 10) / 10) + "x" : "zoom " + r.zoom.min + " to " + r.zoom.max);
  return parts.length ? "Reach: " + parts.join(", ") : "";
}
