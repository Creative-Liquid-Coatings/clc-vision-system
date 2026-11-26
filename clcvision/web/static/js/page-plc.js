// PLC / IO: who the PLC master is, live assemblies (1 s), heartbeats, handshake logic-analyser trace, virtual PLC
// panel, fault codes, exports (incl. the Modbus register map).
// The panel is built once (inputs keep their values); only the live sections are redrawn on each poll.
import { el, api, svgEl, fmtNum, toast, progNo, progRev } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, cardHead, table, kv, lamp, button, act } from "/static/js/ui.js";

const root = document.getElementById("root");
const OPERATOR_OK = new Set(["ack", "fault_reset"]);
let snap = null;
let faults = [];
let pollTimer = null;
const MAP = "/api/plc/export/modbus_register_map";
const live = { master: el("div"), note: el("div", { class: "small muted" }), conn: el("div"), inBits: el("div"), inWords: el("div"), outBits: el("div"), outWords: el("div"), trace: el("div", { class: "timeline" }), faults: el("div") };

function bits(list) {
  if (!list.length) return empty("No bits reported.");
  return el("div", { class: "bits" }, list.map((b) => el("div", { class: "bit" }, lamp(!!b.value), el("span", {}, b.name),
    b.dint !== undefined ? el("span", { class: "addr" }, "D" + b.dint + "." + b.bit) : null)));
}

function words(list) {
  return table([
    { label: "DINT", cls: "num", render: (w) => w.dint ?? "" }, { label: "Name", render: (w) => el("strong", {}, w.name) },
    { label: "Value", cls: "num", render: (w) => el("span", { class: "mono" }, String(w.value)) },
    { label: "Decoded", cls: "wrap", render: (w) => Array.isArray(w.decoded) ? (w.decoded.length ? w.decoded.join("; ") : "none") : (w.decoded ?? "") },
  ], list, { empty: empty("No words reported.") });
}

// Logic-analyser view: one row per signal, step trace over the window that holds the latest transitions.
function trace(events, nowMs) {
  if (!events.length) return empty("No handshake activity yet.", "Trigger a part with the PLC test panel below to see Trigger, TriggerAck, Busy, ResultValid and ResultAck.");
  const recent = events.slice(-48);
  const t0 = recent[0].t_ms - 20, t1 = Math.max(recent[recent.length - 1].t_ms + 40, t0 + 100);
  const names = [];
  for (const e of recent) if (!names.includes(e.signal)) names.push(e.signal);
  const W = 960, L = 150, R = 12, rowH = 26, top = 18, H = top + names.length * rowH + 8;
  const x = (t) => L + ((t - t0) / (t1 - t0)) * (W - L - R);
  const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Handshake trace of the last " + recent.length + " transitions" });
  const step = Math.pow(10, Math.floor(Math.log10((t1 - t0) / 4)));
  const tick = [1, 2, 5, 10].map((m) => m * step).find((s) => (t1 - t0) / s <= 8) || step * 10;
  for (let t = Math.ceil(t0 / tick) * tick; t <= t1; t += tick) {
    svg.appendChild(svgEl("line", { class: "grid", x1: x(t), x2: x(t), y1: top - 4, y2: H - 4 }));
    svg.appendChild(svgEl("text", { class: "tick", x: x(t) + 2, y: 12 }, fmtNum(t - t0, 0) + " ms"));
  }
  names.forEach((name, i) => {
    const y0 = top + i * rowH, hi = y0 + 5, lo = y0 + rowH - 6;
    const evs = recent.filter((e) => e.signal === name);
    let level = evs.length ? 1 - evs[0].value : 0;
    let d = "M" + L + " " + (level ? hi : lo);
    for (const e of evs) { d += " H" + x(e.t_ms).toFixed(1) + " V" + (e.value ? hi : lo); level = e.value; }
    d += " H" + (W - R);
    svg.appendChild(svgEl("text", { class: "sig-name", x: 6, y: y0 + rowH / 2 + 4 }, name + (evs[0] && evs[0].dir === "out" ? "  (PLC)" : "")));
    svg.appendChild(svgEl("path", { class: "trace" + (evs[0] && evs[0].dir === "in" ? " in" : ""), d }));
  });
  return el("div", {}, svg, el("div", { class: "small muted", style: { marginTop: "4px" } },
    "Blue = PLC outputs, green = vision inputs. Strict lock-step: TriggerReady stays off until ResultAck."));
}

function ago(ms) {
  if (ms === null || ms === undefined) return "-";
  return ms < 10000 ? fmtNum(ms, 0) + " ms ago" : fmtNum(ms / 1000, 1) + " s ago";
}

// The PLC master: who owns the output assembly, from where, and whether it is alive.
function renderMaster() {
  const m = snap.master || {}, owner = m.owner, ok = !!m.heartbeat_ok;
  const peers = Array.isArray(m.peers) ? (m.peers.length ? m.peers.join(", ") : "no Modbus client connected") : "-";
  const head = owner
    ? el("div", {}, lamp(ok, !ok), " ", el("strong", {}, m.kind), " owns the output assembly",
      ok ? "" : el("strong", { class: "ng-text" }, " - heartbeat lost"))
    : el("div", {}, lamp(false, false), " ", el("strong", {}, "No PLC master"), " - outputs read as 0. Start the PLC test panel below (Test mode) or connect the line PLC over Modbus TCP.");
  mount(live.master, el("div", {}, head, el("div", { class: "grid-2 collapse-md", style: { marginTop: "8px" } },
    kv([["Owner", owner || "none"],
      ["Client address", owner === "virtual" ? "inside the app" : peers],
      ["Modbus server", m.endpoint ? "Modbus TCP " + m.endpoint : "not running"]]),
    kv([["Heartbeat counter", m.heartbeat_counter ?? "-"], ["Heartbeat changed", ago(m.heartbeat_age_ms)],
      ["Last write", ago(m.last_write_age_ms) + (m.writes !== null && m.writes !== undefined ? " (" + m.writes + " writes)" : "")]]))));
  mount(live.note, owner === "modbus" ? "An external Modbus master owns the outputs: these buttons are refused while it holds them." : "");
}

function renderLive() {
  if (!snap) return;
  renderMaster();
  panelState();
  const c = snap.connection || {}, hb = snap.heartbeat || {};
  mount(live.conn, kv([
    ["Connection", el("span", {}, lamp(c.state === "connected", c.state !== "connected"), " ", c.state || "-", c.transport ? " - " + c.transport : "")],
    ["Owner", snap.owner || c.owner || "-"], ["RPI", c.rpi_ms ? c.rpi_ms + " ms" : "-"],
    ["Last packet", c.last_packet_age_ms !== null && c.last_packet_age_ms !== undefined ? c.last_packet_age_ms + " ms ago" : "-"],
    ["PLC heartbeat", el("span", {}, lamp(hb.plc_ok, !hb.plc_ok), " ", hb.plc_ok ? "alive" : "LOST", hb.plc_age_ms !== undefined ? " - " + fmtNum(hb.plc_age_ms, 0) + " ms" : "", hb.plc_counter !== undefined ? " - count " + hb.plc_counter : "")],
    ["Vision heartbeat", hb.vision_age_ms !== undefined ? fmtNum(hb.vision_age_ms, 0) + " ms" : "-"],
    ["Stale after", hb.stale_after_ms ? hb.stale_after_ms + " ms" : "-"],
    ["Active fault", snap.fault ? el("span", { class: "ng-text" }, snap.fault.code + " " + snap.fault.text) : "none"]]));
  mount(live.inBits, bits(snap.inputs.bits)); mount(live.inWords, words(snap.inputs.words));
  mount(live.outBits, bits(snap.outputs.bits)); mount(live.outWords, words(snap.outputs.words));
  mount(live.trace, trace(snap.timeline || [], snap.now_ms));
  const active = snap.fault ? snap.fault.code : null;
  mount(live.faults, table([
    { label: "Code", cls: "num", render: (f) => el("strong", { class: f.code === active ? "ng-text" : "" }, f.code) },
    { label: "Severity", render: (f) => el("span", { class: "badge " + (f.severity === "Fault" ? "s-fault" : f.severity === "Warn" ? "s-warn" : "s-info") }, f.severity) },
    { label: "Text", cls: "wrap", render: (f) => f.code === active ? el("strong", {}, f.text + " (ACTIVE)") : f.text },
    { label: "Likely cause", cls: "wrap", render: (f) => f.cause }, { label: "Corrective action", cls: "wrap", render: (f) => f.action },
    { label: "PLC action", cls: "wrap", render: (f) => f.plc_action },
  ], faults, { empty: empty("No fault table loaded.") }));
}

// OPSFIX (QA4-B m7): the answer of the last panel action stays on the panel (a refused trigger was a green toast
// that vanished); a refusal is a warning.
async function send(action, params, btn) {
  const r = await act(btn, () => api("POST", "/api/plc/virtual", { action, params: params || {} }));
  if (!r) return;
  if (r.message) {
    toast(r.message, r.ok === false ? "warn" : "ok");
    if (live.lastAction) mount(live.lastAction, el("div", { class: "small " + (r.ok === false ? "ng-text" : "muted"), id: "plc-last-action", role: "status" }, el("strong", {}, "Last action: "), r.message));
  }
  if (r.snapshot) { snap = r.snapshot; renderLive(); } else poll();
}

// Buttons of the PLC test panel that follow its state (stopped: only Start; Production: only Stop).
const vbtns = [];
function panelState() {
  if (!snap) return;
  const prod = String((window.clcvStatus && window.clcvStatus.mode) || "") === "production";
  const v = snap.virtual_plc || {};
  const running = v.running !== undefined ? !!v.running : !!(snap.master && snap.master.owner === "virtual");
  const modbus = !!(snap.master && snap.master.owner === "modbus");
  for (const [action, x] of vbtns) {
    const off = modbus || (prod ? action !== "stop" : action === "start" ? running : action === "stop" ? !running : !running);
    x.disabled = off;
    x.title = off ? (modbus ? "A Modbus master (the line PLC) owns the outputs: the test panel waits until it lets go." : prod ? "Test mode only: the line PLC drives the station in Production." : action === "start" ? "Already running." : "Press Start first.") : "";
  }
  if (live.vstate) mount(live.vstate, prod ? el("div", { class: "banner info" }, "Production mode: the PLC test panel is off. The line PLC drives the station.")
    : running ? el("div", {}, lamp(true, false), " Running: it owns the PLC outputs and sends the PLC heartbeat.")
    : el("div", {}, lamp(false, false), " Stopped. Press Start to drive the station the way the line PLC would (results are TEST)."));
}

function panel() {
  const tech = can("technician");
  live.vstate = live.vstate || el("div", { class: "vstate", style: { marginBottom: "8px" } });
  live.lastAction = live.lastAction || el("div", { class: "plc-last-action", style: { marginTop: "8px" } });
  const b = (label, action, params, kind) => {
    const x = button(label, (e, btn) => send(action, typeof params === "function" ? params() : params, btn),
      { kind, disabled: !(tech || OPERATOR_OK.has(action)), why: needRole("technician") });
    if (!x.classList.contains("locked") && !x.disabled) vbtns.push([action, x]);
    return x;
  };
  const prog = el("input", { type: "number", min: "1", max: "999", value: String((window.clcvStatus && window.clcvStatus.active_program && window.clcvStatus.active_program.number) || 1), style: { width: "80px" }, "aria-label": "Program number" });
  const part = el("input", { type: "number", min: "0", placeholder: "next", style: { width: "100px" }, "aria-label": "Part sequence number" });
  // QA3: "Request challenge" sent no part and always answered "Challenge part None has no number."
  const chal = el("input", { type: "text", placeholder: "CH-101", value: "CH-101", style: { width: "90px" }, "aria-label": "Challenge part" });
  return card(cardHead("PLC test panel", el("span", { class: "small muted" }, "Test mode only: a stand-in for the line PLC for commissioning; every action is audited")),
    live.vstate, live.note, el("div", { class: "vpanel" },
      el("fieldset", {}, el("legend", {}, "PLC"), b("Start", "start"), b("Stop", "stop", null, "danger"), b("Power-up reset", "reset")),
      el("fieldset", {}, el("legend", {}, "Heartbeat"), b("On", "heartbeat_on"), b("Off", "heartbeat_off", null, "danger")),
      el("fieldset", {}, el("legend", {}, "Program"), prog, b("Load", "load_program", () => ({ number: Number(prog.value) }))),
      el("fieldset", {}, el("legend", {}, "Part"), el("label", { class: "f" }, "Part seq.", part),
        b("Trigger", "trigger", () => (part.value ? { part_seq: Number(part.value) } : {}), "primary"), b("Ack result", "ack")),
      el("fieldset", {}, el("legend", {}, "Line"), b("Inhibit", "inhibit", { on: true }), b("Enable", "inhibit", { on: false }),
        b("Test mode on", "test_mode", { on: true }), b("Test mode off", "test_mode", { on: false })),
      el("fieldset", {}, el("legend", {}, "Faults"), b("Fault reset", "fault_reset"),
        el("label", { class: "f" }, "Challenge part", chal), b("Request challenge", "request_challenge", () => ({ part: chal.value.trim() })))), live.lastAction);
}

async function exportsCard() {
  try {
    const r = await api("GET", "/api/plc/export", undefined, { quiet: true });
    return card(cardHead("Downloads", el("span", { class: "small muted" }, "Generated from the interface map: Studio 5000 UDTs, tag list, Modbus map")),
      table([{ label: "File", render: (f) => el("a", { href: "/api/plc/export/" + encodeURIComponent(f.filename), download: f.filename }, f.filename) },
        { label: "Size", cls: "num", render: (f) => fmtNum(f.bytes / 1024, 1) + " KB" }], r.files, { empty: empty("No export files are generated.") }));
  } catch (err) { return card("Downloads", errorBox(err)); }
}

// Tag names of the PLC project and the per-program check map (which bit is which check).
const TAGS_KEY = "clcv_plc_tags";
async function tagsCard() {
  const saved = (() => { try { return JSON.parse(localStorage.getItem(TAGS_KEY) || "{}"); } catch { return {}; } })();
  const inp = (key, def, label) => el("label", { class: "f" }, label, el("input", { type: "text", value: saved[key] || def, maxlength: "40", "data-k": key, style: { width: "11em" } }));
  const module = inp("module", "Vision", "I/O module name"), inTag = inp("in_tag", "VIS1_In", "Input tag (vision > PLC)"), outTag = inp("out_tag", "VIS1_Out", "Output tag (PLC > vision)");
  const vals = () => Object.fromEntries([module, inTag, outTag].map((l) => { const i = l.querySelector("input"); return [i.dataset.k, i.value.trim()]; }));
  const qs = () => new URLSearchParams(vals()).toString();
  const tagsLink = el("a", { class: "btn", download: "tags.csv" }, "Download tag list (tags.csv)");
  const sel = el("select", { "aria-label": "Program" });
  const table1 = el("div");
  const csvLink = el("a", { class: "btn", download: "" }, "Download check map (CSV)");
  async function loadMap() {
    if (!sel.value) { table1.replaceChildren(empty("No programs yet.", "Set up a part first; its checks appear here.")); return; }
    try {
      const r = await api("GET", "/api/plc/checks/" + sel.value + "?" + qs(), undefined, { quiet: true });
      csvLink.href = "/api/plc/checks/" + sel.value + ".csv?revision=" + r.revision + "&" + qs();
      table1.replaceChildren(el("div", { class: "small muted", style: { margin: "4px 0 8px" } }, "Program " + progRev(r.number, r.revision) + " (" + r.state + "), signature " + r.signature_hex + ". Check n is Res.CheckStatus[n-1] and FailMask bit n-1; Res.FirstFailCheck = n."),
        table([{ label: "Check", cls: "num", render: (x) => x.check }, { label: "Name", render: (x) => x.name }, { label: "Tool id", render: (x) => el("span", { class: "mono small" }, x.tool_id) },
          { label: "Gating", render: (x) => (x.gating ? "yes" : "report only") }, { label: "FailMask bit", cls: "num", render: (x) => (x.fail_mask_bit ?? "-") },
          { label: "Status tag", render: (x) => el("span", { class: "mono small" }, x.check_status_tag || x.note) }, { label: "Value tag", render: (x) => el("span", { class: "mono small" }, x.check_value_tag || "-") }], r.items));
    } catch (err) { table1.replaceChildren(errorBox(err)); }
  }
  const refresh = () => {
    const v = vals();
    localStorage.setItem(TAGS_KEY, JSON.stringify(v));
    tagsLink.href = "/api/plc/export/tags.csv?" + qs();
    loadMap();
  };
  for (const l of [module, inTag, outTag]) l.querySelector("input").addEventListener("change", refresh);
  sel.addEventListener("change", loadMap);
  try {
    const progs = (await api("GET", "/api/programs", undefined, { quiet: true })).items || [];
    const cur = snap && snap.active_program ? snap.active_program.number : null;
    sel.replaceChildren(...progs.map((p) => { const o = el("option", { value: String(p.number) }, progNo(p.number) + "  " + p.name); if (p.number === cur) o.selected = true; return o; }));
  } catch (err) { /* the table shows the error */ }
  refresh();
  return card(cardHead("Tags for your PLC project", el("span", { class: "small muted" }, "name the tags like your PLC program; the check map says which bit is which check")),
    el("div", { class: "row gap-s wrap" }, module, inTag, outTag, tagsLink),
    el("div", { class: "small muted", style: { margin: "6px 0 12px" } }, "Import the two UDT files below into Studio 5000, create the input and output tags with these names, then import tags.csv for the descriptions. Renaming a check in Program Studio changes only its text; moving a check changes its bit, so download the check map again after editing a program."),
    el("div", { class: "row gap-s wrap" }, el("label", { class: "f" }, "Program", sel), csvLink), table1);
}

async function poll() {
  try {
    snap = await api("GET", "/api/plc", undefined, { quiet: true });
    renderLive();
  } catch (err) { mount(live.conn, errorBox(err)); }
}

async function start() {
  try {
    [snap, faults] = await Promise.all([api("GET", "/api/plc", undefined, { quiet: true }), api("GET", "/api/plc/faults", undefined, { quiet: true }).then((r) => r.items)]);
  } catch (err) { mount(root, errorBox(err, start)); return; }
  const mapLinks = el("span", { class: "small" }, "Modbus register map: ",
    el("a", { href: MAP + ".csv", download: "modbus_register_map.csv" }, "CSV"), " / ",
    el("a", { href: MAP + ".md", download: "modbus_register_map.md" }, "Markdown"));
  mount(root, el("div", { class: "stack" },
    card(cardHead("PLC master", mapLinks), live.master),
    el("div", { class: "grid-2 collapse-md" }, card("Connection and heartbeats", live.conn), panel()),
    card(cardHead("Handshake trace", el("span", { class: "small muted" }, "last transitions, live")), live.trace),
    el("div", { class: "grid-2 collapse-md" },
      card("Inputs: vision > PLC (assembly 100)", live.inBits, el("div", { style: { marginTop: "10px" } }, live.inWords)),
      card("Outputs: PLC > vision (assembly 150)", live.outBits, el("div", { style: { marginTop: "10px" } }, live.outWords))),
    card("Fault and warning codes", live.faults), await tagsCard(), await exportsCard()));
  renderLive();
  pollTimer = setInterval(() => { if (document.visibilityState === "visible") poll(); }, 1000);
}
window.addEventListener("pagehide", () => clearInterval(pollTimer));
start();
