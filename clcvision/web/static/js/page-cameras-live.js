// Live view and camera settings for one camera (USB, network or GenICam), and "Add network camera".
// The image is polled (GET /api/cameras/live/<serial>.jpg) a few times per second: no long-lived connection, nothing
// stored. Settings are written immediately and read back; "Save to program" copies them into a draft revision.
import { el, api, fmtNum, toast } from "/static/js/common.js";
import { can, needRole, kv, button, act, dialog } from "/static/js/ui.js";

const ORDER = ["ExposureTime", "Gain", "Brightness", "Contrast", "Gamma", "Saturation", "Sharpness",
  "WhiteBalanceTemperature", "BacklightCompensation", "Hue", "Focus", "Zoom", "Pan", "Tilt", "Iris", "Roll"];
const LABEL = { ExposureTime: "Exposure", WhiteBalanceTemperature: "White balance", BacklightCompensation: "Backlight comp." };
const AUTO = { ExposureTime: "ExposureAuto", WhiteBalanceTemperature: "BalanceWhiteAuto", Focus: "FocusAuto", Gain: "GainAuto" };

function exposureText(v) {
  const s = Math.pow(2, v);
  return s >= 1 ? fmtNum(s, 1) + " s" : "1/" + Math.round(1 / s) + " s (" + fmtNum(s * 1000, 1) + " ms)";
}

function valueText(name, v) { return name === "ExposureTime" ? exposureText(v) : String(v); }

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
  const add = button("Add and test", async (e, b) => {
    const r = await act(b, () => api("POST", "/api/cameras/network", { url: url.value, name: name.value, fps: Number(fps.value) || 5 }));
    if (!r) return;
    toast(r.reachable ? "Camera added: " + (r.details && r.details.max_resolution ? r.details.max_resolution : "image received")
      : "Camera added, but no image yet: " + ((r.details && r.details.error) || "check the URL"), r.reachable ? "ok" : "warn");
    dlg.close();
    if (onDone) onDone(r);
  }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
  const dlg = dialog("Add network camera", body, [add]);
  url.focus();
}

export function openLive(cam, { bindings = [], onChange = () => {} } = {}) {
  const serial = cam.identity.serial;
  const title = (cam.identity.model || serial) + "  -  " + serial;
  const img = el("img", { class: "live-img", alt: "Live image from " + title });
  const info = el("div", { class: "small muted" }, "Connecting to the camera...");
  const problem = el("div");
  const panel = el("div", { class: "stack" }, el("div", { class: "muted" }, "Reading camera settings..."));
  let stop = false, paused = false, shown = 0, t0 = performance.now(), lastUrl = null;

  async function tick() {
    if (stop) return;
    if (paused) { setTimeout(tick, 300); return; }
    try {
      const res = await fetch("/api/cameras/live/" + encodeURIComponent(serial) + ".jpg?w=1280&t=" + Date.now(), { cache: "no-store" });
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        problem.replaceChildren(el("div", { class: "banner ng" }, el("strong", {}, b.message || ("No image (HTTP " + res.status + ")")),
          b.action ? el("div", {}, b.action) : null));
        info.textContent = "No image - retrying every 2 s";
        setTimeout(tick, 2000);
        return;
      }
      const url = URL.createObjectURL(await res.blob());
      img.onload = () => { if (lastUrl) URL.revokeObjectURL(lastUrl); lastUrl = url; };
      img.src = url;
      problem.replaceChildren();
      shown++;
      const dt = (performance.now() - t0) / 1000;
      info.textContent = (res.headers.get("X-Frame-Size") || "") + "  -  frame " + res.headers.get("X-Frame-Id") +
        "  -  image age " + res.headers.get("X-Frame-Age-Ms") + " ms  -  view " + fmtNum(shown / Math.max(dt, 0.001), 1) + " fps";
      if (dt > 5) { t0 = performance.now(); shown = 0; }
    } catch (err) { info.textContent = "Live view error: " + err; }
    setTimeout(tick, 120);
  }

  let pending = {}, timer = null;
  function queue(features) {
    Object.assign(pending, features);
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const send = pending; pending = {};
      try {
        const r = await api("POST", "/api/cameras/" + encodeURIComponent(serial) + "/controls", { features: send }, { quiet: true });
        if (!r.ok) toast(r.mismatches.map((m) => m.feature + ": asked " + m.requested + ", camera reports " + m.read_back).join("; "), "warn");
        renderPanel(r.controls);
      } catch (err) { toast("Setting not written: " + (err.message || err), "error", err.action || ""); }
    }, 220);
  }

  function controlRow(name, c) {
    const tech = can("technician");
    const out = el("span", { class: "mono small" }, valueText(name, c.value));
    const slider = el("input", { type: "range", min: String(c.min), max: String(c.max), step: String(c.step || 1), value: String(c.value),
      "aria-label": LABEL[name] || name });
    slider.disabled = !tech || (c.auto && c.auto_capable);
    slider.addEventListener("input", () => { out.textContent = valueText(name, Number(slider.value)); queue({ [name]: Number(name === "ExposureTime" ? Math.pow(2, Number(slider.value)) * 1e6 : slider.value) }); });
    let auto = null;
    if (c.auto_capable && AUTO[name]) {
      auto = el("input", { type: "checkbox", "aria-label": "Automatic " + (LABEL[name] || name) });
      auto.checked = !!c.auto;
      auto.disabled = !tech;
      auto.addEventListener("change", () => { slider.disabled = auto.checked; queue({ [AUTO[name]]: auto.checked ? "Continuous" : "Off" }); });
    }
    return el("div", { class: "ctl-row", title: "range " + c.min + " .. " + c.max + ", default " + valueText(name, c.default) },
      el("span", {}, LABEL[name] || name), slider, out, auto ? el("label", { class: "small" }, auto, " auto") : el("span"));
  }

  function renderPanel(info) {
    const ctl = info.controls || {};
    const names = ORDER.filter((n) => ctl[n]).concat(Object.keys(ctl).filter((n) => !ORDER.includes(n)));
    const fmt = info.format || {};
    const modes = info.modes || [];
    const modeSel = el("select", { "aria-label": "Video mode" }, modes.map((m, i) => {
      const o = el("option", { value: String(i) }, m.pixel_format + "  " + m.width + " x " + m.height + "  @ " + m.fps + " fps");
      if (m.width === fmt.width && m.height === fmt.height && m.pixel_format === fmt.pixel_format) o.selected = true;
      return o;
    }));
    modeSel.disabled = !can("technician") || !modes.length;
    modeSel.addEventListener("change", () => {
      const m = modes[Number(modeSel.value)];
      queue({ AcquisitionFrameRate: m.fps, Width: m.width, Height: m.height, PixelFormat: m.pixel_format });
    });
    const defaults = button("Defaults", () => {
      const f = {};
      for (const n of names) { f[n] = n === "ExposureTime" ? Math.pow(2, ctl[n].default) * 1e6 : ctl[n].default; if (AUTO[n] && ctl[n].auto_capable) f[AUTO[n]] = "Continuous"; }
      queue(f);
    }, { disabled: !can("technician") || !names.length, why: needRole("technician") });
    panel.replaceChildren(...[
      kv([["Camera", (info.model || "") + (info.driver_id ? "  (" + info.driver_id + ")" : "")],
        ["Video mode", modes.length ? modeSel : (fmt.width ? fmt.width + " x " + fmt.height : "-")],
        ["Frames received", String(info.frames ?? "-")]]),
      names.length ? el("div", { class: "stack-s" }, names.map((n) => controlRow(n, ctl[n])))
        : el("div", { class: "muted" }, info.note || "This camera has no adjustable settings here."),
      names.length ? el("div", { class: "row gap-s" }, defaults) : null,
      info.error ? el("div", { class: "banner warn" }, info.error) : null].filter(Boolean));
  }

  async function loadPanel() {
    try { renderPanel(await api("GET", "/api/cameras/" + encodeURIComponent(serial) + "/controls", undefined, { quiet: true })); }
    catch (err) { panel.replaceChildren(el("div", { class: "banner ng" }, el("strong", {}, err.message || String(err)), err.action ? el("div", {}, err.action) : null)); }
  }

  const roleIn = el("input", { type: "text", value: "main", size: "8", "aria-label": "Station role" });
  const useBtn = button("Use for this role", async (e, b) => {
    const role = roleIn.value.trim() || "main";
    const current = bindings.find((x) => x.role === role);
    if (current && current.serial === serial) { toast("Already bound to role " + role, "info"); return; }
    const path = current ? "/api/cameras/accept-replacement" : "/api/cameras/bind";
    const r = await act(b, () => api("POST", path, { role, serial }), "Role " + role + " now uses " + (cam.identity.model || serial));
    if (r) onChange();
  }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
  const progIn = el("input", { type: "number", min: "0", max: "999", placeholder: "program", style: { width: "6em" }, "aria-label": "Program number" });
  const saveBtn = button("Save settings to program", async (e, b) => {
    const n = Number(progIn.value);
    if (!progIn.value || !Number.isInteger(n)) { toast("Enter the program number first", "warn"); return; }
    const r = await act(b, () => api("POST", "/api/cameras/" + encodeURIComponent(serial) + "/save-to-program", { program_number: n, role: roleIn.value.trim() || "main" }));
    if (r) toast("Saved to P" + r.program.number + " r" + r.program.revision + " (" + r.program.state + "): " + Object.keys(r.features).length + " settings", "ok");
  }, { disabled: !can("engineer"), why: needRole("engineer") });
  const pause = button("Pause", (e, b) => { paused = !paused; b.textContent = paused ? "Resume" : "Pause"; });

  const body = el("div", { class: "live-grid" },
    el("div", { class: "stack-s" }, problem, img, info),
    el("div", { class: "stack" }, panel,
      el("div", { class: "stack-s" }, el("strong", {}, "Station role"),
        el("div", { class: "row gap-s wrap" }, roleIn, useBtn),
        el("div", { class: "small muted" }, "A new or swapped camera starts PENDING. Test mode runs on it right away; Production needs an industrial camera that is calibrated, challenged and verified.")),
      el("div", { class: "stack-s" }, el("strong", {}, "Program camera settings"),
        el("div", { class: "row gap-s wrap" }, progIn, saveBtn),
        el("div", { class: "small muted" }, "Copies the settings shown here into the program's camera role as a draft revision."))));
  const dlg = dialog("Live view - " + title, body, [pause]);
  dlg.classList.add("wide");
  dlg.addEventListener("close", () => {
    stop = true;
    if (lastUrl) URL.revokeObjectURL(lastUrl);
    if (!bindings.some((x) => x.serial === serial)) api("POST", "/api/cameras/" + encodeURIComponent(serial) + "/release", undefined, { quiet: true }).catch(() => {});
  });
  tick();
  loadPanel();
  return dlg;
}
