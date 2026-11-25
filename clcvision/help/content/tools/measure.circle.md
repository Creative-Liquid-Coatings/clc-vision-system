---
id: tool.measure.circle
title: Circle / hole
kind: tool
tip: Fits a circle to the edge of a hole or boss and reports its diameter, centre and roundness.
keywords: hole, circle, diameter, boss, roundness, measure
---
Sends rays out from the window's centre, finds the edge on each ray and fits a circle to the edge points (outliers dropped). Reports diameter and centre in mm, roundness and how many rays hit (coverage).

## When to use it
- Hole diameter, hole position, a boss or a pin.
- Draw a circle window roughly on the hole.

## Parameters
### r_min_mm
tip: Inner search radius in mm; empty uses half the window's radius.

### r_max_mm
tip: Outer search radius in mm; empty uses 1.5 times the window's radius.
- Keep other edges (a nearby hole, the part edge) outside this ring.

### rays
tip: Number of rays around the circle.
- Typical: 72. More is steadier on rough edges, slower.

### polarity
tip: Edge direction going outward: rising (dark to bright), falling or either.
- A dark hole in a bright part: rising.

### min_contrast
tip: Smallest step height (grey levels) that counts as the edge.
- Typical: 10-30.

### sigma_px
tip: Smoothing (pixels) along each ray.
- Typical: 1-2.

### inlier_px
tip: How far (pixels) an edge point may be from the circle and still count.
- Typical: 1-2. Too high: burrs and flash pull the circle.

### min_coverage
tip: Share of rays (percent) that must hit the circle; below it the hole is not measured.
- Typical: 60 %. Lower for holes partly hidden by a clip.

## Common problems
- **Coverage low**: the edge is weak or shadowed; light from below or from the axis.
- **Diameter off by a constant**: check the scale (mm/px) of the camera role.
