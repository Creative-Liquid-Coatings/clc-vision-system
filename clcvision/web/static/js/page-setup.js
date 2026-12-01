// Set up a new part with a FIXED camera, controller-style step flow (night 2, lane SETUP, 2026-11-23):
// 1 Camera -> 2 Master images -> 3 Part position -> 4 Checks -> 5 Test -> 6 Save & run.
// The arch liner recipe (POST /api/quick-setup) proposes and teaches the whole program from the master pictures; the
// readability check says in plain words whether the camera position can read the code and the date sticker.
// Everything runs in Test mode: results are TEST and never release a part. Quality approval comes later.
// Deep links (resume / screenshots): /setup?images=id1,id2&step=2|3, /setup?setup=<id>&step=4|5|6[&extra=id,id][&sel=id]
import { el, api, toast, fmtNum, progRev } from "/static/js/common.js";
import { can, needRole, card, cardHead, button, act, mount, errorBox, signIn, helpTip, confirmBox } from "/static/js/ui.js";

const root = document.getElementById("root");
const STEPS = [[1, "Set image"], [2, "Capture masters"], [3, "Teach position"], [4, "Add checks"], [5, "Verify"], [6, "Release workflow"]];
const PAINTS = [["auto", "Auto (from the Data Matrix)"], ["2AW", "Glacier White (2AW)"], ["1AW", "Midnight (1AW)"]];
const S = { step: 1, bindings: [], programs: [], cols: [], role: "main", paint: "auto", name: "", part: "", images: [],
  read: null, region: null, clips: [], mark: "part", setup: null, tests: null, extra: [], sel: null, tool: null, draw: null,
  verifyOrientation: true, orientation: null, number: null, saved: null, busy: "", live: { stop: false, url: null, running: false } };
const $id = (id) => document.getElementById(id);
const imgUrl = (id) => "/api/library/images/" + encodeURIComponent(id) + ".png";
const thumbUrl = (id) => "/api/library/images/" + encodeURIComponent(id) + "/thumb.jpg";
const viewUrl = (id, w) => "/api/quick-setup/" + S.setup.setup_id + "/view/" + encodeURIComponent(id) + ".jpg?w=" + (w || 1600) +
  "&v=" + encodeURIComponent(S.setup.program_sha || "");
const slug = (s) => (s || "part").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "part";
const serialFor = (role) => { const b = S.bindings.find((x) => x.role === role); return b ? b.serial : null; };
const VERDICT = { good: "good", sharp: "good", ok: "good", marginal: "marginal", soft: "marginal", unknown: "marginal",
  too_small: "poor", blurred: "poor", too_bright: "poor", too_dark: "poor", not_found: "poor" };
const WORD = { good: "Good", sharp: "Sharp", ok: "Good", marginal: "Marginal", soft: "Soft", unknown: "?", too_small: "Too small",
  blurred: "Blurred", too_bright: "Too bright", too_dark: "Too dark", not_found: "Not found" };

function reachable(n) {
  if (n <= 2) return true;
  if (n === 6) return !!S.setup && !!S.tests;
  if (n === 3) return S.images.length > 0;
  return !!S.setup;
}

function go(n) { if (!reachable(n)) return; S.step = n; S.draw = null; render(); if (n === 5 && !S.tests) runTest(); }

// controller-style pass (2026-11-25): navigator look - each step shows a one-line state under its name (same reachable() logic).
function stepState(n) {
  if (n === 1) return S.bindings.length ? S.role + (serialFor(S.role) ? " - " + serialFor(S.role) : "") : "no camera yet";
  if (n === 2) return S.images.length ? S.images.length + " picture" + (S.images.length === 1 ? "" : "s") : "take pictures";
  if (n === 3) return S.region ? "part box" + (S.clips.length ? ", " + S.clips.length + " clip" + (S.clips.length === 1 ? "" : "s") : "") : reachable(3) ? "draw the part box" : "needs pictures";
  if (n === 4) return S.setup ? ((S.setup.program && S.setup.program.tools) || []).filter((t) => t.enabled).length + " checks" : "build first";
  if (n === 5) return S.tests ? S.tests.filter((r) => r.ok).length + "/" + S.tests.length + " OK" : S.setup ? "not run" : "build first";
  return S.saved ? "saved" : S.setup ? "not saved" : "build first";
}

function stepBar() {
  return el("ol", { class: "qs-steps", "aria-label": "Setup steps" }, STEPS.map(([n, name]) => {
    const cls = n === S.step ? "current" : n < S.step && reachable(n) ? "done" : "";
    return el("li", { class: cls }, el("button", { type: "button", disabled: !reachable(n), "aria-current": n === S.step ? "step" : null,
      onclick: () => go(n) }, el("span", { class: "qs-n" }, n < S.step && reachable(n) ? "\u2713" : String(n)),
      el("span", { class: "qs-t" }, el("b", {}, name), el("small", {}, stepState(n)))));
  }));
}

function nav(back, next) {
  return el("div", { class: "qs-nav" }, back || el("span"), next || el("span"));
}

// ------------------------------------------------------------------------------------------------ picture with boxes
// boxes: [{x, y, w, h, cls, label}] in image px. opts.size = [w, h] natural size; opts.onDraw(box) -> drag a box;
// opts.onClick(pt) -> click a point.
function picture(src, boxes, opts = {}) {
  const img = el("img", { src, draggable: "false", alt: opts.alt || "Master picture" });
  const wrap = el("div", { class: "qs-img" + (opts.onDraw || opts.onClick ? " draw" : "") }, img);
  const size = () => opts.size || [img.naturalWidth, img.naturalHeight];
  const place = (node, b) => {
    const [W, H] = size();
    if (!W) return;
    Object.assign(node.style, { left: (100 * b.x / W) + "%", top: (100 * b.y / H) + "%", width: (100 * b.w / W) + "%", height: (100 * b.h / H) + "%" });
  };
  const nodes = (boxes || []).map((b) => { const n = el("div", { class: "qs-box " + (b.cls || "") }, b.label ? el("span", { class: "qs-tag" }, b.label) : null); wrap.appendChild(n); return [n, b]; });
  const drawn = el("div", { class: "qs-box new", style: { display: "none" } });
  wrap.appendChild(drawn);
  const layout = () => nodes.forEach(([n, b]) => place(n, b));
  img.addEventListener("load", layout);
  if (opts.size) setTimeout(layout, 0);
  const pos = (e) => {
    const r = img.getBoundingClientRect(), [W] = size(), k = W / r.width;
    return [Math.max(0, Math.min(r.width, e.clientX - r.left)) * k, Math.max(0, Math.min(r.height, e.clientY - r.top)) * k];
  };
  let start = null, box = null;
  if (opts.onDraw || opts.onClick) {
    wrap.addEventListener("pointerdown", (e) => { if (!size()[0]) return; start = pos(e); box = null; wrap.setPointerCapture(e.pointerId); e.preventDefault(); });
    wrap.addEventListener("pointermove", (e) => {
      if (!start || !opts.onDraw) return;
      const [x, y] = pos(e);
      box = { x: Math.round(Math.min(x, start[0])), y: Math.round(Math.min(y, start[1])), w: Math.round(Math.abs(x - start[0])), h: Math.round(Math.abs(y - start[1])) };
      drawn.style.display = "block"; place(drawn, box);
    });
    wrap.addEventListener("pointerup", () => {
      const s = start; start = null;
      if (opts.onDraw && box && box.w >= 16 && box.h >= 16) { opts.onDraw(box); return; }
      drawn.style.display = "none";
      if (opts.onClick && s) opts.onClick({ x: Math.round(s[0]), y: Math.round(s[1]) });
    });
  }
  return wrap;
}

// ------------------------------------------------------------------------------------------------ 1. camera
function cameraStep() {
  const roles = S.bindings.map((b) => b.role);
  if (!roles.includes(S.role) && roles.length) S.role = roles[0];
  const roleSel = el("select", { "aria-label": "Camera" }, (roles.length ? roles : ["main"]).map((r) => {
    const b = S.bindings.find((x) => x.role === r);
    return el("option", { value: r, selected: r === S.role }, r + (b ? "  -  " + b.serial + " (" + b.state + ")" : ""));
  }));
  roleSel.addEventListener("change", () => { S.role = roleSel.value; });
  const paint = el("select", { "aria-label": "Part colour" }, PAINTS.map(([v, t]) => el("option", { value: v, selected: v === S.paint }, t)));
  paint.addEventListener("change", () => { S.paint = paint.value; if (!S.nameTouched) { S.name = defaultName(); const n = $id("qs-name"); if (n) n.value = S.name; } });
  const name = el("input", { id: "qs-name", type: "text", maxlength: "100", value: S.name || defaultName() });
  name.addEventListener("input", () => { S.name = name.value; S.nameTouched = true; });
  const part = el("input", { type: "text", maxlength: "40", placeholder: "optional", value: S.part });
  part.addEventListener("input", () => { S.part = part.value; });
  const noCam = !S.bindings.length ? el("div", { class: "banner warn" }, "No camera is assigned to this station yet. Plug it in, open ",
    el("a", { href: "/cameras" }, "Cameras"), " and press Use for this station on the new camera banner (or Live view, then Use for this role).") : null;
  return card(cardHead(el("h2", {}, "1  Camera"), el("span", { class: "small muted" }, "Fixed camera: put a good part in the holder and check the picture.")),
    noCam,
    el("div", { class: "qs-body" },
      el("div", { class: "stack-s" }, el("img", { id: "qs-live", class: "qs-live", alt: "Live camera picture", hidden: true }),
        el("div", { id: "qs-liveph", class: "qs-liveph" }, el("span", { class: "spinner" }), el("span", {}, "Connecting to the camera...")),
        el("div", { id: "qs-liveinfo", class: "small muted" }, "Connecting to the camera...")),
      el("div", { class: "stack" },
        el("label", { class: "f" }, "Camera", roleSel), el("label", { class: "f" }, "Part", paint),
        el("label", { class: "f" }, "Program name", name), el("label", { class: "f" }, "Part number", part),
        el("div", { class: "small muted" }, "The whole part must be in the picture, sharp, with the Data Matrix label and the date sticker facing the camera. No zoom, no aiming: what you see is what the program gets."))),
    nav(null, button("Next: master pictures", () => go(2), { kind: "primary big" })));
}

function defaultName() {
  const p = PAINTS.find(([v]) => v === S.paint);
  return "RH arch liner - " + (S.paint === "auto" ? "fixed camera" : p[1]);
}

async function tickLive() {
  const img = $id("qs-live"), info = $id("qs-liveinfo");
  if (S.live.stop || !img) { S.live.running = false; return; }
  const serial = serialFor(S.role);
  if (!serial) { info.textContent = ""; livePlaceholder("No camera on role " + S.role + "."); setTimeout(tickLive, 1500); return; }
  if (!can("technician")) { info.textContent = "The live picture needs the Technician role (Sign in, top right)."; S.live.running = false; return; }
  try {
    const res = await fetch("/api/cameras/live/" + encodeURIComponent(serial) + ".jpg?w=960&t=" + Date.now(), { cache: "no-store", signal: AbortSignal.timeout(4500) });
    if (!res.ok) {
      const b = await res.json().catch(() => ({}));
      info.textContent = "";
      livePlaceholder(b.message || ("No picture from camera " + serial + " (HTTP " + res.status + ")."));
      // TIDYA (QA1 #15 on New part): a camera that sends no picture (lost, held by another program) is asked less
      // often - 2, 4, 8, then every 15 s - instead of a red console line every 2 s; a role refusal stops the loop
      if (res.status === 403) { S.live.running = false; return; }
      S.live.fails = (S.live.fails || 0) + 1;
      setTimeout(tickLive, [2000, 4000, 8000, 15000][Math.min(3, S.live.fails - 1)]);
      return;
    }
    const blob = await res.blob();
    if (img !== $id("qs-live") || serial !== serialFor(S.role)) { setTimeout(tickLive, 0); return; }
    S.live.fails = 0;
    const url = URL.createObjectURL(blob);
    img.onload = () => { if (S.live.url) URL.revokeObjectURL(S.live.url); S.live.url = url; };
    img.src = url;
    img.hidden = false;
    const ph = $id("qs-liveph");
    if (ph) ph.hidden = true;
    info.textContent = "Live: " + serial + "  -  " + (res.headers.get("X-Frame-Size") || "");
  } catch (err) { info.textContent = ""; livePlaceholder("No live picture: " + (err.message || err)); }
  setTimeout(tickLive, 300);
}

// No picture (camera missing, not bound, unplugged): a clean placeholder that says what to do, never a broken image.
function livePlaceholder(why) {
  const img = $id("qs-live"), ph = $id("qs-liveph");
  if (img) img.hidden = true;
  if (!ph) return;
  ph.hidden = false;
  const key = why;
  if (ph.dataset.why === key) return;               // polled every 2 s: do not rebuild the same text
  ph.dataset.why = key;
  ph.replaceChildren(el("strong", {}, "No live picture"), el("span", {}, why),
    el("ol", { class: "qs-liveph-do" }, el("li", {}, "Plug the camera into the USB port."),
      el("li", {}, "Open ", el("a", { href: "/cameras" }, "Cameras"), " and press Use for this station."),
      el("li", {}, "Come back here: the picture shows up by itself.")));
}

function startLive() { if (S.live.running || S.step !== 1) return; S.live.running = true; tickLive(); }

// ------------------------------------------------------------------------------------------------ 2. master images
async function checkReadability() {
  if (!S.images.length) { S.read = null; return; }
  S.busy = "read"; render();
  try {
    S.read = await api("POST", "/api/quick-setup/readability", { image_ids: S.images, region: S.region }, { quiet: true });
  } catch (err) { S.read = { error: String(err.message || err) }; }
  S.busy = ""; render();
}

function verdictRow(name, item) {
  const v = (item && item.verdict) || "unknown";
  return el("div", { class: "qs-row" }, el("span", { class: "qs-verdict " + (VERDICT[v] || "none") }, name + ": " + (WORD[v] || v)),
    el("span", {}, (item && item.message) || ""));
}

function readCard() {
  if (S.busy === "read") return el("div", { class: "qs-busy" }, el("span", { class: "spinner" }), " Checking what the camera can read...");
  if (!S.read) return null;
  if (S.read.error) return el("div", { class: "banner ng" }, S.read.error);
  const first = S.read.items[0];
  if (!first) return null;
  const tone = first.overall === "good" ? "ok" : first.can_work ? "warn" : "ng";
  const head = first.overall === "good" ? "This camera position can read the part." : first.can_work ?
    "This camera position can work, but it is marginal." : "This camera position cannot read the part.";
  const others = S.read.items.slice(1).map((it, i) => el("div", { class: "small muted" }, "Picture " + (i + 2) + ": code " +
    (WORD[it.code.verdict] || it.code.verdict) + (it.code.module_px ? " (" + fmtNum(it.code.module_px, 1) + " px)" : "") + ", sticker " +
    (WORD[it.sticker.verdict] || it.sticker.verdict) + ", focus " + (WORD[it.focus.verdict] || it.focus.verdict)));
  return el("div", { class: "stack-s" },
    el("div", { class: "banner " + tone }, el("div", {}, el("div", { class: "b-title" }, head),
      el("div", { class: "small" }, "Picture 1, " + first.image_size[0] + " x " + first.image_size[1] + " px."))),
    el("div", { class: "qs-read" }, verdictRow("Code", first.code), verdictRow("Sticker", first.sticker), verdictRow("Focus", first.focus),
      verdictRow("Exposure", first.exposure)), others);
}

function readBoxes() {
  const it = S.read && S.read.items && S.read.items[0];
  if (!it) return [];
  const out = [];
  const bx = (b, cls, label) => b && out.push({ x: b[0], y: b[1], w: b[2] - b[0], h: b[3] - b[1], cls, label });
  bx(it.code.label_box, "code", "Data Matrix" + (it.code.module_px ? " " + fmtNum(it.code.module_px, 1) + " px/module" : ""));
  bx(it.sticker.box, "sticker", "Sticker" + (it.sticker.print_px ? " " + fmtNum(it.sticker.print_px, 0) + " px print" : ""));
  return out;
}

function mastersStep() {
  const count = el("input", { type: "number", min: "1", max: "8", value: "3", style: { width: "5em" }, "aria-label": "Number of pictures" });
  const cap = button("Take pictures", async (e, b) => {
    const r = await act(b, () => api("POST", "/api/library/capture", { collection: slug(S.name) + "-ok", role: S.role,
      count: Number(count.value) || 3, interval_ms: 400, label: "ok", note: "good part - quick setup of " + (S.name || "part") }),
      (x) => x.items.length + " pictures saved in the library");
    if (r) { S.images = r.items.map((i) => i.id); resetSetup(); checkReadability(); }
  }, { kind: "primary big", disabled: !can("technician"), why: needRole("technician") });
  const colSel = el("select", { "aria-label": "Library collection" }, el("option", { value: "" }, "or pick pictures from the library..."),
    S.cols.map((c) => el("option", { value: c.id }, c.id + " (" + (c.count ?? "?") + ")")));
  const useLib = button("Use", async (e, b) => {
    if (!colSel.value) { toast("Pick a collection first.", "warn"); return; }
    const r = await act(b, () => api("GET", "/api/library/images?collection=" + encodeURIComponent(colSel.value), undefined, { quiet: true }));
    if (!r) return;
    const items = (r.items || []).filter((i) => i.label !== "ng").slice(0, 4);
    if (!items.length) { toast("That collection has no good-part pictures.", "warn"); return; }
    S.images = items.map((i) => i.id); resetSetup(); checkReadability();
  });
  const thumbs = S.images.length ? el("div", { class: "qs-thumbs" }, S.images.map((id) => el("div", { class: "qs-thumb" },
    el("img", { src: thumbUrl(id), alt: "Master picture", title: id }),
    button("\u00d7", () => { S.images = S.images.filter((x) => x !== id); resetSetup(); checkReadability(); }, { why: "Remove this picture" })))) : null;
  return card(cardHead(el("h2", {}, "2  Master images"), el("span", { class: "small muted" }, "Two or three pictures of one good part, lifted out and put back between pictures.")),
    el("div", { class: "qs-body" },
      el("div", { class: "stack-s" }, S.images.length ? picture(imgUrl(S.images[0]), readBoxes(), { alt: "Master picture 1 with the code and sticker found" }) :
        el("div", { class: "muted" }, "No pictures yet."), thumbs),
      el("div", { class: "stack" },
        el("div", { class: "row gap-s wrap" }, el("label", { class: "f" }, "Pictures", count), cap,
          helpTip("Why several?", "Pictures are saved without compression in the library (collection ", el("b", {}, slug(S.name) + "-ok"),
            "). Two or three placements of the same good part let the recipe teach the part position, the paint and the clips on more than one picture.")),
        el("div", { class: "row gap-s wrap" }, colSel, useLib),
        readCard())),
    nav(button("Back", () => go(1)), button("Next: part position", () => go(3), { kind: "primary big", disabled: !S.images.length, why: "Take or pick pictures first." })));
}

function resetSetup() { S.orientation = null; S.setup = null; S.tests = null; S.saved = null; S.sel = null; S.tool = null; S.region = S.region || null; }

// ------------------------------------------------------------------------------------------------ 3. part position
function positionStep() {
  const size = S.read && S.read.items && S.read.items[0] ? S.read.items[0].image_size : null;
  const boxes = [];
  if (S.region) boxes.push({ ...S.region, cls: "part", label: "Part" });
  const cw = size ? Math.max(24, Math.round(0.04 * (S.region ? Math.max(S.region.w, S.region.h) : Math.max(size[0], size[1])))) : 48;
  S.clips.forEach((c, i) => boxes.push({ x: c.x - cw / 2, y: c.y - cw * 0.425, w: cw, h: cw * 0.85, cls: "clip", label: "Clip " + (i + 1) }));
  for (const site of (S.orientation?.sites || [])) {
    boxes.push({ x: site.xy[0] - site.radius, y: site.xy[1] - site.radius,
      w: 2 * site.radius, h: 2 * site.radius, cls: "ok", label: site.id });
  }
  const pic = picture(imgUrl(S.images[0]), boxes, { size, alt: "Master picture: draw the part box, click the clips",
    onDraw: S.mark === "part" ? (b) => { S.region = b; S.orientation = null; resetSetupKeepRegion(); render(); } : null,
    onClick: S.mark === "clips" ? (p) => { if (S.clips.length >= 8) { toast("At most 8 clips.", "warn"); return; } S.clips.push(p); resetSetupKeepRegion(); render(); } : null });
  const seg = el("div", { class: "seg", role: "group", "aria-label": "What to mark" },
    el("button", { type: "button", "aria-pressed": String(S.mark === "part"), onclick: () => { S.mark = "part"; render(); } }, "Part box"),
    el("button", { type: "button", "aria-pressed": String(S.mark === "clips"), onclick: () => { S.mark = "clips"; render(); } }, "Clips"));
  const status = el("div", { id: "qs-build", class: "qs-busy" });
  const verify = el("input", { type: "checkbox", checked: S.verifyOrientation, onchange: (e) => {
    S.verifyOrientation = e.target.checked; S.orientation = null; resetSetupKeepRegion(); render();
  } });
  const review = button("Review orientation view", (e, b) => act(b, async () => {
    const image = S.images[0], region = S.region;
    const result = await api("POST", "/api/quick-setup/orientation", { image_id: image, region });
    if (S.images[0] === image && S.region === region && S.verifyOrientation) {
      S.orientation = result; render();
    }
  }), { disabled: !S.verifyOrientation || !can("engineer") });
  const build = button(S.setup ? "Build again" : "Build the program", async (e, b) => {
    const t0 = performance.now();
    const tick = setInterval(() => { status.textContent = "Reading the code, finding the sticker, teaching the part and the clips... " + Math.round((performance.now() - t0) / 1000) + " s"; }, 500);
    try {
      const r = await act(b, () => api("POST", "/api/quick-setup", { image_ids: S.images, region: S.region, clips: S.clips, paint: S.paint,
        name: S.name, camera_serial: serialFor(S.role), verify_orientation: S.verifyOrientation }));
      if (r) { S.setup = r; S.orientation = r.report.orientation_training || null; S.tests = null; S.saved = null; S.tool = null; S.step = 4; render(); }
    } finally { clearInterval(tick); status.textContent = ""; }
  }, { kind: "primary big", disabled: !can("engineer"), why: needRole("engineer") });
  return card(cardHead(el("h2", {}, "Teach position"), el("span", { class: "small muted" }, "Drag a box around the part. Then click each spring clip.")),
    el("div", { class: "qs-body" },
      el("div", { class: "stack-s" }, pic),
      el("div", { class: "stack" }, seg,
        el("label", { class: "row gap-s" }, verify, "Prove hand and orientation (no CAD needed)"),
        review,
        S.orientation ? el("div", { class: "banner ok", role: "status" },
          S.orientation.sites.length + " fixed landmarks visible. View ready for teaching, not qualified for release.") :
          S.verifyOrientation ? el("div", { class: "small muted" }, "Show the entire part with a margin and keep the fixed mounting holes in focus.") : null,
        el("div", { class: "small" }, S.region ? "Part box: " + S.region.w + " x " + S.region.h + " px." : "No part box: the whole picture is used."),
        el("div", { class: "stack-s" }, el("b", {}, S.clips.length + " clip" + (S.clips.length === 1 ? "" : "s")),
          S.clips.map((c, i) => el("div", { class: "row gap-s" }, el("span", { class: "mono small" }, "Clip " + (i + 1) + " at " + c.x + ", " + c.y),
            button("Remove", () => { S.clips.splice(i, 1); resetSetupKeepRegion(); render(); })))),
        el("div", { class: "small muted" }, "The program reads the Data Matrix wherever it is on the part, checks the paint against it, reads the date sticker and counts a clip at each spot you click."),
        build, status)),
    nav(button("Back", () => go(2)), S.setup ? button("Next: checks", () => go(4), { kind: "primary big" }) : null));
}

function resetSetupKeepRegion() { S.setup = null; S.tests = null; S.saved = null; }

// ------------------------------------------------------------------------------------------------ 4. checks
function toolBoxes(selected) {
  const boxes = (S.setup && S.setup.boxes) || {};
  const tools = (S.setup && S.setup.program.tools) || [];
  return tools.filter((t) => boxes[t.id] && t.enabled && t.id !== "image_quality").map((t) => ({ ...boxes[t.id],
    cls: (t.id === "locator" ? "part" : t.id.startsWith("clip") ? "clip" : t.id.startsWith("dm") ? "code" : t.id.startsWith("sticker") ? "sticker" : "") +
      (t.id === selected ? " sel" : ""), label: t.id === selected || t.id === "locator" ? t.name : "" }));
}

function found(t) {
  const v = t.values || {};
  if (t.id === "dm_code") return v.text || "";
  if (t.id === "part_colour") return v.L !== undefined ? "L " + fmtNum(v.L, 1) + "  a " + fmtNum(v.a, 1) + "  b " + fmtNum(v.b, 1) : "";
  if (t.id === "sticker_date") return v.latest || v.text || v.texts || "";
  if (t.id === "locator") return v.score !== undefined ? "score " + fmtNum(v.score, 2) : "";
  if (t.id.startsWith("clip_")) return v.count !== undefined ? "count " + v.count : "";
  if (t.id === "image_quality") return v.focus !== undefined ? "focus " + fmtNum(v.focus, 0) + ", mean " + fmtNum(v.mean, 0) : "";
  if (v.count !== undefined) return "found " + v.count;
  return "";
}

async function setEnabled(id, on) {
  const r = await api("POST", "/api/quick-setup/" + S.setup.setup_id + "/tool/" + encodeURIComponent(id), { enabled: on }).catch(() => null);
  if (r) { S.setup = r; S.tests = null; render(); }
}

function checksStep() {
  const rep = S.setup.report, facts = rep.facts || {};
  const tools = rep.tools || [];
  const list = el("div", { class: "qs-checks" }, tools.map((t) => {
    const required = S.setup.program.tools.some((spec) => spec.id === t.id && spec.required);
    const chk = el("input", { type: "checkbox", checked: t.enabled, disabled: required,
      "aria-label": required ? t.name + " (required)" : "Use " + t.name });
    chk.addEventListener("click", (e) => e.stopPropagation());
    chk.addEventListener("change", () => setEnabled(t.id, chk.checked));
    const ok = t.ok === t.n;
    return el("div", { class: "qs-check" + (S.tool === t.id ? " sel" : ""), onclick: () => { S.tool = S.tool === t.id ? null : t.id; render(); } },
      chk, el("div", {}, el("div", { class: "qs-what" }, t.name, required ? " · Required" : ""), el("div", { class: "small muted" }, t.what),
        el("div", { class: "qs-found" }, found(t)), !ok && t.message ? el("div", { class: "small" }, t.message) : null),
      el("span", { class: "badge " + (!t.enabled ? "" : ok ? "ok" : "ng") }, t.enabled ? t.ok + "/" + t.n + " OK" : "off"));
  }));
  const warns = rep.warnings || [];
  return card(cardHead(el("h2", {}, "4  Checks"), el("span", { class: "small muted" }, "Click a check to see its box. Required checks cannot be switched off.")),
    el("div", { class: "qs-body" },
      el("div", { class: "stack-s" }, picture(viewUrl(S.setup.image_ids[0]), S.tool ? toolBoxes(S.tool) : [], { size: S.setup.image_size, alt: "Master 1 with the checks" }),
        el("dl", { class: "qs-facts" },
          el("dt", {}, "Data Matrix"), el("dd", {}, facts.dm_text || "not read"),
          el("dt", {}, "Paint"), el("dd", {}, facts.paint ? facts.paint + " (" + facts.paint_code + ")" : "not known"),
          el("dt", {}, "Code size"), el("dd", {}, facts.module_px ? fmtNum(facts.module_px, 1) + " px per module" : "-"),
          el("dt", {}, "Date sticker"), el("dd", {}, (facts.sticker_text || (facts.sticker_box ? "found" : "not found")) +
            (facts.sticker_print_px ? ", print " + fmtNum(facts.sticker_print_px, 0) + " px" : "") +
            (facts.sticker_mode ? ", " + ({ finder: "found anywhere on the part", fixed_area: "read near its master spot", labels_area: "read near its master spot" }[facts.sticker_mode] || facts.sticker_mode) : "")))),
      el("div", { class: "stack-s" },
        el("div", { class: "banner " + (rep.all_ok ? "ok" : "warn") }, el("div", {}, el("div", { class: "b-title" },
          rep.all_ok ? "Every check passes on every master." : "Some checks do not pass on the masters yet."),
          el("div", { class: "small" }, (S.setup.program.tools.length) + " checks, about " + fmtNum(rep.cycle_ms || 0, 0) + " ms per part."))),
        warns.length ? el("div", { class: "banner warn" }, el("ul", {}, warns.map((w) => el("li", {}, w)))) : null,
        list)),
    nav(button("Back", () => go(3)), button("Next: test", () => go(5), { kind: "primary big" })));
}

// ------------------------------------------------------------------------------------------------ 5. test
async function runTest() {
  if (!S.setup) return;
  S.busy = "test"; render();
  try {
    const r = await api("POST", "/api/quick-setup/" + S.setup.setup_id + "/test", { image_ids: S.extra });
    S.tests = r.results;
    if (S.toolAuto) { S.tool = null; S.toolAuto = false; }      // follow the first failing check of the picture
    if (!S.sel || !S.tests.find((x) => x.image_id === S.sel)) {
      const bad = S.tests.find((x) => !x.ok);
      S.sel = (bad || S.tests[0]).image_id;
    }
  } catch (err) { toast(String(err.message || err), "ng"); }
  S.busy = ""; render();
}

async function applyFix(body, what) {
  const t0 = performance.now();
  S.busy = "fix"; render();
  try {
    const r = await api("POST", "/api/quick-setup/" + S.setup.setup_id + "/tool/" + encodeURIComponent(S.tool), body);
    S.setup = r; S.draw = null;
    toast(what + " (" + fmtNum((performance.now() - t0) / 1000, 1) + " s)", "ok");
    S.busy = ""; await runTest();
  } catch (err) { toast(String(err.message || err), "ng"); S.busy = ""; render(); }
}

function fixPanel() {
  const tools = S.setup.program.tools;
  if (!S.tool) {
    const sel = S.tests && S.tests.find((x) => x.image_id === S.sel);
    S.tool = sel && sel.first_fail && sel.first_fail.id ? sel.first_fail.id : tools[0].id;
    S.toolAuto = true;
  }
  const t = tools.find((x) => x.id === S.tool) || tools[0];
  const pick = el("select", { "aria-label": "Check to fix" }, tools.map((x) => el("option", { value: x.id, selected: x.id === t.id }, x.name)));
  pick.addEventListener("change", () => { S.tool = pick.value; S.toolAuto = false; S.draw = null; render(); });
  if (t.required) return el("div", { class: "stack-s" }, pick,
    el("p", { class: "small muted" }, "This check is required. Return to Teach position to rebuild it from a better view."));
  const box = S.setup.boxes[t.id];
  const follows = t.fixture === "dm_find" || t.fixture === "sticker_find";
  const drawPic = picture(viewUrl(S.setup.image_ids[0], 1280), [...(box ? [{ ...box, cls: "sel", label: t.name }] : []), ...(S.draw ? [{ ...S.draw, cls: "new", label: "new box" }] : [])],
    { size: S.setup.image_size, alt: "Master 1: draw the new box", onDraw: (b) => { S.draw = b; render(); } });
  const rows = Object.entries(t.limits || {}).map(([name, lim]) => {
    const lo = el("input", { type: "number", step: "any", value: lim.lo ?? "", "aria-label": name + " low limit" });
    const hi = el("input", { type: "number", step: "any", value: lim.hi ?? "", "aria-label": name + " high limit" });
    lo.dataset.name = name; hi.dataset.name = name; lo.dataset.k = "lo"; hi.dataset.k = "hi";
    return [el("span", { class: "mono small" }, name + (lim.unit ? " (" + lim.unit + ")" : "")), lo, hi];
  });
  const limBox = el("div", { class: "qs-limits" }, el("b", { class: "small" }, "Limit"), el("b", { class: "small" }, "low"), el("b", { class: "small" }, "high"), ...rows.flat());
  const saveLim = button("Apply limits", () => {
    const limits = {};
    limBox.querySelectorAll("input").forEach((i) => { const n = i.dataset.name; limits[n] = limits[n] || {}; limits[n][i.dataset.k] = i.value === "" ? null : Number(i.value); });
    applyFix({ limits }, "Limits changed");
  }, { disabled: !rows.length || S.busy === "fix" });
  return el("div", { class: "stack-s" },
    el("div", { class: "row gap-s wrap" }, el("b", {}, "Quick fix"), pick),
    el("div", { class: "small muted" }, follows ? "This box follows what its finder found: drawing changes only its size." : "Draw the new box on master 1 (any size, anywhere on the picture)."),
    drawPic,
    el("div", { class: "row gap-s wrap" },
      button("Apply the new box", () => applyFix({ roi: S.draw }, "Box moved"), { kind: "primary", disabled: !S.draw || S.busy === "fix", why: "Draw a box first." }),
      button("Re-teach on the masters", async (e, b) => {
        const r = await act(b, () => api("POST", "/api/quick-setup/" + S.setup.setup_id + "/reteach", {}), "Re-taught on the masters");
        if (r) { S.setup = r; runTest(); }
      }),
      S.sel && !S.setup.image_ids.includes(S.sel) ? button("Use this picture as a master", async (e, b) => {
        const r = await act(b, () => api("POST", "/api/quick-setup/" + S.setup.setup_id + "/reteach", { add_image_ids: [S.sel] }), "Added as a master and re-taught");
        if (r) { S.setup = r; S.extra = S.extra.filter((x) => x !== S.sel); runTest(); }
      }) : null),
    rows.length ? limBox : el("div", { class: "small muted" }, "This check has no limits to adjust."), rows.length ? saveLim : null);
}

function testStep() {
  const colSel = el("select", { "aria-label": "More pictures from the library" }, el("option", { value: "" }, "add pictures from the library..."),
    S.cols.map((c) => el("option", { value: c.id }, c.id + " (" + (c.count ?? "?") + ")")));
  const add = button("Add", async (e, b) => {
    if (!colSel.value) return;
    const r = await act(b, () => api("GET", "/api/library/images?collection=" + encodeURIComponent(colSel.value), undefined, { quiet: true }));
    if (!r) return;
    const ids = (r.items || []).map((i) => i.id).filter((i) => !S.setup.image_ids.includes(i));
    S.extra = [...new Set([...S.extra, ...ids])].slice(0, 20);
    runTest();
  });
  const res = S.tests || [];
  const nOk = res.filter((r) => r.ok).length;
  const tiles = el("div", { class: "qs-tiles" }, res.map((r) => el("button", { type: "button", class: "qs-tile " + (r.ok ? "ok" : "ng") + (r.image_id === S.sel ? " sel" : ""),
    onclick: () => { S.sel = r.image_id; S.tool = null; S.toolAuto = false; S.draw = null; render(); } },
    el("img", { src: thumbUrl(r.image_id), alt: (r.master ? "Master" : "Test picture") + " " + r.image_id }),
    el("div", { class: "row gap-s" }, el("span", { class: "qs-judge " + (r.ok ? "ok" : "ng") }, r.ok ? "OK" : "NG"), el("span", { class: "small muted" }, r.master ? "master" : "test")),
    el("div", { class: "qs-fail" }, r.ok ? fmtNum(r.time_ms, 0) + " ms" : (r.first_fail ? r.first_fail.name + ": " + (r.first_fail.message || "") : r.total)))));
  const cur = res.find((r) => r.image_id === S.sel);
  const big = cur ? el("div", { class: "stack-s" },
    el("div", { class: "row gap-s wrap" }, el("span", { class: "qs-big " + (cur.ok ? "ok" : "ng") }, cur.ok ? "OK" : "NG"),
      el("span", {}, cur.ok ? "All checks pass." : (cur.first_fail ? el("span", {}, el("b", {}, cur.first_fail.name), ": " + (cur.first_fail.message || "")) : cur.total))),
    cur.total === "NOT_EVALUATED" && !cur.tools.length ? null : picture(viewUrl(cur.image_id), [], { size: S.setup.image_size, alt: "Test picture with the checks" })) : null;
  return card(cardHead(el("h2", {}, "Verify on saved images"), el("span", { class: "small muted" }, "The program on every master and on any library picture. Fix here without leaving the flow.")),
    el("div", { class: "row gap-s wrap", style: { marginBottom: "10px" } },
      el("span", { class: "badge " + (res.length && nOk === res.length ? "ok" : res.length ? "ng" : "") }, res.length ? nOk + " / " + res.length + " OK" : "not run"),
      button(S.busy === "test" ? "Testing..." : "Run the test again", () => runTest(), { kind: "primary", disabled: S.busy === "test" }), colSel, add,
      S.busy ? el("span", { class: "qs-busy" }, el("span", { class: "spinner" }), " working...") : null),
    tiles,
    el("div", { class: "qs-body", style: { marginTop: "12px" } }, big || el("div", { class: "muted" }, "Pick a picture."), fixPanel()),
    nav(button("Back", () => go(4)), button("Next: release workflow", () => go(6), { kind: "primary big", disabled: !S.tests })));
}

// ------------------------------------------------------------------------------------------------ 6. save & run
function saveStep() {
  const used = new Set(S.programs.map((p) => p.number));
  let free = S.setup.program.number || 1;
  while (used.has(free) && (!S.saved || S.saved.number !== free)) free++;
  const num = el("input", { type: "number", min: "1", max: "65535", value: String(S.number || (S.saved && S.saved.number) || free), style: { width: "8em" } });
  num.addEventListener("input", () => { S.number = Number(num.value) || null; });
  const name = el("input", { type: "text", maxlength: "120", value: S.name || S.setup.program.name });
  name.addEventListener("input", () => { S.name = name.value; });
  const res = S.tests || [];
  const nOk = res.filter((r) => r.ok).length;
  const save = async (b, run) => {
    // night 2 QA: a program that fails its own masters judges every good part NG - say so before it goes on trial
    const badMasters = res.filter((r) => r.master && !r.ok);
    if (badMasters.length && !(await confirmBox("Masters fail",
      "The program fails on " + badMasters.length + " of " + res.filter((r) => r.master).length + " master pictures (" +
      [...new Set(badMasters.map((r) => (r.first_fail && r.first_fail.name) || r.total))].join(", ") + "). " +
      "Good parts will come out NG until that check is fixed in step 5 before release. Save this as a bench draft anyway?", "Save anyway"))) return;
    // A trial runs in Test mode only (the station refuses it in Production): offer the switch first, never silently.
    const st = await api("GET", "/api/station/status", undefined, { quiet: true }).catch(() => null);
    if (st && st.mode && st.mode !== "test") {
      if (!(await confirmBox("Switch to Test mode", "The station is in Production. The new program runs on trial in Test mode only: " +
        "results are TEST and never release a part. Switch the station to Test mode now?", "Switch to Test mode"))) return;
      const m = await act(b, () => api("POST", "/api/station/mode", { mode: "test" }), "Station in Test mode");
      if (!m) return;
      window.dispatchEvent(new CustomEvent("clcv:station", { detail: m }));
    }
    const r = await act(b, () => api("POST", "/api/quick-setup/" + S.setup.setup_id + "/save", { number: Number(num.value), name: name.value,
      part_numbers: S.part && S.part.trim() ? [S.part.trim()] : [], trial: true }),
      (x) => "Program " + progRev(x.saved.number, x.saved.revision) + " saved" + (x.saved.trial.set ? " and on trial" : ""));
    if (!r) return;
    S.saved = r.saved;
    if (run && r.saved.trial && r.saved.trial.set) location.href = r.run_url || "/run";
    else render();                                    // not on trial: stay and show why (the banner below)
  };
  return card(cardHead(el("h2", {}, "Save draft for bench trial"), el("span", { class: "small muted" }, "Saved as a draft and put on trial on this station (Test mode). Quality approves later.")),
    el("div", { class: "qs-body" },
      el("div", { class: "stack" },
        el("label", { class: "f" }, "Program number (the PLC selects it by this number)", num),
        el("label", { class: "f" }, "Program name", name),
        el("div", { class: "row gap-s wrap" },
          button("Save", (e, b) => save(b, false), { kind: "big", disabled: !can("engineer"), why: needRole("engineer") }),
          button("Save & run", (e, b) => save(b, true), { kind: "primary big", disabled: !can("engineer"), why: needRole("engineer") })),
        S.saved ? el("div", { class: "banner " + (S.saved.trial.set ? "ok" : "warn") }, el("div", {}, el("div", { class: "b-title" },
          "Program " + progRev(S.saved.number, S.saved.revision) + " saved as a draft."),
          S.saved.trial.set ? "It is on trial: the Run page shows its results (TEST)." : "Not on trial: " + (S.saved.trial.why || ""),
          el("div", { class: "row gap-s wrap", style: { marginTop: "8px" } }, el("a", { class: "btn primary", href: "/run" }, "Open Run"),
            el("a", { class: "btn", href: "/programs/" + S.saved.number + "/studio?rev=" + S.saved.revision }, "Open verification and approval in Studio")))) : null),
      el("div", { class: "stack-s" },
        el("div", { class: "banner " + (res.length && nOk === res.length ? "ok" : "warn") }, el("div", {}, el("div", { class: "b-title" },
          res.length ? "Test: " + nOk + " of " + res.length + " pictures OK." : "Not tested yet."),
          res.length && nOk !== res.length ? "NG pictures must be bad parts. A good part that fails needs a fix in step 5." : "")),
        el("ol", { class: "small muted" },
          el("li", {}, "Save & run opens the Run page: trigger on the real camera, results are TEST."),
          el("li", {}, "Make each defect on a real part (clip off, sticker missing, wrong colour), capture it labelled NG and check it fails."),
          el("li", {}, "Verify in Studio, Quality approves, then activate for Production.")))),
    nav(button("Back", () => go(5)), null));
}

// ------------------------------------------------------------------------------------------------ page
function render() {
  const lock = !can("engineer") ? el("div", { class: "next-step" }, el("div", { class: "grow" }, el("div", { class: "b-title" }, "Setting up a part needs the Engineer role"),
    "You can watch the camera; building and saving programs need an engineer."), button("Sign in", () => signIn("engineer"), { kind: "primary" })) : null;
  const body = { 1: cameraStep, 2: mastersStep, 3: positionStep, 4: checksStep, 5: testStep, 6: saveStep }[S.step];
  mount(root, lock, stepBar(), body());
  startLive();
}

async function load() {
  try {
    const [b, p, c] = await Promise.all([api("GET", "/api/cameras/bindings", undefined, { quiet: true }).catch(() => ({ items: [] })),
      api("GET", "/api/programs", undefined, { quiet: true }).catch(() => ({ items: [] })),
      api("GET", "/api/library/collections", undefined, { quiet: true }).catch(() => ({ items: [] }))]);
    S.bindings = (b.items || []).filter((x) => x.serial);
    S.programs = p.items || [];
    S.cols = (c.items || []).filter((x) => (x.count ?? 1) > 0);
    S.name = defaultName();
    const q = new URLSearchParams(location.search);
    if (q.get("setup")) {
      S.setup = await api("GET", "/api/quick-setup/" + encodeURIComponent(q.get("setup")), undefined, { quiet: true });
      S.images = S.setup.image_ids; S.region = S.setup.region ? { x: S.setup.region[0], y: S.setup.region[1], w: S.setup.region[2] - S.setup.region[0], h: S.setup.region[3] - S.setup.region[1] } : null;
      S.clips = (S.setup.clips || []).map((c) => ({ x: c.x, y: c.y }));
      S.name = S.setup.program.name; S.paint = S.setup.paint || "auto";
      S.extra = (q.get("extra") || "").split(",").filter(Boolean);
      S.sel = q.get("sel") || null;
      S.tool = q.get("tool") || null;
      if ((S.setup.tests || []).length) S.tests = S.setup.tests;     // the last test run of this setup
    } else if (q.get("images")) {
      S.images = q.get("images").split(",").filter(Boolean).slice(0, 8);
    }
    if (q.get("region")) { const [x, y, w, h] = q.get("region").split(",").map(Number); S.region = { x, y, w, h }; }
    if (q.get("clips")) S.clips = q.get("clips").split(";").map((s) => s.split(",").map(Number)).map(([x, y]) => ({ x, y }));
    if (q.get("paint")) S.paint = q.get("paint");
    const want = Number(q.get("step") || 1);
    S.step = reachable(want) ? want : 1;
    render();
    if (S.images.length && S.step <= 3) checkReadability();
    if (S.step === 5) runTest();
  } catch (err) { mount(root, errorBox(err, load)); }
}
window.addEventListener("pagehide", () => { S.live.stop = true; });
load();
