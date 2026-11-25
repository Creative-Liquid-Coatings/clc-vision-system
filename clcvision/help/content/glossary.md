---
id: glossary
title: Glossary
kind: glossary
tip: Plain explanations of the words used on the station: OK / NG, fixture, region, px/mm, trigger, Cp / Cpk, PTZ, GigE Vision and more.
keywords: glossary, words, terms, dictionary
order: 1
---
## Terms
### OK / NG
tip: OK = the part passed every gating check. NG (no good) = at least one gating check failed: the part must not go on.

### Not evaluated
tip: The station could not judge the part (bad picture, tool error). Never treated as OK.

### Program
tip: The inspection recipe of one part number: cameras, tools, limits and PLC output. Selected by its number.

### Revision
tip: A saved version of a program. Every change makes a new revision; old ones are kept.

### Tool
tip: One inspection step: it looks at a window of the picture and measures something (presence, a code, a distance ...).

### Check
tip: A tool as the PLC and the reports see it: check 1 = T001.

### Region (ROI / window)
tip: The part of the picture a tool looks at: a rectangle, circle or polygon.

### Fixture
tip: The locate tool a check follows: when the part moves or turns, the check's window moves with it (position adjustment).

### Position adjustment
tip: Finding where the part is on each picture (with a locate tool), so the other tools look in the right place.

### Master image
tip: A picture of a good part used to set up and teach the program.

### Teach
tip: Let the station learn a pattern, a colour, a surface or limits from pictures of good (and bad) parts.

### Limits
tip: The lower and upper values a measurement must stay between to be OK.

### Gating / report-only
tip: A gating check decides OK / NG; a report-only check is only recorded.

### px/mm
tip: Pixels per millimetre: how many picture pixels one millimetre of the part covers. More px/mm = more detail.

### Trigger
tip: The signal that takes a picture and starts the inspection: from the PLC, the F5 key, or an automatic part detector.

### Test mode
tip: Mode for trying programs and cameras; results are TEST and never release a part.

### Production mode
tip: Mode for real parts: only the PLC triggers and only approved, active programs run.

### Trial
tip: Running a draft or other revision on the station in Test mode.

### Challenge part
tip: A part with a known answer (red rabbit: must be NG; golden master: must be OK), run at shift start to prove the station.

### Red rabbit
tip: A deliberately bad challenge part; the station must call it NG.

### Golden master
tip: A known good challenge part; the station must call it OK.

### Exposure
tip: How long the camera collects light for one picture.

### Gain
tip: Electronic brightening of the picture; adds noise.

### Focus
tip: The distance at which the camera's picture is sharp.

### PTZ
tip: Pan-tilt-zoom: a camera that can turn left / right (pan), up / down (tilt) and zoom in.

### Extents
tip: Everything a PTZ camera can reach by panning, tilting and zooming; shown as the panorama.

### Panorama
tip: One stitched overview picture of everything a PTZ camera can reach.

### Deep inspect (scour)
tip: The PTZ camera zooms in tile by tile over an area and stitches one sharp, high-detail picture.

### Part map
tip: Everything found on a part by Analyse: codes, labels, text, clips, holes, outline, colours and marks, with position and size.

### Mosaic
tip: A picture stitched from several zoomed-in pictures (Deep inspect).

### GigE Vision
tip: The standard for industrial cameras on Ethernet; any maker's GigE Vision camera works with the built-in driver.

### USB3 Vision
tip: The standard for industrial cameras on USB 3; needs the maker's USB driver.

### UVC
tip: Ordinary USB webcams. Good for trials; not qualified for production.

### GenICam
tip: The standard naming of camera settings (ExposureTime, Gain, PixelFormat ...) used by industrial cameras.

### Packet size
tip: The size of the network packets a GigE camera sends; must fit the network card.

### ONVIF
tip: A standard for IP (security-type) cameras to be found and give their stream address.

### RTSP
tip: The video stream protocol of IP cameras.

### Camera role
tip: The name a program uses for a camera (main, side ...); the Cameras page connects it to a real camera.

### PENDING
tip: A newly bound camera: usable in Test mode, not yet qualified for Production.

### Station default
tip: Camera settings used by every program that has none of its own for that camera's role.

### Data Matrix
tip: A square 2-D code of black and white cells, often on traceability labels.

### OCR
tip: Optical character recognition: reading printed text from the picture.

### ΔE00 (delta E)
tip: The colour difference number (CIEDE2000). About 1-2 is just visible; above 5 is clearly different.

### L*a*b*
tip: Colour numbers: L* lightness, a* green-red, b* blue-yellow.

### Short shot
tip: A moulded part with missing material (the mould did not fill).

### Flash
tip: Extra thin material at the edge of a moulded part.

### LH / RH
tip: Left-hand and right-hand versions of a part (mirror images).

### Sigma
tip: Standard deviation: how much a measured value spreads around its average.

### Cp / Cpk
tip: Process capability: Cp compares the tolerance width with the spread; Cpk also counts how centred the process is. 1.33 or more is good, below 1.00 makes bad parts.
- Cp = (upper limit - lower limit) / (6 x sigma). Cpk = the smaller of (upper limit - average) and (average - lower limit), divided by 3 x sigma.
- With only one limit, only Cpk on that side is given. Under 25 parts there is not enough data.

### Pareto
tip: A bar chart of NG causes, biggest first: fix the top one or two first.

### Yield
tip: OK parts divided by all parts, in percent.

### Cycle time
tip: How long the station needs for one part, from trigger to result.

### PLC
tip: The line's controller: selects the program, triggers the station and reads OK / NG.

### Fail mask
tip: One bit per check sent to the PLC: the bit is set when that check is NG.

### Audit trail
tip: The tamper-evident record of every change: who, what, when.

### Signature
tip: A short code computed from the program content; the PLC can check it is running the expected program.
