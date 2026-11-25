---
id: tool.locate.pattern
title: Pattern locate
kind: tool
tip: Finds a taught picture detail on the part and gives its position and angle to the other tools.
keywords: pattern, locate, fixture, template, position, matching, position adjustment
---
Teach cuts the pattern out of the master picture (the tool's window). On each part the tool searches for it, turning it within the angle range, and reports where it is and how well it matches (score 0-1). Tools that use it as their fixture follow the part.

## When to use it
- As the first tool (position adjustment) of almost every program.
- Choose a distinctive detail that appears once: a corner, a logo, a hole pattern.

## Parameters
### angle_range_deg
tip: How far (± degrees) the pattern may be turned on the part.
- Typical: 5-15 in a nest, up to 180 for parts placed any way. Larger is slower.

### search_area
tip: Search the whole picture, or only around the tool's window.
- roi is faster and avoids look-alike details elsewhere.

### search_margin_mm
tip: How far (mm) around the window the search looks when search_area is roi.
- Typical: 5-20 mm: the most the part can move.

### pyramid_levels
tip: How many times the picture is halved for the coarse search; empty chooses automatically.
- More is faster but may miss small patterns.

## Common problems
- **Low score**: the light changed, or the pattern includes background; teach a tighter window on the part.
- **Finds the wrong place**: the detail is not unique; choose another or use search_area = roi.
