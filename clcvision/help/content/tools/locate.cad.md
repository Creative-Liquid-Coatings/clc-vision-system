---
id: tool.locate.cad
title: CAD locate (drawing)
kind: tool
tip: Finds the part from its CAD drawing (left or right hand), draws the drawing on the picture and gives the position.
keywords: cad, drawing, locate, lh, rh, left hand, right hand, fixture, pose, step
---
Matches the outline and edges of the taught CAD drawings to the picture, finds the part's position, angle and size, and tells left-hand from right-hand parts. The drawing is drawn on the picture so you see the fit. Later tools use it as their fixture, and [Silhouette vs drawing](help:tool.inspect.silhouette) compares the outline.

## When to use it
- Moulded parts with a CAD model in the station's CAD library (Drawings page, From CAD library).
- To check the right hand (expected_part).

## Parameters
### part_numbers
tip: The drawings to look for; empty tries every drawing taught in the program.
- List both hands (LH and RH) to tell them apart.

### expected_part
tip: The part number that must be found; empty accepts any taught drawing.

### search
tip: auto: near the taught position first, then everywhere; hint: only near it (fastest); full: always everywhere.
- Use hint in a fixed nest, auto when parts are placed by hand.

### search_area
tip: Search the whole picture, or only inside the tool's window.

### angle_range_deg
tip: How far (± degrees) the full search turns the drawing.
- Typical: 180 (any angle) or 10-20 in a nest. Smaller is faster.

### scale_min
tip: Smallest size compared with the taught part (part farther from the camera).
- Typical: 0.9.

### scale_max
tip: Largest size compared with the taught part (part closer to the camera).
- Typical: 1.1.

### hint_margin_px
tip: Search radius (pixels) around the taught position for the quick search.
- Typical: 50-150.

### hint_angle_deg
tip: Rotation range (± degrees) around the taught angle for the quick search.
- Typical: 5-10.

### focal_px
tip: Camera focal length in pixels, used when teaching; empty uses 0.615 x picture width.
- Only change it for unusual lenses.

### final_level
tip: Finest picture level used: 0 = full resolution (slower, most exact), 1 = half, 2 = quarter.
- Typical: 1.

## Common problems
- **Wrong hand**: the part lies upside down (B-side up looks like the other hand); check how the part is placed.
- **Low score**: dark part on a dark background; improve contrast or lighting.
- **Slow**: use search = hint and a smaller angle range.
