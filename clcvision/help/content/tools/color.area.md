---
id: tool.color.area
title: Colour area
kind: tool
tip: Measures how much of the window has a taught colour (coverage, masking, overspray).
keywords: colour, color, coverage, overspray, masking, paint, area, delta e
---
Counts the pixels whose colour is within a colour distance (ΔE00) of a reference colour and reports the area in pixels, percent of the window and mm2. Judge it with a lower limit (enough coverage) or an upper limit (no overspray).

## When to use it
- Paint coverage on a painted area, masking tape present, overspray on a masked area.
- Use [Colour ID](help:tool.color.id) or [Paint identification](help:tool.color.paint) to name the colour instead.

## Parameters
### reference
tip: The reference colour as L*, a*, b*; set by Teach from a good part, not typed by hand.
- Teach on the station's own camera and light: colours measured elsewhere do not match.

### paint_code
tip: Use a paint code taught in this program's paint catalogue as the reference instead of a separate reference.
- For overspray, draw the window only over a surface that should be free of this paint. The tool refuses nominal display swatches and untaught paints.
- Set an upper area limit from clean and oversprayed examples. Teach the catalogue first; with paint_code set, Teach updates the area limits without learning the forbidden surface as the paint colour.

### max_de
tip: Colour radius: how far (ΔE00) a pixel may be from the reference and still count.
- Typical: 3-8. About 2 is a just-visible difference to a trained eye.
- Too high: neighbouring colours count too. Too low: shading and glare on the right colour stop counting.

## Common problems
- **Area drifts during the shift**: the light changed; check the camera's imaging health and the light.
- **Mono camera**: colour tools need a colour picture (BGR); the tool reports an error on a mono frame.
