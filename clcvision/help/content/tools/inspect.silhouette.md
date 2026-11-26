---
id: tool.inspect.silhouette
title: Silhouette vs drawing (short shot / flash)
kind: tool
tip: Compares the part's outline with its CAD drawing and reports missing material (short shot) and extra material (flash).
keywords: short shot, flash, silhouette, cad, outline, drawing, moulding
---
Uses the drawing and position found by [CAD locate](help:tool.locate.cad), separates the part from the background and compares the two shapes. Missing material inside the drawing is a short shot, material outside it is flash. A band along the outline (the tolerance) is not judged.

**Against the good part.** A drawing and a real part never match exactly all round, so the drawing compare needs loose limits. When the check is taught (Teach, the program builder's rounds, or **Teach outline** in Program Studio), it also learns the part's OWN outline from the good pictures: every good silhouette is lined up with the others and stacked. A part is then also compared with that good outline - lined up with this part first, so a locator that ends a little off does not matter. Material outside the good outline is *Extra material (flash?)*, no material where every good part had some is *Material missing (short shot?)*, each with its size in mm2, its place in words ("at the lower edge") and a box on the picture. Their limits come from the good pictures themselves: each good picture is compared with the outline learned from the others (worst good + margin). Without a taught outline the check works on the drawing only.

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

### good_band_mm
tip: Band (mm) round the taught good-part outline that is not judged, on top of the spread the good pictures showed.
- Default: 1 mm. Raise it when good parts are judged "Extra material" along the whole edge; lower it to catch smaller flash.

### good_open_px
tip: Extra or missing slivers thinner than about twice this (analysis pixels) along the good outline are ignored.
- Default: 1. 0 keeps every sliver (more sensitive, more false alarms on a ragged background).

### good_min_mm2
tip: Extra or missing regions against the good outline smaller than this area (mm2) are ignored.
- Default: 0 (the limits decide). Raise it to ignore dust.

## Teach outline from good pictures
Program Studio > **Teach outline** (engineer and above, recorded in the audit log): learns the good outline from the good results of the revision you have open (up to 40, newest first) and saves the draft in place (an approved revision gets a new draft revision). If the program has no outline check yet, one is added behind the CAD locator; its drawing values then only catch big shape errors (worst good + 10 points). Teach again with more good parts when a good part is judged "Extra material" - an odd picture becomes part of the good outline once it is taught.

### One odd good picture
From 10 good pictures on, material (or a gap) seen on ONE good picture only is not taken as good part, so one odd picture cannot widen the good outline for every part. The exception is a picture that would fail against the outline of the others (more than half the limit): its outline is kept there and the teach notes name it, for example *"Good picture 18 of 40 measured 373 mm2 of extra material (flash?) at the upper edge against the others: its outline is kept as good part there"*. Up to about that much extra material at that place then passes - if that place matters, improve the light or the background there, or teach without that picture. The picture number counts the good results used, newest first.

## Common problems
- **Extra material (flash?) on a good part**: a shadow or the background was taken for part on this picture. Teach the outline again with this part among the good pictures, or raise good_band_mm.
- **Material missing (short shot?) at a dark edge**: the part blends with the background there; improve the contrast or the light.
- **Missing % high on a good part**: the part blends with the background (dark on dark); improve contrast with the background or the light.
- **Out of view %**: the part is partly outside the picture; move the camera or the part.
