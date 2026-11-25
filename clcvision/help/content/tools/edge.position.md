---
id: tool.edge.position
title: Edge position
kind: tool
tip: Finds one edge along its rectangle and reports where it is, in millimetres.
keywords: edge, position, caliper, measure, flush, step
---
Looks along the long axis of its (rotatable) rectangle for a step from dark to bright or bright to dark and reports its position in mm from the start of the rectangle, with the step height (contrast).

## When to use it
- Check that an edge, a tab or a trim line is in the right place.
- Measure the distance between two edges with [Edge width / gap](help:tool.edge.width) instead.
- Draw the rectangle across the edge: the arrow (+x) points along the search direction.

## Parameters
### polarity
tip: The direction of the step along +x: rising (dark to bright), falling (bright to dark) or either.
- Set it when another edge with the opposite step is nearby.

### select
tip: Which edge counts when several qualify: the strongest, the first or the last along +x.

### min_contrast
tip: Smallest step height (grey levels) that counts as an edge.
- Typical: 10-30. Too high: a soft edge is missed (not measured, NG). Too low: texture or noise is taken.

### sigma_px
tip: Smoothing (in pixels) along the rectangle before looking for the edge.
- Typical: 1-2. Raise for grainy or textured parts; too high blurs two close edges together.

## Common problems
- **Edge not found**: low contrast; add light from a better angle or lower min_contrast.
- **Jumping value**: two edges compete; set polarity and select.
