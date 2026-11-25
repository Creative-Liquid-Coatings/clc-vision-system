---
id: page.run
title: Run screen
kind: page
tip: The operation screen: the camera picture with every check, the total judgement (OK / NG), counters and the image history.
keywords: run, operation, trigger, judgement, ok, ng, counters, filmstrip, statistics, trend, histogram, hold ng
page: run
path: /run
order: 1
---
The Run screen is where operators live. The last picture fills the left side; every tool draws its window on it with its number (T001, T002 ...) in its judgement colour: **green** OK, **red** NG, **grey** not evaluated.

## On this screen
### Status line
tip: The line over the picture: mode (TEST / PRODUCTION), program number and name, trigger count, processing time and the total judgement box.

### Total judgement
tip: The big OK / NG box: the result of the last part. NG shows the first failing check and what to do.

### Trigger
tip: Takes a picture and inspects it now ([[F5]]). Test mode only; in Production the PLC triggers.

### Camera chip
tip: The camera this role uses and its state. Engineers can switch to another camera in one click (Test mode).
- See [One-click camera switcher](help:feature.device-picker).

### Live / Last
tip: Live shows the camera's live picture; Last shows the picture of the last inspected part.

### Result tab
tip: Every check of the last part: number, name, measured value, lower / upper limit and OK / NG.
- Click a check to mark its window on the picture and chart it on the Trend and Histogram tabs.

### Statistics tab
tip: Counts (total, OK, NG, NG rate) and per check: n, min, max, average, sigma and NG count.
- See [Statistics and Clear statistics](help:feature.statistics).

### Trend tab
tip: The selected check's value over the last parts, with its limits as red lines and NG points in red.

### Histogram tab
tip: How the selected check's values are spread, with the limits drawn in.

### Hold NG
tip: When on, the screen stays on the newest NG picture until you press Release ([[Space]]).
- See [Hold NG](help:feature.ng-hold).

### Image history strip
tip: The last parts under the picture; click one to look at it without touching the station. NG only filters the strip.
- [[Left]] / [[Right]] step through the history; **Back to live** returns. See [Image history](help:page.results).

### Program picker
tip: Engineers can put another program on trial here (Test mode). The program number in the top bar opens a keypad.

## Usual steps
1. Watch the judgement box: OK parts go on, NG parts go to the NG bin as the plant rule says.
2. On NG, read the first failing check and its action under the box. **Why it failed** shows a close-up.
3. Several NG in a row on good-looking parts: call the technician (camera knocked, light off, dirty lens).
4. Use the Statistics tab at shift start and end; Clear statistics only when your supervisor asks.

## Common problems
- **CHECK SETUP / NOT READY** in the top bar: hover it to see what is missing (camera, program, PLC).
- **The picture does not change**: the camera may be held by another program or unplugged; see the status bar at the bottom.
- **Trigger greyed out**: Production mode (the PLC triggers), or your role cannot trigger.
