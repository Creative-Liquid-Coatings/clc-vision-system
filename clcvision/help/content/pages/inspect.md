---
id: page.inspect
title: Inspect
kind: page
tip: Look at any part closely: take a picture (or a PTZ panorama), draw round the area, map everything on it, identify the part, compare it with its drawing and make a draft program.
keywords: inspect, deep inspect, analyse, map, identify, drawing, compare, make program, ptz, zoom, read
page: inspect
path: /inspect
order: 4
---
The Inspect workspace is for looking at a part you do not have a program for yet, or for looking much closer than the Run screen. Left: where the picture comes from. Centre: the picture (mouse wheel zooms, drag pans, click corners to draw an area). Right: the tabs.

## Picture source
### Camera chip
tip: Which camera takes the picture; switch cameras in one click. PTZ cameras first.

### Take picture
tip: Takes a full-resolution picture with the selected camera.

### PTZ panorama
tip: With a PTZ camera: sweeps everything the camera can reach and stitches it into one overview picture.

### Upload picture
tip: Uses a picture file instead of a camera (for example from a phone or another station).

## Tabs
### Look for
tip: Choose what to find (codes, labels, text, outline, holes, clips, colours, edges, surface marks), the sensitivity and the scale, then press Analyse.

### Analyse
tip: Maps everything on the part inside the drawn area (or the whole picture): each feature with position, size, content and confidence.

### Deep inspect
tip: With a PTZ camera: zooms in tile by tile over the drawn area and stitches one sharp, high-detail picture. Fine is faster, Finest shows more.

### Results
tip: Every feature found, by type. Click one to see it; codes and labels too small to read offer Zoom in and read.

### Zoom in and read
tip: Aims the PTZ camera at the selected code or label, zooms until it is readable, takes a picture and reads it. A fixed camera says how much closer it needs to be.

### Identify
tip: Which known part this is (codes, label text, colour, outline, feature counts), ranked with the evidence in plain words.

### Drawing
tip: Compares the part with its engineering drawing: missing or extra features, outline deviation in mm, OK / NG. Opens the Drawings page.

### Make program
tip: Builds a draft program with a check for each feature you accept. Opens in Studio; never activated automatically. No drawing is needed. For a handed part, leave the orientation view check on: show the whole part and at least three clear mounting holes that do not form a mirrored pattern. If the view is ambiguous, retake and analyse the picture before teaching. Check moved good parts and the opposite hand separately in Studio.

### Sensitivity
tip: Higher finds fainter holes, clips and marks, but also more false ones. Start at 0.5.

### Scale
tip: Pixels per millimetre of this picture. With a scale every size is in mm; without it, in pixels.

## Usual steps
1. Pick the camera and take a picture (or a PTZ panorama).
2. Click round the part to draw the area (double-click closes it).
3. **Look for**: tick what matters, press **Analyse**.
4. With a PTZ camera: **Deep inspect** for detail, **Zoom in and read** for small labels.
5. **Make program** from the image. **Identify** and **Drawing** are optional aids.
