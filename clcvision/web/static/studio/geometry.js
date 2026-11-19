// Pose2D and ROI maths mirroring clcvision/model/geometry.py exactly.
// Conventions: image x right, y down, origin at the CENTRE of the top-left pixel (pixel-centred);
// angles clockwise-positive on screen; Pose2D maps part millimetres -> image pixels:
//   p_img = scale * R(theta) * p_mm + t,   R(theta) = [[cos, -sin], [sin, cos]].
// /static/selftest.html checks these functions against vectors generated from the Python implementation,
// so ROI editing in the browser and judging in the engine agree to the last pixel.

export const DEG = Math.PI / 180;

export class Pose2D {
  constructor(x, y, theta, scale) {
    this.x = Number(x); this.y = Number(y); this.theta = Number(theta); this.scale = Number(scale);
  }

  // Image frame expressed in millimetres from the top-left pixel centre.
  static identity(pxPerMm = 1) { return new Pose2D(0, 0, 0, pxPerMm); }

  // JSON form produced by Pose2D.to_dict(): {x, y, theta_deg, px_per_mm}.
  static fromDict(d) { return new Pose2D(d.x, d.y, d.theta_deg * DEG, d.px_per_mm); }

  toDict() { return { x: this.x, y: this.y, theta_deg: this.theta / DEG, px_per_mm: this.scale }; }

  matrix() {
    const c = Math.cos(this.theta), s = Math.sin(this.theta);
    return [[this.scale * c, -this.scale * s, this.x], [this.scale * s, this.scale * c, this.y]];
  }

  // pts: [[x_mm, y_mm], ...] -> [[x_px, y_px], ...]
  apply(pts) {
    const m = this.matrix();
    return pts.map((p) => [m[0][0] * p[0] + m[0][1] * p[1] + m[0][2], m[1][0] * p[0] + m[1][1] * p[1] + m[1][2]]);
  }

  // pts: [[x_px, y_px], ...] -> [[x_mm, y_mm], ...]
  inverseApply(pts) {
    const c = Math.cos(this.theta), s = Math.sin(this.theta);
    return pts.map((p) => {
      const dx = p[0] - this.x, dy = p[1] - this.y;
      return [(dx * c + dy * s) / this.scale, (-dx * s + dy * c) / this.scale];
    });
  }

  // Image pose of a sub-frame placed at (x, y, theta) in this part frame (same scale).
  compose(lx, ly, ltheta = 0) {
    const o = this.apply([[lx, ly]])[0];
    return new Pose2D(o[0], o[1], this.theta + ltheta, this.scale);
  }
}

// RectROI.corners_mm: centre, size, clockwise angle in degrees -> 4 corners (TL, TR, BR, BL before rotation).
export function rectCorners(cx, cy, w, h, angleDeg) {
  const a = angleDeg * DEG, c = Math.cos(a), s = Math.sin(a), hw = w / 2, hh = h / 2;
  return [[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]].map((p) => [p[0] * c - p[1] * s + cx, p[0] * s + p[1] * c + cy]);
}

// CircleROI polygon (numpy linspace(0, 2pi, n, endpoint=False) => a_i = i * (2pi / n)).
export function circlePoints(cx, cy, r, n = 72) {
  const step = (2 * Math.PI) / n, out = [];
  for (let i = 0; i < n; i++) out.push([cx + r * Math.cos(i * step), cy + r * Math.sin(i * step)]);
  return out;
}

// ROISpec.to_geometry().polygon_px(pose)
export function roiPolygonPx(roi, pose, n = 72) {
  if (roi.shape === "circle") return pose.apply(circlePoints(roi.cx, roi.cy, roi.r, n));
  if (roi.shape === "polygon") return pose.apply(roi.points || []);
  return pose.apply(rectCorners(roi.cx, roi.cy, roi.w, roi.h, roi.angle_deg || 0));
}

export function normAngle(a) {
  let v = ((a + 180) % 360 + 360) % 360 - 180;
  if (v === -180) v = 180;
  return v;
}

export function roundTo(v, digits) {
  const f = Math.pow(10, digits);
  const r = Math.round(v * f) / f;
  return r === 0 ? 0 : r;            // no "-0" in program JSON
}

// Editing representation in image pixels. A similarity pose keeps a rect a rect:
// centre -> pose.apply(centre), size * scale, angle + theta.
export function roiToPx(roi, pose) {
  if (roi.shape === "polygon") return { shape: "polygon", points: pose.apply(roi.points || []) };
  const c = pose.apply([[roi.cx || 0, roi.cy || 0]])[0];
  if (roi.shape === "circle") return { shape: "circle", cx: c[0], cy: c[1], r: (roi.r || 0) * pose.scale };
  return { shape: "rect", cx: c[0], cy: c[1], w: (roi.w || 0) * pose.scale, h: (roi.h || 0) * pose.scale,
           angle: (roi.angle_deg || 0) + pose.theta / DEG };
}

// Inverse of roiToPx: a complete ROISpec dict in part millimetres (unused fields reset to defaults).
export function roiFromPx(g, pose, digits = 4) {
  const base = { shape: g.shape, cx: 0, cy: 0, w: 0, h: 0, angle_deg: 0, r: 0, points: [] };
  if (g.shape === "polygon") {
    base.points = pose.inverseApply(g.points).map((p) => [roundTo(p[0], digits), roundTo(p[1], digits)]);
    return base;
  }
  const c = pose.inverseApply([[g.cx, g.cy]])[0];
  base.cx = roundTo(c[0], digits);
  base.cy = roundTo(c[1], digits);
  if (g.shape === "circle") {
    base.r = roundTo(g.r / pose.scale, digits);
    return base;
  }
  base.w = roundTo(g.w / pose.scale, digits);
  base.h = roundTo(g.h / pose.scale, digits);
  base.angle_deg = roundTo(normAngle(g.angle - pose.theta / DEG), 3);
  return base;
}

// Outline of a px editing shape (rect corners, circle polygon, polygon points).
export function pxOutline(g, n = 72) {
  if (g.shape === "circle") return circlePoints(g.cx, g.cy, g.r, n);
  if (g.shape === "polygon") return g.points;
  return rectCorners(g.cx, g.cy, g.w, g.h, g.angle);
}

// Point in a px rect's local frame (x along the rect's width axis).
export function toRectLocal(g, p) {
  const a = g.angle * DEG, c = Math.cos(a), s = Math.sin(a), dx = p[0] - g.cx, dy = p[1] - g.cy;
  return [dx * c + dy * s, -dx * s + dy * c];
}

export function fromRectLocal(g, l) {
  const a = g.angle * DEG, c = Math.cos(a), s = Math.sin(a);
  return [g.cx + l[0] * c - l[1] * s, g.cy + l[0] * s + l[1] * c];
}

export function pointInPolygon(p, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const a = poly[i], b = poly[j];
    if ((a[1] > p[1]) !== (b[1] > p[1]) && p[0] < ((b[0] - a[0]) * (p[1] - a[1])) / (b[1] - a[1]) + a[0]) inside = !inside;
  }
  return inside;
}

export function pointInShape(g, p) {
  if (g.shape === "circle") return Math.hypot(p[0] - g.cx, p[1] - g.cy) <= g.r;
  if (g.shape === "polygon") return pointInPolygon(p, g.points);
  const l = toRectLocal(g, p);
  return Math.abs(l[0]) <= g.w / 2 && Math.abs(l[1]) <= g.h / 2;
}

export function centroid(points) {
  if (!points.length) return [0, 0];
  let sx = 0, sy = 0;
  for (const p of points) { sx += p[0]; sy += p[1]; }
  return [sx / points.length, sy / points.length];
}
