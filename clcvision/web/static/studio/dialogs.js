// Modal dialogs: generic open / confirm, program settings, teach (pick OK / NG images -> engine report -> apply),
// revision diff and service reports. One <dialog id="st-dialog"> is reused; opening a dialog closes the previous.
import { api, el, fmtNum, statusClass, toast, TOOL_STATUS } from "/static/js/common.js";
import { S, emit, commit, toolById, regression, sampleId, canEdit } from "./store.js";
import { thumbUrl } from "./library.js";

const ROLE_RE = /^[A-Za-z][A-Za-z0-9_-]{0,31}$/;
const STATUS_CODES = { NOT_EXECUTED: 0, OK: 1, NG: 2, ERROR: 3, REPORT_ONLY: 4, DISABLED: 5 };
const STATUS_WORDS = /^(OK|NG|PASS|FAIL|ERROR|NOT_EVALUATED|NOT_EXECUTED|REPORT_ONLY|DISABLED|TIMEOUT|VERIFIED|APPROVED|ACTIVE|DRAFT)$/i;
let closeCurrent = null;

// buttons: [{label, value, primary, danger, disabled, title, id, onclick}]; onclick returning false keeps it open.
export function openDialog(title, body, buttons = [{ label: "Close", value: null }]) {
  if (closeCurrent) closeCurrent(null);
  const d = document.getElementById("st-dialog");
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => {
      if (done) return;
      done = true;
      closeCurrent = null;
      if (d.open) d.close();
      resolve(v);
    };
    closeCurrent = finish;
    const foot = el("div", { class: "dlg-foot" }, buttons.map((b) => el("button", {
      class: "btn" + (b.primary ? " primary" : "") + (b.danger ? " danger" : ""), type: "button", id: b.id || null,
      disabled: !!b.disabled, title: b.title || null,
      onclick: async () => { if (b.onclick && (await b.onclick()) === false) return; finish(b.value); },
    }, b.label)));
    d.replaceChildren(el("div", { class: "dlg-wrap" },
      el("div", { class: "dlg-head" }, el("h2", {}, title), el("button", { class: "btn sm", type: "button", title: "Close (Esc)", onclick: () => finish(null) }, "Close")),
      el("div", { class: "dlg-body" }, body), foot));
    d.oncancel = (e) => { e.preventDefault(); finish(null); };
    d.showModal();
  });
}

export async function confirmDialog(title, message, okLabel = "OK", danger = true) {
  const v = await openDialog(title, el("p", {}, message), [{ label: "Cancel", value: false }, { label: okLabel, value: true, primary: !danger, danger }]);
  return v === true;
}

function scalar(v) {
  // QA2: counts and picture numbers read "4", not "4.000" (teach report, verify, diff)
  if (typeof v === "number") return el("span", { class: "mono" }, Number.isInteger(v) ? String(v) : fmtNum(v, 3));
  if (typeof v === "boolean") return el("span", { class: "badge " + (v ? "s-ok" : "s-ng") }, v ? "yes" : "no");
  if (typeof v === "string" && STATUS_WORDS.test(v)) return el("span", { class: "badge " + statusClass(v.toUpperCase()) }, v);
  return el("span", {}, String(v));
}

// Generic, depth-limited view of a service report (verify, diff) whose exact shape belongs to another lane.
export function renderAny(v, depth = 0) {
  if (v === null || v === undefined) return el("span", { class: "faint" }, "-");
  if (typeof v !== "object") return scalar(v);
  if (depth > 3) return el("code", {}, JSON.stringify(v).slice(0, 200));
  if (Array.isArray(v)) {
    if (!v.length) return el("span", { class: "faint" }, "(none)");
    if (v.every((x) => x && typeof x === "object" && !Array.isArray(x))) {
      const cols = [...new Set(v.flatMap((x) => Object.keys(x)))].slice(0, 12);
      return el("table", { class: "t compact" }, el("thead", {}, el("tr", {}, cols.map((c) => el("th", {}, c)))),
        el("tbody", {}, v.slice(0, 500).map((row) => el("tr", {}, cols.map((c) => el("td", {}, renderAny(row[c], depth + 1)))))));
    }
    return el("span", { class: "mono-cell" }, v.slice(0, 50).map((x) => (typeof x === "object" ? JSON.stringify(x) : String(x))).join(", "));
  }
  return el("div", { class: "kv" }, Object.entries(v).flatMap(([k, x]) => [el("span", { class: "k" }, k), el("div", {}, renderAny(x, depth + 1))]));
}

export function reportDialog(title, report) { return openDialog(title, renderAny(report)); }

function field(label, input, hint, full) {
  return el("label", { class: "f" + (full ? " full" : "") }, label, input, hint ? el("span", { class: "hint" }, hint) : null);
}

// ------------------------------------------------------------------------------------------ program settings
export async function settingsDialog() {
  const p = S.program;
  const dis = !canEdit();
  const f = {
    number: el("input", { type: "number", min: 1, step: 1, value: String(p.number), disabled: dis || !S.isNew }),
    name: el("input", { type: "text", value: p.name, maxlength: 80, disabled: dis }),
    parts: el("input", { type: "text", value: (p.part_numbers || []).join(", "), placeholder: "e.g. 52119-0E120, 52119-0E130", disabled: dis }),
    cycle: el("input", { type: "number", min: 1, step: 1, value: String(p.max_cycle_ms), disabled: dis }),
    revnote: el("input", { type: "text", value: p.revision_note || "", placeholder: "What changed in this revision and why", disabled: dis }),
    notes: el("textarea", { rows: 2, disabled: dis }, p.notes || ""),
    fast: el("input", { type: "checkbox", checked: !!(p.resources && p.resources.options && p.resources.options.fast_locator === true), disabled: dis }),
  };
  const errBox = el("div", { class: "banner ng", hidden: true });

  const camRows = [];
  const camBody = el("tbody");
  const addCam = (c, orig) => {
    const row = { orig, base: c,
      role: el("input", { type: "text", value: c.role, disabled: dis }),
      cls: el("input", { type: "text", value: c.imaging_class || "", placeholder: "e.g. IC-BEZEL-25MM", disabled: dis }),
      mm: el("input", { type: "number", step: "any", min: 0, value: c.nominal_mm_per_px === null || c.nominal_mm_per_px === undefined ? "" : String(c.nominal_mm_per_px), placeholder: "empty = pixels", disabled: dis }) };
    row.tr = el("tr", {}, el("td", {}, row.role), el("td", {}, row.cls), el("td", {}, row.mm),
      el("td", {}, el("button", { class: "btn sm", type: "button", disabled: dis, onclick: () => { camRows.splice(camRows.indexOf(row), 1); row.tr.remove(); } }, "Remove")));
    camRows.push(row);
    camBody.append(row.tr);
  };
  p.cameras.forEach((c) => addCam(c, c.role));

  const chRows = [];
  const chBody = el("tbody");
  const addCh = (c) => {
    const row = { base: c,
      id: el("input", { type: "text", value: c.id, placeholder: "CH-101", disabled: dis }),
      desc: el("input", { type: "text", value: c.description || "", placeholder: "e.g. bezel with 2 mm scratch", disabled: dis }),
      total: el("select", { disabled: dis }, el("option", { value: "2" }, "NG (red rabbit)"), el("option", { value: "1" }, "OK (golden master)")),
      checks: el("input", { type: "text", placeholder: "paint=NG, locator=OK", disabled: dis,
        value: Object.entries(c.expected_checks || {}).map(([k, v]) => k + "=" + (TOOL_STATUS[v] || v)).join(", ") }),
      storage: el("input", { type: "text", value: c.storage || "", placeholder: "where it is kept", disabled: dis }) };
    row.total.value = String(c.expected_total === 1 ? 1 : 2);
    row.tr = el("tr", {}, el("td", {}, row.id), el("td", {}, row.desc), el("td", {}, row.total), el("td", {}, row.checks), el("td", {}, row.storage),
      el("td", {}, el("button", { class: "btn sm", type: "button", disabled: dis, onclick: () => { chRows.splice(chRows.indexOf(row), 1); row.tr.remove(); } }, "Remove")));
    chRows.push(row);
    chBody.append(row.tr);
  };
  (p.challenge_parts || []).forEach(addCh);

  let result = null;
  const apply = () => {
    const errs = [];
    const number = Number(f.number.value);
    if (!Number.isInteger(number) || number < 1) errs.push("Program number must be a whole number of 1 or more.");
    const name = f.name.value.trim();
    if (!name) errs.push("Name is required.");
    const cycle = Number(f.cycle.value);
    if (!Number.isInteger(cycle) || cycle <= 0) errs.push("Max cycle time must be a positive whole number of milliseconds.");
    const cameras = [], seen = new Set(), renames = {};
    for (const r of camRows) {
      const role = r.role.value.trim();
      if (!ROLE_RE.test(role)) errs.push("Camera role '" + role + "': start with a letter; letters, digits, _ and - only.");
      if (seen.has(role)) errs.push("Camera role '" + role + "' is listed twice.");
      seen.add(role);
      const mmText = r.mm.value.trim();
      const mm = mmText === "" ? null : Number(mmText);
      if (mm !== null && !(mm > 0)) errs.push("Camera role '" + role + "': nominal mm/px must be positive or empty.");
      cameras.push({ ...r.base, role, imaging_class: r.cls.value.trim(), nominal_mm_per_px: mm });
      if (r.orig && r.orig !== role) renames[r.orig] = role;
    }
    if (!cameras.length) errs.push("At least one camera role is required.");
    const parts = [], ids = new Set();
    for (const r of chRows) {
      const id = r.id.value.trim();
      if (!id) { errs.push("Every challenge part needs an id."); continue; }
      if (ids.has(id)) errs.push("Challenge part '" + id + "' is listed twice.");
      ids.add(id);
      const checks = {};
      for (const tok of r.checks.value.split(",").map((s) => s.trim()).filter(Boolean)) {
        const m = tok.match(/^([^=\s]+)\s*=\s*([A-Za-z_]+|[0-5])$/);
        const code = m ? (/^[0-5]$/.test(m[2]) ? Number(m[2]) : STATUS_CODES[m[2].toUpperCase()]) : undefined;
        if (code === undefined) { errs.push("Challenge part '" + id + "': cannot read '" + tok + "' (use tool=OK or tool=NG)."); continue; }
        checks[m[1]] = code;
      }
      parts.push({ ...r.base, id, description: r.desc.value.trim(), expected_total: Number(r.total.value), expected_checks: checks, storage: r.storage.value.trim() });
    }
    if (errs.length) {
      errBox.replaceChildren(el("div", {}, errs.map((m) => el("div", {}, m))));
      errBox.hidden = false;
      return false;
    }
    result = { number, name, cycle, cameras, parts, renames,
      part_numbers: f.parts.value.split(",").map((s) => s.trim()).filter(Boolean),
      revision_note: f.revnote.value.trim(), notes: f.notes.value, fast: f.fast.checked };
    return true;
  };

  const body = el("div", { class: "col" },
    S.isNew ? el("div", { class: "banner info" }, "New program: choose a free program number (the PLC selects programs by this number) and a name, then add a locator and the checks.") : null,
    errBox,
    el("div", { class: "pf-grid" },
      field("Program number", f.number, S.isNew ? "PLC program number" : "fixed after the first save"),
      field("Name", f.name),
      field("Part numbers", f.parts, "comma separated", true),
      field("Max cycle time (ms)", f.cycle, "results slower than this are flagged"),
      // QA3: the checkbox sat alone in the middle of the column; it now reads as a switch with its words beside it
      field("Fast locator", el("span", { style: { display: "flex", gap: "8px", alignItems: "center", minHeight: "36px" } }, f.fast,
        el("span", {}, "Find big position patterns faster")),
        "A smaller copy of the picture is searched first, then the pattern is placed exactly on the full picture. Same result, several times faster on 4K cameras."),
      field("Revision note", f.revnote, null, true),
      field("Notes", f.notes, null, true)),
    el("h3", {}, "Camera roles"),
    el("p", { class: "pf-small" }, "Tools bind to roles, never to camera serials. Nominal mm/px sets the ROI unit (empty = pixels); camera features are managed on the Cameras page."),
    el("table", { class: "t compact" }, el("thead", {}, el("tr", {}, el("th", {}, "Role"), el("th", {}, "Imaging class"), el("th", {}, "Nominal mm/px"), el("th", {}, ""))), camBody),
    el("div", {}, el("button", { class: "btn sm", type: "button", disabled: dis,
      onclick: () => addCam({ role: "cam" + (camRows.length + 1), imaging_class: "", features: {}, strobe: {}, nominal_mm_per_px: null }, null) }, "+ Camera role")),
    el("h3", {}, "Challenge parts"),
    el("p", { class: "pf-small" }, "Red rabbits (expected NG) and golden masters (expected OK) prove the station at shift start. Expected checks are optional: tool=OK, tool=NG."),
    el("table", { class: "t compact" }, el("thead", {}, el("tr", {}, el("th", {}, "Id"), el("th", {}, "Description"), el("th", {}, "Expected"), el("th", {}, "Expected checks"), el("th", {}, "Storage"), el("th", {}, ""))), chBody),
    el("div", {}, el("button", { class: "btn sm", type: "button", disabled: dis,
      onclick: () => addCh({ id: "CH-" + (101 + chRows.length), description: "", storage: "", expected_total: 2, expected_checks: {}, variant: 0 }) }, "+ Challenge part")));

  const v = await openDialog("Program settings", body, [{ label: "Cancel", value: false },
    { label: "Apply", value: true, primary: true, disabled: dis, title: dis ? "Read-only for your role" : null, onclick: apply }]);
  if (v !== true || !result) return;
  const res = result;
  commit("program settings", (prog) => {
    if (S.isNew) prog.number = res.number;
    prog.name = res.name;
    prog.part_numbers = res.part_numbers;
    prog.max_cycle_ms = res.cycle;
    prog.revision_note = res.revision_note;
    prog.notes = res.notes;
    prog.cameras = res.cameras;
    prog.challenge_parts = res.parts;
    const opts = { ...((prog.resources && prog.resources.options) || {}) };
    if (res.fast) opts.fast_locator = true; else delete opts.fast_locator;
    prog.resources = { ...(prog.resources || {}) };
    if (Object.keys(opts).length) prog.resources.options = opts; else delete prog.resources.options;
    for (const t of prog.tools) if (res.renames[t.camera_role]) t.camera_role = res.renames[t.camera_role];
  });
  for (const [a, b] of Object.entries(res.renames)) if (S.images[a]) { S.images[b] = S.images[a]; delete S.images[a]; }
  const roles = S.program.cameras.map((c) => c.role);
  if (!roles.includes(S.role)) { S.role = res.renames[S.role] || roles[0]; emit("role", S.role); }
}

// ------------------------------------------------------------------------------------------ teach
function picker(ids) {
  const boxes = [];
  const grid = el("div", { class: "teach-pick" }, ids.map((id) => {
    const cb = el("input", { type: "checkbox", checked: true, value: id });
    boxes.push(cb);
    const m = S.libraryById[id];
    return el("label", { title: m ? m.filename || id : id }, el("img", { src: thumbUrl(id), alt: "", loading: "lazy" }), el("span", {}, cb, " ", m ? m.filename || id : id));
  }));
  return { grid, picked: () => boxes.filter((b) => b.checked).map((b) => b.value) };
}

function limitText(l) {
  if (!l) return "not judged";
  const lo = l.lo === null || l.lo === undefined ? "-inf" : fmtNum(l.lo, 3);
  const hi = l.hi === null || l.hi === undefined ? "+inf" : fmtNum(l.hi, 3);
  return lo + " .. " + hi + (l.unit ? " " + l.unit : "");
}

function teachReport(o) {
  const before = o.previous.limits || {}, after = o.spec.limits || {};
  const names = [...new Set(Object.keys(before).concat(Object.keys(after)))];
  const pb = o.previous.params || {}, pa = o.spec.params || {};
  const changed = [...new Set(Object.keys(pb).concat(Object.keys(pa)))].filter((k) => JSON.stringify(pb[k]) !== JSON.stringify(pa[k]));
  const report = { ...(o.report || {}) };
  const warnings = Array.isArray(report.warnings) ? report.warnings : [];
  delete report.warnings;
  return el("div", { class: "col" },
    el("h3", {}, "Proposed limits"),
    names.length ? el("table", { class: "t compact" },
      el("thead", {}, el("tr", {}, el("th", {}, "Value"), el("th", {}, "Before"), el("th", {}, "Taught"))),
      el("tbody", {}, names.map((n) => el("tr", {}, el("td", {}, n), el("td", { class: "mono-cell" }, limitText(before[n])),
        el("td", { class: "mono-cell" }, limitText(after[n]))))))
      : el("div", { class: "pf-small" }, "The engine did not set limits for this tool."),
    changed.length ? el("div", { class: "pf-small" }, "Parameters changed: " + changed.join(", ")) : null,
    o.resource_keys.length ? el("div", { class: "pf-small" }, "Resources taught: " + o.resource_keys.join(", ")) : null,
    warnings.map((w) => el("div", { class: "banner warn small" }, typeof w === "string" ? w : JSON.stringify(w))),
    Object.keys(report).length ? el("h3", {}, "Engine report") : null,
    Object.keys(report).length ? renderAny(report) : null);
}

export async function teachDialog(toolId) {
  const t = toolById(toolId);
  if (!t) return;
  const reg = regression();
  const okIds = reg.ok.map(sampleId), ngIds = reg.ng.map(sampleId);
  const title = "Teach: " + (t.name || t.id);
  if (!okIds.length) {
    // QA2: say where the OK buttons are and take the user there (the dialog used to end in a dead end)
    const go = await openDialog(title, el("div", { class: "banner warn" }, "Teaching needs known-good images. Mark at least one image OK in the image library (OK button on a thumbnail); add NG images too, so the taught limits are checked against real defects."),
      [{ label: "Close", value: null }, { label: "Open the Images list", value: "images", primary: true }]);
    if (go === "images") { const tab = document.querySelector('.st-tab[data-tab="library"]'); if (tab) tab.click(); }
    return;
  }
  const okPick = picker(okIds), ngPick = picker(ngIds);
  const out = el("div");
  let outcome = null;
  const body = el("div", { class: "col" },
    el("p", { class: "pf-small" }, "The engine measures this tool on the selected images and proposes parameters and limits with margin. Nothing changes until you apply; applying is an unsaved edit you can undo."),
    el("h3", {}, "OK images (" + okIds.length + ")"), okPick.grid,
    el("h3", {}, "NG images (" + ngIds.length + ")"),
    ngIds.length ? ngPick.grid : el("div", { class: "pf-small faint" }, "No NG images marked: the taught limits cannot be checked against defects."),
    out);
  const teach = async () => {
    const ok = okPick.picked(), ng = ngPick.picked();
    if (!ok.length) { toast("Select at least one OK image.", "warn"); return false; }
    out.replaceChildren(el("div", { class: "pf-small" }, el("span", { class: "spin" }), " Teaching on " + ok.length + " OK and " + ng.length + " NG image(s)..."));
    try {
      outcome = await api("POST", "/api/studio/teach", { program: S.program, tool_id: toolId, ok, ng }, { quiet: true });
    } catch (err) {
      outcome = null;
      out.replaceChildren(el("div", { class: "banner ng" }, el("div", {}, err.message, err.action ? el("div", { class: "small" }, err.action) : null)));
      return false;
    }
    out.replaceChildren(teachReport(outcome));
    const btn = document.getElementById("teach-apply");
    if (btn) btn.disabled = false;
    return false;
  };
  const v = await openDialog(title, body, [{ label: "Cancel", value: null }, { label: "Teach", onclick: teach },
    { label: "Apply taught settings", value: "apply", primary: true, id: "teach-apply", disabled: true }]);
  if (v !== "apply" || !outcome) return;
  const o = outcome;
  const applied = commit("teach " + toolId, (p) => {
    const i = p.tools.findIndex((x) => x.id === toolId);
    if (i >= 0) p.tools[i] = o.spec;
    p.resources = o.resources;
  });
  if (applied) toast("Taught settings applied to '" + (t.name || t.id) + "' (unsaved).", "ok");
}

// ------------------------------------------------------------------------------------------ diff
function show(v) { return v === null || v === undefined ? "-" : typeof v === "object" ? JSON.stringify(v) : String(v); }

function renderDiff(d) {
  return el("div", { class: "col" },
    el("div", { class: "kv" },
      el("span", { class: "k" }, "rev " + d.a), el("span", { class: "mono" }, d.signature_a + "   sha256 " + d.sha256_a.slice(0, 16) + "..."),
      el("span", { class: "k" }, "rev " + d.b), el("span", { class: "mono" }, d.signature_b + "   sha256 " + d.sha256_b.slice(0, 16) + "...")),
    d.changes.length ? el("table", { class: "t compact" },
      el("thead", {}, el("tr", {}, el("th", {}, "Field"), el("th", {}, "Change"), el("th", {}, "rev " + d.a), el("th", {}, "rev " + d.b))),
      el("tbody", {}, d.changes.map((c) => el("tr", {}, el("td", { class: "mono-cell" }, c.path || "(program)"),
        el("td", { class: "diff-" + c.change }, c.change), el("td", { class: "mono-cell" }, show(c.a)), el("td", { class: "mono-cell" }, show(c.b))))))
      : el("div", { class: "st-empty" }, "No differences."),
    d.service && Object.keys(d.service).length ? el("details", {}, el("summary", {}, "Program service diff"), renderAny(d.service)) : null);
}

export async function diffDialog(number, revisions, current) {
  const revs = revisions.map((r) => r.revision);
  const earlier = revs.filter((r) => r < current);
  const selA = el("select", {}, revs.map((r) => el("option", { value: String(r) }, "rev " + r)));
  const selB = el("select", {}, revs.map((r) => el("option", { value: String(r) }, "rev " + r)));
  selA.value = String(earlier.length ? earlier[earlier.length - 1] : revs[0]);
  selB.value = String(current);
  const out = el("div");
  const load = async () => {
    out.replaceChildren(el("span", { class: "spin" }));
    try {
      const d = await api("GET", "/api/studio/programs/" + number + "/diff?a=" + selA.value + "&b=" + selB.value, undefined, { quiet: true });
      out.replaceChildren(renderDiff(d));
    } catch (err) {
      out.replaceChildren(el("div", { class: "banner warn" }, err.message));
    }
  };
  selA.addEventListener("change", load);
  selB.addEventListener("change", load);
  load();
  await openDialog("Revision diff - program No." + String(number).padStart(3, "0"), el("div", { class: "col" }, el("div", { class: "row" }, "Compare ", selA, " with ", selB), out));
}
