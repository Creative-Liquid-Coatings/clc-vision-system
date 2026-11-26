// Health page (lane OPS): green / yellow / red, watchdog, cameras (lost / back, downtime), disk and picture retention,
// backups and restore, settings and the last errors. Technician and above; settings, clean-up and backups need an
// engineer (the server enforces every rule). Refreshes every 5 s.
import { el, api, fmtTime, toast } from "/static/js/common.js";
import { can, empty, errorBox, mount, card, cardHead, table, kv, act, button, confirmBox, dialog, fmtAge } from "/static/js/ui.js";

const root = document.getElementById("root");
const REFRESH_MS = 5000;
let timer = null;
let backupsCache = null;
let settingsCache = null;
let editing = false;

const WORD = { green: "GOOD", yellow: "CHECK", red: "ACT NOW" };
const SUB = { green: "Everything needed for production is working.", yellow: "Working, but something needs attention soon.",
  red: "Something stops or will stop production. Act now." };

function dur(s) {
  if (s === null || s === undefined) return "-";
  s = Math.round(s);
  if (s < 60) return s + " s";
  if (s < 3600) return Math.floor(s / 60) + " min " + (s % 60) + " s";
  if (s < 172800) return Math.floor(s / 3600) + " h " + Math.floor((s % 3600) / 60) + " min";
  return Math.floor(s / 86400) + " d " + Math.floor((s % 86400) / 3600) + " h";
}
const num = (v, d) => (v === null || v === undefined ? "-" : el("span", { class: "hl-num" }, typeof v === "number" ? v.toFixed(d || 0) : String(v)));
const gb = (v) => (v === null || v === undefined ? "-" : el("span", { class: "hl-num" }, (v >= 100 ? v.toFixed(0) : v.toFixed(1)) + " GB"));
const mb = (b) => (b === null || b === undefined ? "-" : el("span", { class: "hl-num" }, (b / 1e6).toFixed(1) + " MB"));
const stateChip = (s) => el("span", { class: "hl-state s-" + (s || "closed") }, String(s || "closed").toUpperCase());

function verdict(h) {
  const lv = h.level || "yellow";
  const box = el("div", { class: "hl-verdict lv-" + lv, id: "hl-verdict", role: "status" },
    el("div", { class: "muted small" }, "Station health"),
    el("div", { class: "hl-word", id: "hl-level", "data-level": lv }, WORD[lv] || lv.toUpperCase()),
    el("div", {}, SUB[lv] || ""),
    el("div", { class: "muted small" }, "Checked " + fmtTime(h.time)));
  const items = (h.problems || []).map((p) => el("li", { class: p.level },
    el("span", { class: "hl-dot", "aria-hidden": "true" }),
    el("div", {}, el("strong", {}, p.area + ": "), p.text, p.action ? el("span", { class: "hl-act" }, p.action) : null)));
  const list = items.length ? el("ul", { class: "hl-problems", id: "hl-problems" }, items)
    : el("div", { class: "empty" }, el("strong", {}, "No problems found."), el("div", { class: "small" }, "Watchdog, cameras, disk, backups and the error log were checked."));
  return el("div", { class: "hl-top" }, box, card("What needs attention", list));
}

function software(h) {
  const s = h.supervisor || {};
  const p = h.process || {};
  const sup = s.running ? el("span", {}, "running (pid " + s.pid + ")") : el("span", { class: "muted" }, s.text || "not running");
  const last = s.last_restart ? (s.last_restart.reason + ", " + fmtAge(s.last_restart.at)) : "none";
  return card("Station software", kv([
    ["Running for", dur(h.uptime_s)],
    ["Version", (h.version || "-") + (h.commit ? " (" + h.commit + ")" : "")],
    ["Watchdog", sup],
    ["Restarts by the watchdog", el("span", { id: "hl-restarts" }, num(s.restarts === undefined ? null : s.restarts))],
    ["Restarts asked by the station", num(s.requested_restarts === undefined ? null : s.requested_restarts)],
    ["Last restart", last],
    ["CPU (this program)", p.cpu_pct === null || p.cpu_pct === undefined ? "measuring..." : el("span", { class: "hl-num" }, p.cpu_pct.toFixed(1) + " %")],
    ["Memory", p.memory_mb ? el("span", { class: "hl-num" }, p.memory_mb.toFixed(0) + " MB") : "-"],
    ["Threads", num(p.threads)],
    ["Crash dumps", h.crash_dumps ? num(h.crash_dumps.dumps) : "-"],
  ]));
}

function plcConn(c) {
  if (c === null || c === undefined) return "-";
  if (typeof c !== "object") return String(c);
  return (c.state || "-") + (c.transport ? " (" + c.transport + ")" : "") + (c.last_packet_age_ms !== null && c.last_packet_age_ms !== undefined ? ", last packet " + Math.round(c.last_packet_age_ms) + " ms ago" : "");
}
function plcBeat(b) {
  if (b === null || b === undefined) return "-";
  if (typeof b !== "object") return String(b);
  const ok = b.plc_ok ? "PLC heartbeat OK" : "no PLC heartbeat";
  return ok + (b.plc_age_ms !== null && b.plc_age_ms !== undefined ? " (" + Math.round(b.plc_age_ms) + " ms)" : "") + (b.vision_age_ms !== null && b.vision_age_ms !== undefined ? "; vision " + Math.round(b.vision_age_ms) + " ms" : "");
}

function stationCard(h) {
  const st = h.station || {};
  const plc = h.plc || {};
  const reasons = (st.reasons || []).map((r) => el("li", {}, r.text + (r.action ? " - " + r.action : "")));
  return card("Station and PLC", kv([
    ["State", st.state || "-"],
    ["Mode", st.mode || "-"],
    ["PLC / IO connection", plcConn(plc.connection)],
    ["PLC heartbeat", plcBeat(plc.heartbeat)],
    ["PLC owner", plc.owner || (plc.connection && plc.connection.owner) || "-"],
  ]), reasons.length ? el("div", {}, el("div", { class: "muted small" }, "Why not ready:"), el("ul", { class: "small" }, reasons)) : null);
}

function cameras(h) {
  const rows = h.cameras || [];
  return card(cardHead("Cameras", el("a", { class: "btn sm", href: "/cameras" }, "Cameras page")), table([
    { label: "Role", render: (c) => el("strong", {}, c.role) },
    { label: "Camera", cls: "wrap", render: (c) => el("span", { title: c.serial }, c.name) },
    { label: "State", render: (c) => stateChip(c.state) },
    { label: "Frame rate", cls: "num", render: (c) => (c.fps ? c.fps.toFixed(1) + " fps" : "-") },
    { label: "Last frame", cls: "num", render: (c) => (c.last_frame_age_s === null || c.last_frame_age_s === undefined ? "-" : c.last_frame_age_s.toFixed(1) + " s ago") },
    { label: "Lost", cls: "num", render: (c) => String(c.losses || 0) + "x" },
    { label: "Downtime", cls: "num", render: (c) => (c.down_total_s ? dur(c.down_total_s) : "0 s") + (c.last_down_s ? " (last " + dur(c.last_down_s) + ")" : "") },
    { label: "Problem", cls: "wrap", render: (c) => (c.error ? el("span", {}, c.error, c.tries ? el("span", { class: "muted" }, " (try " + c.tries + ")") : null) : "-") },
  ], rows, { empty: empty("No camera is bound to this station.", "Bind one on the Cameras page.") }));
}

function diskCard(h) {
  const d = h.disk || {};
  const used = d.free_pct === null || d.free_pct === undefined ? 0 : Math.max(0, Math.min(100, 100 - d.free_pct));
  const pics = h.pictures || {};
  const r = h.retention || {};
  const s = r.settings || {};
  const last = r.last || {};
  const meter = el("div", { class: "hl-meter " + (d.level || ""), role: "img", "aria-label": "Disk used " + used.toFixed(0) + " %" }, el("span", { style: { width: used + "%" } }));
  const run = can("engineer") ? button("Clean up now", async (e, b) => {
    const out = await act(b, () => api("POST", "/api/ops/retention/run"), (x) => "Clean-up done: " + (x.removed_results || 0) + " results' pictures removed (" + (x.freed_mb || 0) + " MB)");
    if (out) load(true);
  }, { title: "Remove pictures older than the retention now (the result records stay)" }) : null;
  return card("Disk and pictures", el("div", { id: "hl-disk", "data-level": d.level || "" }, d.text || "-"), meter, kv([
    ["Free", gb(d.free_gb)],
    ["Pictures", pics.files === undefined ? "-" : el("span", { class: "hl-num" }, pics.files + " files, " + (pics.gb || 0).toFixed(2) + " GB")],
    ["Oldest picture day", pics.oldest || "-"],
    ["Keep OK / NG pictures", (s.keep_ok_days || "-") + " / " + (s.keep_ng_days || "-") + " days"],
    ["Picture folder limit", s.picture_cap_gb ? s.picture_cap_gb + " GB" : "none"],
    ["Last clean-up", last.ts ? fmtTime(last.ts) + ": " + (last.removed_results || 0) + " removed, " + (last.freed_mb || 0) + " MB" + (last.interrupted ? " (" + last.interrupted + ")" : "") : "not yet"],
    ["Next clean-up", r.running ? "running now" : (r.next_at ? fmtAge(r.next_at) : "when the station runs under the watchdog")],
  ]), el("div", { class: "muted small" }, "Challenge-part and pinned pictures are always kept; the result records always stay."), el("div", { class: "hl-actions" }, run));
}

function dataCard(h) {
  const db = h.database || {};
  const b = h.backup || {};
  const lb = b.last || {};
  return card("Database and backups", kv([
    ["Database", db.mb === undefined ? "-" : el("span", { class: "hl-num" }, db.mb.toFixed(1) + " MB")],
    ["Results", num(db.results)],
    ["Program revisions", num(db.program_revisions)],
    ["Audit entries", num(db.audit_entries)],
    ["Last backup", lb.at ? (lb.ok ? fmtTime(lb.at) + " (" + fmtAge(lb.at) + ")" : el("span", { class: "hl-refused" }, "FAILED " + fmtTime(lb.at) + ": " + lb.error)) : "none yet"],
    ["Daily backup", b.daily && b.daily.enabled ? "at " + b.daily.time + ", keep " + b.daily.keep + (b.daily.next ? ", next " + fmtTime(b.daily.next) : "") : "off"],
    ["Restore waiting", b.pending_restore ? b.pending_restore.backup + " (applies at the next start)" : "no"],
    ["Last restore", b.last_restore ? (b.last_restore.ok ? "OK " : "FAILED ") + (b.last_restore.backup || "") + " " + fmtTime(b.last_restore.applied_at) : "none"],
  ]));
}

function jobsCard(h) {
  return card("Background jobs", table([
    { label: "Job", render: (j) => j.name.replace(/^clcv-/, "") },
    { label: "Running", cls: "num", render: (j) => String(j.count) },
  ], h.jobs || [], { empty: empty("No background jobs.") }));
}

// Lane TIDYA (QA3-B, Health): a log line such as "camera lost {'serial': 'UVC-1', 'reason': 'unplugged'}" showed the raw
// Python dict: show its fields as words ("serial UVC-1, reason unplugged"). The log file itself is unchanged.
// (RegExp from strings: tests/test_web_static_js.py counts brackets and does not read regex literals)
const LOG_DICT = new RegExp("\\{((?:\\s*'[^']*'\\s*:\\s*(?:'[^']*'|[^,{}]*)\\s*,?)+)\\}", "g");
const LOG_PAIR = new RegExp("'([^']*)'\\s*:\\s*('([^']*)'|[^,{}]*)", "g");
export function plainLogMessage(msg) {
  return String(msg || "").replace(LOG_DICT, (m, body) => {
    const parts = [...body.matchAll(LOG_PAIR)].map((x) => x[1].replace(/_/g, " ") + " " + (x[3] !== undefined ? x[3] : x[2].trim()));
    return parts.length ? parts.join(", ") : m;
  });
}

function errorsCard(h) {
  return card("Last errors in the log", el("div", { class: "hl-err" }, table([
    { label: "Time", cls: "nowrap", render: (e) => fmtTime(e.time) },
    { label: "Level", render: (e) => e.level },
    { label: "Where", render: (e) => (e.logger || "").replace(/^clcvision\./, "") },
    { label: "Message", cls: "msg wrap", render: (e) => plainLogMessage(e.message) },
  ], h.errors_log || [], { empty: empty("No warnings or errors logged.", "The log files are in the data folder, logs\\clcvision.log.") })));
}

// ------------------------------------------------------------ backups
function partsPicker(parts, chosen, allowed) {
  const box = el("div", { class: "hl-parts" });
  for (const k of allowed) {
    const id = "part-" + k;
    box.appendChild(el("label", { class: "chk", for: id }, el("input", { type: "checkbox", id, value: k, checked: chosen.includes(k) }), " " + (parts[k] || k)));
  }
  return box;
}
const picked = (box) => [...box.querySelectorAll("input:checked")].map((i) => i.value);

async function previewAndRestore(b, name) {
  const info = backupsCache || {};
  const pv = await act(b, () => api("GET", "/api/ops/backups/" + encodeURIComponent(name) + "/preview"));
  if (!pv) return;
  if (!pv.ok) {
    dialog("This backup cannot be restored", el("div", { class: "hl-refused", id: "hl-refused" }, el("p", {}, "Refused:"), el("ul", {}, pv.problems.map((p) => el("li", {}, p)))), []);
    return;
  }
  const parts = info.parts || {};
  const picker = partsPicker(parts, pv.available, pv.available);
  const list = el("div", { class: "hl-changes" });
  const render = (p) => {
    list.replaceChildren(...Object.entries(p.changes || {}).map(([cat, ch]) => el("div", { class: "hl-cat" },
      el("strong", {}, parts[cat] || cat), " - ", ch.comes_back.length + " come back, " + ch.changes.length + " change, " + ch.goes.length + " go, " + ch.same + " unchanged",
      ch.comes_back.length || ch.changes.length || ch.goes.length ? el("ul", {},
        ch.comes_back.slice(0, 12).map((x) => el("li", {}, "comes back: " + x)),
        ch.changes.slice(0, 12).map((x) => el("li", {}, "changes: " + x)),
        ch.goes.slice(0, 12).map((x) => el("li", {}, "goes (kept in the safety backup): " + x))) : null)));
  };
  render(pv);
  picker.addEventListener("change", async () => {
    const p = await api("GET", "/api/ops/backups/" + encodeURIComponent(name) + "/preview?parts=" + picked(picker).join(","), undefined, { quiet: true }).catch(() => null);
    if (p) render(p);
  });
  const confirm = el("input", { type: "text", id: "hl-confirm", placeholder: "RESTORE", autocomplete: "off", spellcheck: "false" });
  const go = el("button", { class: "btn danger", type: "button", id: "hl-restore-go" }, "Restore");
  const body = el("div", { class: "stack" },
    el("p", {}, "Backup " + name + " from " + fmtTime(pv.created) + " (software " + pv.app_version + (pv.commit ? ", " + pv.commit : "") + ")."),
    el("p", { class: "small muted" }, "A safety backup of the station as it is now is made first. The station then restarts and restores while it starts. Station mode, counters and the audit trail are never restored."),
    el("div", {}, el("strong", {}, "Restore these parts:"), picker), list,
    el("label", { for: "hl-confirm" }, "Type RESTORE to confirm ", confirm));
  const dlg = dialog("Restore " + name, body, [go]);
  go.addEventListener("click", async () => {
    const out = await act(go, () => api("POST", "/api/ops/backups/" + encodeURIComponent(name) + "/restore", { parts: picked(picker), confirm: confirm.value.trim() }));
    if (out) { dlg.close(); toast(out.message, "ok"); setTimeout(() => load(true), out.restarting ? 6000 : 200); }
  });
}

function backupsCard(info) {
  if (!can("engineer")) return card("Backups", empty("Backups and restore need an engineer.", "Switch user (top right) to an engineer."));
  const parts = info.parts || {};
  const chooser = partsPicker(parts, info.default.concat([]), info.default.concat(info.optional));
  const now = button("Back up now", async (e, b) => {
    const out = await act(b, () => api("POST", "/api/ops/backups", { include: picked(chooser) }), (x) => "Backup saved: " + x.name + " (" + (x.bytes / 1e6).toFixed(1) + " MB, " + x.files + " files)");
    if (out) loadBackups();
  }, { kind: "primary", title: "Make a backup zip with a checksum of every file" });
  const file = el("input", { type: "file", accept: ".zip", id: "hl-upload", style: { display: "none" } });
  const up = el("label", { class: "btn", for: "hl-upload", title: "Add a backup zip from a USB stick or another station" }, "Add a backup file", file);
  file.addEventListener("change", async () => {
    if (!file.files.length) return;
    const fd = new FormData();
    fd.append("file", file.files[0]);
    const out = await act(null, () => api("POST", "/api/ops/backups/upload", fd), (x) => x.ok ? "Backup added: " + x.name : "Added, but it cannot be restored: " + x.problems[0]);
    file.value = "";
    if (out) loadBackups();
  });
  const pending = info.pending_restore ? el("div", { class: "banner warn" }, "Restore of " + info.pending_restore.backup + " is staged and applies at the next start. ",
    button("Cancel it", async (e, b) => { if (await act(b, () => api("POST", "/api/ops/restore/cancel"), "Staged restore cancelled")) loadBackups(); }, { kind: "sm" })) : null;
  return card(cardHead("Backups", now, up), pending,
    el("div", { class: "small muted" }, "Folder: " + info.folder),
    el("div", {}, el("strong", { class: "small" }, "Back up: "), chooser),
    table([
      { label: "Backup", cls: "wrap", render: (x) => el("span", { class: "hl-num" }, x.name) },
      { label: "Made", cls: "nowrap", render: (x) => (x.created ? fmtTime(x.created) : fmtTime(x.modified)) },
      { label: "Kind", render: (x) => x.reason || "-" },
      { label: "By", render: (x) => x.user || "-" },
      { label: "Size", cls: "num", render: (x) => mb(x.bytes) },
      { label: "Files", cls: "num", render: (x) => (x.problem ? el("span", { class: "hl-refused" }, x.problem) : String(x.files)) },
      { label: "", cls: "nowrap", render: (x) => el("span", { class: "row gap-s" },
        el("a", { class: "btn sm", href: "/api/ops/backups/" + encodeURIComponent(x.name) + "/download", download: x.name }, "Download"),
        button("Restore...", (e, b) => previewAndRestore(b, x.name), { kind: "sm" })) },
    ], (info.backups || []).slice(0, 30), { empty: empty("No backups yet.", "Press 'Back up now'. A daily backup runs at the set time.") }));
}

// ------------------------------------------------------------ settings
function settingsCard(info) {
  const s = info.settings || {};
  const labels = info.labels || {};
  const edit = info.can_edit;
  const inputs = {};
  const field = (k, type) => {
    let input;
    if (type === "bool") {
      input = el("input", { type: "checkbox", id: "set-" + k, checked: !!s[k], disabled: !edit });
      inputs[k] = () => input.checked;
      return el("label", { class: "chk", for: "set-" + k }, input, labels[k] || k);
    }
    input = el("input", { type: type, id: "set-" + k, value: s[k] === null || s[k] === undefined ? "" : String(s[k]), disabled: !edit, readonly: edit ? null : "", step: type === "number" ? "any" : null });
    input.addEventListener("focus", () => { editing = true; });
    inputs[k] = () => (type === "number" ? Number(input.value) : input.value);
    return el("label", { for: "set-" + k }, labels[k] || k, input);
  };
  // FIX2: for technicians the disabled inputs still looked editable: read-only values (no box), see health.css .hl-ro
  const form = el("div", { class: "hl-form" + (edit ? "" : " hl-ro"), id: "hl-settings", "aria-readonly": edit ? null : "true" },
    field("disk_warn_pct", "number"), field("disk_warn_gb", "number"), field("disk_crit_pct", "number"), field("disk_crit_gb", "number"),
    field("keep_ok_days", "number"), field("keep_ng_days", "number"), field("picture_cap_gb", "number"), field("protect_days", "number"),
    field("janitor_minutes", "number"), field("backup_daily", "bool"), field("backup_time", "time"), field("backup_keep", "number"),
    field("backup_extra_dir", "text"), field("backup_results", "bool"), field("backup_library", "bool"));
  const save = edit ? button("Save settings", async (e, b) => {
    const changes = {};
    for (const [k, get] of Object.entries(inputs)) changes[k] = get();
    const out = await act(b, () => api("POST", "/api/ops/settings", { changes }), "Settings saved");
    if (out) { editing = false; settingsCache = null; load(true); }
  }, { kind: "primary" }) : el("span", { class: "muted small hl-ro-note" }, "Read only: changing these needs an engineer (switch user, top right).");
  return card("Disk, retention and backup settings", form, el("div", { class: "hl-actions" }, save));
}

// ------------------------------------------------------------ loading
let last = null;
async function loadBackups() {
  if (!can("engineer")) { backupsCache = null; return; }
  try { backupsCache = await api("GET", "/api/ops/backups", undefined, { quiet: true }); } catch (e) { backupsCache = { error: e }; }
  render();
}

function render() {
  if (!last) return;
  const h = last;
  const nodes = [verdict(h), el("div", { class: "hl-grid" }, software(h), stationCard(h), dataCard(h)), cameras(h),
    el("div", { class: "hl-grid" }, diskCard(h), jobsCard(h), errorsCard(h))];
  if (backupsCache && !backupsCache.error) nodes.push(backupsCard(backupsCache));
  else if (backupsCache && backupsCache.error) nodes.push(card("Backups", errorBox(backupsCache.error, loadBackups)));
  else if (!can("engineer")) nodes.push(backupsCard({}));
  if (settingsCache) nodes.push(settingsCard(settingsCache));
  const keep = document.activeElement && root.contains(document.activeElement) && document.activeElement.closest("#hl-settings");
  if (keep || editing) {                 // never wipe what an engineer is typing: refresh only the facts above it
    [...root.children].slice(0, 3).forEach((n, i) => n.replaceWith(nodes[i]));
    return;
  }
  mount(root, ...nodes);
}

async function load(force) {
  if (!can("technician")) {
    mount(root, empty("The Health page is for technicians and above.", "Switch user (top right) to a technician or engineer."));
    return;
  }
  try {
    last = await api("GET", "/api/health?detail=1", undefined, { quiet: true });
    if (!settingsCache || force) settingsCache = await api("GET", "/api/ops/settings", undefined, { quiet: true });
    if (force || backupsCache === null) await loadBackups();
    render();
  } catch (err) {
    if (!last) mount(root, errorBox(err, () => load(true)));
  }
}

load(true);
timer = setInterval(() => { if (!document.hidden) load(false); }, REFRESH_MS);
window.addEventListener("beforeunload", () => clearInterval(timer));
