---
id: tool.inspect.silhouette
title: Silhouette vs drawing (short shot / flash)
kind: tool
tip: Compares the part's outline with its CAD drawing and reports missing material (short shot) and extra material (flash).
keywords: short shot, flash, silhouette, cad, outline, drawing, moulding
---
Uses the drawing and position found by [CAD locate](help:tool.locate.cad), separates the part from the background and compares the two shapes. Missing material inside the drawing is a short shot, material outside it is flash. A band along the outline (the tolerance) is not judged.

## When to use it
- Moulded parts: short shots, flash, broken tabs, missing corners.
- It needs a CAD locate tool before it (the fixture or the cad_tool).

## Parameters
### cad_tool
tip: The CAD locate tool whose drawing and position are used; empty uses the fixture.

### tolerance_mm
tip: Width (mm) of the band along the drawing outline that is not judged.
- Typical: 1-3 mm. Too low: small position errors look like flash or short shot. Too high: small defects at the edge are missed.

### min_tolerance_px
tip: The band is at least this many pixels wide, whatever the scale.
- Typical: 3-5 px.

### band_mm
tip: How far outside the drawing (mm) flash is looked for.
- Typical: 15-30 mm. Must not reach other parts or the fixture.

### min_region_px
tip: Missing or extra specks smaller than this (full-resolution pixels) are ignored.
- Typical: 30. Raise to ignore dust; lower to catch small flash.

### work_px
tip: Size of the part's longer side for the analysis, in pixels (speed against detail).
- Typical: 240-600. Higher finds smaller defects but is slower.

### iterations
tip: Rounds of the part / background separation (more = steadier, slower).
- Typical: 1-2.

### local_align
tip: Refine the drawing's position against the part's edges (small window round the locator's position) before measuring.
- Default: off. Try it when the locator ends a little off on a part with clear edges; on dark parts on a dark background it does not make the result steadier.

## Common problems
- **Missing % high on a good part**: the part blends with the background (dark on dark); improve contrast with the background or the light.
- **Out of view %**: the part is partly outside the picture; move the camera or the part.
