// Add camera: one "Find cameras" scan for every kind (USB, GigE Vision, USB3 Vision, IP / ONVIF, Cognex In-Sight,
// watch folders), cards with type icons and status, then the guided steps: Use for this station (engineer+, audited,
// PENDING + Test mode) -> Test picture -> Live view with the setup helpers. Manual add for cameras a scan cannot find
// (IP camera URL, ONVIF login, In-Sight by IP, GigE Vision by IP, watch folder), "Fix IP" for GigE cameras on the
// wrong subnet (engineer+, explicit confirmation, audited) and plain install steps for cameras that need a driver.
import { el, api, toast } from "/static/js/common.js";
import { can, needRole, empty, card, cardHead, kv, stateBadge, button, act, dialog, confirmBox } from "/static/js/ui.js";
import { openLive, openDiagnostics } from "/static/js/page-cameras-live.js";

const ICON = {
  usb: '<path d="M9 3h6v5H9z"/><path d="M7 8h10v7a5 5 0 0 1-10 0z"/><path d="M12 20v2"/>',
  usb3: '<path d="M9 3h6v5H9z"/><path d="M7 8h10v7a5 5 0 0 1-10 0z"/><path d="M12 20v2"/><path d="M10.5 11.5h3"/>',
  gige: '<rect x="3" y="6" width="18" height="12" rx="1.5"/><path d="M7 18v-4h2v-2h6v2h2v4"/>',
  ip: '<path d="M4 7h16v4a8 8 0 0 1-16 0z"/><circle cx="12" cy="11" r="2.5"/><path d="M8 21h8"/>',
  onvif: '<path d="M4 9h16v3a8 8 0 0 1-16 0z"/><circle cx="12" cy="12" r="2.2"/><path d="M8.5 5.5a5 5 0 0 1 7 0M6.5 3.5a8 8 0 0 1 11 0"/>',
  insight: '<rect x="3" y="5" width="13" height="14" rx="2"/><circle cx="9.5" cy="12" r="3"/><path d="M16 9l5-2v10l-5-2"/>',
  folder: '<path d="M3 6h6l2 2h10v11H3z"/><path d="M8 14l3 3 5-6"/>',
  grabber: '<rect x="2" y="7" width="20" height="10" rx="1"/><path d="M5 17v3M9 17v3M13 17v3M17 7V4h3"/>',
  genicam: '<rect x="3" y="7" width="13" height="10" rx="1.5"/><circle cx="9.5" cy="12" r="2.5"/><path d="M16 10h5v4h-5"/>',
  test: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 15l3-3 2 2 3-4"/>',
};
const STATUS_CLS = { ready: "s-ok", bound: "s-info", "in-use": "s-warn", "wrong-subnet": "s-warn", "needs-driver": "s-ng",
  "needs-software": "s-warn", "needs-login": "s-info", offline: "s-ng" };
const STATUS_TEXT = { ready: "Ready", bound: "Used here", "in-use": "In use", "wrong-subnet": "Wrong subnet", "needs-driver": "Needs driver",
  "needs-software": "Needs software", "needs-login": "Needs login", offline: "Not answering" };

let found = null;            // last Find result
let busy = false;
let getCtx = () => ({ bindings: [], required_roles: [], station: "" });
let onChange = () => {};

function icon(kind) {
  const span = el("span", { class: "kind-icon k-" + (kind || "genicam"), "aria-hidden": "true" });
  span.innerHTML = '<svg viewBox="0 0 24 24" width="30" height="30" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' + (ICON[kind] || ICON.genicam) + "</svg>";
  return span;
}
const chip = (text, cls) => el("span", { class: "chip" + (cls ? " " + cls : "") }, text);
const camFor = (c) => ({ identity: { serial: c.serial, model: c.model, vendor: c.vendor, driver_id: c.driver, strength: c.identity }, reachable: c.present, unproven: c.unproven, kind: c.kind });

function stepsBar(active) {
  const names = ["1  Find cameras", "2  Use for this station", "3  Test picture", "4  Live view and focus"];
  return el("div", { class: "add-steps", role: "list" }, names.map((n, i) => el("span", { role: "listitem", class: i + 1 === active ? "on" : (i + 1 < active ? "done" : "") }, n)));
}

// ---------------------------------------------------------------------- find
async function find(btn, host, automatic = false) {
  if (busy) return;
  busy = true;
  if (btn) { btn.disabled = true; btn.textContent = "Looking for cameras..."; }
  try {
    found = await api("POST", "/api/cameras/find", undefined, { quiet: automatic });
    const s = found.summary || {};
    if (!automatic) toast((s.cameras || 0) + " camera(s) found in " + ((found.took_ms || 0) / 1000).toFixed(1) + " s" + (s.attention ? ", " + s.attention + " need attention" : ""), "ok");
    onChange();
  } catch (err) { /* api() showed the error */ }
  finally { busy = false; if (btn) { btn.disabled = !can("technician"); btn.textContent = "Find cameras"; } render(host); }
}

// ---------------------------------------------------------------------- card actions
async function useCard(c, btn, host) {
  const ctx = getCtx();
  const roles = Array.from(new Set(["main", ...(ctx.required_roles || []), ...(ctx.bindings || []).map((b) => b.role)]));
  const sel = el("select", { "aria-label": "Station role" }, roles.map((r) => el("option", { value: r }, r)));
  const current = () => (ctx.bindings || []).find((b) => b.role === sel.value);
  // real cameras 2026-11-25: a camera bound to another role answered with a bare 409; now the dialog offers the move
  const other = () => (ctx.bindings || []).find((b) => b.serial === c.serial && b.role !== sel.value);
  const warn = el("div", { class: "small" });
  const upd = () => {
    const cur = current(), o = other();
    const repl = cur && cur.serial !== c.serial ? "Replaces camera " + cur.serial + " (" + cur.state + ") through the audited replacement path." : "";
    warn.textContent = o ? "This camera is used for role " + o.role + " now. Moving it leaves role " + o.role + " without a camera (recorded in the audit trail). " + repl : repl;
    if (go) go.textContent = o ? "Move it from " + o.role + " to " + sel.value : "Use for this station";
  };
  let go = null;
  sel.addEventListener("change", upd);
  const body = el("div", { class: "stack" }, stepsBar(2),
    el("p", {}, "Use ", el("strong", {}, (c.vendor ? c.vendor + " " : "") + (c.model || c.serial)), " for this station. The binding starts ",
      el("strong", {}, "PENDING"), ": the station runs in Test mode on it right away; production stays refused until the camera is calibrated, challenged and verified."),
    c.identity === "weak" ? el("div", { class: "banner warn" }, "This kind of camera has a weak identity: Test mode only, never production.") : null,
    c.unproven ? el("div", { class: "banner warn" }, "Not yet proven on a real In-Sight: Test mode only.") : null,
    el("label", { class: "f" }, "Station role", sel), warn);
  go = button("Use for this station", async (e, b) => {
    const r = await act(b, () => useOrMove(c.serial, sel.value, !!other()),
      (x) => "Role " + x.role + " now uses " + (c.model || c.serial) + " (" + x.state + (x.station_mode === "test" ? ", Test mode" : "") + ")");
    if (!r) return;
    dlg.close();
    window.dispatchEvent(new CustomEvent("clcv:cameras"));
    onChange();
    await testPicture(c, null, 3);
  }, { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  upd();
  const dlg = dialog("Use for this station", body, [go]);
}

// Use for this station; a camera that has another role here is moved after a yes (the page's list may be older than
// the station's: the station's answer "camera-in-other-role" asks too). Exported for the Cameras page banner.
export async function useOrMove(serial, role, move) {
  const url = "/api/cameras/use-for-station";
  try {
    return await api("POST", url, { serial, role, move: !!move }, { quiet: true });
  } catch (err) {
    if (err && err.code === "camera-in-other-role") {
      const from = (String(err.action || "").match(/^Move it from (\S+) to /) || [])[1] || "its role";
      if (await confirmBox("Move this camera", err.message + " " + err.action, "Move it from " + from + " to " + role, "Keep it there")) {
        return await api("POST", url, { serial, role, move: true });
      }
      return null;
    }
    toast(err.message, "error", err.action);
    throw err;
  }
}

async function testPicture(c, btn, step) {
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/cameras/snapshot/" + encodeURIComponent(c.serial) + ".jpg", { cache: "no-store" });
    if (!res.ok) {
      const b = await res.json().catch(() => ({}));
      toast(b.message || ("No test picture (HTTP " + res.status + ")"), "error", b.action || "");
      return;
    }
    const url = URL.createObjectURL(await res.blob());
    const status = res.headers.get("X-Frame-Status") || "";
    const live = button("Open live view", () => { dlg.close(); openLive(camFor(c), { bindings: getCtx().bindings, onChange }); }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
    const diag = button("Diagnostics", () => openDiagnostics(c.serial, c.model || c.serial));
    const dlg = dialog("Test picture - " + (c.model || c.serial), el("div", { class: "stack" }, stepsBar(step || 3),
      el("div", { class: "viewer test-shot" }, el("img", { src: url, alt: "Test picture from " + (c.model || c.serial) })),
      kv([["Frame status", stateBadge(status === "OK" ? "OK" : "WARNING")], ["Meaning", status === "OK" ? "production-grade frame" :
        status === "NON_PRODUCTION" ? "good picture, Test mode only (identity or driver not production-grade)" : status],
        ["Frame id", res.headers.get("X-Frame-Id")]]),
      el("div", { class: "small muted" }, "Next: open the live view to mount, frame and focus the camera.")), [diag, live]);
    dlg.addEventListener("close", () => URL.revokeObjectURL(url));
  } finally { if (btn) btn.disabled = false; }
}

async function removeCard(c, btn, host) {
  if (!(await confirmBox("Remove camera", "Remove " + (c.model || c.serial) + " (" + c.address + ")? Its address and login are deleted.", "Remove"))) return;
  if (await act(btn, () => api("DELETE", "/api/cameras/source/" + encodeURIComponent(c.serial)), "Camera removed")) {
    if (found) found.cards = found.cards.filter((x) => x.id !== c.id);
    render(host); onChange();
  }
}

function fixIp(c, host) {
  const f = c.fix_ip || {};
  const ip = el("input", { type: "text", value: f.suggested_ip || "", inputmode: "decimal", "aria-label": "New IP address" });
  const mask = el("input", { type: "text", value: f.suggested_subnet || f.interface_mask || "255.255.255.0", inputmode: "decimal", "aria-label": "Subnet mask" });
  const gw = el("input", { type: "text", value: "0.0.0.0", inputmode: "decimal", "aria-label": "Gateway" });
  const ok = el("input", { type: "checkbox" });
  const body = el("div", { class: "stack" },
    el("p", {}, "The camera and this PC's network card are in different networks, so pictures cannot flow. ",
      "Give the camera an address in the network card's network. Nothing else on the PC or the network is changed."),
    kv([["Camera", (c.vendor || "") + " " + (c.model || "") + "  -  " + (c.serial || "")], ["MAC", el("span", { class: "mono" }, c.mac || "-")],
      ["Current address", el("span", { class: "mono ng-text" }, (f.current_ip || "?") + " / " + (f.current_subnet || "?"))],
      ["PC network card", el("span", { class: "mono" }, (f.interface_ip || "?") + " / " + (f.interface_mask || "?"))],
      ["Suggested", el("span", { class: "mono ok-text" }, (f.suggested_ip || "-") + " / " + (f.suggested_subnet || "-"))]]),
    el("div", { class: "grid-3 collapse-md" }, el("label", { class: "f" }, "New IP address", ip), el("label", { class: "f" }, "Subnet mask", mask), el("label", { class: "f" }, "Gateway", gw)),
    el("label", { class: "row gap-s confirm-line" }, ok, el("span", {}, "I understand: the camera takes this address until it restarts (temporary). This is recorded in the audit trail.")));
  const go = button("Set IP address", async (e, b) => {
    if (!ok.checked) { toast("Tick the confirmation first", "warn"); return; }
    const r = await act(b, () => api("POST", "/api/cameras/gige/force-ip", { mac: c.mac, ip: ip.value.trim(), subnet: mask.value.trim(), gateway: gw.value.trim() || "0.0.0.0", confirm: true }),
      (x) => x.ok ? "Camera now answers at " + ip.value.trim() : "Address sent; the camera has not answered at the new address yet");
    if (!r) return;
    dlg.close();
    if (r.note) toast(r.note, "info");
    find(null, host);
  }, { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  const dlg = dialog("Fix IP - " + (c.model || c.mac), body, [go]);
}

function installHelp(c) {
  const h = c.install || {};
  const link = el("span", { class: "mono select-all" }, h.link || "");
  const copy = button("Copy address", async () => { try { await navigator.clipboard.writeText(h.link || ""); toast("Copied", "ok"); } catch (e) { toast("Select the address and copy it", "info"); } });
  dialog(h.title || "Install the camera software", el("div", { class: "stack" },
    el("p", {}, el("strong", {}, (c.vendor ? c.vendor + " " : "") + (c.model || "camera")), ": ", c.status_text || ""),
    el("ol", { class: "install-steps" }, (h.steps || []).map((s) => el("li", {}, s))),
    kv([["Software", h.software || "-"], ["Download page", el("div", { class: "row gap-s wrap" }, link, h.link ? copy : null)]]),
    el("div", { class: "small muted" }, h.note || "")), []);
}

// ---------------------------------------------------------------------- manual add forms
function field(label, input, hint) { return el("label", { class: "f" }, label, input, hint ? el("span", { class: "small muted" }, hint) : null); }
const txt = (ph, v) => el("input", { type: "text", placeholder: ph || "", value: v || "", autocomplete: "off" });
const pwd = () => el("input", { type: "password", autocomplete: "new-password", placeholder: "(not shown again)" });

// QA 2026-11-25: "Add and test" on a camera that does not answer closed the dialog and showed a short popup. The
// dialog now stays open and says why and what to do; the camera is in the list already (Close keeps it).
const DEAD_HINTS = ["Check the address: open it in a web browser on this PC (an RTSP address in VLC).",
  "Check the user name and password on the camera's own web page.",
  "RTSP: try the other transport (TCP / UDP); a firewall may block port 554.",
  "Check that the camera has power and its network cable is in (its link light is on)."];
function deadInDialog(body, r, what, host) {
  if (!r || r.reachable !== false || !body) return false;
  let box = body.querySelector(".add-dead");
  if (!box) { box = el("div", { class: "banner warn add-dead", role: "alert", style: { display: "block" } }); body.prepend(box); }
  const notes = ((r.card && r.card.notes) || []).filter((n) => n && !/^Test mode only/.test(n));
  box.replaceChildren(el("strong", {}, what + " added, but no picture yet"),
    el("div", {}, r.error ? (/timed out/i.test(r.error) ? "The camera did not answer in time (" + plainError(r.error).replace(/[<>]/g, "") + ")." : plainError(r.error)) : "The camera did not send a picture."),
    el("div", { class: "small" }, "What to do:"),
    el("ul", { class: "add-dead-list" }, (notes.length ? notes : DEAD_HINTS).map((n) => el("li", {}, n))),
    el("div", { class: "small muted" }, "The camera is in the camera list. Correct the fields and press the button again (it asks before replacing), or Close."),
    // QA3-B #18: a camera that never answered can be taken out of the list right here
    r.card && r.card.id ? el("div", { class: "row gap-s", style: { marginTop: "6px" } }, button("Remove it from the list", async (e, b) => {
      const serial = r.card.id;
      if (!(await act(b, () => api("DELETE", "/api/cameras/source/" + encodeURIComponent(serial)), what + " removed from the camera list"))) return;
      if (found) found.cards = found.cards.filter((x) => x.id !== serial);
      const dlg = body.closest("dialog"); if (dlg) dlg.close();
      if (host) { render(host); onChange(); }
    }, { disabled: !can("technician"), why: needRole("technician") })) : null);
  return true;
}

function keepCard(r, host) {
  const cardData = r && r.card;
  if (cardData) {
    found = found || { cards: [], summary: {}, drivers: [], producers: [] };
    found.cards = [cardData, ...found.cards.filter((x) => x.id !== cardData.id)];
  }
  render(host); onChange();
}

async function afterAdd(r, host, what) {
  const cardData = r && r.card;
  if (cardData) {
    found = found || { cards: [], summary: {}, drivers: [], producers: [] };
    found.cards = [cardData, ...found.cards.filter((x) => x.id !== cardData.id)];
  }
  toast(what + (r && r.reachable ? " added: picture received" : " added, but no picture yet" + (r && r.error ? ": " + plainError(r.error) : "")), r && r.reachable ? "ok" : "warn");
  render(host); onChange();
}

// A camera already in the list is never replaced silently: the station says which one it is and asks first.
async function sendOrReplace(path, body) {
  try {
    return await api("POST", path, body, { quiet: true });
  } catch (err) {
    if (err && err.code === "camera-exists") {
      const ok = await confirmBox("Camera already added", err.message + " Replace its settings with the ones entered here?", "Replace", "Keep the existing one");
      return ok ? await api("POST", path, { ...body, replace: true }) : null;
    }
    toast(err.message, "error", err.action);
    throw err;
  }
}

function addIp(host) {
  const url = txt("rtsp://192.168.1.64:554/stream1  or  http://192.168.1.50/snapshot.jpg");
  const name = txt("e.g. Bench camera"), user = txt("user name (optional)"), pass = pwd();
  const transport = el("select", { "aria-label": "RTSP transport" }, el("option", { value: "tcp" }, "TCP (recommended)"), el("option", { value: "udp" }, "UDP"));
  const settle = el("input", { type: "number", min: "0", max: "2000", step: "10", value: "0" });
  const rtspBox = el("div", { class: "grid-2 collapse-md" }, field("RTSP transport", transport), field("Fresh-frame delay (ms)", settle, "Frames that arrive sooner after a trigger are skipped (camera latency)."));
  const upd = () => { rtspBox.hidden = !/^rtsps?:/i.test(url.value.trim()); };
  url.addEventListener("input", upd); upd();
  const body = el("div", { class: "stack" },
    el("p", {}, "An IP camera that sends its picture as an RTSP stream, an MJPEG stream or one JPEG per HTTP request. Test mode only: the address does not prove which camera answers."),
    field("Address (URL)", url), field("Name", name), el("div", { class: "grid-2 collapse-md" }, field("User", user), field("Password", pass, "Stored on this station only; never shown again.")), rtspBox);
  const go = button("Add and test", async (e, b) => {
    const r = await act(b, () => sendOrReplace("/api/cameras/add/ip", { url: url.value.trim(), name: name.value, user: user.value.trim(), password: pass.value || null, transport: transport.value, settle_ms: Number(settle.value) || 0 }));
    if (!r) return;
    if (deadInDialog(body, r, "IP camera", host)) { keepCard(r, host); return; }
    dlg.close(); afterAdd(r, host, "IP camera");
  }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
  const dlg = dialog("Add IP camera", body, [go]);
  url.focus();
}

function addOnvif(host, pre) {
  const addr = txt("192.168.1.64  or  http://192.168.1.64/onvif/device_service", pre && pre.xaddr);
  const name = txt("e.g. Dock camera", pre && pre.name), user = txt("admin"), pass = pwd();
  const body = el("div", { class: "stack" },
    el("p", {}, "ONVIF cameras tell us their own stream and snapshot addresses. Log in with an ONVIF user of the camera (some makers need one created on the camera's web page first)."),
    field("Camera address", addr), field("Name", name), el("div", { class: "grid-2 collapse-md" }, field("User", user), field("Password", pass, "Stored on this station only; never shown again.")));
  const go = button("Log in and add", async (e, b) => {
    const r = await act(b, () => api("POST", "/api/cameras/add/onvif", { address: addr.value.trim(), user: user.value.trim(), password: pass.value, name: name.value }));
    if (!r) return;
    if (deadInDialog(body, r, "ONVIF camera", host)) { keepCard(r, host); return; }
    dlg.close(); afterAdd(r, host, "ONVIF camera " + ((r.device && r.device.model) || ""));
  }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
  const dlg = dialog("Add ONVIF camera", body, [go]);
  (pre ? user : addr).focus();
}

function addInsight(host) {
  const host_ = txt("192.168.10.30"), name = txt("e.g. In-Sight label check"), user = txt("admin", "admin"), pass = pwd();
  // QA3-B #6: the port can be given (Native Mode uses 23); "host:port" typed in the address box is split too
  const port = el("input", { type: "number", min: "1", max: "65535", step: "1", value: "23", "aria-label": "Port" });
  const trig = el("select", { "aria-label": "Trigger" }, el("option", { value: "sw8" }, "This app triggers the camera (SW8)"), el("option", { value: "none" }, "The line triggers it: only read its picture"));
  const body = el("div", { class: "stack" },
    el("div", { class: "banner warn" }, "Not yet proven on a real In-Sight: Test mode only until it has been."),
    el("p", {}, "Cognex In-Sight smart cameras over Native Mode (Telnet, port 23): log in, trigger (SW8), read the picture (RB). The job's AcquireImage trigger must be Network, Manual or External and the camera Online."),
    el("div", { class: "grid-2 collapse-md" }, field("Camera IP address", host_), field("Port", port, "Native Mode uses 23.")), field("Name", name), el("div", { class: "grid-2 collapse-md" }, field("User", user), field("Password", pass, "Default: admin with an empty password.")), field("Trigger", trig));
  const go = button("Log in and add", async (e, b) => {
    const hp = host_.value.trim().match(/^([^:\s]+):(\d{1,5})$/);
    const addr = hp ? hp[1] : host_.value.trim();
    const portNo = hp ? Number(hp[2]) : (Number(port.value) || 23);
    const r = await act(b, () => sendOrReplace("/api/cameras/add/insight", { host: addr, port: portNo, user: user.value.trim() || "admin", password: pass.value, name: name.value, trigger: trig.value }));
    if (!r) return;
    if (deadInDialog(body, r, "In-Sight", host)) { keepCard(r, host); return; }
    dlg.close(); afterAdd(r, host, "In-Sight " + ((r.camera && r.camera.serial) || ""));
  }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
  const dlg = dialog("Add Cognex In-Sight", body, [go]);
  host_.focus();
}

async function probeGige(ip, btn, result) {
  const r = await act(btn, () => api("POST", "/api/cameras/gige/probe", { ip }));
  if (!r) return;
  result.replaceChildren(el("div", { class: "strong" },
    (r.vendor || "") + " " + (r.model || "GigE Vision camera") + " answered"),
    kv([["Serial", r.serial || r.mac || "-"], ["Camera", r.ip + " / " + r.subnet],
        ["Host adapter", [r.interface_name, r.interface_ip, r.interface_mask].filter(Boolean).join(" · ") || "-"]]),
    el("div", { class: "muted small" }, "Read-only check. No address or station assignment changed."));
}

function addGige(host) {
  const ip = txt("192.168.10.20");
  const result = el("div", { "aria-live": "polite" });
  const body = el("div", { class: "stack" },
    el("p", {}, "Check one GigE Vision address without saving it, or remember it for future searches."),
    field("Camera IP address", ip), result);
  ip.addEventListener("input", () => result.replaceChildren());
  const check = button("Check address", (e, b) => probeGige(ip.value.trim(), b, result),
    { disabled: !can("technician"), why: needRole("technician") });
  const go = button("Remember camera", async (e, b) => {
    const r = await act(b, () => api("POST", "/api/cameras/add/gige", { ip: ip.value.trim() }));
    if (!r) return;
    dlg.close(); afterAdd({ ...r, reachable: r.reachable }, host, "GigE Vision camera " + ((r.device && r.device.model) || ""));
  }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
  const dlg = dialog("GigE Vision camera by IP", body, [check, go]);
  ip.focus();
}

function addFolder(host) {
  const path = txt("D:\\vision\\cam1  or  \\\\server\\share\\cam1"), pattern = txt("*.png;*.jpg;*.bmp"), name = txt("e.g. Line 3 vision PC pictures");
  const wait = el("input", { type: "number", min: "200", max: "60000", step: "100", value: "5000" });
  const body = el("div", { class: "stack" },
    el("p", {}, "Any camera or vision system that saves or FTPs its pictures into a folder: on each trigger the newest picture written after it becomes the frame (it waits until the file is complete). Test mode only."),
    field("Folder", path), el("div", { class: "grid-2 collapse-md" }, field("File pattern", pattern, "Separate several with ;"), field("Wait for a picture (ms)", wait)), field("Name", name));
  const go = button("Add folder", async (e, b) => {
    const r = await act(b, () => api("POST", "/api/cameras/add/folder", { path: path.value.trim(), pattern: pattern.value.trim(), name: name.value, wait_ms: Number(wait.value) || 5000 }));
    if (!r) return;
    dlg.close(); afterAdd(r, host, "Watch folder");
  }, { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  const dlg = dialog("Add watch folder", body, [go]);
  path.focus();
}

// ---------------------------------------------------------------------- render
// QA pass (2026-11-25): a USB camera's address is a long Windows device path (\\?\usb#vid_32e4&pid_9230&mi_00#...).
// The card shows "USB 32E4:9230" (vendor:product id, as the plug banner does); the full path stays in the tooltip.
// A driver's error can start with its Python class name ("ConnectionError: the RTSP stream did not open ..."): the user
// reads only the plain sentence.
export const plainError = (s) => String(s || "").replace(/^[A-Z][A-Za-z]*(Error|Exception|Timeout): /, "");

export function shortAddress(addr) {
  const m = /^\\\\\?\\usb#vid_([0-9a-f]{4})&pid_([0-9a-f]{4})/i.exec(String(addr || ""));
  return m ? "USB " + m[1].toUpperCase() + ":" + m[2].toUpperCase() : (addr || "-");
}

function cardView(c, host) {
  const tech = can("technician");
  const A = new Set(c.actions || []);
  const acts = [];
  if (A.has("use")) acts.push(button(c.status === "bound" ? "Use for another role" : "Use for this station", (e, b) => useCard(c, b, host), { kind: c.status === "bound" ? "" : "primary", disabled: !can("engineer"), why: needRole("engineer") }));
  if (A.has("test")) acts.push(button("Test picture", (e, b) => testPicture(c, b), { disabled: !tech, why: needRole("technician") }));
  if (A.has("live")) acts.push(button("Live view", () => openLive(camFor(c), { bindings: getCtx().bindings, onChange }), { disabled: !tech, why: needRole("technician") }));
  if (A.has("fix-ip")) acts.push(button("Fix IP...", () => fixIp(c, host), { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") }));
  if (A.has("add-onvif")) acts.push(button("Log in and add...", () => addOnvif(host, c.onvif), { kind: "primary", disabled: !tech, why: needRole("technician") }));
  if (A.has("install-help")) acts.push(button("What to install", () => installHelp(c), { kind: "primary" }));
  if (A.has("diagnose")) acts.push(button("Diagnostics", () => openDiagnostics(c.serial, c.model || c.serial), { disabled: !tech, why: needRole("technician") }));
  if (A.has("remove")) acts.push(button("Remove", (e, b) => removeCard(c, b, host), { disabled: !tech, why: needRole("technician") }));
  const title = [c.vendor, c.model].filter(Boolean).join(" ") || c.serial || "Camera";
  const n = c.network;
  const checked = el("div", { "aria-live": "polite" });
  if (n && c.address && c.status !== "wrong-subnet") {
    acts.push(button("Check address", (e, b) => probeGige(c.address, b, checked), { disabled: !tech, why: needRole("technician") }));
  }
  return el("article", { class: "cam-card st-" + c.status, "aria-label": title + ": " + (STATUS_TEXT[c.status] || c.status) },
    el("div", { class: "cam-card-head" }, icon(c.kind),
      el("div", { class: "grow" }, el("div", { class: "cam-card-title" }, title),
        el("div", { class: "row gap-s wrap" }, el("span", { class: "badge kind-badge" }, c.kind_label || c.kind),
          el("span", { class: "badge " + (STATUS_CLS[c.status] || "") }, STATUS_TEXT[c.status] || c.status),
          c.unproven ? el("span", { class: "badge s-warn", title: "Not yet proven on a real In-Sight" }, "not yet proven") : null,
          c.identity === "weak" ? el("span", { class: "badge s-warn", title: "Weak identity: Test mode only" }, "Test only") : null))),
    el("div", { class: "cam-card-body" },
      c.status_text && c.status_text !== STATUS_TEXT[c.status] ? el("div", { class: "small" }, plainError(c.status_text)) : null,
      kv([["Serial", el("span", { class: "mono" }, c.serial || "-")], ["Address", el("span", { class: "mono wrap-any", title: c.address || "" }, shortAddress(c.address))],
        ["Driver", c.driver_label || c.driver || "-"]].concat(c.also_seen_by && c.also_seen_by.length ? [["Also seen by", c.also_seen_by.join(", ")]] : [])),
      n ? kv([["Network adapter", [n.interface_name, n.interface_ip].filter(Boolean).join(" · ") || "-"],
        ["Subnet mask", n.subnet || "-"], ["Address mode", n.link_local ? "Link-local (same network only)"
          : n.ip_config?.persistent ? "Static" : n.ip_config?.dhcp ? "DHCP" : "-"]]) : null,
      checked,
      (c.capabilities || []).length ? el("div", { class: "chips" }, c.capabilities.map((x) => chip(x))) : null,
      (c.notes || []).length ? el("ul", { class: "cam-notes" }, c.notes.map((n) => el("li", {}, n))) : null),
    el("div", { class: "cam-card-actions" }, acts));
}

function driversLine(f) {
  const items = (f.drivers || []).map((d) => el("span", { class: "chip " + (d.ok ? "" : "chip-bad"), title: d.error || "" }, d.label.split(" (")[0] + ": " + (d.ok ? d.count : "failed") + (d.seconds !== null && d.seconds !== undefined ? " (" + d.seconds + " s)" : "")));
  const g = f.gige || {};
  items.push(el("span", { class: "chip" + (g.available ? "" : " chip-warn"), title: g.reason || "" }, "GigE discovery: " + (g.available ? (g.answered || 0) + " answered" : "not in this build")));
  return el("div", {}, el("div", { class: "chips" }, items),
    (g.interfaces || []).length ? el("div", { class: "muted small" }, "GigE adapters searched: " + g.interfaces.join(" · ")) : null);
}

function producersView(f) {
  const list = f.producers || [];
  const usable = list.filter((p) => p.usable);
  const det = el("details", { class: "producers" }, el("summary", {}, "GenTL producers: " + (usable.length ? usable.length + " found" : "none found") +
    " (camera software for USB3 Vision, frame grabbers and maker-specific GigE)"),
    list.length ? el("table", { class: "tbl small" }, el("thead", {}, el("tr", {}, el("th", {}, "Maker"), el("th", {}, "File"), el("th", {}, "Found in"), el("th", {}, "Usable"))),
      el("tbody", {}, list.map((p) => el("tr", {}, el("td", {}, p.vendor || "-"), el("td", { class: "mono wrap-any", title: p.path }, p.file), el("td", {}, p.source),
        el("td", {}, p.usable ? "yes" : el("span", { class: "warn-text" }, (p.machine || "?") + " (needs 64-bit)"))))))
      : el("div", { class: "small muted" }, "Searched GENICAM_GENTL64_PATH and the install folders of Basler, Teledyne FLIR, Allied Vision, IDS, Balluff / Matrix Vision, Euresys, Hikrobot, Daheng, Cognex, Teledyne DALSA, The Imaging Source and Matrox. GigE Vision cameras do not need one (built-in driver)."));
  return det;
}

export function render(host) {
  if (!host) return;
  const tech = can("technician");
  const findBtn = button("Find cameras", (e, b) => find(b, host), { kind: "primary big", disabled: !tech, why: needRole("technician") });
  const tiles = el("div", { class: "add-tiles" },
    button("IP camera (RTSP / HTTP)", () => addIp(host), { disabled: !tech, why: needRole("technician") }),
    button("ONVIF camera", () => addOnvif(host), { disabled: !tech, why: needRole("technician") }),
    button("Cognex In-Sight", () => addInsight(host), { disabled: !tech, why: needRole("technician") }),
    button("GigE Vision by IP", () => addGige(host), { disabled: !tech, why: needRole("technician") }),
    button("Watch folder", () => addFolder(host), { disabled: !can("engineer"), why: needRole("engineer") }));
  const f = found;
  let results;
  if (!f) {
    results = el("div", { class: "find-hint" }, "Press ", el("strong", {}, "Find cameras"), " to look for every kind of camera at once: USB, GigE Vision (any maker, also on the wrong subnet), USB3 Vision, ONVIF IP cameras and the ones added by hand. It takes about 3 seconds and changes no camera setting; the cameras it sees are remembered in the camera list below.");
  } else {
    const s = f.summary || {};
    results = el("div", { class: "stack" },
      el("div", { class: "find-summary" }, el("strong", {}, (s.cameras || 0) + " camera(s)"), " found in " + ((f.took_ms || 0) / 1000).toFixed(1) + " s",
        s.ready ? "  -  " + s.ready + " ready" : "", s.attention ? "  -  " + s.attention + " need attention" : "", (f.late || []).length ? "  -  still looking: " + f.late.join(", ") : ""),
      driversLine(f),
      // lane CAMFIX: a look that failed (or missed a camera that is open and streaming) changed nothing; say so
      (f.looks || []).length ? el("div", { class: "banner warn find-looks", role: "status" }, f.looks.map((l) => el("div", {}, l.text))) : null,
      (f.cards || []).length ? el("div", { class: "find-grid" }, f.cards.map((c) => cardView(c, host)))
        : empty("No camera found.", "Check that the camera has power and its cable is plugged in. USB3 Vision cameras need the maker's driver; IP cameras on another network can be added by address."),
      producersView(f));
  }
  host.replaceChildren(card(cardHead("Add a camera", el("div", { class: "row gap-s wrap" }, findBtn)),
    el("div", { class: "stack" }, stepsBar(f ? 2 : 1),
      el("div", { class: "row gap-s wrap add-manual" }, el("span", { class: "small muted" }, "Or add by hand:"), tiles), results)));
}

export function addCameraCard(ctxFn, changed) {
  getCtx = ctxFn || getCtx;
  onChange = changed || onChange;
  const host = el("div", { class: "add-host" });
  render(host);
  if (can("technician")) void find(host.querySelector("button"), host, true);
  return host;
}
