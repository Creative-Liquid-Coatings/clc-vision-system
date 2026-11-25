---
id: tool.quality.image
title: Image quality gate
kind: tool
tip: Stops the inspection (not evaluated) when the picture is too dark, too bright (clipped) or blurred.
keywords: image quality, dark, saturated, blur, focus, exposure, gate
---
Measures the window's mean brightness, the share of clipped bright and clipped dark pixels, and a focus number. When a limit is broken the part is **not evaluated** (an error, not an NG): a bad picture must never pass or fail a part.

## When to use it
- As one of the first tools of every program, so a broken light or a dirty lens stops the line instead of judging parts on a bad picture.

## Parameters
### saturation_level
tip: Grey level counted as clipped bright (saturated).
- Typical: 250-254.

### dark_level
tip: Grey level counted as clipped dark.
- Typical: 5-10.

## Common problems
- **Not evaluated after a light change**: check the light; re-check exposure on the Cameras page.
- **Focus value dropped**: clean the lens, check that the camera has not been knocked.
