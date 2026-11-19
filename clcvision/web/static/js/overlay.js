// SVG overlays drawn from ToolResult.overlays (image px, pixel-centred). SVG pixels are edge-anchored, so the
// group is shifted by half a pixel. Stroke widths are in screen pixels (non-scaling) so lines stay crisp at any zoom.
import { el, svgEl } from "/static/js/common.js";

const COLOR = { ok: "#2ecc40", ng: "#ff3b30", warn: "#ffb300", info: "#4aa3ff" };

function circleParams(p) {
  if (!p.length || p[0].length < 2) return null;
  const [cx, cy] = p[0];
  let r = null;
  if (p[0].length >= 3) r = p[0][2];
  else if (p.length >= 2 && p[1].length === 1) r = p[1][0];
  else if (p.length >= 2) r = Math.hypot(p[1][0] - cx, p[1][1] - cy);
  return r ? [cx, cy, Math.abs(r)] : null;
}

function drawOne(g, o, scale) {
  const c = COLOR[o.style] || COLOR.info;
  const pts = o.points || [];
  const stroke = { fill: "none", stroke: c, "stroke-width": 2, "vector-effect": "non-scaling-stroke" };
  let anchor = pts.length ? pts[0] : null;
  if ((o.kind === "polygon" || o.kind === "polyline" || o.kind === "line") && pts.length >= 2) {
    g.appendChild(svgEl(o.kind === "polygon" ? "polygon" : "polyline", { ...stroke, points: pts.map((q) => q[0] + "," + q[1]).join(" ") }));
    if (o.kind !== "polygon") anchor = pts[pts.length - 1];
  } else if (o.kind === "point") {
    const a = 7 * scale;
    for (const q of pts) g.appendChild(svgEl("path", { ...stroke, d: "M" + (q[0] - a) + " " + q[1] + "h" + 2 * a + "M" + q[0] + " " + (q[1] - a) + "v" + 2 * a }));
  } else if (o.kind === "circle") {
    const cp = circleParams(pts);
    if (cp) { g.appendChild(svgEl("circle", { ...stroke, cx: cp[0], cy: cp[1], r: cp[2] })); anchor = [cp[0] - cp[2], cp[1] - cp[2]]; }
  }
  if (o.label && anchor) {
    g.appendChild(svgEl("text", { x: anchor[0], y: anchor[1] - 5 * scale, fill: c, "font-size": 13 * scale, "stroke-width": 3 * scale }, o.label));
  }
}

// tools: tool views ({tool_id, camera_role, overlays}); only overlays of tools on this camera role are drawn.
export function drawOverlays(svg, tools, role, width, height) {
  svg.replaceChildren();
  svg.setAttribute("viewBox", "0 0 " + width + " " + height);
  const scale = Math.max(width, height) / 900;
  const root = svgEl("g", { transform: "translate(0.5 0.5)" });
  for (const t of tools || []) {
    if (role && t.camera_role && t.camera_role !== role) continue;
    const g = svgEl("g", { class: "tool", "data-tool": t.tool_id });
    for (const o of t.overlays || []) drawOne(g, o, scale);
    root.appendChild(g);
  }
  svg.appendChild(root);
}

export function highlight(container, toolId) {
  container.querySelectorAll("svg.ovl").forEach((svg) => {
    svg.classList.toggle("dim", !!toolId);
    svg.querySelectorAll("g.tool").forEach((g) => g.classList.toggle("hl", g.dataset.tool === toolId));
  });
}

// One evidence image with its overlays; shows a clear message when the stored file is missing.
export function evidenceViewer(image, tools, opts = {}) {
  const svg = svgEl("svg", { class: "ovl", "aria-hidden": "true" });
  const img = el("img", { src: image.image_url, alt: "Evidence image, camera " + image.role, decoding: "async" });
  const box = el("div", { class: "viewer" + (opts.selected ? " sel" : ""), title: opts.title || null }, img, svg,
    opts.label === false ? null : el("span", { class: "vlabel" }, image.role + (image.camera_serial ? " - " + image.camera_serial : "")));
  img.addEventListener("load", () => drawOverlays(svg, tools, image.role, img.naturalWidth, img.naturalHeight));
  img.addEventListener("error", () => box.replaceChildren(el("div", { class: "vmissing" },
    "Evidence image for camera '" + image.role + "' is missing or unreadable. The judgement record is still valid; check the evidence store (Diagnostics > disk).")));
  return box;
}
