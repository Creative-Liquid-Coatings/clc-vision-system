---
id: tool.edge.width
title: Edge width / gap
kind: tool
tip: Measures the distance between two edges: a gap, a flush line or the width of a strip.
keywords: gap, width, flush, distance, caliper, measure
---
Finds a pair of edges along its rectangle (the first and the second step) and reports the distance between them in mm, plus where each one is.

## When to use it
- Gap between two parts, width of a rib, a slot or a strip of paint.
- Draw the rectangle across both edges, the arrow pointing from the first edge to the second.

## Parameters
### polarity_start
tip: Step direction of the first edge along +x: rising, falling or either.
- For a dark gap in a bright part: falling (into the gap).

### polarity_end
tip: Step direction of the second edge along +x.
- For a dark gap in a bright part: rising (out of the gap).

### select
tip: Which pair counts: the strongest pair, or the outermost edges.

### min_contrast
tip: Smallest step height (grey levels) that counts as an edge.
- Typical: 10-30. Too high: an edge is missed; too low: noise is taken.

### sigma_px
tip: Smoothing (pixels) along the rectangle before looking for edges.
- Typical: 1-2. Higher for grainy surfaces; too high merges a narrow gap.

## Common problems
- **Width is 0 or missing**: the second edge is outside the rectangle; make it longer.
- **mm look wrong**: check the camera role's scale (px/mm) in the program settings.
