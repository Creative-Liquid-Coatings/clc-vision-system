---
id: tool.locate.blob
title: Blob locate
kind: tool
tip: Finds the part from its largest bright or dark area and gives its position and angle to the other tools.
keywords: locate, blob, fixture, position, centroid, angle
---
Separates bright from dark (automatically or with a fixed threshold), takes the largest area and reports its centre and main axis. Tools that use it as their fixture move and turn with it.

## When to use it
- A part that stands out clearly from its background (light part on a dark nest or the reverse).
- For parts with detail but no clear contrast, use [Pattern locate](help:tool.locate.pattern) or [CAD locate](help:tool.locate.cad).

## Parameters
### polarity
tip: Is the part brighter or darker than its surroundings?

### threshold_mode
tip: otsu chooses the bright/dark split automatically on every picture; fixed uses the threshold below.
- Use fixed when the background is sometimes empty or when the light is very stable.

### threshold
tip: The fixed bright/dark split (0-255 grey) when threshold_mode is fixed.
- Pick a value half-way between the part's and the background's grey level.

### min_contrast
tip: Least separation between the two grey groups (otsu mode); below it there is no part.
- Typical: 10-30. Too low: an empty nest finds a "part" in noise.

### min_area_mm2
tip: Areas smaller than this are ignored.
- Set it to about half the part's area to ignore dirt and labels.

### orientation
tip: moments takes the angle from the blob's main axis; none keeps the angle at 0.
- Use none for round or square parts (their axis is meaningless).

### ref_angle_deg
tip: The main-axis angle on the master picture, so the tools' angle is 0 on the master.

## Common problems
- **Position jumps**: two areas of similar size compete; set min_area_mm2 or use a pattern.
- **Angle flips by 180°**: the blob is symmetric; use a pattern locate for direction.
