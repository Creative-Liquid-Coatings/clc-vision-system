// Image library: collections, lazy thumbnail grid, upload, OK/NG labels, "Use in Studio".
import { el, api, badge, toast, fmtTime, progNo } from "/static/js/common.js";
import { can, needRole, empty, errorBox, mount, card, button, act, loading, dialog, confirmBox } from "/static/js/ui.js";

const root = document.getElementById("root");
let cols = [];
let current = new URLSearchParams(location.search).get("collection") || "";
let labelFilter = "";
let activeProgram = null;
const grid = el("div", { id: "lib-grid" });
const colBox = el("div", { class: "collections", role: "group", "aria-label": "Collections" });

function labelBadge(l) { return l === "ok" ? badge("OK") : l === "ng" ? badge("NG") : el("span", { class: "badge s-idle" }, "unlabelled"); }

async function setLabel(item, label, btn) {
  const r = await act(btn, () => api("POST", "/api/library/images/" + encodeURIComponent(item.id) + "/label", { label }), "Label of " + item.id + ": " + (label || "cleared"));
  if (r) { item.label = r.label; loadImages(); }
}

// Lane TIDYA (QA3-A #7): a wrong upload can be deleted (engineer and above, confirm, audited). The server refuses a
// picture a program still uses (and names the programs) and the read-only collections (legacy import, evidence, challenge).
const READ_ONLY = new Set(["legacy", "evidence", "challenge"]);
async function deleteImage(item, btn) {
  const name = item.filename || item.id;
  if (!(await confirmBox("Delete picture", "Delete '" + name + "' from the Library? Programs that use it are checked first. " +
    "The file is kept in the Library's _deleted folder on the station PC, so IT can bring it back.", "Delete"))) return;
  const r = await act(btn, () => api("DELETE", "/api/library/images/" + encodeURIComponent(item.id)), "Deleted " + name);
  if (r) { await loadCollections(); loadImages(); }
}

function thumb(item) {
  const tech = can("technician");
  const kind = (cols.find((c) => c.id === item.collection) || {}).kind || "upload";
  const del = READ_ONLY.has(kind) ? null : button("Delete", (e, b) => deleteImage(item, b),
    { kind: "danger", disabled: !can("engineer"), why: needRole("engineer"), title: "Delete this picture from the Library" });
  const lb = (text, label) => button(text, (e, b) => setLabel(item, label, b), { disabled: !tech || item.label === label, why: !tech ? needRole("technician") : "Already " + (label || "unlabelled") });
  const studio = activeProgram !== null && can("engineer")
    ? el("a", { class: "btn", href: "/programs/" + activeProgram + "/studio?image=" + encodeURIComponent(item.id), title: "Open " + progNo(activeProgram) + " in Studio with this image" }, "Use in Studio")
    : null;
  return el("div", { class: "thumb" },
    el("a", { class: "img", href: "/api/library/images/" + encodeURIComponent(item.id) + ".png", target: "_blank", rel: "noopener", title: "Open full image" },
      el("img", { src: "/api/library/images/" + encodeURIComponent(item.id) + "/thumb.jpg", loading: "lazy", decoding: "async", alt: item.filename || item.id })),
    el("div", { class: "tmeta" },
      el("div", { class: "row gap-s" }, labelBadge(item.label), el("span", { class: "fn", title: item.filename }, item.filename || item.id)),
      el("div", { class: "small muted" }, [Number.isFinite(item.width) && Number.isFinite(item.height) ? item.width + " x " + item.height : "Size not recorded", item.notes || ""].filter(Boolean).join(" - ")),
      el("div", { class: "tact" }, lb("OK", "ok"), lb("NG", "ng"), lb("Clear", ""), studio, del)));
}

async function loadImages() {
  mount(grid, loading());
  const q = new URLSearchParams();
  if (current) q.set("collection", current);
  if (labelFilter) q.set("label", labelFilter);
  try {
    const r = await api("GET", "/api/library/images?" + q.toString(), undefined, { quiet: true });
    const counts = { ok: 0, ng: 0, "": 0 };
    r.items.forEach((i) => { counts[i.label || ""] = (counts[i.label || ""] || 0) + 1; });
    mount(grid, el("div", { class: "small muted", style: { marginBottom: "8px" } }, r.items.length + " image(s)" + (labelFilter ? "" : " - OK " + counts.ok + ", NG " + counts.ng + ", unlabelled " + counts[""])),
      r.items.length ? el("div", { class: "thumbs" }, r.items.map(thumb))
        : empty("No images here yet.", can("technician") ? "Use Capture from camera or Upload images (top right), or capture evidence from the Run screen." : "A technician can upload images."));
  } catch (err) { mount(grid, errorBox(err, loadImages)); }
}

function renderCollections() {
  mount(colBox, [{ id: "", label: "All images", count: cols.reduce((a, c) => a + (c.count || 0), 0), kind: "" }].concat(cols).map((c) =>
    el("button", { type: "button", "aria-pressed": String(c.id === current), onclick: () => { current = c.id; history.replaceState(null, "", c.id ? "?collection=" + encodeURIComponent(c.id) : "/library"); renderCollections(); loadImages(); } },
      el("span", {}, c.label, c.kind ? el("div", { class: "small muted" }, c.kind) : null), el("span", { class: "muted" }, c.count))));
}

function uploadForm(close) {
  const tech = can("technician");
  // no "required": the browser's own bubble did not show in every browser, so "Upload" seemed to do nothing (QA3-A #17)
  const files = el("input", { type: "file", name: "files", multiple: true, accept: "image/png,image/bmp,image/tiff,image/jpeg" });
  const col = el("select", { name: "collection" }, ["uploads"].concat(cols.map((c) => c.id).filter((x) => x !== "uploads")).map((c) => el("option", { value: c }, c)));
  const label = el("select", { name: "label" }, el("option", { value: "" }, "no label"), el("option", { value: "ok" }, "OK"), el("option", { value: "ng" }, "NG"));
  const submit = el("button", { class: "btn primary", type: "submit", disabled: tech ? null : true, title: tech ? null : needRole("technician") }, "Upload");
  const form = el("form", { class: "col gap-s" }, el("label", { class: "f" }, "Images", files), el("label", { class: "f" }, "Collection", col), el("label", { class: "f" }, "Label", label), submit);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!files.files.length) { toast("Choose one or more image files first.", "warn"); return; }
    const fd = new FormData();
    for (const f of files.files) fd.append("files", f);
    fd.append("collection", col.value); fd.append("label", label.value);
    const r = await act(submit, () => api("POST", "/api/library/upload", fd), (x) => x.items.length + " image(s) added to " + col.value);
    if (r) { form.reset(); if (close) close(); await loadCollections(); loadImages(); }
  });
  return form;
}

function captureForm(close) {
  const tech = can("technician");
  const list = el("datalist", { id: "lib-cols" }, cols.map((c) => el("option", { value: c.id })));
  const col = el("input", { type: "text", list: "lib-cols", value: current || "", placeholder: "e.g. part-1-ok", required: true });
  const role = el("input", { type: "text", value: "main", size: "8" });
  const count = el("input", { type: "number", min: "1", max: "50", value: "5", style: { width: "5em" } });
  const label = el("select", {}, el("option", { value: "" }, "no label"), el("option", { value: "ok" }, "OK"), el("option", { value: "ng" }, "NG"));
  const note = el("input", { type: "text", placeholder: "e.g. clip 3 removed", maxlength: "200" });
  const go = button("Capture", async (e, b) => {
    if (!col.value.trim()) { toast("Enter a collection name first.", "warn"); return; }
    const r = await act(b, () => api("POST", "/api/library/capture", { collection: col.value.trim(), role: role.value.trim() || "main",
      count: Number(count.value) || 1, interval_ms: 400, label: label.value, note: note.value }), (x) => x.items.length + " image(s) captured into " + col.value.trim());
    if (r) { current = r.items.length ? r.items[0].collection : current; if (close) close(); await loadCollections(); loadImages(); }
  }, { kind: "primary", disabled: !tech, why: needRole("technician") });
  go.id = "lib-capture-go";
  return el("div", { class: "col gap-s" }, list,
    el("label", { class: "f" }, "Collection (new or existing)", col),
    el("div", { class: "row gap-s wrap" }, el("label", { class: "f" }, "Station role", role), el("label", { class: "f" }, "Images", count)),
    el("label", { class: "f" }, "Label", label), el("label", { class: "f" }, "Note", note),
    go, el("div", { class: "small muted" }, "Fresh frames from the camera bound to the role, saved as lossless PNG. Capture several good parts as OK, then make each defect and capture it as NG."));
}

// Capture and Upload open from the page head (top right): visible without scrolling at 1366x768 (night pass).
function formDialog(title, make) {
  let dlg = null;
  dlg = dialog(title, make(() => { if (dlg) dlg.close(); }), []);
  const first = dlg.querySelector(".dlg-body input");
  if (first) first.focus();
}

function headActions() {
  const tech = can("technician");
  const cap = button("Capture from camera", () => formDialog("Capture from camera", captureForm), { kind: "primary", disabled: !tech, why: needRole("technician") });
  cap.id = "lib-capture";
  const up = button("Upload images", () => formDialog("Upload images", uploadForm), { disabled: !tech, why: needRole("technician") });
  up.id = "lib-upload";
  mount("page-actions", cap, up);
}

async function loadCollections() {
  cols = (await api("GET", "/api/library/collections", undefined, { quiet: true })).items;
  renderCollections();
}

async function start() {
  try {
    await loadCollections();
    const st = window.clcvStatus || await api("GET", "/api/station/status", undefined, { quiet: true }).catch(() => null);
    activeProgram = st && st.active_program ? st.active_program.number : null;
  } catch (err) { mount(root, errorBox(err, start)); return; }
  const seg = el("div", { class: "seg", role: "group", "aria-label": "Label filter" }, [["", "All"], ["ok", "OK"], ["ng", "NG"], ["unlabelled", "Unlabelled"]].map(([v, t]) => {
    const b = el("button", { type: "button", "aria-pressed": String(v === labelFilter) }, t);
    b.addEventListener("click", () => { labelFilter = v; seg.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); loadImages(); });
    return b;
  }));
  headActions();
  mount(root, el("div", { class: "lib-grid" },
    el("div", { class: "stack" }, card("Collections", colBox)),
    el("div", { class: "stack" }, el("div", { class: "row wrap" }, seg, el("span", { class: "small muted" }, "Click a thumbnail for the full-resolution PNG.")), grid)));
  loadImages();
}
start();
