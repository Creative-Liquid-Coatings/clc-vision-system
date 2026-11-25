// Studio state: the working copy of the program, undo/redo, dirty tracking, selection and the latest run.
// Every program edit goes through commit() so the undo history, the unsaved-changes guard and the
// debounced auto-run all see the same change.
import { Pose2D } from "./geometry.js";

export const S = {
  boot: null,            // server boot data (studio-boot JSON)
  program: null,         // working copy (Program JSON)
  meta: null,            // {sha256, signature_text, revisions, permissions, problems} of the stored revision
  savedCanon: "",        // canonical JSON of the stored revision (dirty tracking)
  isNew: false,
  types: [],             // engine tool_types()
  typeMap: {},
  selected: null,        // selected tool id
  role: "main",          // camera role shown on the canvas
  images: {},            // role -> library image id used for runs
  imageDims: {},         // role -> {w, h} of the displayed image
  libraryById: {},
  run: null,             // last /api/studio/run payload
  runError: null,
  running: false,
  knownPoses: {},        // locating tool id -> {pose: Pose2D, stale: bool}
  undo: [],
  redo: [],
  // Setting navigator (controller-style pass): current step 1..6 (navigation only, never a lock), the settings tab of the
  // selected tool and the last test run over stored images.
  step: 4,
  propTab: "region",       // region | detection | judgement | output
  testRun: { running: false, rows: [], source: "sets", canon: "", stop: false },
};

export const TOOL_ID_RE = /^[A-Za-z][A-Za-z0-9_.-]{0,39}$/;
const MAX_HISTORY = 200;
const listeners = {};

export function on(evt, fn) { (listeners[evt] = listeners[evt] || []).push(fn); }
export function emit(evt, data) { for (const fn of listeners[evt] || []) fn(data); }

// Key-sorted JSON: dirty tracking must not flag a change when only key order differs.
export function canonical(v) {
  if (Array.isArray(v)) return "[" + v.map(canonical).join(",") + "]";
  if (v && typeof v === "object") {
    return "{" + Object.keys(v).sort().map((k) => JSON.stringify(k) + ":" + canonical(v[k])).join(",") + "}";
  }
  return JSON.stringify(v === undefined ? null : v);
}

export function permission(name) {
  const perms = S.meta ? S.meta.permissions : S.boot.permissions;
  return (perms && perms[name]) || { ok: false, why: "Unknown permission." };
}
export function canEdit() { return !!permission("edit").ok; }
export function isDirty() { return !!S.program && (S.isNew || canonical(S.program) !== S.savedCanon); }

export function setProgram(program, meta, isNew = false) {
  S.program = program;
  S.meta = meta;
  S.isNew = isNew;
  S.savedCanon = isNew ? "" : canonical(program);
  S.undo = [];
  S.redo = [];
  const roles = program.cameras.map((c) => c.role);
  if (!roles.includes(S.role)) S.role = roles[0] || "main";
  if (S.selected && !toolById(S.selected)) S.selected = null;
  emit("program", { label: "load", rerun: true });
}

// After a save or a lifecycle action the stored revision is the working copy again.
export function markSaved(program, meta, rerun = false) {
  S.program = program;
  S.meta = meta;
  S.isNew = false;
  S.savedCanon = canonical(program);
  if (S.selected && !toolById(S.selected)) S.selected = null;
  emit("program", { label: "saved", rerun });
}

export function commit(label, mutate, { rerun = true } = {}) {
  if (!S.program || !canEdit()) return false;
  const before = JSON.stringify(S.program);
  mutate(S.program);
  if (JSON.stringify(S.program) === before) return false;
  S.undo.push(before);
  if (S.undo.length > MAX_HISTORY) S.undo.shift();
  S.redo = [];
  emit("program", { label, rerun });
  return true;
}

function restore(from, to, label) {
  if (!from.length || !canEdit()) return;
  to.push(JSON.stringify(S.program));
  S.program = JSON.parse(from.pop());
  if (S.selected && !toolById(S.selected)) S.selected = null;
  emit("program", { label, rerun: true });
}
export function undo() { restore(S.undo, S.redo, "undo"); }
export function redo() { restore(S.redo, S.undo, "redo"); }

export function toolIndex(id) { return S.program ? S.program.tools.findIndex((t) => t.id === id) : -1; }
export function toolById(id) { return S.program ? S.program.tools.find((t) => t.id === id) || null : null; }
export function selectedTool() { return toolById(S.selected); }
export function select(id) {
  if (S.selected === id) return;
  S.selected = id;
  emit("select", id);
}

// Engine contract default: px/mm = 1 / nominal_mm_per_px when set, else 1 (ROI units are then pixels).
export function pxPerMm(role) {
  const cam = S.program.cameras.find((c) => c.role === role);
  return cam && cam.nominal_mm_per_px > 0 ? 1 / cam.nominal_mm_per_px : 1;
}
export function unitsFor(role) {
  const cam = S.program.cameras.find((c) => c.role === role);
  return cam && cam.nominal_mm_per_px > 0 ? "mm" : "px";
}

// Frame a tool's ROI is expressed in: its fixture's pose from the latest run, or the image frame.
// source: "image" | "fixture" | "stale" (pose from an earlier image) | "unresolved" (fixture never found).
export function frameFor(t) {
  const ppm = pxPerMm(t.camera_role);
  if (!t.fixture) return { pose: Pose2D.identity(ppm), source: "image" };
  const known = S.knownPoses[t.fixture];
  if (known) return { pose: known.pose, source: known.stale ? "stale" : "fixture" };
  return { pose: Pose2D.identity(ppm), source: "unresolved" };
}
export function frameUsable(f) { return f.source === "image" || f.source === "fixture"; }

export function updatePoses(run) {
  const fresh = (run && run.poses) || {};
  for (const id of Object.keys(S.knownPoses)) if (!(id in fresh)) S.knownPoses[id].stale = true;
  for (const [id, d] of Object.entries(fresh)) S.knownPoses[id] = { pose: Pose2D.fromDict(d), stale: false };
}

export function resultFor(id) { return S.run ? S.run.tools.find((r) => r.tool_id === id) || null : null; }

export function typeInfo(type) {
  return S.typeMap[type] || { type, label: type, category: "Unknown", params: [], values: [], unknown: true };
}
// The engine catalogue says whether a type provides a pose; the name heuristic only covers types without a schema.
export function isLocatorType(info) {
  if (typeof info.provides_pose === "boolean") return info.provides_pose;
  return /^(locate|fixture|align)/i.test(info.type || "") || /locat|position|align|fixture/i.test(info.category || "");
}
export function isLocator(t) { return isLocatorType(typeInfo(t.type)) || !!S.knownPoses[t.id]; }

export function sampleId(s) { return typeof s === "string" ? s : (s && Object.values(s)[0]) || ""; }
export function regression() {
  const r = (S.program && S.program.resources && S.program.resources.regression) || {};
  return { ok: Array.isArray(r.ok) ? r.ok : [], ng: Array.isArray(r.ng) ? r.ng : [] };
}
export function regressionLabel(imageId) {
  const r = regression();
  if (r.ok.some((s) => sampleId(s) === imageId)) return "ok";
  if (r.ng.some((s) => sampleId(s) === imageId)) return "ng";
  return "";
}
// An image is in at most one set; label "" removes it.
export function setRegression(imageId, label) {
  return commit(label ? "mark " + label.toUpperCase() : "unmark image", (p) => {
    p.resources = p.resources || {};
    const r = p.resources.regression && typeof p.resources.regression === "object" ? p.resources.regression : {};
    const ok = (Array.isArray(r.ok) ? r.ok : []).filter((s) => sampleId(s) !== imageId);
    const ng = (Array.isArray(r.ng) ? r.ng : []).filter((s) => sampleId(s) !== imageId);
    if (label === "ok") ok.push(imageId);
    if (label === "ng") ng.push(imageId);
    p.resources.regression = { ...r, ok, ng };
  }, { rerun: false });
}

export function uniqueToolId(base) {
  const clean = String(base || "tool").toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "") || "tool";
  const stem = (/^[a-z]/.test(clean) ? clean : "t_" + clean).slice(0, 34);
  const ids = new Set(S.program.tools.map((t) => t.id));
  if (!ids.has(stem)) return stem;
  for (let i = 2; ; i++) if (!ids.has(stem + "_" + i)) return stem + "_" + i;
}
