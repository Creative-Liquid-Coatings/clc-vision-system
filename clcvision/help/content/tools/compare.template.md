---
id: tool.compare.template
title: Golden template compare
kind: tool
tip: Compares the window with a taught picture of good parts and marks what is different (stains, missing print).
keywords: template, golden, compare, defect, variation, stain, missing print, difference
---
Teach builds a reference from good parts: for every pixel the average brightness and how much it varies. On each part the tool marks pixels that differ more than the tolerance (absolute part a + b standard deviations), groups them into blobs and reports the defect area, the worst level and the blob count.

## When to use it
- Print, labels or moulded detail that must look the same on every part.
- Use [Surface vs good parts](help:tool.surface.variation) for a learned surface model with alignment tolerance; use [Scratch](help:tool.surface.scratch) or [Spots](help:tool.surface.spots) when nothing can be taught.
- The part must be positioned by a fixture (Pattern locate or CAD locate) so the window always covers the same detail.

## Parameters
### abs_threshold
tip: Grey levels a pixel may always differ from the reference (the fixed part of the tolerance).
- Typical: 8-20. Too low: noise and small light changes become defects. Too high: faint stains are missed.

### var_threshold
tip: Extra tolerance in standard deviations of the good parts (pixels that vary a lot on good parts may vary more).
- Typical: 2-4. Too low: edges and texture become defects. Too high: real defects on busy areas are missed.

### segment_px
tip: Size of the squares the window is compared in, in pixels.
- Typical: 8. Smaller finds smaller defects but is slower and more sensitive to misalignment.

### mode
tip: Which defects count: lighter than the reference, darker, or both.
- Use dark for dirt on a light part, light for scratches on a dark part.

### min_defect_px
tip: Smallest defect blob (in pixels) that is reported.
- Typical: 16. Raise to ignore dust specks; lower to catch pinholes.

### normalize_mean
tip: Remove the window's overall brightness change before comparing (light drift, paint shade).
- Turn on when the whole picture gets brighter or darker during the day.

## Common problems
- **Everything is a defect**: the part is not aligned; check the fixture, re-teach with more good parts.
- **"Not taught"**: press Teach with at least 3-5 OK pictures.
