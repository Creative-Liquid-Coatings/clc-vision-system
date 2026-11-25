---
id: tool.surface.scratch
title: Scratch
kind: tool
tip: Finds scratches: thin, long light or dark marks on the surface. Nothing needs teaching.
keywords: scratch, defect, surface, mark, line, paint
---
Looks for thin, long marks that are lighter or darker than the surface around them and reports how many, the longest, the total length, the widest and where they are. Judge with an upper limit on count or longest_mm.

## When to use it
- Painted or glossy surfaces where scratches are the main defect.
- Keep labels, codes and moulded text out of the window or list them in exclude_rects_mm.

## Parameters
### sensitivity
tip: 0 finds only strong marks, 1 finds faint marks too.
- Typical: 0.4-0.6. Too high: grain and texture become scratches. Too low: faint scratches are missed.

### min_length_mm
tip: Shortest mark (mm) that is reported as a scratch.
- Typical: 2-5 mm.

### max_width_mm
tip: Widest mark (mm) still called a scratch (wider marks are spots or stains).
- Typical: 1-2 mm.

### polarity
tip: Report light marks, dark marks or both.
- Light on dark paint, dark on light paint.

### edge_margin_px
tip: Border (pixels) of the window and the part outline that is not judged.
- Typical: 4-10. Too low: the part edge is reported as a scratch.

### exclude_rects_mm
tip: Areas left out: [cx, cy, w, h] per rectangle in mm, in the window's frame (labels, codes, moulded text).

## Common problems
- **Edges reported**: raise edge_margin_px or tighten the window.
- **Needs a scale**: lengths in mm need the camera role's scale.
