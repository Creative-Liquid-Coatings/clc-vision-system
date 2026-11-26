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

With a 3D CAD drawing, press **Identify** on the Inspect page first. The compare then uses the camera's focal length from Identify and cuts the part out round the pose Identify found. That way the verdict is the same whether the area is drawn close to the part or wide.

## Common problems
- **Wrong hand**: a left-hand part lying B-side up looks like a right-hand part; check how the part lies.
- **Scale wrong**: set the units, or the picture's px/mm on the Inspect page.
- **A good part reads short shot or flash against a 3D drawing**: press Identify first, then compare again. The result says which focal length it used. If it says "assumed", the station does not know the camera's lens, and the drawing's outline can be bent at the ends of the part.
- **What a 3D drawing compare can see**: the result gives the limits for its own scale. At the overview (about 1.44 px/mm), it calls NG for missing material in one place at least 22 mm across and 1000 mm² (for example a 110 px corner cut), or flash at least 15 mm out from the edge and 800 mm² (for example a 110 x 70 px blob). It does not judge bands up to 10 mm wide along the edge, or dark side walls. Smaller defects, such as a 60 x 40 px blob (about 40 x 28 mm), need a closer picture or the program's Silhouette tool.
- **"The drawn area holds more than the part"**: without Identify, an area that also holds the filter or the cabinet is refused, so the compare does not judge the furniture. Draw the area a little wider than the part, or press Identify first.
