// Program Studio entry point: loads the program and the engine catalogue, wires the panes together, re-runs the
// unsaved program after every edit (debounced, single-flight) and drives save / verify / approve / activate.
import { api, el, toast } from "/static/js/common.js";
import { S, on, emit, canonical, setProgram, markSaved, isDirty, undo, redo, select, canEdit, permission, updatePoses } from "./store.js";
import { StudioCanvas } from "./canvas.js";
import { renderToolList, renderProps, renderPropsLive, deleteTool } from "./tools.js";
import { renderResults } from "./results.js";
import { LibraryPane, imageUrl } from "./library.js";
import { openDialog, confirmDialog, settingsDialog, teachDialog, diffDialog, reportDialog } from "./dialogs.js";
import { initScan } from "./scan.js";
import { renderSteps, renderStepPanel, renderJudge, renderTestRun, setStep, leftTab, initNavigator, initialStep } from "./navigator.js";
import { explain, helpTip, signIn } from "/static/js/ui.js";

const RUN_DEBOUNCE_MS = 350;
const STATE_CLASS = { draft: "s-idle", verified: "s-info", approved: "s-ok", active: "s-ok", retired: "s-idle" };
const APPROVAL_FIELDS = ["number", "revision", "state", "author", "approved_by", "approved_at"];
const $ = (id) => document.getElementById(id);

let canvas = null;
let library = null;
let runTimer = 0;
let runAgain = false;
let leaving = false;

function metaOf(d) {
  return { sha256: d.sha256, signature: d.signature, signature_text: d.signature_text, revisions: d.revisions,
    permissions: d.permissions, problems: d.problems };
}

function blankProgram() {
  return { number: S.boot.next_number, revision: 1, name: "New program", part_numbers: [], variants: {},
    cameras: [{ role: "main", imaging_class: "", features: {}, strobe: {}, nominal_mm_per_px: null }],
    tools: [], expressions: {}, challenge_parts: [], max_cycle_ms: 1500, resources: { regression: { ok: [], ng: [] }, options: { fast_locator: true } },
    state: "draft", author: S.boot.user.name, approved_by: null, approved_at: null, notes: "", revision_note: "" };
}

// ------------------------------------------------------------------------------------------ revision bar
// Night UI2: a refused action stays tappable and says why (toast), or offers the sign-in when a higher role would
// unlock it - same behaviour as the locked buttons on the other pages. lifecycle() still re-checks before any request.
function gate(btn, name, blocked) {
  const p = permission(name);
  const why = blocked || (p.ok ? "" : p.why || "Not allowed.");
  explain(btn, why);
  btn.title = why;
}

function renderRevbar() {
  const p = S.program;
  if (!p) return;
  const m = S.meta;
  const dirty = isDirty();
  $("rv-number").textContent = "No." + String(p.number).padStart(3, "0");
  $("rv-name").textContent = p.name;
  $("rv-name").title = p.name + (p.part_numbers.length ? " - part numbers " + p.part_numbers.join(", ") : "");
  const revs = m ? m.revisions : [{ revision: p.revision, state: "new" }];
  const revSel = $("rv-rev");
  revSel.replaceChildren(...revs.map((r) => el("option", { value: String(r.revision) }, r.revision + " " + r.state)));
  revSel.value = String(p.revision);
  revSel.disabled = !m || revs.length < 2;
  $("rv-state").replaceChildren(el("span", { class: "badge " + (STATE_CLASS[p.state] || "s-idle"),
    title: p.approved_by ? "approved by " + p.approved_by + (p.approved_at ? " at " + p.approved_at : "") : "author " + (p.author || "-") },
    (S.isNew ? "NEW " : "") + p.state.toUpperCase()));
  const sig = $("rv-sig");
  sig.textContent = m && !S.isNew ? m.signature_text : "16#--------";
  sig.style.fontStyle = dirty ? "italic" : "";
  sig.title = dirty ? "Signature of the saved revision; it changes when you save." : "PLC program signature: first 4 bytes of the SHA-256 of the program content (approval metadata excluded).";
  $("rv-dirty").hidden = !dirty;
  const probs = (S.run && S.run.problems) || (m && m.problems) || { errors: [], warnings: [] };
  const n = probs.errors.length + probs.warnings.length;
  $("rv-problems").replaceChildren(n ? el("button", { class: "badge " + (probs.errors.length ? "s-ng" : "s-warn"), type: "button",
    style: { cursor: "pointer" }, title: probs.errors.concat(probs.warnings).join("\n"),
    onclick: () => openDialog("Program problems", el("div", { class: "col" },
      probs.errors.map((x) => el("div", { class: "banner ng small" }, x)), probs.warnings.map((x) => el("div", { class: "banner warn small" }, x)))) },
    [probs.errors.length ? probs.errors.length + " error(s)" : "", probs.warnings.length ? probs.warnings.length + " warning(s)" : ""].filter(Boolean).join(", ")) : "");
  const save = $("btn-save");
  const nextRev = m && m.revisions.length ? Math.max(...m.revisions.map((r) => r.revision)) + 1 : p.revision + 1;
  save.textContent = !S.isNew && p.state !== "draft" ? "Save as rev " + nextRev : "Save draft";
  explain(save, !canEdit() ? permission("save").why : dirty ? "" : "No unsaved changes.");
  save.title = !canEdit() ? permission("save").why : dirty ? "Save draft (Ctrl+S)" : "No unsaved changes";
  const blocked = S.isNew ? "Save the new program first." : dirty ? "Save the draft first: this acts on the saved revision." : "";
  gate($("btn-verify"), "verify", blocked);
  gate($("btn-approve"), "approve", blocked);
  gate($("btn-activate"), "activate", blocked);
  $("btn-undo").disabled = !S.undo.length || !canEdit();
  $("btn-redo").disabled = !S.redo.length || !canEdit();
  const diff = $("btn-diff");
  const noDiff = !m || m.revisions.length < 2;
  explain(diff, noDiff ? (S.isNew ? "Save the new program first: there is nothing to compare yet." : "Only one revision so far: nothing to compare.") : "");
  diff.title = noDiff ? diff.dataset.why : "Compare this revision with an earlier one";
  // lane TUNE: "Set limits from good results" (engineer and above) - opens its own page for this revision
  const lim = $("btn-limits");
  const rank = ["operator", "technician", "engineer", "quality", "admin"].indexOf(S.boot.user.role);
  explain(lim, S.isNew ? "Save the new program first: it has no results yet." : rank < 2 ? "Setting limits from results needs the engineer role." : "");
  lim.title = lim.dataset.why || "Set limits from good results: propose limits from the results of good parts and save them as a new draft revision";
}

// Night UI2: each notice is one short line; the full text sits behind its "?" (at 1366x768 two full-width banners
// pushed the image down by about 90 px). [kind, short line, full text, optional action]
function renderBanners() {
  const items = [];
  if (!S.boot.engine.run) items.push(["warn", "Engine not loaded: edit and save only",
    "The inspection engine is not loaded on this server: tools can be edited and saved, but not run or taught."]);
  if (S.program && !canEdit()) items.push(["info", "Read-only for " + S.boot.user.role,
    "Read-only: role '" + S.boot.user.role + "' cannot edit programs. Switch user (top right) to an engineer to edit; quality approves.",
    el("button", { class: "btn st-bn-act", type: "button", onclick: () => signIn("engineer", permission("edit").why) }, "Sign in to edit")]);
  if (S.program && !S.isNew && S.program.state !== "draft" && canEdit()) {
    items.push(["info", "r" + S.program.revision + " is " + S.program.state + ": saving creates a new draft",
      "Revision " + S.program.revision + " is " + S.program.state + ". You may edit it: saving creates a new draft revision and leaves this one unchanged."]);
  }
  const ap = permission("approve");
  if (S.meta && !ap.ok && ["quality", "admin"].includes(S.boot.user.role) && /author/.test(ap.why)) {
    items.push(["warn", "You wrote this revision: another person must approve it", ap.why]);
  }
  $("st-banners").replaceChildren(...items.map(([k, short, full, extra]) => el("div", { class: "banner compact st-bn " + k },
    el("span", { class: "st-bn-text", title: full }, short), helpTip("", full), extra || null)));
}

// Setting navigator: the step decides which panels show (navigation only; every panel keeps working in every step).
function applyStep() {
  const n = S.step;
  $("st-results").hidden = n >= 5;
  $("st-judge").hidden = n !== 5;
  $("st-testrun").hidden = n !== 6;
  $("st-props").hidden = n <= 2;
  $("st-steppanel").classList.toggle("big", n <= 2);
}

function renderStepViews() {
  renderSteps($("st-steps"));
  renderStepPanel($("st-steppanel"));
  if (S.step === 5) renderJudge($("st-judge"));
  if (S.step === 6) renderTestRun($("st-testrun"));
}

function renderAll() {
  renderRevbar();
  renderBanners();
  applyStep();
  renderToolList($("st-tools"));
  renderProps($("st-props"));
  renderResults($("st-results"));
  renderStepViews();
}

// ------------------------------------------------------------------------------------------ live run
function scheduleRun(delay = RUN_DEBOUNCE_MS) {
  clearTimeout(runTimer);
  if (!S.boot.engine.run || !S.program || !S.images[S.role]) return;
  runTimer = setTimeout(runNow, delay);
}

async function runNow() {
  if (S.running) { runAgain = true; return; }
  const images = {};
  for (const c of S.program.cameras) if (S.images[c.role]) images[c.role] = S.images[c.role];
  if (!Object.keys(images).length) return;
  S.running = true;
  renderResults($("st-results"));
  try {
    S.run = await api("POST", "/api/studio/run", { program: S.program, images }, { quiet: true });
    S.runError = null;
    updatePoses(S.run);
  } catch (err) {
    S.run = null;
    S.runError = err;
    updatePoses(null);
  } finally {
    S.running = false;
  }
  emit("run", S.run);
  if (runAgain) { runAgain = false; scheduleRun(0); }
}

// ------------------------------------------------------------------------------------------ save + lifecycle
async function save() {
  if (!S.program) return;
  if (!canEdit()) { toast(permission("save").why, "warn"); return; }
  if (!isDirty()) { toast("No unsaved changes.", "info"); return; }
  const sent = canonical(S.program);
  const body = { program: S.program, create: S.isNew, base_sha256: S.meta && !S.isNew ? S.meta.sha256 : null };
  let data;
  try {
    data = await api("POST", "/api/studio/programs", body);
  } catch (err) {
    return;                                  // api() showed the refusal and its corrective action
  }
  const local = S.program;
  const editedMeanwhile = canonical(local) !== sent;
  markSaved(data.program, metaOf(data));
  if (editedMeanwhile) {                     // keep edits made while the request was in flight (now unsaved)
    const keep = JSON.parse(JSON.stringify(local));
    for (const k of APPROVAL_FIELDS) keep[k] = data.program[k];
    S.program = keep;
    emit("program", { label: "edits during save", rerun: true });
  }
  S.boot.mode = "edit";
  S.boot.number = data.program.number;
  S.boot.revision = data.program.revision;
  history.replaceState(null, "", "/programs/" + data.program.number + "/studio?rev=" + data.program.revision + "&step=" + S.step);
  toast("Saved program No." + String(data.program.number).padStart(3, "0") + " revision " + data.program.revision + " (" + data.signature_text + ").", "ok");
}

async function lifecycle(action) {
  const p = S.program;
  if (!p || S.isNew) { toast("Save the program first.", "warn"); return; }
  if (isDirty()) { toast("Save the draft first: " + action + " acts on the saved revision.", "warn"); return; }
  const perm = permission(action);
  if (!perm.ok) { toast(perm.why, "warn"); return; }
  const sig = S.meta.signature_text;
  if (action === "approve" && !(await confirmDialog("Approve revision", "Approve program No." + String(p.number).padStart(3, "0") + " revision " + p.revision + " (" + sig +
      ") for production? The approval is recorded under the name " + S.boot.user.name + ".", "Approve", false))) return;
  if (action === "activate" && !(await confirmDialog("Activate revision", "Make program No." + String(p.number).padStart(3, "0") + " revision " + p.revision + " (" + sig +
      ") the active revision? The station inspects the next parts with it.", "Activate", false))) return;
  let data;
  try {
    data = await api("POST", "/api/studio/programs/" + p.number + "/" + p.revision + "/" + action);
  } catch (err) {
    return;
  }
  markSaved(data.program, metaOf(data));
  toast("Program No." + String(p.number).padStart(3, "0") + " revision " + p.revision + " is now " + data.program.state + ".", "ok");
  if (action === "verify") reportDialog("Verification - program No." + String(p.number).padStart(3, "0") + " revision " + p.revision, data.report);
}

// ------------------------------------------------------------------------------------------ wiring
function isTyping(t) { return !!t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable); }

function wire() {
  for (const b of document.querySelectorAll(".st-tab")) b.addEventListener("click", () => leftTab(b.dataset.tab));
  $("btn-settings").addEventListener("click", () => settingsDialog());
  $("btn-undo").addEventListener("click", () => undo());
  $("btn-redo").addEventListener("click", () => redo());
  $("btn-save").addEventListener("click", () => save());
  $("btn-verify").addEventListener("click", () => lifecycle("verify"));
  $("btn-approve").addEventListener("click", () => lifecycle("approve"));
  $("btn-activate").addEventListener("click", () => lifecycle("activate"));
  $("btn-diff").addEventListener("click", () => { if (S.meta) diffDialog(S.program.number, S.meta.revisions, S.program.revision); });
  $("btn-limits").addEventListener("click", () => {
    if (!S.isNew && S.program && !$("btn-limits").dataset.why) location.href = "/programs/" + S.program.number + "/limits?rev=" + encodeURIComponent(S.program.revision);
  });
  // lane FLASH: "Teach outline from good pictures" (engineer and above, audited server-side) - the outline check
  // learns the part's own outline from this revision's good results and judges flash / short shots against it.
  const tob = el("button", { class: "btn", id: "btn-teach-outline", type: "button",
    title: "Teach outline from good pictures: learn the part's own outline from this revision's good results (flash / short shot against the good part). Saves the draft." }, "Teach outline");
  $("btn-limits").after(tob);
  tob.addEventListener("click", async () => {
    const rank = ["operator", "technician", "engineer", "quality", "admin"].indexOf(S.boot.user.role);
    if (S.isNew || !S.program) return toast("Save the new program first: it has no good results yet.", "warn");
    if (rank < 2) return toast("Teaching the outline needs the engineer role.", "warn");
    if (isDirty()) return toast("Save the draft first: the outline is taught on the saved revision.", "warn");
    if (!(await confirmDialog("Teach outline from good pictures", "Learn the part's own outline from the good results of No." +
      S.program.number + " rev " + S.program.revision + " and save it with the outline check (added if missing)?", "Teach outline"))) return;
    tob.disabled = true;
    try {
      const out = await api("POST", "/api/studio/programs/" + S.program.number + "/teach-outline",
        { revision: S.program.revision, base_sha256: S.meta && S.meta.sha256 });
      const o = out.outline || {};
      toast("Outline taught from " + (o.results || []).length + " good results" + (o.added ? " (outline check added)" : "") + ".", "info");
      location.href = "/programs/" + S.program.number + "/studio?rev=" + encodeURIComponent(out.program.revision);
    } catch (e) { /* api() showed the reason */ } finally { tob.disabled = false; }
  });
  $("rv-rev").addEventListener("change", async (e) => {
    const rev = e.target.value;
    if (!S.program || String(S.program.revision) === rev) return;
    if (isDirty() && !(await confirmDialog("Discard changes", "Open revision " + rev + " and discard your unsaved changes?", "Discard"))) {
      e.target.value = String(S.program.revision);
      return;
    }
    leaving = true;
    location.href = "/programs/" + S.program.number + "/studio?rev=" + encodeURIComponent(rev);
  });
  window.addEventListener("beforeunload", (e) => { if (!leaving && isDirty()) { e.preventDefault(); e.returnValue = ""; } });
  document.addEventListener("keydown", (e) => {
    if (!e.key || $("st-dialog").open || !S.program) return;
    const mod = e.ctrlKey || e.metaKey;
    const k = e.key.toLowerCase();
    if (mod && k === "s") { e.preventDefault(); save(); return; }
    if (isTyping(e.target)) return;
    if (mod && k === "z") { e.preventDefault(); if (e.shiftKey) redo(); else undo(); return; }
    if (mod && k === "y") { e.preventDefault(); redo(); return; }
    if (canvas.handleKey(e)) { e.preventDefault(); return; }
    if (e.key === "Delete" && S.selected) { e.preventDefault(); deleteTool(S.selected); return; }
    if (e.key === "[" || e.key === "]") { e.preventDefault(); library.step(e.key === "]" ? 1 : -1); }
  });

  on("program", (e) => { renderAll(); if (e && e.rerun) scheduleRun(); });
  on("select", (id) => {
    if (id && S.step <= 2) { setStep(4); return; }       // picking a tool opens its settings
    renderToolList($("st-tools")); renderProps($("st-props")); renderResults($("st-results")); renderStepViews();
  });
  on("run", () => { renderToolList($("st-tools")); renderPropsLive($("st-props")); renderResults($("st-results")); renderRevbar(); renderStepViews(); });
  on("step", () => { renderAll(); canvas.render(); });
  on("prop-tab", () => renderProps($("st-props")));
  on("testrun", () => { renderSteps($("st-steps")); if (S.step === 6) { renderTestRun($("st-testrun")); renderStepPanel($("st-steppanel")); } });
  on("image", () => {
    const id = S.images[S.role];
    canvas.setImage(id, imageUrl(id));
    S.run = null;
    S.runError = null;
    updatePoses(null);
    renderResults($("st-results"));
    renderStepViews();
    scheduleRun(0);
  });
  on("role", () => {
    const id = S.images[S.role] || null;
    canvas.setImage(id, id ? imageUrl(id) : "");
    renderAll();
    scheduleRun(0);
  });
  on("teach", (id) => teachDialog(id));
  on("draw", (mode) => { canvas.setMode(mode); $("st-viewport").focus({ preventScroll: true }); });
  on("run-now", () => scheduleRun(0));
  on("verify", () => lifecycle("verify"));
}

function fatal(err) {
  $("rv-name").textContent = S.boot.number ? "Program No." + String(S.boot.number).padStart(3, "0") + " is not available" : "Program Studio";
  $("st-banners").replaceChildren(el("div", { class: "banner ng" }, el("div", {}, el("b", {}, err.message || String(err)), " ",
    err.action || "", " ", el("a", { href: "/programs" }, "Back to the program list"))));
}

async function main() {
  S.boot = JSON.parse($("studio-boot").textContent);
  canvas = new StudioCanvas($("st-viewport"), $("st-canvasbar"));
  library = new LibraryPane($("tab-library"), $("tab-regression"), $("reg-count"));
  initNavigator(library);
  wire();
  initScan(canvas);
  if (S.boot.error) { fatal(S.boot.error); return; }
  try {
    const tt = await api("GET", "/api/studio/tool-types", undefined, { quiet: true });
    S.types = tt.types || [];
  } catch (err) {
    S.types = [];
    toast("The tool catalogue is unavailable: " + err.message, "warn");
  }
  S.typeMap = {};
  for (const t of S.types) S.typeMap[t.type] = t;
  if (S.boot.mode === "new") {
    setProgram(blankProgram(), null, true);
  } else {
    try {
      const q = S.boot.revision ? "?rev=" + encodeURIComponent(S.boot.revision) : "";
      const data = await api("GET", "/api/studio/programs/" + S.boot.number + q, undefined, { quiet: true });
      setProgram(data.program, metaOf(data));
      // QA2 #4 (lane CAM2): a program made on the Inspect page opens on the capture it was made from
      S.sourceImage = data.source_image_id || null;
      // QA3-B #9: reading never copies; the copy into the library is its own (audited, labelled) request
      if (!S.sourceImage && data.source_capture_id && canEdit()) {
        try {
          const got = await api("POST", "/api/studio/programs/" + S.boot.number + "/source-image" + q, undefined, { quiet: true });
          S.sourceImage = got.source_image_id || null;
          if (got.copied) toast("Source picture " + data.source_capture_id + " copied to the library (Inspect captures) for this program.", "info");
        } catch (err) {
          toast("The source picture could not be copied: " + err.message, "warn");
        }
      }
    } catch (err) {
      fatal(err);
      return;
    }
  }
  if (S.program.tools.length) select(S.program.tools[0].id);
  setStep(initialStep(), { quiet: true });
  renderAll();
  await library.load();
  const source = S.sourceImage && S.libraryById && S.libraryById[S.sourceImage] ? S.sourceImage : null;
  const first = source || library.firstImage();
  if (first) library.pick(first);
  if (S.boot.mode === "new") settingsDialog();
}

main().catch((err) => { console.error(err); toast("The studio failed to start: " + err.message, "error"); });
