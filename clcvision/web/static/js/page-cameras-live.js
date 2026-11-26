// Live view, setup helpers and camera settings for one camera (USB, network or GenICam), and "Add network camera".
// The image is polled (GET /api/cameras/live/<serial>.jpg?w=<shown width>) at up to 10 fps: the server sends a preview
// downscaled to the width shown, so a 4K camera stays smooth. Setup helpers for mounting and focusing the camera:
// focus meter with peak hold (measured on the server on full-resolution pixels of the focus box), exposure histogram
// with clipped highs / lows, framing grid and a "part fills x %" guide. Settings are written immediately and read back;
// the video mode is remembered per camera; "Save to program" copies the settings into a draft revision.
import { el, api, fmtNum, toast, progRev } from "/static/js/common.js";
import { can, needRole, kv, button, act, dialog, helpTip, confirmBox } from "/static/js/ui.js";
import { mountPtzPanel } from "/static/js/ptz-panel.js";
import { devicePicker } from "/static/js/device-picker.js";
import { withHelp } from "/static/js/help.js";        // lane HELP: "?" next to every camera setting

const ORDER = ["ExposureTime", "Gain", "Brightness", "Contrast", "Gamma", "Saturation", "Sharpness",
  "WhiteBalanceTemperature", "BacklightCompensation", "Hue", "Focus", "Zoom", "Pan", "Tilt", "Iris", "Roll"];
const PTZ = ["Pan", "Tilt", "Zoom", "Roll", "Iris"];
// Plain names for the settings a camera reports (UVC and GenICam feature names). QA pass (2026-11-25): GigE / USB3
// Vision cameras showed raw feature names (AcquisitionFrameRate, GevSCPSPacketSize ...); the name stays in the tooltip.
const LABEL = { ExposureTime: "Exposure", WhiteBalanceTemperature: "White balance", BacklightCompensation: "Backlight comp.",
  PixelFormat: "Pixel format", AcquisitionFrameRate: "Frame rate", TriggerMode: "Trigger", TriggerSource: "Trigger input",
  TriggerActivation: "Trigger edge", TriggerDelay: "Trigger delay", GevSCPSPacketSize: "Packet size", GevSCPD: "Packet delay",
  DeviceLinkThroughputLimit: "USB bandwidth limit", BlackLevel: "Black level", BalanceWhiteAuto: "Auto white balance",
  BinningHorizontal: "Binning (horizontal)", BinningVertical: "Binning (vertical)", ExposureAuto: "Auto exposure", GainAuto: "Auto gain" };
const AUTO = { ExposureTime: "ExposureAuto", WhiteBalanceTemperature: "BalanceWhiteAuto", Focus: "FocusAuto", Gain: "GainAuto" };
const BOX0 = { x: 0.35, y: 0.35, w: 0.3, h: 0.3 };
const VIEW_FPS = 10;                       // live view cap: enough to aim and focus, light on CPU and network
const PREFS = "clcv.live.helpers";

function exposureText(v) {
  const s = Math.pow(2, v);
  return s >= 1 ? fmtNum(s, 1) + " s" : "1/" + Math.round(1 / s) + " s (" + fmtNum(s * 1000, 1) + " ms)";
}
function exposureShort(v) {
  const s = Math.pow(2, v);
  return s >= 1 ? fmtNum(s, 1) + " s" : fmtNum(s * 1000, s < 0.01 ? 1 : 0) + " ms";
}
// GenICam cameras report ExposureTime in microseconds (unit "us"); USB (DirectShow) cameras in log2 seconds.
const isLog2 = (name, c) => name === "ExposureTime" && !(c && c.unit === "us");
function usText(v) { const n = Number(v); return n >= 1000 ? fmtNum(n / 1000, n >= 100000 ? 0 : 1) + " ms" : fmtNum(n, 0) + " us"; }
function numText(name, v, c) {
  if (v === null || v === undefined) return "-";
  if (c && c.unit === "us") return usText(v);
  if (typeof v === "number" && !Number.isInteger(v)) return fmtNum(v, 2) + (c && c.unit ? " " + c.unit : "");
  return String(v) + (c && c.unit && c.unit !== "us" ? " " + c.unit : "");
}
function valueText(name, v, c) { return isLog2(name, c) ? exposureText(v) : numText(name, v, c); }
function rangeText(name, c) { return isLog2(name, c) ? exposureShort(c.min) + " .. " + exposureShort(c.max) : numText(name, c.min, c) + " .. " + numText(name, c.max, c); }
const VERDICT = { ok: ["s-ok", "OK"], warn: ["s-warn", "Check"], bad: ["s-ng", "Problem"], unknown: ["", "Unknown"] };
// TIDYA h1 (QA3-B #22): driver texts can carry a Python class name ("ConnectionError: the RTSP stream did not open") or a
// socket wrapper ("<urlopen error [WinError 10061] No connection could be made ...>"): the user reads the plain sentence.
export function plainText(s) {
  let t = String(s || "").replace(/\b[A-Z][A-Za-z]*(Error|Exception|Timeout): /g, "");
  if (/WinError 10061|actively refused|Connection refused/i.test(t)) return "Nothing answers at that address and port (the connection was refused).";
  if (/WinError 10060|timed out/i.test(t) && /urlopen|WinError/i.test(t)) return "The camera did not answer in time.";
  if (/getaddrinfo|WinError 11001|Name or service not known/i.test(t)) return "That host name is not known on this network.";
  t = t.replace(/<urlopen error (.*)>/, "$1").replace(/\[(WinError|Errno) -?\d+\]\s*/g, "");
  return t.trim();
}

function checksView(d) {
  return el("div", { class: "diag-list" }, (d.checks || []).map((c) => {
    const [cls, text] = VERDICT[c.verdict] || VERDICT.unknown;
    return el("div", { class: "diag-row v-" + c.verdict }, el("span", { class: "badge " + cls }, text), el("strong", {}, c.label), el("span", { class: "diag-text" }, plainText(c.text)));
  }));
}

export async function openDiagnostics(serial, title) {
  const enc = encodeURIComponent(serial);
  const box = el("div", { class: "stack" }, el("div", { class: "muted" }, "Checking the camera..."));
  const again = button("Check again", () => run());
  async function run() {
    box.replaceChildren(el("div", { class: "muted" }, "Checking the camera..."));
    try {
      const d = await api("GET", "/api/cameras/" + enc + "/diagnostics", undefined, { quiet: true });
      const raw = { ...(d.driver || {}), ...(d.live || {}) };
      box.replaceChildren(kv([["Camera", (d.vendor || "") + " " + (d.model || "")], ["Kind", d.kind_label + "  (" + d.driver_id + ")"],
          ["Open now", d.open ? "yes" : "no"], ["Used by", (d.bindings || []).map((b) => b.station + "/" + b.role + " " + b.state).join(", ") || "-"]]),
        checksView(d),
        Object.keys(raw).length ? el("details", {}, el("summary", {}, "Raw counters"), el("pre", { class: "small mono diag-raw" }, JSON.stringify(raw, null, 1))) : null);
    } catch (err) { box.replaceChildren(el("div", { class: "banner ng" }, el("strong", {}, plainText(err.message || String(err))), err.action ? el("div", {}, err.action) : null)); }
  }
  dialog("Diagnostics - " + (title || serial), box, [again]);
  run();
}
export function modeText(m) { return m && m.width ? m.width + "x" + m.height + " " + (m.pixel_format || "") + (m.fps ? " @ " + fmtNum(m.fps, 0) + " fps" : "") : "-"; }
const sameMode = (a, b) => !!a && !!b && a.width === b.width && a.height === b.height && a.pixel_format === b.pixel_format;
const cssVar = (name, dflt) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || dflt;

function loadPrefs() { try { return JSON.parse(localStorage.getItem(PREFS) || "{}") || {}; } catch (e) { return {}; } }
function savePrefs(p) { try { localStorage.setItem(PREFS, JSON.stringify(p)); } catch (e) { /* private mode: not remembered */ } }

export function addNetworkCamera(onDone) {
  const url = el("input", { type: "url", placeholder: "http://192.168.1.50/snapshot.jpg", style: { width: "100%" } });
  const name = el("input", { type: "text", placeholder: "e.g. Bench camera", style: { width: "100%" } });
  const fps = el("input", { type: "number", min: "0.5", max: "30", step: "0.5", value: "5" });
  const body = el("div", { class: "stack" },
    el("p", {}, "A camera that publishes its picture over HTTP: a snapshot URL (one JPEG per request) or an MJPEG stream. ",
      "It also works for borrowing the live view of another program that holds a USB camera. Development and trials only: ",
      "the identity is the URL, so it can never release production parts."),
    el("label", { class: "f" }, "URL", url), el("label", { class: "f" }, "Name", name),
    el("label", { class: "f" }, "Frames per second (snapshot URLs)", fps));
  // TIDYA h1 (QA1 #13): "Add and test" on an address that does not answer kept only a short popup and closed the
  // dialog. The dialog now stays open with the reason, what to check, and Remove for the entry it just added.
  const result = el("div", { role: "status", "aria-live": "polite" });
  const add = button("Add and test", async (e, b) => {
    const r = await act(b, () => api("POST", "/api/cameras/network", { url: url.value, name: name.value, fps: Number(fps.value) || 5 }));
    if (!r) return;
    if (onDone) onDone(r);
    if (r.reachable) {
      toast("Camera added: " + (r.details && r.details.max_resolution ? r.details.max_resolution : "image received"), "ok");
      dlg.close();
      return;
    }
    const why = plainText((r.details && r.details.error) || "") || "The camera did not send a picture.";
    const remove = r.serial ? button("Remove it from the list", async (e2, b2) => {
      if (!(await act(b2, () => api("DELETE", "/api/cameras/network/" + encodeURIComponent(r.serial)), "Removed from the camera list"))) return;
      dlg.close();
      if (onDone) onDone(null);
    }, { disabled: !can("technician"), why: needRole("technician") }) : null;
    result.replaceChildren(el("div", { class: "banner warn add-dead", role: "alert", style: { display: "block" } },
      el("strong", {}, "Added, but no picture yet"), el("div", {}, why),
      el("ul", { class: "add-dead-list" }, el("li", {}, "Open the address in a web browser on this PC: it must show a picture."),
        el("li", {}, "Check the port and the path (for example /snapshot.jpg), and that the camera has power and network.")),
      el("div", { class: "small muted" }, "It is in the camera list. Correct the URL and press Add and test again, or remove it."),
      remove ? el("div", { class: "row gap-s", style: { marginTop: "6px" } }, remove) : null));
  }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
  body.appendChild(result);
  const dlg = dialog("Add network camera", body, [add]);
  url.focus();
}

export function openLive(cam, { bindings = [], onChange = () => {} } = {}) {
  const serial = cam.identity.serial;
  const enc = encodeURIComponent(serial);
  const title = (cam.identity.model || serial) + "  -  " + serial;
  const prefs = loadPrefs();
  const H = { grid: prefs.grid !== false, fill: !!prefs.fill, fillPct: Number(prefs.fillPct) || 60,
    box: (prefs.boxes && prefs.boxes[serial]) || { ...BOX0 }, peak: 0, drag: null };
  const q = new URLSearchParams(location.search);              // deep link: /cameras?live=<serial>&fill=60
  if (q.get("fill")) { H.fill = true; H.fillPct = Number(q.get("fill")) || H.fillPct; }
  const remember = () => { const p = loadPrefs(); p.grid = H.grid; p.fill = H.fill; p.fillPct = H.fillPct; p.boxes = { ...(p.boxes || {}), [serial]: H.box }; savePrefs(p); };

  const img = el("img", { class: "live-img", alt: "Live image from " + title });
  const ovl = el("canvas", { class: "live-ovl", "aria-label": "Drag on the image to draw the focus box" });
  const stage = el("div", { class: "live-stage" }, img, ovl);
  const info = el("div", { class: "live-stats" }, "Connecting to the camera...");
  const camStats = el("div", { class: "live-stats" });
  const problem = el("div");
  const panel = el("div", { class: "stack" }, el("div", { class: "muted" }, "Reading camera settings..."));
  let stop = false, paused = false, shown = 0, t0 = performance.now(), lastUrl = null, frameSize = null;
  // TIDYA h1 (QA1 #15): a camera that sends no picture is asked again after 2 s, 4 s, 8 s, then every 15 s (it was every
  // 2 s with one red console line each, plus the focus helper every 0.35 s). A refusal for this role stops the loop.
  let fails = 0, liveTimer = null, halted = false;
  const retryIn = () => Math.min(15000, 2000 * 2 ** Math.min(fails - 1, 3));

  // ------------------------------------------------------------------ overlay: grid, focus box, fill guide
  function draw() {
    const w = img.clientWidth, h = img.clientHeight;
    if (!w || !h) return;
    const dpr = window.devicePixelRatio || 1;
    if (ovl.width !== Math.round(w * dpr) || ovl.height !== Math.round(h * dpr)) { ovl.width = Math.round(w * dpr); ovl.height = Math.round(h * dpr); }
    const g = ovl.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    g.lineWidth = 1;
    if (H.grid) {
      g.strokeStyle = cssVar("--text", "#e7eaee");
      g.globalAlpha = 0.45;
      g.beginPath();
      for (const f of [1 / 3, 2 / 3]) { g.moveTo(w * f, 0); g.lineTo(w * f, h); g.moveTo(0, h * f); g.lineTo(w, h * f); }
      g.stroke();
      g.globalAlpha = 0.8;
      g.beginPath(); g.moveTo(w / 2 - 14, h / 2); g.lineTo(w / 2 + 14, h / 2); g.moveTo(w / 2, h / 2 - 14); g.lineTo(w / 2, h / 2 + 14); g.stroke();
      g.globalAlpha = 1;
    }
    if (H.fill) {
      const f = Math.max(5, Math.min(100, H.fillPct)) / 100;
      g.strokeStyle = cssVar("--accent", "#2d8cf0");
      g.lineWidth = 2;
      g.setLineDash([8, 6]);
      g.strokeRect(w * (1 - f) / 2, h * (1 - f) / 2, w * f, h * f);
      g.setLineDash([]);
      label(g, "part fills " + Math.round(f * 100) + " %", w * (1 - f) / 2 + 4, h * (1 - f) / 2 + 4, cssVar("--accent", "#2d8cf0"));
    }
    const b = H.drag && H.drag.box ? H.drag.box : H.box;
    g.strokeStyle = cssVar("--warn", "#f59e0b");
    g.lineWidth = 2;
    g.strokeRect(b.x * w, b.y * h, b.w * w, b.h * h);
    label(g, "focus", b.x * w + 4, b.y * h + 4, cssVar("--warn", "#f59e0b"));
  }
  function label(g, text, x, y, color) {
    g.font = "600 12px " + cssVar("--font", "sans-serif");
    const tw = g.measureText(text).width;
    g.fillStyle = cssVar("--bg", "#14171b");
    g.globalAlpha = 0.7; g.fillRect(x - 2, y - 1, tw + 8, 17); g.globalAlpha = 1;
    g.fillStyle = color; g.textBaseline = "top"; g.fillText(text, x + 2, y + 2);
  }
  const at = (e) => { const r = ovl.getBoundingClientRect(); return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) }; };
  ovl.addEventListener("pointerdown", (e) => { if (!can("technician")) return; H.drag = { from: at(e), box: null }; ovl.setPointerCapture(e.pointerId); });
  ovl.addEventListener("pointermove", (e) => {
    if (!H.drag) return;
    const p = at(e), a = H.drag.from;
    H.drag.box = { x: Math.min(a.x, p.x), y: Math.min(a.y, p.y), w: Math.abs(p.x - a.x), h: Math.abs(p.y - a.y) };
    draw();
  });
  ovl.addEventListener("pointerup", () => {
    const b = H.drag && H.drag.box;
    H.drag = null;
    if (b && b.w > 0.02 && b.h > 0.02) { H.box = b; H.peak = 0; remember(); measure(); }
    draw();
  });
  img.addEventListener("load", draw);
  window.addEventListener("resize", draw);

  // ------------------------------------------------------------------ live image (downscaled on the server, fps cap)
  function wantWidth() {
    const shownW = (stage.clientWidth || 960) * (window.devicePixelRatio || 1);
    return Math.max(320, Math.min(1600, Math.ceil(shownW / 160) * 160));
  }
  function tryAgainNow() { if (stop) return; clearTimeout(liveTimer); halted = false; fails = 0; tick(); }
  async function tick() {
    if (stop) return;
    if (paused) { liveTimer = setTimeout(tick, 300); return; }
    const started = performance.now();
    try {
      const res = await fetch("/api/cameras/live/" + enc + ".jpg?w=" + wantWidth() + "&q=72&t=" + Date.now(), { cache: "no-store" });
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        fails += 1;
        // 403 / forbidden: this role may not watch it; 404: the station does not know the camera - asking again will not help
        halted = res.status === 403 || b.error === "forbidden" || res.status === 404;
        const again = button("Try again now", () => tryAgainNow());
        problem.replaceChildren(el("div", { class: "banner ng" }, el("div", {}, el("strong", {}, plainText(b.message) || ("No image (HTTP " + res.status + ")")),
          b.action ? el("div", {}, b.action) : null, res.status === 403 || b.error === "forbidden" ? null : el("div", { class: "row gap-s", style: { marginTop: "6px" } }, again))));
        if (halted) { info.textContent = "No image - live view stopped."; return; }
        info.textContent = "No image - next try in " + Math.round(retryIn() / 1000) + " s";
        liveTimer = setTimeout(tick, retryIn());
        return;
      }
      fails = 0;
      const url = URL.createObjectURL(await res.blob());
      img.onload = () => { if (lastUrl) URL.revokeObjectURL(lastUrl); lastUrl = url; draw(); };
      img.src = url;
      problem.replaceChildren();
      shown++;
      frameSize = res.headers.get("X-Frame-Size") || frameSize;
      const dt = (performance.now() - t0) / 1000;
      info.textContent = (frameSize || "") + "  -  frame " + res.headers.get("X-Frame-Id") +
        "  -  image age " + res.headers.get("X-Frame-Age-Ms") + " ms  -  view " + fmtNum(shown / Math.max(dt, 0.001), 1) + " fps";
      const fr = document.querySelector(".lv-frames");                        // the panel shows the count at open: keep it live
      if (fr && res.headers.get("X-Frame-Id")) fr.textContent = res.headers.get("X-Frame-Id");
      if (dt > 5) { t0 = performance.now(); shown = 0; }
    } catch (err) {
      fails += 1;
      info.textContent = "Live view error: " + plainText(err && err.message ? err.message : String(err)) + " - next try in " + Math.round(retryIn() / 1000) + " s";
      liveTimer = setTimeout(tick, retryIn());
      return;
    }
    liveTimer = setTimeout(tick, Math.max(15, 1000 / VIEW_FPS - (performance.now() - started)));
  }

  // ------------------------------------------------------------------ setup helpers (focus meter, exposure)
  const focusNum = el("div", { class: "focus-num" }, "-");
  const fill = el("div", { class: "fill" });
  const peakMark = el("div", { class: "peak" });
  const peakText = el("span", { class: "small muted" }, "Peak -");
  const hist = el("canvas", { class: "hist", width: "256", height: "72", "aria-label": "Brightness histogram" });
  const clips = el("div", { class: "clip-row" });
  const hint = el("div", { class: "helper-hint" });
  const resetPeak = button("Reset peak", () => { H.peak = 0; measure(); });
  const meterBar = el("div", { class: "meter-bar" });
  const focusNote = el("div", { class: "small muted focus-note" });
  const focusCard = el("div", { class: "helper" },
    el("div", { class: "helper-head" }, el("strong", {}, "Focus"), el("div", { class: "row gap-s" }, peakText, resetPeak,
      helpTip("", "Sharpness of the orange focus box, measured on the full camera image. Turn the lens ring slowly: the number rises, peaks, then falls. ",
        "Stop where the bar turns green (within 5 % of the peak). Drag on the image to move the box onto the label or edge that must be sharp."))),
    focusNum, (meterBar.append(fill, peakMark), meterBar), focusNote);
  const exposureCard = el("div", { class: "helper" },
    el("div", { class: "helper-head" }, el("strong", {}, "Exposure"), helpTip("", "Brightness histogram of the whole image: dark on the left, bright on the right. ",
      "Clipped highs (pure white) hide white paint and labels; clipped lows (pure black) hide black parts. Keep both near 0 %.")),
    hist, clips, hint);

  function drawHist(bins) {
    const g = hist.getContext("2d");
    const w = hist.width, h = hist.height, n = bins.length, bw = w / n;
    g.clearRect(0, 0, w, h);
    bins.forEach((v, i) => {
      g.fillStyle = (i <= 1 || i >= n - 2) ? cssVar("--ng", "#ef4444") : cssVar("--muted", "#9aa5b1");
      const bh = Math.max(v > 0 ? 1 : 0, Math.round(v * (h - 2)));
      g.fillRect(i * bw, h - bh, Math.max(1, bw - 1), bh);
    });
  }
  let measuring = false;
  async function measure() {
    if (measuring || stop) return;
    measuring = true;
    try {
      const b = H.box;
      const r = await api("GET", "/api/cameras/" + enc + "/assist?x=" + b.x.toFixed(4) + "&y=" + b.y.toFixed(4) + "&w=" + b.w.toFixed(4) + "&h=" + b.h.toFixed(4), undefined, { quiet: true });
      // TIDYA h1 (QA3-B #25): a black picture (lens cap, no light) has no detail to focus on; its tiny sharpness number
      // filled a green bar. Grey, empty bar and the reason instead; the peak is not moved by it.
      const dark = r.mean !== null && r.mean !== undefined && Number(r.mean) < 5;
      meterBar.classList.toggle("dark", dark);
      focusNote.textContent = dark ? "No detail: picture too dark. Light the part or open the lens, then focus." : "";
      if (dark) {
        focusNum.textContent = "No detail";
        focusNum.classList.remove("good");
        fill.style.width = "0%";
        fill.classList.remove("good");
      }
      if (!dark) H.peak = Math.max(H.peak, r.focus);
      const scale = Math.max(H.peak * 1.1, r.focus, 1e-9);
      const good = H.peak > 0 && r.focus >= 0.95 * H.peak;
      if (!dark) {
        focusNum.textContent = fmtNum(r.focus, r.focus >= 100 ? 0 : 1);
        focusNum.classList.toggle("good", good);
        fill.style.width = (100 * r.focus / scale).toFixed(1) + "%";
        fill.classList.toggle("good", good);
      }
      peakMark.style.left = (100 * H.peak / scale).toFixed(1) + "%";
      peakMark.hidden = !H.peak;
      peakText.textContent = "Peak " + fmtNum(H.peak, H.peak >= 100 ? 0 : 1);
      drawHist(r.histogram || []);
      clips.replaceChildren(
        el("span", { class: r.clipped_high_pct > 2 ? "bad" : "" }, "Highs clipped " + fmtNum(r.clipped_high_pct, 1) + " %"),
        el("span", { class: r.clipped_low_pct > 10 ? "bad" : "" }, "Lows clipped " + fmtNum(r.clipped_low_pct, 1) + " %"),
        el("span", { class: "muted" }, "Mean " + fmtNum(r.mean, 0)));
      hint.textContent = r.hint || "";
    } catch (err) { hint.textContent = "Helpers paused: " + (err.message || err); }
    finally { measuring = false; }
  }
  const helperTimer = setInterval(() => { if (!paused && !fails) measure(); }, 350);    // no picture: helpers wait

  // ------------------------------------------------------------------ toolbar
  const gridBox = el("input", { type: "checkbox" }); gridBox.checked = H.grid;
  gridBox.addEventListener("change", () => { H.grid = gridBox.checked; remember(); draw(); });
  const fillBox = el("input", { type: "checkbox" }); fillBox.checked = H.fill;
  const fillPct = el("input", { type: "number", min: "5", max: "100", step: "5", value: String(H.fillPct), "aria-label": "Part fills percent" });
  fillBox.addEventListener("change", () => { H.fill = fillBox.checked; remember(); draw(); });
  fillPct.addEventListener("input", () => { H.fillPct = Number(fillPct.value) || 60; H.fill = true; fillBox.checked = true; remember(); draw(); });
  const centre = button("Centre box", () => { H.box = { ...BOX0 }; H.peak = 0; remember(); draw(); measure(); });
  const pause = button("Pause", (e, b) => { paused = !paused; b.textContent = paused ? "Resume" : "Pause"; });
  const tools = el("div", { class: "live-tools" }, el("label", {}, gridBox, "Grid"),
    el("label", {}, fillBox, "Part fills"), el("span", { class: "row gap-s" }, fillPct, "%"), centre, pause,
    el("span", { class: "small muted" }, "Drag on the image to draw the focus box"));

  // ------------------------------------------------------------------ settings panel
  let pending = {}, timer = null;
  function queue(features) {
    Object.assign(pending, features);
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const send = pending; pending = {};
      try {
        const r = await api("POST", "/api/cameras/" + enc + "/controls", { features: send }, { quiet: true });
        const unsupported = (r.read_back && r.read_back._unsupported) || [];
        if (unsupported.length) toast("Not supported by this camera: " + unsupported.join(", "), "info");
        if (!r.ok) toast(r.mismatches.map((m) => m.feature + ": asked " + m.requested + ", camera reports " + m.read_back).join("; "), "warn");
        renderPanel(r.controls);
      } catch (err) { toast("Setting not written: " + (err.message || err), "error", err.action || ""); }
    }, 220);
  }

  function enumRow(name, c) {
    const sel = el("select", { "aria-label": LABEL[name] || name }, (c.entries || [c.value]).map((x) => el("option", { value: String(x) }, String(x))));
    sel.value = String(c.value);
    sel.disabled = !can("technician") || c.writable === false;
    sel.addEventListener("change", () => queue({ [name]: sel.value }));
    return el("div", { class: "ctl-row ctl-enum", title: (LABEL[name] || name) + ": " + (c.entries || []).join(", ") },
      el("span", { class: "ctl-name" }, LABEL[name] || name, el("small", {}, c.group || "")), sel, el("span"), el("span"));
  }

  function controlRow(name, c) {
    if (c.kind === "enum") return enumRow(name, c);
    const tech = can("technician");
    const log2 = isLog2(name, c);
    const out = el("span", { class: "mono small" }, valueText(name, c.value, c));
    const slider = el("input", { type: "range", min: String(c.min), max: String(c.max), step: String(c.step || 1), value: String(c.value),
      "aria-label": LABEL[name] || name });
    slider.disabled = !tech || (c.auto && c.auto_capable) || c.writable === false;
    slider.addEventListener("input", () => { out.textContent = valueText(name, Number(slider.value), c); queue({ [name]: Number(log2 ? Math.pow(2, Number(slider.value)) * 1e6 : slider.value) }); });
    let auto = null;
    if (c.auto_capable && AUTO[name]) {
      auto = el("input", { type: "checkbox", "aria-label": "Automatic " + (LABEL[name] || name) });
      auto.checked = !!c.auto;
      auto.disabled = !tech;
      auto.addEventListener("change", () => { slider.disabled = auto.checked; queue({ [AUTO[name]]: auto.checked ? "Continuous" : "Off" }); });
    }
    return el("div", { class: "ctl-row", title: "range " + rangeText(name, c) + ", default " + valueText(name, c.default, c) },
      el("span", { class: "ctl-name" }, LABEL[name] || name, el("small", {}, rangeText(name, c))), slider, out,
      auto ? el("label", { class: "small" }, auto, " auto") : el("span"));
  }

  function modeRow(info) {
    const modes = info.modes || [];
    const fmt = info.format || {};
    if (info.mode_selectable && modes.length) {
      const best = info.best_mode;
      const sel = el("select", { "aria-label": "Video mode" },
        el("option", { value: "auto" }, "Auto - best: " + modeText(best)),
        modes.map((m, i) => el("option", { value: String(i) }, modeText(m))));
      const pref = info.preferred_mode;
      sel.value = pref ? String(Math.max(0, modes.findIndex((m) => sameMode(m, pref)))) : "auto";
      sel.disabled = !can("technician");
      sel.addEventListener("change", async () => {
        const m = sel.value === "auto" ? null : modes[Number(sel.value)];
        sel.disabled = true;
        toast("Switching the camera to " + (m ? modeText(m) : "its best mode") + " (a few seconds)...", "info");
        try {
          const r = await api("POST", "/api/cameras/" + enc + "/mode", m ? { width: m.width, height: m.height, pixel_format: m.pixel_format } : { auto: true });
          toast("Video mode: " + r.target_text + (r.auto ? " (auto)" : " (remembered for this camera)"), "ok");
        } catch (err) { /* api() showed it */ }
        loadPanel();
      });
      return [["Video mode", sel], ["Active", el("span", { class: "cam-mode" }, modeText(info.active_mode || fmt))]];
    }
    if (modes.length) {                        // other drivers: write the mode as settings (not remembered)
      const sel = el("select", { "aria-label": "Video mode" }, modes.map((m, i) => {
        const o = el("option", { value: String(i) }, modeText(m));
        if (m.width === fmt.width && m.height === fmt.height && m.pixel_format === fmt.pixel_format) o.selected = true;
        return o;
      }));
      sel.disabled = !can("technician");
      sel.addEventListener("change", () => { const m = modes[Number(sel.value)]; queue({ AcquisitionFrameRate: m.fps, Width: m.width, Height: m.height, PixelFormat: m.pixel_format }); });
      return [["Video mode", sel]];
    }
    return [["Video mode", fmt.width ? fmt.width + " x " + fmt.height : "-"]];
  }

  function statsText(info) {
    const t = info.timing || {};
    const parts = [];
    if (t.fps) parts.push("camera " + fmtNum(t.fps, 1) + " fps");
    if (t.grabs) parts.push("trigger to fresh frame " + fmtNum(t.avg_ms, 0) + " ms avg, " + fmtNum(t.max_ms, 0) + " ms max (" + t.grabs + " grabs)");
    if (info.reconnects) parts.push(info.reconnects + " reconnect(s)");
    camStats.textContent = parts.join("  -  ");
  }

  function renderPanel(info) {
    const caps = info.capabilities || null;
    const ctl = info.controls || {};
    let names = ORDER.filter((n) => ctl[n]).concat(Object.keys(ctl).filter((n) => !ORDER.includes(n)));
    if (caps && !caps.ptz) names = names.filter((n) => !PTZ.includes(n));         // fixed camera: no pan / tilt / zoom
    // QA3-B #8: on a PTZ camera the PTZ panel above owns pan, tilt, zoom and focus; rows here went stale after a move
    // (and touching one moved the camera back), so they are left out
    if (caps && caps.ptz) names = names.filter((n) => !PTZ.includes(n) && n !== "Focus");
    const notes = [];
    if (caps && !caps.ptz) notes.push("Fixed camera: no pan, tilt or zoom.");
    if (caps && caps.ptz) notes.push("Pan, tilt, zoom and focus: use the PTZ panel above.");
    if (caps && !caps.focus) notes.push("Focus is set on the lens (no focus motor).");
    const defaults = button("Defaults", () => {
      const f = {};
      for (const n of names) { if (ctl[n].writable === false) continue; f[n] = isLog2(n, ctl[n]) ? Math.pow(2, ctl[n].default) * 1e6 : ctl[n].default; if (AUTO[n] && ctl[n].auto_capable) f[AUTO[n]] = "Continuous"; }
      queue(f);
    }, { disabled: !can("technician") || !names.length, why: needRole("technician") });
    statsText(info);
    panel.replaceChildren(...[
      kv([["Camera", (info.model || "") + (info.driver_id ? "  (" + info.driver_id + ")" : "")], ...modeRow(info),
        ["Frames received", el("span", { class: "lv-frames tnum" }, String(info.frames ?? "-"))]]),
      notes.length ? el("div", { class: "cap-note" }, notes.join(" ")) : null,
      names.length ? el("div", { class: "stack-s" }, names.map((n) => withHelp(controlRow(n, ctl[n]), "camera.settings", n)))
        : el("div", { class: "muted" }, info.note || "This camera has no adjustable settings here."),
      names.length ? el("div", { class: "row gap-s" }, defaults) : null,
      info.error ? el("div", { class: "banner warn" }, info.error) : null].filter(Boolean));
  }

  async function loadPanel() {
    try { renderPanel(await api("GET", "/api/cameras/" + enc + "/controls", undefined, { quiet: true })); }
    catch (err) { panel.replaceChildren(el("div", { class: "banner ng" }, el("div", {}, el("strong", {}, err.message || String(err)), err.action ? el("div", {}, err.action) : null))); }
  }
  const statsTimer = setInterval(async () => {
    if (paused || stop || fails) return;
    try { statsText(await api("GET", "/api/cameras/" + enc + "/controls", undefined, { quiet: true })); } catch (err) { /* shown by the image loop */ }
  }, 5000);

  const roleIn = el("input", { type: "text", value: "main", size: "8", "aria-label": "Station role" });
  const useBtn = button("Use for this role", async (e, b) => {
    const role = roleIn.value.trim() || "main";
    const current = bindings.find((x) => x.role === role);
    if (current && current.serial === serial) { toast("Already bound to role " + role, "info"); return; }
    // a camera that has another role here: say so and offer the move (it was a bare 409 before, 2026-11-25)
    const send = async () => {
      try { return await api("POST", "/api/cameras/use-for-station", { role, serial }, { quiet: true }); }
      catch (err) {
        if (err && err.code === "camera-in-other-role") {
          const from = (String(err.action || "").match(/^Move it from (\S+) to /) || [])[1] || "its role";
          return (await confirmBox("Move this camera", err.message + " " + err.action, "Move it from " + from + " to " + role, "Keep it there"))
            ? await api("POST", "/api/cameras/use-for-station", { role, serial, move: true }) : null;
        }
        toast(err.message, "error", err.action);
        throw err;
      }
    };
    const r = await act(b, send, (x) => x ? "Role " + role + " now uses " + (cam.identity.model || serial) + " (PENDING, Test mode)" : "");
    if (r) onChange();
  }, { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  const progIn = el("input", { type: "number", min: "0", max: "999", placeholder: "program", style: { width: "6em" }, "aria-label": "Program number" });
  const saveBtn = button("Save settings to program", async (e, b) => {
    const n = Number(progIn.value);
    if (!progIn.value || !Number.isInteger(n)) { toast("Enter the program number first", "warn"); return; }
    const r = await act(b, () => api("POST", "/api/cameras/" + enc + "/save-to-program", { program_number: n, role: roleIn.value.trim() || "main" }));
    if (r) toast("Saved to " + progRev(r.program.number, r.program.revision) + " (" + r.program.state + "): " + Object.keys(r.features).length + " settings", "ok");
  }, { disabled: !can("engineer"), why: needRole("engineer") });
  // The camera's own settings on this station, used by every program without camera settings for its role (so a
  // program's exposure / size / gain never stays on the camera for the next one: real Cognex, 2026-11-25).
  const defNote = el("div", { class: "small muted live-default" }, "");
  const showDefault = (d) => {
    // QA3-B #26: an automatic default (taken when the camera was bound) is not shown as "saved by <user>"
    const when = d && d.saved_at ? " " + new Date(d.saved_at).toLocaleString(undefined, { hour12: false }) : "";
    defNote.textContent = d && d.count ? "Station default: " + d.count + " settings, " + (d.how || (d.by ? "saved by " + d.by : "saved")) + when + "." :
      "No station default yet: programs without camera settings leave the camera as it is.";
  };
  api("GET", "/api/cameras/" + enc + "/station-default", undefined, { quiet: true }).then((x) => showDefault(x.station_default)).catch(() => showDefault(null));
  const defBtn = button("Save as station default", async (e, b) => {
    if (!(await confirmBox("Save as station default", "Programs that have no camera settings for this camera's role will use the settings shown here (exposure, gain, picture size...). The camera is never moved by it. Recorded in the audit trail.", "Save as station default"))) return;
    const r = await act(b, () => api("POST", "/api/cameras/" + enc + "/station-default"), (x) => "Station default saved: " + ((x.station_default || {}).count || 0) + " settings");
    if (r) showDefault(r.station_default);
  }, { disabled: !can("engineer"), why: needRole("engineer") });

  // per-kind diagnostics (GigE subnet / firewall / packets, USB mode and bandwidth, IP latency / frame age /
  // reconnects, In-Sight login / online / transfer, folder last file age)
  const diagBox = el("div", { class: "small muted" }, "Press Check to test the connection.");
  const diagCard = el("div", { class: "helper" },
    el("div", { class: "helper-head" }, el("strong", {}, "Diagnostics"), button("Check", async (e, b) => {
      b.disabled = true;
      try { diagBox.replaceChildren(checksView(await api("GET", "/api/cameras/" + enc + "/diagnostics", undefined, { quiet: true }))); }
      catch (err) { diagBox.replaceChildren(el("span", { class: "ng-text" }, err.message || String(err))); }
      finally { b.disabled = false; }
    })), diagBox);
  // lane FIX item 11: flip the live view to another camera in one click (the same device chip as the Run screen)
  const sourceRow = el("div", { class: "row gap-s live-source" }, el("span", { class: "small muted" }, "Camera"),
    devicePicker({ mode: "source", serial, onPick: (d) => switchTo(d) }).el);
  const drv = cam.identity.driver_id;
  const kindNote = drv === "insight" ? el("div", { class: "banner warn" }, "Cognex In-Sight - not yet proven on a real In-Sight: Test mode only. The live view shows the camera's current picture and never triggers it.")
    : (cam.identity.strength === "weak" && drv !== "uvc") ? el("div", { class: "banner info" }, "Test mode only: this source cannot prove which physical camera it is.") : null;
  const body = el("div", { class: "live-grid" },
    el("div", { class: "stack-s" }, sourceRow, kindNote, problem, tools, stage, info, camStats),
    el("div", { class: "stack" }, mountPtzPanel(el("div"), serial, { live: false, liveImage: img }).el, focusCard, exposureCard, panel, diagCard,
      el("div", { class: "stack-s" }, el("strong", {}, "Station role"),
        el("div", { class: "row gap-s wrap" }, roleIn, useBtn),
        el("div", { class: "small muted" }, "The camera starts PENDING: Test mode runs on it right away; Production needs a qualified industrial camera.")),
      el("div", { class: "stack-s" }, el("strong", {}, "Program camera settings"),
        el("div", { class: "row gap-s wrap" }, progIn, saveBtn),
        el("div", { class: "small muted" }, "Copies the settings shown here into the program's camera role as a draft revision.")),
      el("div", { class: "stack-s" }, el("strong", {}, "Station default settings"),
        el("div", { class: "row gap-s wrap" }, defBtn), defNote,
        el("div", { class: "small muted" }, "Used for programs that have no camera settings for this camera."))));
  const dlg = dialog("Live view - " + title, body, []);
  function switchTo(d) {
    if (!d || d.serial === serial) return;
    dlg.close();
    openLive({ identity: { serial: d.serial, model: d.name, vendor: d.vendor, driver_id: d.driver, strength: d.strength }, reachable: d.present },
      { bindings, onChange });
  }
  dlg.classList.add("wide");
  dlg.addEventListener("close", () => {
    stop = true;
    clearTimeout(liveTimer);
    clearInterval(helperTimer);
    clearInterval(statsTimer);
    window.removeEventListener("resize", draw);
    if (lastUrl) URL.revokeObjectURL(lastUrl);
    if (!bindings.some((x) => x.serial === serial)) api("POST", "/api/cameras/" + enc + "/release", undefined, { quiet: true }).catch(() => {});
  });
  tick();
  loadPanel();
  measure();
  return dlg;
}
