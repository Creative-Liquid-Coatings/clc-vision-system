---
id: tool.color.paint
title: Paint identification
kind: tool
tip: Names the paint on the part from the paint list, with a confidence; handles glare, bare plastic and light drift.
keywords: paint, colour, color, midnight, glacier white, paint code, white reference, ciede2000
---
Measures the colour in several spots (or a grid over the window), drops spots that show glare or bare plastic, corrects for light drift with an optional white reference patch, and names the nearest paint of the program's paint list. It reports a confidence (0-1), how many spots agree, and can compare the paint with the paint code read from a label.

## When to use it
- Check that the part has the right paint (expected) or only report it (check = report).
- Check that the paint matches the paint code on the label (label_tool + label_regex).

## Parameters
### expected
tip: The paint the part must have: its name or paint code; empty means any known paint.

### check
tip: must_be: NG unless the paint is identified (and is the expected one); report: only record the paint.
- Use report while the paint list is being taught.

### spots
tip: Spot centres x1, y1, x2, y2 ... in part millimetres; empty uses a grid over the window.
- Place spots on flat, evenly lit paint, away from edges, labels and moulded text.

### spot_radius_mm
tip: Radius of each measuring spot in millimetres.
- Typical: 1.5-4 mm. Too big: spots catch edges and glare. Too small: grain and noise move the reading.

### grid
tip: Grid cells per side when no spots are listed (3 gives 9 spots).
- Typical: 3. More cells give more spots but more of them may land on edges.

### min_margin
tip: The best paint must be at least this much (ΔE00) closer than the second best paint.
- Typical: 2. Raise it for paints that look alike.

### min_confidence
tip: Least confidence (0-1) needed to name the paint.
- Typical: 0.6. Too high: good parts become "unknown". Too low: wrong paints may be named.

### min_spots
tip: How many spots must agree on the paint (when fewer are usable, all of them must agree).
- Typical: 2-3.

### lightness_weight
tip: How much lightness counts in the colour distance; 2 counts it half, because exposure changes lightness most.
- Typical: 1 (standard) to 2 (light that varies).

### glare_level
tip: A pixel with any channel at or above this grey level is treated as glare and left out.
- Typical: 250. Lower it (230-240) on glossy parts with bright reflections.

### white_roi
tip: Optional white or grey reference patch [cx, cy, w, h] in part millimetres, used to correct light drift.
- Use a fixed white tile in view of the camera, not part of the part.

### white_lab
tip: The taught L*a*b* of the white reference patch; set by Teach.

### require_taught
tip: Require this station's camera to have taught the identified paint before the part can pass.
- Use this for production checks, including pieces without a paint code on their label. The original nine swatches are only for display.

### label_tool
tip: An earlier Code reader or Text reader whose text holds the paint code.
- Example: the tool that reads the label "RH MIDNIGHT ...".

### label_regex
tip: Pattern with one group that picks the paint code out of the label text; empty finds any paint code as a word.

## Common problems
- **"No paint catalogue in the program"**: copy the station's paint list into the program or teach the paints.
- **Black part named as another dark paint**: raise min_margin, teach on this camera, add a white reference.
- **Low confidence**: spots on edges or glare; place spots by hand.
