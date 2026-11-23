// Set up a new part: live camera -> pictures of a good part -> mark the part -> Auto-detect (pixel-by-pixel feature
// scan) -> tick the checks -> create the program (taught and proven on the pictures) -> try it on the station.
// Everything here runs in Test mode: results are TEST and never release a part. Quality approval comes later.
import { el, api, toast, fmtNum } from "/static/js/common.js";
import { can, needRole, card, cardHead, button, act, mount, errorBox, signIn, helpTip } from "/static/js/ui.js";

const root = document.getElementById("root");
const KIND = { locator: "Locator", bright_blob: "Bright feature", dark_blob: "Dark feature", slot_group: "Vent / grille",
  circle: "Circle", edge: "Straight edge", edge_pair: "Width", code: "Code", label: "Label", colour: "Colour region" };
const S = { bindings: [], programs: [], cols: [], role: "main", images: [], region: null, scan: null, picked: new Set(),
  created: null, live: { stop: false, url: null, busy: false } };
const $id = (id) => document.getElementById(id);
const slug = (s) => (s || "part").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "part";
const imgUrl = (id) => "/api/library/images/" + encodeURIComponent(id) + ".png";
const thumbUrl = (id) => "/api/library/images/" + encodeURIComponent(id) + "/thumb.jpg";

function freeNumber() {
  const used = new Set(S.programs.map((p) => p.number));
  for (let n = 1; n < 65535; n++) if (!used.has(n)) return n;
  return 1;
}

function serialFor(role) { const b = S.bindings.find((x) => x.role === role); return b ? b.serial : null; }

function step(n, title, sub, ...body) {
  return card(cardHead(el("h2", { class: "step-h" }, el("span", { class: "step-num" }, String(n)), title), sub ? el("span", { class: "small muted" }, sub) : null), ...body);
}

// ------------------------------------------------------------------------------------------------ 1. camera
function cameraStep() {
  const name = el("input", { id: "su-name", type: "text", placeholder: "e.g. Grey panel LH", maxlength: "80", value: S.name || "" });
  const part = el("input", { id: "su-part", type: "text", placeholder: "e.g. 12345-ABC (optional)", maxlength: "40", value: S.part || "" });
  name.addEventListener("input", () => { S.name = name.value; });
  part.addEventListener("input", () => { S.part = part.value; });
  const roles = S.bindings.map((b) => b.role);
  if (!roles.includes(S.role) && roles.length) S.role = roles[0];
  const roleSel = el("select", { id: "su-role", "aria-label": "Camera role" }, (roles.length ? roles : ["main"]).map((r) => {
    const b = S.bindings.find((x) => x.role === r);
    const o = el("option", { value: r }, r + (b ? "  -  " + b.serial + " (" + b.state + ")" : ""));
    if (r === S.role) o.selected = true;
    return o;
  }));
  roleSel.addEventListener("change", () => { S.role = roleSel.value; startLive(); });
  const live = el("img", { id: "su-live", class: "su-live", alt: "Live camera image" });
  const liveInfo = el("div", { id: "su-liveinfo", class: "small muted" }, "Connecting to the camera...");
  const count = el("input", { type: "number", min: "1", max: "12", value: "5", style: { width: "5em" }, "aria-label": "Number of pictures" });
  const cap = button("Capture pictures of the good part", async (e, b) => {
    if (!S.name || !S.name.trim()) { toast("Give the part a name first.", "warn"); name.focus(); return; }
    const r = await act(b, () => api("POST", "/api/library/capture", { collection: slug(S.name) + "-ok", role: S.role,
      count: Number(count.value) || 5, interval_ms: 400, label: "ok", note: "good part - set-up of " + S.name.trim() }),
      (x) => x.items.length + " pictures saved (lossless) in the library");
    if (r) { S.images = r.items.map((i) => i.id); S.region = null; S.scan = null; render(); }
  }, { kind: "primary", disabled: !can("technician"), why: needRole("technician") });
  const colSel = el("select", { "aria-label": "Library collection" }, el("option", { value: "" }, "pictures already in the library..."),
    S.cols.map((c) => el("option", { value: c.id }, c.id + " (" + (c.count ?? "?") + ")")));
  const useLib = button("Use these", async (e, b) => {
    if (!colSel.value) { toast("Pick a collection first.", "warn"); return; }
    const r = await act(b, () => api("GET", "/api/library/images?collection=" + encodeURIComponent(colSel.value), undefined, { quiet: true }));
    if (!r) return;
    const items = (r.items || []).filter((i) => i.label !== "ng").slice(0, 6);
    if (!items.length) { toast("That collection has no usable pictures.", "warn"); return; }
    S.images = items.map((i) => i.id); S.region = null; S.scan = null;
    if (!S.name) S.name = colSel.value.replace(/-ok$/, "").replace(/-/g, " ");
    render();
  });
  const noCam = !S.bindings.length ? el("div", { class: "banner warn" }, "No camera is assigned to a station role yet. Open ",
    el("a", { href: "/cameras" }, "Cameras"), ", pick the camera, Live view, then Use for this role.") : null;
  return step(1, "Camera and part", "Put a good part where it will sit in production, check the picture, capture.",
    noCam,
    el("div", { class: "su-grid" },
      el("div", { class: "stack-s" }, live, liveInfo),
      el("div", { class: "stack" },
        el("label", { class: "f" }, "Part name", name), el("label", { class: "f" }, "Part number", part),
        el("label", { class: "f" }, "Camera", roleSel),
        el("div", { class: "row gap-s wrap" }, el("label", { class: "f" }, "Pictures", count), cap,
          helpTip("Why several?", "Pictures are saved without compression in the library (collection ", el("b", {}, slug(S.name || "part") + "-ok"),
            "). Several pictures let Auto-detect measure the camera noise, so it only proposes features that are stable.")),
        el("div", { class: "row gap-s wrap" }, colSel, useLib))),
    S.images.length ? el("div", { class: "su-thumbs" }, el("span", { class: "small muted" }, S.images.length + " pictures: "),
      S.images.map((id) => el("img", { src: thumbUrl(id), alt: "Captured picture", title: id }))) : null);
}

async function tickLive() {
  if (S.live.stop) return;
  const img = $id("su-live"), info = $id("su-liveinfo");
  const serial = serialFor(S.role);
  if (!img || !serial) { if (info) info.textContent = "No camera on role " + S.role + "."; setTimeout(tickLive, 1500); return; }
  if (!can("technician")) { info.textContent = "The live picture needs the Technician role (Sign in, top right)."; return; }
  try {
    const res = await fetch("/api/cameras/live/" + encodeURIComponent(serial) + ".jpg?w=960&t=" + Date.now(), { cache: "no-store" });
    if (!res.ok) {
      const b = await res.json().catch(() => ({}));
      info.textContent = (b.message || "No picture (HTTP " + res.status + ")") + (b.action ? "  -  " + b.action : "");
      setTimeout(tickLive, 2000);
      return;
    }
    const url = URL.createObjectURL(await res.blob());
    img.onload = () => { if (S.live.url) URL.revokeObjectURL(S.live.url); S.live.url = url; };
    img.src = url;
    info.textContent = "Live: " + serial + "  -  " + (res.headers.get("X-Frame-Size") || "") + "  -  image age " + res.headers.get("X-Frame-Age-Ms") + " ms";
  } catch (err) { info.textContent = "Live picture error: " + err; }
  setTimeout(tickLive, S.images.length ? 1000 : 250);
}

function startLive() { if (S.live.running) return; S.live.running = true; tickLive(); }

// ------------------------------------------------------------------------------------------------ 2. scan
function regionPicker(src) {
  const img = el("img", { src, class: "rp-img", draggable: "false", alt: "Picture of the part: drag a box around it" });
  const box = el("div", { class: "rp-box" });
  const wrap = el("div", { class: "rp-wrap", title: "Drag a box around the part" }, img, box);
  const show = () => {
    const r = S.region;
    if (!r || !img.naturalWidth) { box.style.display = "none"; return; }
    Object.assign(box.style, { display: "block", left: (100 * r.x / img.naturalWidth) + "%", top: (100 * r.y / img.naturalHeight) + "%",
      width: (100 * r.w / img.naturalWidth) + "%", height: (100 * r.h / img.naturalHeight) + "%" });
  };
  img.addEventListener("load", show);
  let start = null;
  const pos = (e) => {
    const b = img.getBoundingClientRect(), k = img.naturalWidth / b.width;
    return [Math.max(0, Math.min(b.width, e.clientX - b.left)) * k, Math.max(0, Math.min(b.height, e.clientY - b.top)) * k];
  };
  wrap.addEventListener("pointerdown", (e) => { if (!img.naturalWidth) return; start = pos(e); wrap.setPointerCapture(e.pointerId); e.preventDefault(); });
  wrap.addEventListener("pointermove", (e) => {
    if (!start) return;
    const [x, y] = pos(e);
    S.region = { x: Math.round(Math.min(x, start[0])), y: Math.round(Math.min(y, start[1])), w: Math.round(Math.abs(x - start[0])), h: Math.round(Math.abs(y - start[1])) };
    show();
  });
  wrap.addEventListener("pointerup", () => {
    start = null;
    if (S.region && (S.region.w < 24 || S.region.h < 24)) S.region = null;
    show();
    const t = $id("su-region"); if (t) t.textContent = regionText();
  });
  return wrap;
}

function regionText() {
  const r = S.region;
  return r ? "Part area: " + r.w + " x " + r.h + " px at " + r.x + ", " + r.y + "." : "No box drawn: the whole picture is scanned (background may add false features).";
}

function scanStep() {
  if (!S.images.length) return step(2, "Mark the part and Auto-detect", null, el("div", { class: "muted" }, "Capture (or pick) pictures in step 1 first."));
  const go = button(S.scan ? "Scan again" : "Auto-detect features", async (e, b) => {
    const t0 = performance.now();
    const r = await act(b, () => api("POST", "/api/scan", { image_ids: S.images, region: S.region, role: S.role }));
    if (!r) return;
    S.scan = r; S.created = null;
    S.picked = new Set(r.proposals.filter((p) => p.select).map((p) => p.candidate_id));
    toast(r.candidates.length + " features found in " + fmtNum((performance.now() - t0) / 1000, 1) + " s", "ok");
    render();
  }, { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  const clear = button("Whole picture", () => { S.region = null; render(); });
  const left = S.scan ? scanView() : el("div", { class: "stack-s" }, regionPicker(imgUrl(S.images[0])), el("div", { id: "su-region", class: "small muted" }, regionText()));
  return step(2, "Mark the part and Auto-detect", "Drag a box around the part, then scan. Every pixel is checked for clips, holes, slots, vents, labels, codes, colours, edges and a locator.",
    el("div", { class: "row gap-s wrap", style: { marginBottom: "8px" } }, go, S.scan ? button("Change the box", () => { S.scan = null; render(); }) : clear),
    el("div", { class: "su-grid" }, left, S.scan ? candList() : el("div", { class: "small muted" },
      "Tip: keep the box tight around the part. Auto-detect looks only inside it and ignores the floor, the fixture and people walking by.")));
}

function scanView() {
  const heat = el("input", { type: "checkbox" });
  const img = el("img", { src: S.scan.overlay_url, class: "rp-img", alt: "Auto-detect result: numbered features on the part" });
  heat.addEventListener("change", () => { img.src = heat.checked ? S.scan.heat_url : S.scan.overlay_url; });
  const t = S.scan.timing_ms || {};
  return el("div", { class: "stack-s" }, img,
    el("div", { class: "row gap-s wrap small muted" }, el("label", {}, heat, " show the feature-strength heat map"),
      el("span", {}, S.scan.candidates.length + " features, " + S.scan.frames + " pictures, " + fmtNum((t.total || t.request || 0) / 1000, 2) + " s")),
    (S.scan.warnings || []).length ? el("div", { class: "banner warn" }, S.scan.warnings.join(" ")) : null);
}

function candList() {
  const props = new Map(S.scan.proposals.map((p) => [p.candidate_id, p]));
  const rows = S.scan.candidates.map((c, i) => {
    const p = props.get(c.id);
    const chk = el("input", { type: "checkbox", "aria-label": "Use " + c.name });
    chk.checked = S.picked.has(c.id);
    chk.disabled = !p;
    chk.addEventListener("change", () => { if (chk.checked) S.picked.add(c.id); else S.picked.delete(c.id); updateCount(); });
    return el("label", { class: "cand-row" + (p ? "" : " muted"), title: p ? (p.tool && p.tool.type) || "" : "No check proposed for this feature" },
      chk, el("span", { class: "mono small" }, "#" + (i + 1)), el("span", { class: "swatch", style: { background: c.colour || "#999" } }),
      el("span", {}, (p && p.name) || c.name), el("span", { class: "small muted" }, KIND[c.kind] || c.kind), el("span", { class: "small mono" }, fmtNum(c.score, 2)));
  });
  const pick = (how) => { S.picked = new Set(S.scan.proposals.filter((p) => how === "all" || (how === "suggested" && p.select)).map((p) => p.candidate_id)); render(); };
  return el("div", { class: "stack-s" },
    el("div", { class: "row gap-s wrap" }, el("b", { id: "su-count" }, ""), el("span", { class: "small muted" }, "select"),
      button("suggested", () => pick("suggested")), button("all", () => pick("all")), button("none", () => pick("none"))),
    el("div", { class: "cand-list" }, rows));
}

function updateCount() { const c = $id("su-count"); if (c) c.textContent = S.picked.size + " checks ticked"; const b = $id("su-create-n"); if (b) b.textContent = String(S.picked.size); }

// ------------------------------------------------------------------------------------------------ 3. program
function programStep() {
  if (!S.scan) return step(3, "Create and teach the program", null, el("div", { class: "muted" }, "Run Auto-detect in step 2 first."));
  if (S.created) return createdView();
  const num = el("input", { type: "number", min: "1", max: "65535", value: String(S.number || freeNumber()), style: { width: "7em" } });
  num.addEventListener("input", () => { S.number = Number(num.value) || null; });
  const status = el("div", { class: "small muted" });
  const create = button(el("span", {}, "Create program with ", el("span", { id: "su-create-n" }, String(S.picked.size)), " checks"), async (e, b) => {
    if (!S.picked.size) { toast("Tick at least one check in step 2.", "warn"); return; }
    if (!S.name || !S.name.trim()) { toast("Give the part a name in step 1.", "warn"); return; }
    const t0 = performance.now();
    const tick = setInterval(() => { status.textContent = "Building, teaching and proving the checks on the pictures... " + Math.round((performance.now() - t0) / 1000) + " s"; }, 500);
    try {
      const r = await act(b, () => api("POST", "/api/scan/" + encodeURIComponent(S.scan.scan_id) + "/program", { number: Number(num.value),
        name: S.name.trim(), part_numbers: S.part && S.part.trim() ? [S.part.trim()] : [], selected: [...S.picked] }));
      if (r) { S.created = r; render(); }
    } finally { clearInterval(tick); status.textContent = ""; }
  }, { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  return step(3, "Create and teach the program", "Auto-detect builds the checks, teaches their limits on your pictures and proves each one passes on every picture.",
    el("div", { class: "row gap-s wrap" }, el("label", { class: "f" }, "Program number (the PLC selects it by this number)", num), create),
    status);
}

function createdView() {
  const { program, report } = S.created;
  const p = program.program || program;
  const tools = (p.tools || []).filter((t) => t.enabled !== false);
  const dropped = (report && report.dropped) || [], replaced = (report && report.replaced) || [];
  const trial = button("Try it now on the station", async (e, b) => {
    const st = await act(b, () => api("POST", "/api/station/trial", { number: p.number, revision: p.revision }), "Program " + p.number + " is on trial in Test mode");
    if (st) location.href = "/run";
  }, { kind: "primary", disabled: !can("engineer"), why: needRole("engineer") });
  return step(3, "Program created", null,
    el("div", { class: "banner " + (report && report.all_ok ? "ok" : "warn") }, el("div", { class: "b-title" },
      "Program " + p.number + " r" + p.revision + " \u201c" + p.name + "\u201d saved as a draft: " + tools.length + " checks"),
      report && report.all_ok ? "Every check passed on every picture." : "Some checks did not pass on every picture: open the program in Studio and look at them.",
      report && report.cycle_ms ? "  Inspection time about " + fmtNum(report.cycle_ms, 0) + " ms per part." : ""),
    replaced.length ? el("div", { class: "small" }, "Swapped for a sturdier check: ", replaced.map((r) => r.id + " (" + r.why + ")").join("; ")) : null,
    dropped.length ? el("div", { class: "small" }, "Left out (not stable on your pictures): ", dropped.map((d) => d.name + " (" + d.why + ")").join("; ")) : null,
    el("div", { class: "row gap-s wrap", style: { marginTop: "10px" } }, trial,
      el("a", { class: "btn", href: "/programs/" + p.number + "/studio" }, "Open in Studio"),
      el("a", { class: "btn", href: "/library" }, "Add bad-part pictures"), el("a", { class: "btn", href: "/programs" }, "Programs")),
    el("ol", { class: "small muted su-next" },
      el("li", {}, "Try it now: the Run page triggers it on the real camera (Test mode, results flagged TEST)."),
      el("li", {}, "Make each defect on a real part (clip off, label missing...), capture it in the Library labelled NG, and run Regression in Studio: every NG must fail."),
      el("li", {}, "Verify in Studio, Quality approves, then activate it for Production.")));
}

// ------------------------------------------------------------------------------------------------ page
function render() {
  const lock = !can("engineer") ? el("div", { class: "next-step" }, el("div", { class: "grow" }, el("div", { class: "b-title" }, "Setting up a part needs the Engineer role"),
    "You can watch the camera; scanning and creating programs need an engineer."), button("Sign in", () => signIn("engineer"), { kind: "primary" })) : null;
  mount(root, lock, el("div", { class: "stack" }, cameraStep(), scanStep(), programStep()));
  updateCount();
  startLive();
}

async function load() {
  try {
    const [b, p, c] = await Promise.all([api("GET", "/api/cameras/bindings", undefined, { quiet: true }).catch(() => ({ items: [] })),
      api("GET", "/api/programs", undefined, { quiet: true }), api("GET", "/api/library/collections", undefined, { quiet: true }).catch(() => ({ items: [] }))]);
    S.bindings = (b.items || []).filter((x) => x.serial);
    S.programs = p.items || [];
    S.cols = (c.items || []).filter((x) => (x.count ?? 1) > 0);
    render();
  } catch (err) { mount(root, errorBox(err, load)); }
}
window.addEventListener("pagehide", () => { S.live.stop = true; });
load();
