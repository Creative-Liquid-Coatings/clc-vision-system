// Drawings (2026-11-25, lane DRAW): list + upload + preview of engineering drawings (DXF, SVG, pictures, 3D CAD
// archives, STEP source documents) and the compare viewer (?capture=<id>&drawing=<id>): the picture with the drawing
// on it (green within tolerance, red outside), features found / missing / extra, verdict, measured drawing export.
import { el, svgEl, api, toast, fmtTime } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, cardHead, button, act, loading, dialog, confirmBox, table, kv } from "/static/js/ui.js";

const root = document.getElementById("root");
const actions = document.getElementById("page-actions");
const qs = new URLSearchParams(location.search);
const FORMAT = { dxf: "DXF", svg: "SVG", picture: "Picture", cad3d: "3D CAD", step: "STEP (source)" };
const enc = encodeURIComponent;
const num = (v, d) => (v === null || v === undefined || !isFinite(v)) ? "-" : Number(v).toFixed(d === undefined ? 2 : d);
const stCls = (s) => "st-" + String(s || "").replace(/\s+/g, "-");
// QA2 #28: "512 bytes" below 1 kB (was "0 kB"), kB below 1 MB, then MB
const fmtBytes = (n) => { n = Number(n) || 0; return n < 1024 ? n + (n === 1 ? " byte" : " bytes") : n < 1048576 ? (n / 1024).toFixed(n < 10240 ? 1 : 0) + " kB" : (n / 1048576).toFixed(1) + " MB"; };
const featName = (f) => f.name || f.id;
// lane OPSFIX (QA4-C p9): a close-up's title carried the raw id of the picture it came from ("Close-up of F001 (6.1x)
// from c20261126-015621-30478b"); show that picture's own name, or its time, instead of the id.
const CAP_ID_RE = /\bc(\d{8})-(\d{6})-[0-9a-f]{4,}\b/g;
const hasCapId = (t) => /\bc\d{8}-\d{6}-[0-9a-f]{4,}\b/.test(String(t || ""));
const idTime = (hms) => hms.slice(0, 2) + ":" + hms.slice(2, 4);
let capIndex = [];
function capTitle(c) {
  if (!c) return "";
  const own = String(c.title || "");
  if (!own) { const m = /^c\d{8}-(\d{6})-/.exec(String(c.id || "")); return m ? "Picture of " + idTime(m[1]) : "Picture"; }
  return own.replace(CAP_ID_RE, (id, _d, hms) => {
    const p = capIndex.find((x) => x.id === id);
    return p && p.title && !hasCapId(p.title) ? "\u201c" + p.title + "\u201d" : "the picture of " + idTime(hms);
  });
}
const inPic = (p, w, h) => Array.isArray(p) && p.length === 2 && isFinite(p[0]) && isFinite(p[1]) && p[0] >= 0 && p[1] >= 0 && (!w || p[0] < w) && (!h || p[1] < h);
let drawings = [];
let selected = qs.get("id") || "";

// ------------------------------------------------------------------------------------------------ list page
async function loadList() {
  mount(root, loading());
  try {
    const r = await api("GET", "/api/drawings", undefined, { quiet: true });
    drawings = r.items || [];
    if (!selected && drawings.length) selected = drawings[0].id;
    renderList();
  } catch (err) { mount(root, errorBox(err, loadList)); }
}

function pageActions() {
  const eng = can("engineer");
  mount(actions,
    button("Upload drawing", () => uploadDialog(), { kind: "primary", disabled: !eng, why: needRole("engineer") }),
    button("From CAD library", () => cadLibraryDialog(), { disabled: !eng, why: needRole("engineer") }),
    el("a", { class: "btn", href: "/drawings?capture=", title: "Compare a picture with a drawing, or measure a part" }, "Compare / measure"));
}

function itemCard(d) {
  const s = d.summary || {};
  const size = s.outline_size ? num(s.outline_size[0], 1) + " x " + num(s.outline_size[1], 1) + " " + d.units : "";
  return el("button", { type: "button", class: "dw-item", "aria-pressed": String(d.id === selected),
    onclick: () => { selected = d.id; history.replaceState(null, "", "/drawings?id=" + enc(d.id)); renderList(); } },
    el("img", { class: "dw-thumb", src: "/api/drawings/" + enc(d.id) + "/preview.svg", alt: "", loading: "lazy" }),
    el("div", {}, el("div", { class: "t", title: d.title }, d.title),
      el("div", { class: "small muted" }, (FORMAT[d.format] || d.format) + (size ? " - " + size : "")),
      el("div", { class: "small muted" }, fmtTime(d.created) + (d.user ? " - " + d.user : ""))));
}

function renderList() {
  pageActions();
  if (!drawings.length) {
    mount(root, empty("No drawings yet.", can("engineer")
      ? "Upload a DXF, SVG or a picture of the drawing, or a 3D CAD archive (.npz + .json). PDF cannot be read: export DXF, SVG or PNG from the CAD program."
      : "An engineer can upload drawings."));
    return;
  }
  const detail = el("div", {}, loading());
  mount(root, el("div", { class: "dw-layout" }, el("div", { class: "dw-list", role: "list" }, drawings.map(itemCard)), detail));
  if (selected) showDetail(selected, detail);
}

async function showDetail(id, box) {
  try {
    const r = await api("GET", "/api/drawings/" + enc(id), undefined, { quiet: true });
    const m = r.meta, model = r.model, s = model.summary || {};
    const holes = (model.loops || []).filter((l) => l.role === "hole");
    const slots = (model.loops || []).filter((l) => l.role === "slot");
    const cuts = (model.loops || []).filter((l) => l.role === "cutout");
    const cad = model.cad || null;
    const facts = [
      ["Format", FORMAT[m.format] || m.format],
      ["Units", model.units + (model.unit_note ? " (" + model.unit_note + ")" : "")],
      m.format !== "step" ? ["Outline size", s.outline_size ? num(s.outline_size[0]) + " x " + num(s.outline_size[1]) + " " + model.units : "-"] : null,
      cad ? ["Part", cad.part_number + " " + (cad.hand || "") + " rev " + (cad.revision || "-")] : null,
      cad ? ["Mesh", cad.vertices + " points, " + cad.triangles + " triangles"] : null,
      cad ? ["Checksum", el("code", { class: "small" }, String(cad.mesh_sha256 || "").slice(0, 16) + "...")] : null,
      cad && cad.source_step ? ["STEP source", cad.source_step] : null,
      ["Holes", holes.length ? el("div", { class: "dw-chips" }, holes.map((h) => el("span", { class: "dw-chip", title: h.id }, "\u00d8" + num(h.shape.diameter) + " " + model.units))) :
        (cad && cad.mounting_holes.length ? el("div", { class: "dw-chips" }, cad.mounting_holes.map((h) => el("span", { class: "dw-chip", title: h.id }, "\u00d8" + num(h.diameter) + " mm"))) : "none")],
      slots.length ? ["Slots", el("div", { class: "dw-chips" }, slots.map((h) => el("span", { class: "dw-chip" }, num(h.shape.length, 1) + " x " + num(h.shape.width, 1) + " " + model.units)))] : null,
      cuts.length ? ["Other openings", String(cuts.length)] : null,
      cad && cad.sites.length ? ["Clip sites", cad.sites.map((x) => x.id).join(", ")] : null,
      ["File", m.filename + " (" + fmtBytes(m.bytes) + ")"],
      ["Added", fmtTime(m.created) + (m.user ? " by " + m.user : "")],
    ];
    const notes = (model.notes || []).map((n) => n.text).filter(Boolean);
    const dims = (model.dimensions || []).map((d) => d.text).filter(Boolean);
    const eng = can("engineer");
    const compareBtn = m.format === "step" ? null :
      el("a", { class: "btn primary", href: "/drawings?drawing=" + enc(id) + "&capture=" }, "Compare with a picture");
    mount(box, el("div", { class: "dw-detail" },
      card(cardHead(m.title, compareBtn,
        el("a", { class: "btn", href: "/api/drawings/" + enc(id) + "/file" }, "Download file"),
        button("Delete", (e, b) => removeDrawing(m, b), { kind: "danger", disabled: !eng, why: needRole("engineer") })),
        el("div", { class: "dw-paper" }, el("img", { src: "/api/drawings/" + enc(id) + "/preview.svg?t=" + Date.now(), alt: "Drawing " + m.title }))),
      el("div", {},
        card("What the station read", kv(facts.filter(Boolean))),
        (model.warnings || []).length ? card("Notes on the import", el("ul", {}, model.warnings.map((w) => el("li", { class: "dw-warn" }, w)))) : null,
        notes.length || dims.length ? card("Text on the drawing", notes.length ? el("ul", {}, notes.slice(0, 40).map((t) => el("li", {}, t))) : null,
          dims.length ? el("div", { class: "dw-chips" }, dims.slice(0, 60).map((t) => el("span", { class: "dw-chip" }, t))) : null) : null)));
  } catch (err) { mount(box, errorBox(err, () => showDetail(id, box))); }
}

async function removeDrawing(m, b) {
  if (!(await confirmBox("Delete drawing", "Delete '" + m.title + "'? Comparisons already saved with pictures stay.", "Delete"))) return;
  const r = await act(b, () => api("DELETE", "/api/drawings/" + enc(m.id)), "Drawing deleted");
  if (r) { selected = ""; history.replaceState(null, "", "/drawings"); loadList(); }
}

function uploadDialog() {
  const files = el("input", { type: "file", multiple: true, required: true,
    accept: ".dxf,.svg,.png,.jpg,.jpeg,.bmp,.tif,.tiff,.npz,.json,.stp,.step,.pdf" });
  const title = el("input", { type: "text", placeholder: "e.g. Arch liner LH rev C", maxlength: "120" });
  const units = el("select", {}, ["auto", "mm", "cm", "m", "inch", "ft"].map((u) => el("option", { value: u }, u === "auto" ? "as in the file" : u)));
  const mmpx = el("input", { type: "number", step: "any", min: "0", placeholder: "only for pictures" });
  const dpi = el("input", { type: "number", step: "any", min: "0", placeholder: "only for pictures" });
  const submit = el("button", { class: "btn primary", type: "button" }, "Upload");
  const body = el("div", { class: "dw-form" },
    el("label", {}, "File(s)"), files,
    el("label", {}, "Title"), title,
    el("label", {}, "Units"), units,
    el("label", {}, "mm per pixel"), mmpx,
    el("label", {}, "or dots per inch"), dpi,
    el("div", { class: "hint small muted" },
      "DXF (ASCII), SVG, or a picture of the drawing (PNG / JPEG). For a 3D part choose the .npz and its .json together (add cad_feature_sites.json and the .stp source if you have them). PDF and DWG cannot be read: export DXF, SVG or PNG from the CAD program."));
  const dlg = dialog("Upload drawing", body, [submit]);
  submit.addEventListener("click", async () => {
    if (!files.files.length) { toast("Choose a file first.", "error"); return; }
    const fd = new FormData();
    for (const f of files.files) fd.append("file", f);
    fd.append("title", title.value); fd.append("units", units.value);
    fd.append("mm_per_px", mmpx.value); fd.append("dpi", dpi.value);
    const r = await act(submit, () => api("POST", "/api/drawings", fd), (x) => "Drawing added: " + x.title);
    if (r) { dlg.close(); selected = r.id; history.replaceState(null, "", "/drawings?id=" + enc(r.id)); loadList(); }
  });
  dlg.showModal();
}

async function cadLibraryDialog() {
  const box = el("div", {}, loading());
  const dlg = dialog("3D drawings from the CAD library", box, []);
  dlg.showModal();
  try {
    const r = await api("GET", "/api/drawings/cad-library", undefined, { quiet: true });
    // QA2 #27: no server path in the dialog; a model already in the drawings is said, not imported twice
    const rows = (r.items || r.part_numbers.map((pn) => ({ part_number: pn }))).map((x) => ({ pn: x.part_number, have: x.in_drawings || "" }));
    mount(box, rows.length ? el("div", {},
      el("p", { class: "small muted" }, "CAD library: the qualified part models of this station. Import one to compare parts with it."),
      table([{ label: "Part number", key: "pn" }, { label: "In the drawings", render: (x) => x.have ? el("span", { class: "small muted" }, "as " + x.have) : "-" },
        { label: "", render: (x) => button(x.have ? "Open" : "Import", async (e, b) => {
          const m = await act(b, () => api("POST", "/api/drawings/import-cad", { part_number: x.pn }),
            (y) => y.already ? x.pn + " is already in the drawings as " + y.title : "Imported " + y.title);
          if (m) { dlg.close(); selected = m.id; history.replaceState(null, "", "/drawings?id=" + enc(m.id)); loadList(); }
        }) }], rows))
      : empty("The CAD library is empty.", "Ask the administrator to put the part's .npz + .json in the station's CAD library, or upload them here with Upload drawing."));
  } catch (err) { mount(box, errorBox(err)); }
}

// ------------------------------------------------------------------------------------------------ compare viewer
const cmp = { capture: qs.get("capture") || "", drawing: qs.get("drawing") || "", report: null, cmeta: null, dmeta: null,
  polygon: null, drawingArea: false, job: null, partmap: false };
if (qs.get("area")) {                         // ?area=x,y;x,y;... (a link from the Inspect page may carry the area)
  const pts = qs.get("area").split(";").map((p) => p.split(",").map(Number)).filter((p) => p.length === 2 && p.every(isFinite));
  if (pts.length >= 3) cmp.polygon = pts;
}

async function openCompare() {
  document.getElementById("dw-title").textContent = "Compare with drawing";
  document.getElementById("dw-sub").textContent = "The picture with the drawing on it: green within the tolerance, red outside. Or export a measured drawing of the part.";
  mount(actions, el("a", { class: "btn", href: "/drawings" }, "All drawings"));
  mount(root, loading());
  let caps = [], dws = [];
  try {
    const [c, d] = await Promise.all([api("GET", "/api/inspect/captures?limit=200", undefined, { quiet: true }), api("GET", "/api/drawings", undefined, { quiet: true })]);
    caps = c.items || []; dws = (d.items || []).filter((x) => x.format !== "step"); capIndex = caps;
  } catch (err) { mount(root, errorBox(err, openCompare)); return; }
  const capSel = el("select", { "aria-label": "Picture" }, el("option", { value: "" }, "- choose a picture -"),
    caps.map((c) => el("option", { value: c.id, selected: c.id === cmp.capture, title: c.id }, capTitle(c) + " (" + c.width + " x " + c.height + ")")));
  const dwSel = el("select", { "aria-label": "Drawing" }, el("option", { value: "" }, "- no drawing: measure the part -"),
    dws.map((d) => el("option", { value: d.id, selected: d.id === cmp.drawing }, d.title + " - " + (FORMAT[d.format] || d.format))));
  const go = () => { location.href = "/drawings?capture=" + enc(capSel.value) + "&drawing=" + enc(dwSel.value) + (capSel.value === cmp.capture && qs.get("area") ? "&area=" + enc(qs.get("area")) : ""); };
  capSel.addEventListener("change", go); dwSel.addEventListener("change", go);
  const bar = el("div", { class: "cmp-bar" }, el("label", {}, "Picture", capSel), el("label", {}, "Drawing", dwSel), el("span", { id: "cmp-controls", class: "row wrap gap-s" }));
  const main = el("div", { id: "cmp-main" });
  mount(root, bar, main);
  if (!cmp.capture) {
    mount(main, caps.length ? empty("Choose the picture of the part.", "Pictures come from the Inspect page (a camera frame, a deep scan or an upload).")
      : empty("No pictures yet.", "Take or upload a picture of the part on the Inspect page first."));
    return;
  }
  await loadCompare();
}

async function loadCompare() {
  const main = document.getElementById("cmp-main");
  mount(main, loading());
  try {
    cmp.cmeta = await api("GET", "/api/inspect/captures/" + enc(cmp.capture), undefined, { quiet: true });
    cmp.dmeta = cmp.drawing ? (await api("GET", "/api/drawings/" + enc(cmp.drawing), undefined, { quiet: true })).meta : null;
    cmp.partmap = (cmp.cmeta.artifacts || []).indexOf("partmap.json") >= 0;
    cmp.report = null;
    if ((cmp.cmeta.artifacts || []).indexOf("drawing-compare.json") >= 0) {
      try {
        const rep = await api("GET", "/api/inspect/captures/" + enc(cmp.capture) + "/artifact/drawing-compare.json", undefined, { quiet: true });
        if (cmp.drawing && rep.drawing === cmp.drawing) cmp.report = rep;     // the last comparison with THIS drawing
      } catch (err) { cmp.report = null; }
    }
    if (cmp.report && cmp.report.region && !qs.get("area")) cmp.polygon = cmp.report.region;
  } catch (err) { mount(main, errorBox(err, loadCompare)); return; }
  renderCompare();
}

function controls() {
  const tech = can("technician");
  const isCad = cmp.dmeta && cmp.dmeta.format === "cad3d";
  const tol = el("input", { type: "number", step: "0.1", min: "0.05", value: String(cmp.report ? cmp.report.tolerance : (isCad ? 2 : 1)), id: "cmp-tol" });
  const mirror = el("select", { id: "cmp-mirror" }, [["auto", "find out"], ["no", "same as drawing"], ["yes", "mirrored"]].map(([v, t]) => el("option", { value: v }, t)));
  const area = button(cmp.drawingArea ? "Finish area" : (cmp.polygon ? "Redraw area" : "Draw area"), () => toggleArea(), { title: "Click round the part on the picture; Finish area when done" });
  const clear = cmp.polygon ? button("Clear area", () => { cmp.polygon = null; renderCompare(); }) : null;
  const run = cmp.dmeta ? button("Compare", (e, b) => startCompare(b, tol.value, mirror.value), { kind: "primary", disabled: !tech, why: needRole("technician") }) : null;
  mount("cmp-controls",
    cmp.dmeta ? el("label", {}, "Tolerance (mm)", tol) : null,
    cmp.dmeta && !isCad ? el("label", {}, "Hand / side", mirror) : null,
    area, clear, run,
    el("span", { class: "small muted", style: { alignSelf: "center" } }, cmp.partmap ? "Uses the part map of this picture." : (cmp.polygon ? "Uses the drawn area." : "No area: the whole picture.")));
}

function toggleArea() {
  if (!cmp.drawingArea) { cmp.drawingArea = true; cmp.polygon = []; }
  else { cmp.drawingArea = false; if (!cmp.polygon || cmp.polygon.length < 3) cmp.polygon = null; }
  renderCompare();
}

function overlay(w, h) {
  const rep = cmp.report;
  const sw = Math.max(1.5, w / 700);
  const g = [];
  if (cmp.polygon && cmp.polygon.length) g.push(svgEl(cmp.polygon.length >= 3 && !cmp.drawingArea ? "polygon" : "polyline", { class: "ov-region", "stroke-width": sw, points: cmp.polygon.map((p) => p.join(",")).join(" ") }));
  if (rep) {
    const part = rep.part || {};
    if (part.outline_px && part.outline_px.length) g.push(svgEl("polygon", { class: "ov-part", "stroke-width": sw * 0.7, points: part.outline_px.map((p) => p.join(",")).join(" ") }));
    ((rep.material || {}).missing || []).forEach((m) => g.push(svgEl("polygon", { class: "ov-miss", "stroke-width": sw * 0.6, points: m.polygon_px.map((p) => p.join(",")).join(" ") }, svgEl("title", {}, "Missing material " + num(m.area, 1) + " " + rep.unit + "\u00b2"))));
    ((rep.material || {}).extra || []).forEach((m) => g.push(svgEl("polygon", { class: "ov-extra", "stroke-width": sw * 0.6, points: m.polygon_px.map((p) => p.join(",")).join(" ") }, svgEl("title", {}, "Extra material " + num(m.area, 1) + " " + rep.unit + "\u00b2"))));
    const tol = rep.tolerance;
    ((rep.outline || {}).segments_list || []).forEach((s) => {
      // runs of points within / outside the tolerance, each its own polyline
      let run = [], bad = null;
      const flush = () => { if (run.length > 1) g.push(svgEl("polyline", { class: bad ? "ov-out" : "ov-ok", "data-seg": s.id, "stroke-width": bad ? sw * 1.6 : sw, points: run.map((p) => p.join(",")).join(" ") }, svgEl("title", {}, s.id + ": max " + num(s.signed_max) + " " + rep.unit))); };
      s.points_px.forEach((p, i) => {
        const b = Math.abs(s.dev[i]) > tol;
        if (bad !== null && b !== bad) { run.push(p); flush(); run = [p]; } else run.push(p);
        bad = b;
      });
      flush();
    });
    (rep.features || []).forEach((f) => {
      const st = f.status;
      // QA2 #24: plain names; features outside the picture are listed in the table only (they piled up top-left)
      if (st === "out of view" || st === "not visible" || !inPic(f.center_px, w, h)) return;
      const cls = (st === "found" || st === "located") ? (f.type === "clip site" ? "ov-feat-info" : "ov-feat-found") : st === "extra" || st === "not seen" ? "ov-feat-extra" : "ov-feat-bad";
      const tip = svgEl("title", {}, featName(f) + " (" + f.type + "): " + st + (f.note ? " - " + f.note : ""));
      if (f.polygon_px && f.polygon_px.length >= 3) g.push(svgEl("polygon", { class: cls, "data-feat": f.id, "stroke-width": sw * 1.2, points: f.polygon_px.map((p) => p.join(",")).join(" ") }, tip));
      else g.push(svgEl("circle", { class: cls, "data-feat": f.id, "stroke-width": sw * 1.2, cx: f.center_px[0], cy: f.center_px[1], r: sw * 6 }, tip));
      if (st !== "found" && st !== "located") g.push(svgEl("text", { class: "ov-label", x: f.center_px[0] + sw * 8, y: f.center_px[1], "font-size": sw * 9 }, featName(f) + " " + st));
    });
  }
  const svg = svgEl("svg", { viewBox: "0 0 " + w + " " + h, preserveAspectRatio: "none", "aria-hidden": "true" }, g);
  return svg;
}

function renderCompare() {
  const main = document.getElementById("cmp-main");
  const c = cmp.cmeta, rep = cmp.report;
  controls();
  const img = el("img", { src: "/api/inspect/captures/" + enc(c.id) + "/preview.jpg?w=1600", alt: "Picture " + capTitle(c), draggable: "false" });
  const stage = el("div", { class: "cmp-stage" + (cmp.drawingArea ? " drawing-area" : "") }, img, overlay(c.width, c.height));
  stage.addEventListener("click", (e) => {
    if (!cmp.drawingArea) return;
    const r = img.getBoundingClientRect();
    cmp.polygon.push([Math.round((e.clientX - r.left) / r.width * c.width), Math.round((e.clientY - r.top) / r.height * c.height)]);
    stage.replaceChild(overlay(c.width, c.height), stage.querySelector("svg"));
  });
  const legend = el("div", { class: "cmp-legend" }, el("span", {}, el("i", { class: "l-ok" }), "drawing, within tolerance"), el("span", {}, el("i", { class: "l-out" }), "outside tolerance / missing"),
    el("span", {}, el("i", { class: "l-extra" }), "extra / not seen"), el("span", {}, el("i", { class: "l-part" }), "part edge found"));
  const side = el("div", { class: "cmp-side" }, verdictCard(), exportsCard());
  if (rep) side.appendChild(factsCard());
  mount(main, el("div", { class: "cmp-layout" }, el("div", {}, stage, legend, el("div", { id: "cmp-progress" }), rep ? featuresCard() : null, rep ? edgesCard() : null), side));
}

function verdictCard() {
  const rep = cmp.report;
  if (!cmp.dmeta) return card("Measure the part", el("p", { class: "small muted" }, "No drawing chosen: export a measured drawing of the part below, or choose a drawing above to compare."));
  if (cmp.job) return card("Result", el("div", { class: "cmp-verdict none busy", role: "status" }, "Comparing..."),
    el("p", { class: "small muted" }, "The result of the last comparison is cleared until this one finishes."));
  if (!rep) return card("Result", el("div", { class: "cmp-verdict none" }, "Not compared yet"), el("p", { class: "small muted" }, "Press Compare. " + (cmp.partmap ? "The part map of this picture gives the part's outline." : "Draw an area round the part first if the picture shows more than the part.")));
  return card("Result", el("div", { class: "cmp-verdict " + (rep.verdict === "OK" ? "ok" : "ng"), role: "status" }, rep.verdict),
    el("ul", { class: "cmp-reasons" }, rep.reasons.map((r) => el("li", {}, r))),
    (rep.warnings || []).length ? el("ul", { class: "small dw-warn" }, rep.warnings.map((w) => el("li", {}, w))) : null);
}

function factsCard() {
  const rep = cmp.report, t = rep.transform || {}, s = rep.scale || {}, o = rep.outline || {};
  const hand = rep.hand;
  return card("Measurements", kv([
    ["Drawing", rep.drawing_title || rep.drawing],
    ["Largest deviation", num(o.max_dev) + " " + rep.unit],
    ["Mean deviation", num(o.mean_dev) + " " + rep.unit],
    ["Edges within", Math.round((o.within_share || 0) * 100) + " %"],
    ["Scale", s.px_per_mm ? num(s.px_per_mm, 3) + " px/mm (" + s.source + ")" : "unknown"],
    rep.kind === "cad3d" ? ["Fit (overlap)", num(t.iou, 3) + ", " + num(t.distance_mm, 0) + " mm away"] : ["Turned", num(t.angle_deg, 2) + "\u00b0" + (t.mirrored ? ", mirrored" : "")],
    rep.kind !== "cad3d" ? ["Fit", num(t.fit_rms_px, 2) + " px rms, " + Math.round((t.inlier_share || 0) * 100) + " % of edges line up"] : null,
    hand ? ["Hand", "expected " + (hand.expected || "-") + ", " + (hand.checked_twin && hand.confident === false
      ? "RH or LH cannot be told from this view" + (hand.side === "B" ? " (B side)" : "")
      : "found " + (hand.found || "-") + (hand.side === "A" || hand.side === "B" ? " (" + hand.side + " side)" : "")) + (hand.checked_twin ? "" : " (other hand not on file)")] : null,
    rep.part ? ["Part outline", rep.part.source === "part map" ? "from the part map" : "found in the picture" + (rep.area && rep.area.drawn ? " (area + " + Math.round((rep.area.margin || 0) * 100) + " % margin)" : "")] : null,
    rep.silhouette ? ["Short shot / flash", num(rep.silhouette.missing_pct, 1) + " % / " + num(rep.silhouette.extra_pct, 1) + " %"] : null,
    ["Time", Math.round((rep.timings_ms || {}).total_ms || 0) + " ms"],
    ["Compared", fmtTime(rep.created) + (rep.user ? " by " + rep.user : "")]]));
}

function areaQuery() {
  return !cmp.partmap && cmp.polygon && cmp.polygon.length >= 3 && !cmp.drawingArea
    ? "?area=" + enc(cmp.polygon.map((p) => p.join(",")).join(";")) : "";
}

function showMeasured(box) {
  const url = "/api/inspect/captures/" + enc(cmp.capture) + "/measured.svg" + areaQuery();
  mount(box, loading("Measuring the part..."));
  api("GET", "/api/inspect/captures/" + enc(cmp.capture) + "/measured.json" + areaQuery(), undefined, { quiet: true })
    .then((m) => mount(box, el("div", { class: "dw-paper" }, el("img", { src: url, alt: "Measured drawing" })),
      el("p", { class: "small muted" }, "Overall " + num(m.overall.width, 1) + " x " + num(m.overall.height, 1) + " " + m.units + ", " +
        m.holes.length + " hole(s), " + m.slots.length + " slot(s), " + m.cutouts.length + " other opening(s), " + m.marks.length + " mark(s) - from the " + m.source + ".")))
    .catch((err) => mount(box, errorBox(err)));
}

function exportsCard() {
  const base = "/api/inspect/captures/" + enc(cmp.capture);
  const rep = cmp.report;
  const q = areaQuery();
  const prev = el("div", {});
  if (!cmp.dmeta && (cmp.partmap || q)) showMeasured(prev);
  return card("Export", el("div", { class: "cmp-exports" },
    el("a", { class: "btn", href: base + "/measured.dxf" + q, title: "Measured drawing of the part (DXF, mm)" }, "Measured DXF"),
    el("a", { class: "btn", href: base + "/measured.svg" + q, target: "_blank", rel: "noopener" }, "Measured SVG"),
    rep ? el("a", { class: "btn", href: base + "/artifact/drawing-overlay.png", target: "_blank", rel: "noopener" }, "Overlay picture") : null,
    rep ? el("a", { class: "btn", href: base + "/artifact/drawing-compare.json", target: "_blank", rel: "noopener" }, "Report (JSON)") : null),
    el("p", { class: "small muted" }, cmp.cmeta.px_per_mm ? "Measured drawing in mm (" + num(cmp.cmeta.px_per_mm, 3) + " px/mm)." : "This picture has no scale: the measured drawing is in pixels. Set px per mm on the Inspect page for mm."),
    !cmp.dmeta && !cmp.partmap && !q ? el("p", { class: "small muted" }, "Draw an area round the part (or make a part map on the Inspect page) to see the measured drawing here.") : null,
    prev);
}

function highlight(attr, id) {
  document.querySelectorAll(".cmp-stage .ov-sel").forEach((n) => n.classList.remove("ov-sel"));
  document.querySelectorAll(".cmp-stage [" + attr + "=\"" + id + "\"]").forEach((n) => n.classList.add("ov-sel"));
}

function featuresCard() {
  const rep = cmp.report;
  const feats = rep.features || [];
  const desc = (d) => !d ? "-" : d.diameter !== undefined ? "\u00d8" + num(d.diameter) : d.length !== undefined && d.length !== null ? num(d.length, 1) + " x " + num(d.width, 1) : "-";
  return card("Holes, slots and sites", table([
    { label: "Name", render: (f) => el("span", { title: f.id }, featName(f)) }, { label: "Type", key: "type" },
    { label: "Status", render: (f) => el("span", { class: stCls(f.status) }, f.status) },
    { label: "Drawing", render: (f) => desc(f.drawing) },
    { label: "Measured", render: (f) => desc(f.measured) },
    { label: "Offset", render: (f) => f.measured && f.measured.offset !== undefined ? num(f.measured.offset) + " " + rep.unit : "-" },
    { label: "Note", render: (f) => f.note || "" }], feats, { empty: empty("The drawing has no holes or slots.", ""), onRow: (f) => highlight("data-feat", f.id) }));
}

function edgesCard() {
  const rep = cmp.report;
  const segs = ((rep.outline || {}).segments_list || []).slice().sort((a, b) => b.max_dev - a.max_dev);
  return card("Outline edges (worst first)", table([
    { label: "Edge", key: "id" }, { label: "Kind", render: (s) => s.kind + (s.radius ? " R" + num(s.radius, 1) : "") },
    { label: "Length", render: (s) => num(s.length, 1) },
    { label: "Largest", render: (s) => num(s.signed_max) + " " + rep.unit },
    { label: "Mean", render: (s) => num(s.mean_dev) },
    { label: "Status", render: (s) => el("span", { class: stCls(s.status) }, s.status === "ok" ? "ok" : "outside") }],
    segs, { onRow: (s) => highlight("data-seg", s.id) }));
}

function setVerdictTile() {
  // the verdict card is the first card of the side column
  const side = document.querySelector(".page-drawings .cmp-side");
  if (side && side.firstChild) side.replaceChild(verdictCard(), side.firstChild);
}

async function startCompare(btn, tol, mirror) {
  const body = { capture_id: cmp.capture, drawing_id: cmp.drawing, tolerance_mm: Number(tol) || null, mirror };
  if (cmp.polygon && cmp.polygon.length >= 3) body.polygon = cmp.polygon;
  const r = await act(btn, () => api("POST", "/api/inspect/compare", body));
  if (!r) return;
  btn.disabled = true;
  cmp.job = r.job_id;
  setVerdictTile();                       // QA2 #26: the old verdict is not left standing while re-comparing
  const t0 = Date.now();
  const cancel = button("Cancel", async (e, b) => {
    b.disabled = true;
    try {
      await api("POST", "/api/jobs/" + enc(r.job_id) + "/cancel", {}, { quiet: true });
      const pt = document.getElementById("cmp-ptext"); if (pt) pt.textContent = "Cancelling... (finishes the current step)";
    } catch (err) { b.disabled = false; toast(err.message || "Could not cancel.", "error"); }
  }, { title: "Stop this comparison (the step running now finishes first)" });
  const bar = el("div", { class: "cmp-run" }, el("div", { class: "row gap-s cmp-run-head" }, el("div", { class: "small muted", id: "cmp-ptext" }, "Starting..."), cancel),
    el("div", { class: "cmp-progress" }, el("div", { id: "cmp-pbar" })));
  mount("cmp-progress", bar);
  const finish = () => { cmp.job = null; btn.disabled = false; };
  for (;;) {
    await new Promise((res) => setTimeout(res, 400));
    let j;
    try { j = await api("GET", "/api/jobs/" + enc(r.job_id), undefined, { quiet: true }); } catch (err) { finish(); setVerdictTile(); mount("cmp-progress", errorBox(err)); return; }
    const pb = document.getElementById("cmp-pbar"), pt = document.getElementById("cmp-ptext");
    if (pb) pb.style.width = Math.round((j.progress || 0) * 100) + "%";
    // lane CADFIX: the 3D fit stops between its steps - say so while the current one finishes
    if (pt) pt.textContent = j.cancel_requested && j.state === "running" ? "Cancelling... (finishes the current step)" : (j.text || j.state);
    if (j.state === "done") {
      finish();
      await loadCompare();
      // QA2 #26: a line under the picture instead of a toast (the toast covered the Measurements card at 1366 x 768)
      mount("cmp-progress", el("div", { class: "small muted cmp-done", role: "status" }, "Compared: " + j.result.verdict + " (" + ((Date.now() - t0) / 1000).toFixed(1) + " s)."));
      return;
    }
    if (j.state === "cancelled") {
      finish(); await loadCompare();
      mount("cmp-progress", el("div", { class: "small muted", role: "status" }, "Comparison cancelled. Press Compare to start again."));
      return;
    }
    if (j.state === "failed" || j.state === "error") {
      finish(); setVerdictTile();
      const e = j.error || {};
      mount("cmp-progress", errorBox({ message: e.message || (typeof e === "string" ? e : "The comparison failed."), action: e.action || "" }));
      return;
    }
  }
}

if (qs.has("capture") || qs.has("drawing") && qs.has("capture")) openCompare();
else loadList();
