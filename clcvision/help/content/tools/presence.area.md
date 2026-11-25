---
id: tool.presence.area
title: Area (presence)
kind: tool
tip: Counts the bright, dark or colour-matching pixels in its window: is something there, and how much of it?
keywords: presence, area, missing, pixels, threshold, hsv, foam, tape
---
Counts the pixels in the window that are bright (above the threshold), dark (below it) or inside a colour range (HSV), and reports the count in pixels, percent of the window and mm2. A lower limit checks that something is there; an upper limit checks that something is absent.

## When to use it
- Foam pad, tape, insert or label present; a hole free of material.
- When the part moves, give it a fixture so the window follows.

## Parameters
### mode
tip: Which pixels count: bright ones, dark ones, or a colour range (HSV).
- **bright / dark**: compared with threshold. **hsv**: inside hsv_lo .. hsv_hi.

### threshold
tip: The grey level (0-255) that splits bright from dark.
- Typical: half-way between the feature's and the background's grey level (look at the picture's values).
- Too high (bright mode): little counts, good parts look empty. Too low: background counts too.

### hsv_lo
tip: Lower bound of the colour range [hue degrees, saturation %, value %] in hsv mode.
- Example for red-orange: [0, 40, 30].

### hsv_hi
tip: Upper bound of the colour range [hue degrees, saturation %, value %] in hsv mode.
- Example for red-orange: [30, 100, 100]. Hue runs 0-360 (red is at both ends).

## Common problems
- **Value drifts with the light**: use a fixed light and lock the camera's auto exposure; consider a margin in the limits.
- **Area is 0 on good parts**: the window is off the feature; check the fixture.
