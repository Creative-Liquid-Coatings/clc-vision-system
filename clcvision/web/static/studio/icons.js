// Setting navigator helpers (controller-style pass, lane SETUP, 2026-11-25): tool numbers (T001 = check 1 in program order,
// the same number the PLC check map uses), the add-tool palette groups with one-line plain descriptions, and a small
// inline SVG icon per tool type (drawn here, no external artwork; strokes use currentColor so they follow the theme).
import { svgEl } from "/static/js/common.js";

// T001 ... T999: 1-based position in program.tools (Res.CheckStatus[n-1], FailMask bit n-1, FirstFailCheck n).
export function toolNo(i) { return "T" + String(i + 1).padStart(3, "0"); }

// Palette groups in setting order. Engine categories map onto them; an unknown category gets its own group at the end.
export const GROUPS = [
  { key: "position", label: "Position adjustment", cats: ["locate"], desc: "Find the part first; the other tools follow it." },
  { key: "presence", label: "Presence / Area", cats: ["presence"], desc: "Is it there? How much? How many?" },
  { key: "measure", label: "Measure", cats: ["measure"], desc: "Edges, widths, gaps and holes." },
  { key: "read", label: "Read", cats: ["identify"], desc: "Codes and printed text." },
  { key: "colour", label: "Colour", cats: ["color"], desc: "Paint and colour checks." },
  { key: "quality", label: "Image quality", cats: ["quality"], desc: "Stop when the picture is not good enough." },
  { key: "defect", label: "Defect / compare", cats: ["defect"], desc: "Scratches, spots and stains; compare with good parts or the drawing." },
];

export function groupOf(category) {
  const c = String(category || "").toLowerCase();
  return GROUPS.find((g) => g.cats.includes(c)) || null;
}

// One plain line per known tool type; the engine's own description is the fallback (and the tooltip).
export const PLAIN = {
  "locate.pattern": "Finds the taught part shape; other tools follow it.",
  "locate.blob": "Finds the part by its biggest bright or dark area.",
  "locate.cad": "Finds the part from its drawing (LH / RH).",
  "presence.area": "Counts bright, dark or colour pixels: is it there?",
  "presence.blob_count": "Counts spots of a size: clips, holes, inserts.",
  "presence.pattern_count": "Counts copies of a taught shape (clips, fasteners).",
  "edge.position": "Where is the edge? Position in mm.",
  "edge.width": "Distance between two edges: gap or width.",
  "measure.circle": "Hole or circle: diameter, centre, roundness.",
  "code.find": "Finds a code label; the reader can follow it.",
  "code.read": "Reads a 1-D / 2-D code and checks its text.",
  "code.summary": "Lists every code on the part and counts them.",
  "text.read": "Reads printed text (OCR), e.g. a date.",
  "label.read": "Reads a part label (print + code) and checks part number, hand and colour name.",
  "color.paint": "Names the paint colour.",
  "color.id": "Which taught colour is this?",
  "color.area": "How much of the area has the reference colour.",
  "quality.image": "Stops when the picture is too dark, too bright or blurred.",
  "compare.template": "Compares with good parts: stains, marks, missing print.",
  "surface.scratch": "Finds scratches: thin, long light or dark marks (no teaching).",
  "surface.spots": "Finds spots, dirt and stains on the surface (no teaching).",
  "surface.variation": "Learns the surface from OK parts and marks anything different.",
  "inspect.silhouette": "Outline against the drawing: short shot or flash.",
};

export function plainText(info) { return PLAIN[info.type] || info.description || ""; }

// Icon shapes on a 20 x 20 grid (stroke only).
const SHAPES = {
  locate: [["circle", { cx: 10, cy: 10, r: 5.5 }], ["path", { d: "M10 1.5v4M10 14.5v4M1.5 10h4M14.5 10h4" }], ["circle", { cx: 10, cy: 10, r: 1.2 }]],
  cad: [["path", { d: "M3 15l4-10h6l4 10z" }], ["path", { d: "M1.5 18.5h17", "stroke-dasharray": "2 2" }]],
  presence: [["rect", { x: 3, y: 3, width: 14, height: 14, rx: 1.5 }], ["circle", { cx: 7.5, cy: 7.5, r: 1.6 }], ["circle", { cx: 12.5, cy: 12.5, r: 1.6 }], ["circle", { cx: 12.5, cy: 7.5, r: 1.6 }]],
  area: [["rect", { x: 3, y: 3, width: 14, height: 14, rx: 1.5 }], ["path", { d: "M3 12l4-3 4 4 6-5" }]],
  measure: [["path", { d: "M3 5v10M17 5v10" }], ["path", { d: "M5 10h10M5 10l2.5-2M5 10l2.5 2M15 10l-2.5-2M15 10l-2.5 2" }]],
  edge: [["path", { d: "M10 2.5v15" }], ["path", { d: "M3 6h4M3 10h4M3 14h4", "stroke-dasharray": "1.5 1.5" }], ["path", { d: "M13 7l2 3-2 3" }]],
  circle: [["circle", { cx: 10, cy: 10, r: 6.5 }], ["path", { d: "M3.5 10h13" }]],
  code: [["rect", { x: 3, y: 3, width: 14, height: 14 }], ["path", { d: "M6 6h3v3H6zM11 11h3v3h-3zM11 6h3M6 14h3M6 11h1.5" }]],
  text: [["path", { d: "M4 16l4.5-12h1L14 16M5.8 11.5h6.4" }], ["path", { d: "M15.5 5v11" }]],
  colour: [["path", { d: "M10 2.5c3 4 5 6.6 5 9a5 5 0 0 1-10 0c0-2.4 2-5 5-9z" }]],
  quality: [["circle", { cx: 10, cy: 10, r: 3.2 }], ["path", { d: "M10 2v2.5M10 15.5V18M2 10h2.5M15.5 10H18M4.3 4.3l1.8 1.8M13.9 13.9l1.8 1.8M4.3 15.7l1.8-1.8M13.9 6.1l1.8-1.8" }]],
  defect: [["rect", { x: 2.5, y: 4, width: 7, height: 12, rx: 1 }], ["rect", { x: 10.5, y: 4, width: 7, height: 12, rx: 1 }], ["path", { d: "M13 8.5l2.5 3M15.5 8.5l-2.5 3" }]],
  // QA2: the defect tools used to share the compare icon; one picture per check so the palette can be scanned
  scratch: [["rect", { x: 2.5, y: 2.5, width: 15, height: 15, rx: 1.5 }], ["path", { d: "M5.5 14.5l9-9M8 15l6-6" }]],
  spots: [["rect", { x: 2.5, y: 2.5, width: 15, height: 15, rx: 1.5 }], ["circle", { cx: 7, cy: 7.5, r: 1.6 }], ["circle", { cx: 12.5, cy: 11, r: 2.2 }], ["circle", { cx: 7.5, cy: 13.5, r: 0.9 }]],
  variation: [["rect", { x: 2.5, y: 2.5, width: 15, height: 15, rx: 1.5 }], ["path", { d: "M4.5 8c2-2 3.5 2 5.5 0s3.5 2 5.5 0M4.5 12.5c2-2 3.5 2 5.5 0" }], ["circle", { cx: 14, cy: 13, r: 1.6 }]],
  silhouette: [["path", { d: "M4 15V6l4-2.5h4.5L16 7v8z" }], ["path", { d: "M2.5 16.5V5l5-3.5h6L17.5 6v10.5z", "stroke-dasharray": "1.6 1.6" }]],
  other: [["rect", { x: 3.5, y: 3.5, width: 13, height: 13, rx: 2 }], ["path", { d: "M7 10h6M10 7v6" }]],
};

function shapeKey(type, category) {
  const t = String(type || "");
  if (t === "locate.cad") return "cad";
  if (t === "presence.area") return "area";
  if (t === "color.area") return "colour";
  if (t === "edge.position") return "edge";
  if (t === "measure.circle") return "circle";
  if (t.startsWith("code.")) return "code";
  if (t.startsWith("text.")) return "text";
  if (t === "surface.scratch") return "scratch";
  if (t === "surface.spots") return "spots";
  if (t === "surface.variation") return "variation";
  if (t === "inspect.silhouette") return "silhouette";
  const g = groupOf(category);
  return { position: "locate", presence: "presence", measure: "measure", read: "code", colour: "colour", quality: "quality", defect: "defect" }[g && g.key] || "other";
}

export function toolIcon(type, category, title) {
  const kids = (SHAPES[shapeKey(type, category)] || SHAPES.other).map(([tag, a]) => svgEl(tag, a));
  return svgEl("svg", { class: "tl-icon", viewBox: "0 0 20 20", width: 20, height: 20, fill: "none", stroke: "currentColor",
    "stroke-width": 1.5, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", focusable: "false" },
    title ? svgEl("title", {}, title) : null, kids);
}
