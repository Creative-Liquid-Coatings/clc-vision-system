---
id: feature.program-settings
title: Program settings
kind: feature
tip: Program number, name, part numbers, max cycle time, revision note, camera roles (with scale) and challenge parts.
keywords: program settings, program number, part numbers, cycle time, camera roles, mm per px, imaging class, challenge parts
path: /programs
order: 27
---
Opened with **Settings** in Studio.

## Fields
### Program number
tip: The number the PLC selects the program by (No.000-999). Fixed after the first save.

### Name
tip: The name shown on the Run screen and in reports.

### Part numbers
tip: The part numbers this program inspects, separated by commas.

### Max cycle time
tip: Results slower than this (milliseconds) are flagged.

### Revision note
tip: What changed in this revision and why (shown in the revision history and audit trail).

### Camera role
tip: A name like main or side that tools bind to; the Cameras page connects each role to a real camera.

### Imaging class
tip: An optional class (for example IC-BEZEL-25MM) describing the camera and lens a role needs.

### Nominal mm/px
tip: The scale of the role's picture; with it tool windows and results are in millimetres, without it in pixels.

### Challenge parts
tip: Red rabbits (expected NG) and golden masters (expected OK) used to prove the station at shift start.
