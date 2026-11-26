// Image history (Controller pass, 2026-11-25): the Results page works like the image history of a vision controller.
// A thumbnail grid (newest first) with an OK / NG frame colour, filters All / NG only / OK only, program, kind, date
// range and a text search; a click opens a large viewer with the overlays and the tool result list (T001 ...), Left /
// Right step through the pictures (across pages), and the picture downloads as stored (PNG) or with the overlay (JPEG).
// The list view keeps the old table; Export CSV exports the same filter. Read-only: only GET endpoints are used.
import { el, api, badge, fmtTime, fmtNum, fmtSig, TOTAL_STATUS, statusClass, pad3, progNo, whyLabel } from "/static/js/common.js";
import { empty, errorBox, mount, table, loading, limitsText, dialog } from "/static/js/ui.js";
import { zoomViewer } from "/static/js/overlay.js";

const root = document.getElementById("root");
const PAGE = 48;
const params = new URLSearchParams(location.search);
let offset = Number(params.get("offset") || 0) || 0;
let view = params.get("view") || readStore("clcv_hist_view") || "grid";
let items = [];          // the current page from GET /api/results
let shown = [];          // items that match the text search (what the grid / list and the viewer step through)
let hasMore = false;
let loadSeq = 0;

function readStore(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
function writeStore(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }

// ------------------------------------------------------------------------------------------------ pure helpers
// (kept free of the DOM: the shell tests run them with node)
const SHORT = { OK: "OK", NG: "NG", NOT_EVALUATED: "NOT EVAL", TIMEOUT: "TIMEOUT", ABORTED: "ABORTED", TEST: "TEST",
  CHALLENGE_PASS: "CH PASS", CHALLENGE_FAIL: "CH FAIL", NONE: "-" };
function shortTotal(name) { return SHORT[name] || String(name || "-").replaceAll("_", " "); }
function frameClass(name) {
  if (name === "OK" || name === "CHALLENGE_PASS") return "ok";
  if (name === "NG" || name === "CHALLENGE_FAIL") return "ng";
  if (name === "NOT_EVALUATED" || name === "TIMEOUT" || name === "ABORTED") return "ne";
  return "warn";
}
// Text search over what a summary row carries (inspection #, part, program No., first failing check, judgement,
// source, challenge part; code / serial fields too once the list endpoint returns them). Every word must match.
function matchText(r, q) {
  const words = String(q || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const hay = ["#" + r.id, r.id, "part " + r.part_seq, progNo(r.program_number), "p" + r.program_number, r.first_fail,
    r.total_name, shortTotal(r.total_name), r.source, r.challenge_part, r.code, r.codes, r.serial, r.part_number]
    .flat().filter((x) => x !== null && x !== undefined && x !== "").join(" ").toLowerCase();
  return words.every((w) => hay.includes(w));
}
// The value a tool row shows: the failing check (else the first) against its limits; text results (codes) as text.
function toolValue(t) {
  const checks = t.checks || [];
  const c = checks.find((x) => x.valid && !x.ok) || checks[0];
  if (c) return { value: c.valid ? fmtNum(c.value) + (c.unit ? " " + c.unit : "") : "-", limits: limitsText(c) };
  const vals = Object.entries(t.values || {});
  const txt = vals.find(([, v]) => typeof v === "string" && v);
  if (txt) return { value: txt[1], limits: "" };
  const num = vals.find(([, v]) => typeof v === "number");
  return { value: num ? fmtNum(num[1]) : (t.message || "-"), limits: "" };
}
function stepIndex(i, d, n, more, off) {
  // -> {page: -1 | 0 | 1, index}: where Left (-1) / Right (+1) goes from picture i of n on this page
  const j = i + d;
  if (j < 0) return off > 0 ? { page: -1, index: -1 } : { page: 0, index: i };
  if (j >= n) return more ? { page: 1, index: 0 } : { page: 0, index: i };
  return { page: 0, index: j };
}
// ------------------------------------------------------------------------------------------------ end of pure helpers

// replaceChildren() would print "null" for a skipped part: drop them first.
function put(node, ...kids) { node.replaceChildren(...kids.filter((k) => k !== null && k !== undefined && k !== false)); }

function field(label, input, cls) { return el("label", { class: "f" + (cls ? " " + cls : "") }, label, input); }
function select(name, options, value) {
  return el("select", { name }, options.map(([v, t]) => el("option", { value: v, selected: v === value ? true : null }, t)));
}

// ------------------------------------------------------------------------------------------------ filter bar
const judgeSel = select("total", [["", "All"], ["NOT_OK", "Not OK (NG + not evaluated)"]].concat(Object.values(TOTAL_STATUS).map((n) => [n, n.replaceAll("_", " ")])), params.get("total") || "");
const sourceSel = select("source", [["", "All"], ["trigger", "trigger"], ["plc", "plc"], ["software", "software"], ["replay", "replay"], ["challenge", "challenge"], ["manual", "manual"]], params.get("source") || "");
const search = el("input", { name: "q", type: "search", id: "hist-q", placeholder: "#, part, check, code", value: params.get("q") || "", autocomplete: "off", spellcheck: "false" });
const JUDGE = [["", "All"], ["NOT_OK", "NG only"], ["OK", "OK only"]];   // NG only = every result that is not OK
const judgeSeg = el("div", { class: "seg hist-judge", role: "group", "aria-label": "Judgement" },
  JUDGE.map(([v, t]) => el("button", { type: "button", class: "hj-" + ({ NOT_OK: "ng" }[v] || (v || "all").toLowerCase()), dataset: { v }, onclick: () => { judgeSel.value = v; offset = 0; syncSeg(); load(); } }, t)));
function syncSeg() {
  judgeSeg.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === judgeSel.value)));
}
const more = el("details", { class: "hist-more" }, el("summary", { class: "btn", title: "More filters: any judgement, trigger source" }, "More"),
  el("div", { class: "hist-more-panel" }, field("Judgement", judgeSel), field("Source", sourceSel)));
judgeSel.addEventListener("change", () => { syncSeg(); });
document.addEventListener("click", (e) => { if (more.open && !more.contains(e.target)) more.open = false; });

const form = el("form", { class: "toolbar card hist-filter", role: "search", "aria-label": "Filter the image history" },
  judgeSeg,
  field("Program No.", el("input", { name: "program", type: "number", min: "0", max: "999", placeholder: "000", value: params.get("program") || "", class: "hist-prog" })),
  field("Kind", select("flag", [["", "All"], ["production", "Production"], ["test", "Test"], ["challenge", "Challenge"]], params.get("flag") || "")),
  field("From", el("input", { name: "since", type: "datetime-local", value: params.get("since") || "" })),
  field("To", el("input", { name: "until", type: "datetime-local", value: params.get("until") || "" })),
  field("Search", search, "hist-search"),
  more,
  el("button", { class: "btn primary", type: "submit" }, "Apply"),
  el("button", { class: "btn", type: "button", onclick: () => { form.reset(); [...form.elements].forEach((x) => { if (x.name) x.value = ""; }); offset = 0; syncSeg(); load(); } }, "Clear"));

const viewSeg = el("div", { class: "seg hist-view", role: "group", "aria-label": "View" },
  [["grid", "Pictures"], ["list", "List"]].map(([v, t]) => el("button", { type: "button", dataset: { v }, "aria-pressed": String(view === v),
    onclick: () => { view = v; writeStore("clcv_hist_view", v); viewSeg.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === v))); render(); saveUrl(); } }, t)));
// Export sits in the page head (top right) with the view switch.
mount("page-actions", el("a", { class: "btn", id: "csv", href: "/api/results.csv", download: "", title: "Download the rows matching the filter as CSV" }, "Export CSV"), viewSeg);

function query(withPage) {
  const q = new URLSearchParams();
  for (const x of form.elements) if (x.name && x.value && x.name !== "q") q.set(x.name, x.value);
  if (withPage) { q.set("limit", PAGE); q.set("offset", offset); }
  return q;
}
function saveUrl() {
  const q = query(true);
  if (search.value.trim()) q.set("q", search.value.trim());
  if (view !== "grid") q.set("view", view);
  history.replaceState(null, "", "/results?" + q.toString());
}

// ------------------------------------------------------------------------------------------------ grid and list
const summary = el("div", { class: "hist-sum muted small", id: "hist-sum", "aria-live": "polite" });
const body = el("div", { id: "results-body", class: "hist-body" });
const pager = el("div", { class: "pager hist-pager" });

const timeShort = (iso) => { const d = new Date(iso); return isNaN(d) ? (iso || "-") : d.toLocaleString(undefined, { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }); };
const msText = (v) => (v === null || v === undefined ? "-" : fmtNum(v, 0) + " ms");

function thumb(r, i) {
  const role = (r.roles || [])[0];
  const pic = role ? el("img", { src: "/api/results/" + r.id + "/thumb/" + encodeURIComponent(role) + ".jpg?w=360", loading: "lazy", decoding: "async", alt: "" })
    : el("span", { class: "ht-noimg" }, "No picture");
  return el("button", { class: "ht " + frameClass(r.total_name), type: "button", dataset: { id: r.id }, role: "listitem",
      "aria-label": "Inspection " + r.id + ", " + shortTotal(r.total_name) + ", " + progNo(r.program_number) + ", " + fmtTime(r.started_at),
      title: "#" + r.id + "  " + shortTotal(r.total_name) + (r.first_fail ? " - " + r.first_fail : "") + "\n" + fmtTime(r.started_at), onclick: () => openViewer(i) },
    el("span", { class: "ht-img" }, pic, r.is_test ? el("span", { class: "ht-tag" }, "TEST") : null,
      r.challenge_part ? el("span", { class: "ht-tag ch" }, r.challenge_part) : null),
    el("span", { class: "ht-cap" }, el("b", {}, shortTotal(r.total_name)), el("span", { class: "ht-id" }, "#" + r.id), el("span", { class: "ht-ms" }, msText(r.cycle_ms))),
    el("span", { class: "ht-sub" }, el("span", { class: "ht-no" }, progNo(r.program_number)), el("span", {}, timeShort(r.started_at))),
    el("span", { class: "ht-ff" + (r.first_fail ? "" : " none") }, r.first_fail || "\u00a0"));
}

const columns = [
  { label: "#", cls: "num", render: (r) => el("a", { href: "/results/" + r.id, onclick: (e) => e.stopPropagation() }, r.id) },
  { label: "", cls: "nowrap", render: (r) => r.total_name && r.total_name !== "OK" ? el("a", { href: "/why/" + r.id, class: "small", title: whyLabel(r.total_name), onclick: (e) => e.stopPropagation() }, "why?") : "" },
  { label: "Time", cls: "nowrap", render: (r) => fmtTime(r.started_at) },
  { label: "Program", cls: "nowrap", render: (r) => el("span", {}, progNo(r.program_number) + " rev " + r.program_revision, el("div", { class: "hash" }, fmtSig(r.program_signature))) },
  { label: "Part", cls: "num", render: (r) => r.part_seq },
  { label: "Judgement", render: (r) => badge(r.total_name) },
  { label: "First fail", render: (r) => r.first_fail ? el("span", {}, r.first_fail, r.reason_code !== null ? el("span", { class: "muted small" }, " (" + r.reason_code + ")") : null) : "" },
  { label: "Source", render: (r) => r.source },
  { label: "Flags", render: (r) => el("span", { class: "pill-row" }, r.is_test ? badge("TEST") : null, r.challenge_part ? el("span", { class: "badge s-info" }, r.challenge_part) : null) },
  { label: "Cycle", cls: "num", render: (r) => msText(r.cycle_ms) },
];

function render() {
  shown = items.filter((r) => matchText(r, search.value));
  const ng = shown.filter((r) => frameClass(r.total_name) === "ng").length;
  const ok = shown.filter((r) => frameClass(r.total_name) === "ok").length;
  const range = items.length ? "Pictures " + (offset + 1) + "-" + (offset + items.length) + (totalCount !== null ? " of " + totalCount : "") : "";
  const q = search.value.trim();
  summary.replaceChildren(range ? el("span", {}, range) : "", items.length ? el("span", { class: "hs-ok" }, ok + " OK") : "", items.length ? el("span", { class: "hs-ng" }, ng + " NG") : "",
    q ? el("span", {}, shown.length + " of " + items.length + " on this page match \u201c" + q + "\u201d") : "");
  const none = empty(q && items.length ? "No picture on this page matches \u201c" + q + "\u201d." : "No inspections match these filters.",
    q && items.length ? "The search looks at the pictures of this page; use Next for older ones, or clear the search." : "Clear the filters, or widen the time range.");
  if (view === "list") mount(body, table(columns, shown, { onRow: (r) => openViewer(shown.indexOf(r)), empty: none }));
  else mount(body, shown.length ? el("div", { class: "hist-grid", role: "list", "aria-label": "Inspection pictures, newest first" }, shown.map(thumb)) : none);
  pager.replaceChildren(
    el("button", { class: "btn", type: "button", disabled: offset === 0 ? true : null, onclick: () => { offset = Math.max(0, offset - PAGE); load(); } }, "Newer"),
    el("span", { class: "muted small" }, items.length ? "Page " + (Math.floor(offset / PAGE) + 1) : ""),
    el("button", { class: "btn", type: "button", disabled: hasMore ? null : true, onclick: () => { offset += PAGE; load(); } }, "Older"));
  if (vw) markOn();
}

let totalCount = null;      // all results matching the filters ("Pictures 1-48 of 340")

async function load() {
  const my = ++loadSeq;
  saveUrl();
  document.getElementById("csv").href = "/api/results.csv?" + query(false).toString();
  if (!items.length) mount(body, loading());
  try {
    const res = await api("GET", "/api/results?" + query(true).toString() + "&count=1", undefined, { quiet: true });
    if (my !== loadSeq) return false;
    items = res.items || [];
    totalCount = typeof res.total_count === "number" ? res.total_count : null;
    hasMore = !!res.has_more;
    render();
    return true;
  } catch (err) {
    if (my === loadSeq) { items = []; shown = []; mount(body, errorBox(err, load)); }
    return false;
  }
}

form.addEventListener("submit", (e) => { e.preventDefault(); offset = 0; load(); });
search.addEventListener("input", () => { render(); saveUrl(); });
search.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); render(); } });

// ------------------------------------------------------------------------------------------------ viewer
let vw = null;               // the open viewer: {dlg, zoom, idx, id, detail, role, tool, seq}
const details = new Map();   // inspection id -> GET /api/results/{id} (stepping back and forth does not refetch)

function markOn() {
  body.querySelectorAll(".ht.on").forEach((n) => n.classList.remove("on"));
  const cur = vw && shown[vw.idx];
  const n = cur && body.querySelector('.ht[data-id="' + cur.id + '"]');
  if (n) { n.classList.add("on"); n.scrollIntoView({ block: "nearest" }); }
}

function openViewer(i) {
  if (i < 0 || i >= shown.length) return;
  if (!vw) buildViewer();
  showAt(i);
}

function buildViewer() {
  const zoomText = el("span", { class: "rv-zoom hv-zoom" });
  const zoom = zoomViewer({ onZoom: (s, fit) => { zoomText.textContent = s === null ? "" : (fit ? "Fit " : "") + Math.round(s * 100) + " %"; } });
  const info = el("div", { class: "hv-info" });
  const roles = el("div", { class: "seg seg-s hv-roles", role: "group", "aria-label": "Camera" });
  const bar = el("div", { class: "hv-bar" }, info, el("div", { class: "hv-tools" }, roles, zoomText,
    el("button", { class: "btn sm", type: "button", onclick: () => zoom.fit(), title: "Fit the picture (double-click)" }, "Fit")));
  const stage = el("div", { class: "hv-stage" }, zoom.node);
  const side = el("aside", { class: "hv-side", "aria-label": "Judgement and tool results" });
  const prev = el("button", { class: "btn big", type: "button", id: "hv-prev", title: "Newer picture (Left arrow)" }, "\u25c0 Newer");
  const next = el("button", { class: "btn big", type: "button", id: "hv-next", title: "Older picture (Right arrow)" }, "Older \u25b6");
  const pos = el("span", { class: "hv-pos muted", id: "hv-pos" });
  const links = el("span", { class: "hv-links" });
  const box = el("div", { class: "hv" }, el("section", { class: "hv-main" }, bar, stage), side);
  const dlg = dialog("Image history", box, [prev, pos, next, el("span", { class: "hv-fill" }), links]);
  dlg.classList.add("hv-dlg", "wide");
  vw = { dlg, zoom, info, roles, side, pos, links, prev, next, idx: -1, id: null, detail: null, role: null, tool: null, seq: 0 };
  prev.addEventListener("click", () => step(-1));
  next.addEventListener("click", () => step(1));
  dlg.addEventListener("keydown", (e) => {
    if (e.target && e.target.closest && e.target.closest("input,select,textarea")) return;
    if (e.key === "ArrowLeft") step(-1);
    else if (e.key === "ArrowRight") step(1);
    else return;
    e.preventDefault();
  });
  dlg.addEventListener("close", () => { vw = null; body.querySelectorAll(".ht.on").forEach((n) => n.classList.remove("on")); });
  zoom.node.focus();
}

async function step(d) {
  if (!vw) return;
  const s = stepIndex(vw.idx, d, shown.length, hasMore, offset);
  if (s.page === 0) { if (s.index !== vw.idx) showAt(s.index); return; }
  offset = s.page > 0 ? offset + PAGE : Math.max(0, offset - PAGE);
  if (!await load() || !vw) return;
  showAt(s.page > 0 ? 0 : shown.length - 1);
}

async function showAt(i) {
  const r = shown[i];
  if (!vw || !r) return;
  vw.idx = i;
  vw.id = r.id;
  const my = ++vw.seq;
  markOn();
  vw.pos.textContent = (offset + items.indexOf(r) + 1) + (hasMore ? "" : " / " + (offset + items.length));
  vw.prev.disabled = offset === 0 && i === 0;
  vw.next.disabled = !hasMore && i === shown.length - 1;
  vw.dlg.querySelector(".dlg-head h2").textContent = "Image history - #" + r.id + "  " + shortTotal(r.total_name);
  vw.info.replaceChildren(badge(r.total_name), el("b", { class: "hv-id" }, "#" + r.id), el("span", { class: "muted" }, fmtTime(r.started_at)));
  let d = details.get(r.id);
  if (!d) {
    vw.side.replaceChildren(loading());
    try { d = await api("GET", "/api/results/" + r.id, undefined, { quiet: true }); }
    catch (err) { if (vw && my === vw.seq) { vw.side.replaceChildren(errorBox(err)); vw.zoom.message(el("strong", {}, "Inspection " + r.id), (err && err.message) || "Not available"); } return; }
    details.set(r.id, d);
    if (details.size > 120) details.delete(details.keys().next().value);
  }
  if (!vw || my !== vw.seq) return;
  vw.detail = d;
  const roles = (d.images || []).map((x) => x.role);
  if (!roles.includes(vw.role)) vw.role = roles[0] || null;
  if (vw.tool && !(d.tools || []).some((t) => t.tool_id === vw.tool)) vw.tool = null;
  renderBar(d);
  renderSide(d);
  showImage();
}

function renderBar(d) {
  put(vw.info, badge(d.total_name), el("b", { class: "hv-id" }, "#" + d.id), el("span", { class: "muted" }, fmtTime(d.started_at)),
    d.is_test ? el("span", { class: "rv-histtag" }, "TEST") : null);
  const imgs = d.images || [];
  vw.roles.replaceChildren(...(imgs.length > 1 ? imgs.map((x) => el("button", { type: "button", "aria-pressed": String(x.role === vw.role),
    onclick: () => { vw.role = x.role; renderBar(d); showImage(); } }, x.role)) : []));
  const img = imgs.find((x) => x.role === vw.role);
  const base = "inspection-" + d.id + (vw.role ? "-" + vw.role : "");
  put(vw.links,
    img ? el("a", { class: "btn", href: img.image_url, download: base + ".png", id: "hv-dl", title: "The picture exactly as stored (PNG)" }, "Download image") : null,
    img ? el("a", { class: "btn", href: img.overlay_url, download: base + "-overlay.jpg", title: "The picture with the tool windows drawn in (JPEG)" }, "With overlay") : null,
    el("a", { class: "btn", href: "/results/" + d.id, title: "Full evidence record: traceability, timings" }, "Record"),
    d.total_name !== "OK" ? el("a", { class: "btn", href: "/why/" + d.id }, whyLabel(d.total_name)) : null);
}

function renderSide(d) {
  const f = d.first_fail_detail;
  const tools = (d.tools || []).filter((t) => t.status_name !== "DISABLED");
  const rows = tools.map((t) => {
    const v = toolValue(t);
    const no = "T" + pad3((d.tools || []).indexOf(t) + 1);
    const row = el("div", { class: "hv-tr" + (t.tool_id === vw.tool ? " sel" : "") + (t.gating ? "" : " ro"), tabindex: "0", role: "button", dataset: { tool: t.tool_id },
        title: t.name + " (" + (t.type || "?") + ", camera " + t.camera_role + ")" + (t.message ? "\n" + t.message : "") + (t.gating ? "" : "\nReport only: does not decide OK / NG") },
      el("span", { class: "hv-tno" }, no),
      el("span", { class: "hv-tname" }, t.name),
      el("span", { class: "hv-tval tnum" }, v.value),
      el("span", { class: "ck-chip hv-chip " + statusClass(t.status_name) }, t.status_name === "NOT_EXECUTED" ? "--" : t.status_name === "REPORT_ONLY" ? "INFO" : t.status_name === "ERROR" ? "ERR" : t.status_name),
      el("span", { class: "hv-tlim muted" }, v.limits ? "Limits " + v.limits : (t.message && t.status_name !== "OK" ? t.message : "")));
    const pick = () => selectTool(vw.tool === t.tool_id ? null : t.tool_id, t.camera_role);
    row.addEventListener("click", pick);
    row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    row.addEventListener("mouseenter", () => vw && vw.zoom.highlight(t.tool_id));
    row.addEventListener("mouseleave", () => vw && vw.zoom.highlight(vw.tool));
    return row;
  });
  put(vw.side,
    el("div", { class: "tile hv-tile " + frameClass(d.total_name) }, shortTotal(d.total_name)),
    f ? el("div", { class: "firstfail" + (frameClass(d.total_name) === "ne" ? " ne" : "") }, el("span", { class: "ff-label" }, "First fail"), el("b", {}, f.name),
      el("div", { class: "small" }, f.message || f.status_name || ""), (f.action || d.action) ? el("div", { class: "small muted" }, "Action: " + (f.action || d.action)) : null) : null,
    el("dl", { class: "kv hv-kv" },
      el("dt", {}, "Program"), el("dd", {}, progNo(d.program_number) + " rev " + d.program_revision + (d.program && d.program.name ? "  " + d.program.name : "")),
      el("dt", {}, "Part"), el("dd", {}, d.part_seq === null || d.part_seq === undefined ? "-" : String(d.part_seq)),
      el("dt", {}, "Time"), el("dd", {}, fmtTime(d.started_at)),
      el("dt", {}, "Processing"), el("dd", {}, msText(d.cycle_ms)),
      el("dt", {}, "Source"), el("dd", {}, (d.source || "-") + (d.is_test ? "  (TEST)" : "") + (d.challenge_part ? "  challenge " + d.challenge_part : ""))),
    el("div", { class: "hv-thead" }, el("span", {}, "No."), el("span", {}, "Tool"), el("span", {}, "Value"), el("span", {}, "")),
    rows.length ? el("div", { class: "hv-tlist", role: "list" }, rows) : empty("No tool results.", d.headline || ""));
}

function selectTool(id, toolRole) {
  if (!vw) return;
  vw.tool = id;
  vw.side.querySelectorAll(".hv-tr").forEach((n) => n.classList.toggle("sel", n.dataset.tool === id));
  if (id && toolRole && toolRole !== vw.role && (vw.detail.images || []).some((x) => x.role === toolRole)) { vw.role = toolRole; renderBar(vw.detail); showImage(); return; }
  vw.zoom.highlight(id);
}

async function showImage() {
  if (!vw || !vw.detail) return;
  const d = vw.detail;
  const img = (d.images || []).find((x) => x.role === vw.role);
  if (!img) { vw.zoom.message(el("strong", {}, "No picture"), "No evidence image was stored for this inspection."); return; }
  const want = vw.seq;
  const ok = await vw.zoom.show(img.image_url, d.tools, img.role);
  if (ok && vw && want === vw.seq) vw.zoom.highlight(vw.tool);
}

// ------------------------------------------------------------------------------------------------ start
syncSeg();
mount(root, form, el("section", { class: "card hist-card" }, summary, body, pager));
load();
