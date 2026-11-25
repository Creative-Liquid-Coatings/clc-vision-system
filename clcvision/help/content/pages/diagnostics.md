---
id: page.diagnostics
title: Diagnostics
kind: page
tip: Why the station is not ready, then the state of every part of the system: cameras, PLC, programs, disk, software.
keywords: diagnostics, not ready, health, troubleshooting, status
page: diagnostics
path: /diagnostics
order: 10
---
Start here when the top bar shows NOT READY or CHECK SETUP.

## On this screen
### Why not ready?
tip: Every condition that blocks production, with the action that clears it.

### Subsystems
tip: Cameras, PLC, program store, results database, disk and software modules; a section that failed to load says so.

### Save pictures after the result
tip: Off (normal): the pictures are saved before the OK/NG goes out. On: the OK/NG goes out first, a little faster.
- Off: a part whose picture cannot be saved is NOT EVALUATED.
- On: the result is sent first and the pictures are saved right after it. If a picture cannot be saved, the station stops with the fault "Picture not saved".
- Changing it needs an engineer; every change goes into the audit trail.

## Usual steps
1. Read the first reason and its action; fix it; the list refreshes by itself.
2. Camera problems: Cameras page, Diagnostics on that camera.
