---
id: page.drawings
title: Drawings
kind: page
tip: Engineering drawings (DXF, SVG, pictures) and 3D CAD archives: upload, preview, compare a part with its drawing, export a measured drawing.
keywords: drawings, dxf, svg, cad, step, compare, measured drawing, deviation, lh, rh
page: drawings
path: /drawings
order: 12
---
Engineers keep the drawings the station compares parts with here.

## Buttons
### Upload drawing
tip: Adds a drawing file: DXF (ASCII), SVG, a picture, or a 3D CAD archive (.npz + .json). PDF, DWG and binary DXF must be exported first.

### From CAD library
tip: Copies a part's 3D model from the station's CAD library.

### Compare / measure
tip: Opens a picture (from Inspect) with a drawing on it: green within tolerance, red outside; features found, missing and extra; OK / NG.

### Measured drawing
tip: Exports the part as it was measured (DXF or SVG), when there is no drawing to compare with.

### Units
tip: The drawing's unit (mm, cm, m, inch, ft) when the file does not say; auto reads it from the file.

### Tolerance
tip: How far (mm) an edge may be from the drawing and still be OK.

## Usual steps
1. Upload the drawing (or import it from the CAD library).
2. On the Inspect page, analyse the part and open the **Drawing** tab, or press **Compare / measure** here.
3. Read the verdict and the list of missing or moved features.

## Common problems
- **Wrong hand**: a left-hand part lying B-side up looks like a right-hand part; check how the part lies.
- **Scale wrong**: set the units, or the picture's px/mm on the Inspect page.
