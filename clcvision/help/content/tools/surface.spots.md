---
id: tool.surface.spots
title: Spots / contamination
kind: tool
tip: Finds spots, dirt, stains and dents on the surface. Nothing needs teaching.
keywords: spots, dirt, contamination, stain, dent, defect, surface
---
Looks for small areas that differ from the surface around them (spots, colour stains, dents) and reports how many, the largest area, the total area and where they are.

## When to use it
- Dirt, paint drips, fish-eyes, stains and dents on painted or moulded faces.
- Keep labels and moulded text out of the window or in exclude_rects_mm.

## Parameters
### sensitivity
tip: 0 finds only strong marks, 1 finds faint marks too.
- Typical: 0.4-0.6.

### min_area_mm2
tip: Smallest spot (mm2) that is reported.
- Typical: 0.3-1 mm2. Too low: dust and grain count.

### include
tip: What counts: spots, colour stains and/or dents.

### polarity
tip: Report light marks, dark marks or both.

### edge_margin_px
tip: Border (pixels) of the window and the part outline that is not judged.
- Typical: 4-10.

### exclude_rects_mm
tip: Areas left out: [cx, cy, w, h] per rectangle in mm, in the window's frame (labels, codes, moulded text).

## Common problems
- **Texture reported as spots**: lower sensitivity or raise min_area_mm2.
- **Glare reported**: move the light, or use polarity = dark on a glossy light part.
