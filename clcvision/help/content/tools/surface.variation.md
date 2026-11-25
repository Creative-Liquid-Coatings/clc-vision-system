---
id: tool.surface.variation
title: Surface vs good parts
kind: tool
tip: Learns the surface from several good parts (Teach) and marks anything different: scratch, dent, stain, missing print.
keywords: surface, variation, teach, good parts, defect, model, missing print
---
Teach with several OK pictures builds a model of the surface: the normal brightness of every pixel and its normal spread. On each part the tool marks areas that differ more than the tolerance, allowing a small misalignment, and reports count, area, the largest area, the worst deviation and where.

## When to use it
- Surfaces with print, texture or detail where Scratch and Spots report too much.
- It needs Teach with at least 3-5 good pictures (Studio: Teach on the tool) and a fixture so the window follows the part.

## Parameters
### abs_tolerance
tip: Grey levels always tolerated, on top of the learned spread.
- Typical: 10-20. Too low: noise counts. Too high: faint defects are missed.

### sigma_factor
tip: Tolerance in learned spreads (robust standard deviations) of the good parts.
- Typical: 3-5. Raise when good parts vary a lot.

### envelope_px
tip: How far (pixels) the part may be misaligned without edges being reported.
- Typical: 1-3. Too high hides small defects next to edges.

### min_defect_px
tip: Smallest deviation (pixels) that is reported.
- Typical: 8-20.

### polarity
tip: Report light marks, dark marks or both.

### normalize_brightness
tip: Match the overall brightness to the model before comparing (light drift, paint shade).
- Usually on.

### exclude_rects_mm
tip: Areas left out: [cx, cy, w, h] per rectangle in mm, in the window's frame (labels, codes, moulded text).

## Common problems
- **"Not taught"**: press Teach on the tool with good pictures in the regression set.
- **Edges reported on good parts**: the fixture is not steady; improve the locate tool or raise envelope_px.
