# Legacy CLC Vision app - page-by-page review

*Jarvis, 2026-11-18 (evening and 23:40-23:55 EST). Read-only: plain GET requests for every page, its JavaScript assets and
the read-only JSON endpoints, plus the data export used for the new app's library. No buttons were pressed, nothing was
captured, written, triggered or deleted, and no page script was executed. The Python source was not available, so
backend behaviour is inferred from what the server returns. The backend-level findings from earlier tonight are in
`research/machine-vision/current-system.md`; this document adds the page-level view and maps each page to the new app.*

## Summary

1. **One page does everything.** `/` redirects to `/review`: 884 KB of HTML (631 KB inline JavaScript), 180 buttons,
   136 fields and calls to 60+ endpoints, about 0.95 s to serve. Operator, technician, engineer and admin controls
   (delete captures, write camera nodes, approve recipes, simulate triggers) sit on the same page as the run workflow.
2. **Imaging can be changed from the live view and saved into the running recipe.** `/live-stream` exposes 55 camera
   settings, "Auto optimize image" and a "Save to Active Recipe" button. A released program can change without a
   revision or approval.
3. **Programs are not data yet.** All 32 recipes have empty tools, flow, gates and baselines; 27 of them are AUTO-*
   recipes created by discovery; every approval was automatic (the active recipe was approved by "new-part-form").
4. **ROIs do not follow the part.** Advanced tools are fixed rectangles in image coordinates with no alignment anchor.
5. **Camera identity is an index.** All five known cameras have `serial: null`; the live relay reports "selected USB
   camera 'HD Camera' is not currently available at device index 1".
6. **The PLC path is a polled gateway** (PlantEdge, 250 ms-5 s) with every signal unmapped: no trigger handshake,
   heartbeat or echo.
7. **Payloads are heavy and pagination is ignored** (table below). `/api/advanced/status` is 4.9 MB.
8. **Background discovery floods the audit log**: the newest of 16,440 audit events, 12 s before the export, was
   `camera.commissioning_discovery`.
9. **Good ideas worth keeping**: the Program Studio workflow order, the "is the image inspection-ready?" check,
   explainable per-check results, score baselines, "Why it failed", the parts/drawing library, real admin login,
   retention with evidence protection.

## Page by page

| Page | Size / load | What it does | Problems found | In clc-vision-next |
|---|---|---|---|---|
| `/` | 303 redirect | Sends everyone to `/review` | The landing page is the engineering console, not a run screen | `/` opens **Run** (operator screen) |
| `/review` "Vision control center" | 884 KB, 0.95 s; 631 KB inline JS, 59 KB inline CSS; 180 buttons | Overview; part context from IQMS (presses, work orders, mapping); camera config and discovery; Moxa I/O config and "Simulate Part Trigger"; reference images and master outlines; live inspection; auto capture; OCR/labels; engineering unlock; recipe save/submit/approve/archive; GenICam node read/write; captures delete; support bundle | Every role's controls on one page; destructive actions one click from the run workflow; heaviest page in the app, polled all shift | Split by job and role: **Run**, **Programs/Studio**, **Cameras**, **PLC / IO**, **Diagnostics**, **Library**, **Audit**; risky actions are role-gated and audited |
| `/live-stream` | 344 KB; 188 KB inline JS; 41 buttons, 55 settings | Live MJPEG relay; Capture & Inspect; exposure, gain, auto modes, target brightness, frame rate, resolution, pixel format, gamma, colour controls, white balance; PTZ pan/tilt/zoom and presets; "Auto optimize image", "Balance USB image", **"Save to Active Recipe"**; Capture + Validate | Settings are tunable on the production view and auto modes are offered (the opposite of locked imaging, lane 06); "Save to Active Recipe" changes a released recipe without revision or approval (by its label; not exercised); camera addressed by device index; the stream handler is the likely source of the CLOSE_WAIT leak (49 sockets, current-system.md) | Camera settings live in the program (camera role features), are written, read back and hashed on connect, and the hash is stored with every result; operators cannot change them; changes make a new revision; the **quality.image** tool performs the inspection-ready check on every cycle |
| `/programs` "Program Studio" | 9.9 KB + 26 KB JS | Set Good reference -> locate part -> lock tool regions -> verify Good/Bad (hold-out) -> lock revision -> activate -> lock engineering for live | Workflow is right but unused: no program has saved tools or baselines; list polluted by 27 AUTO-* programs; approvals automatic; no program signature for the PLC | **Program Studio**: locator-fixtured ROIs, Teach (limits from OK/NG images with margins), regression sets, Verify -> Approve (not the author) -> Activate, signature 16#XXXXXXXX, revision diff; programs are created only by people |
| `/advanced` "Advanced Inspection" | 42 KB; 11 buttons | Presence, area, pattern, colour, brightness, contrast and edge tools; "Set up 9 colors + 2 clips"; "Save tools as new draft" | Tool regions are dragged rectangles in image coordinates (clip boxes at 19-39 % and 61-81 % of the frame, alignment "none"), so they miss the clips when the part moves; a second editor alongside Program Studio; `/api/advanced/status` = 4.9 MB, of which 2.07 MB is embedded recent captures | One editor; every ROI is stored in part millimetres relative to the locator's pose; colour ID uses CIEDE2000 against the catalogue with an "unknown" reject; status payloads are small and results load on demand |
| `/camera-management` "Camera Fleet" | 40 KB; 13 buttons | Refresh fleet, scan network (ONVIF, RTSP, phones, USB), assign to station and role, driver readiness | All five cameras `serial: null`, ids are OpenCV indices; nothing marks webcams/phones as non-production; continuous background discovery fills the audit log | Identity by serial with a strong/weak badge; bindings move PENDING -> CALIBRATED -> CHALLENGED -> VERIFIED; a swapped camera drops to PENDING; replacement wizard; production flag per driver; discovery on demand |
| `/equipment` "Equipment Integration" | 55 KB | PlantEdge gateway (polling 250 ms-5 s); machine contract: part present, trigger, part number, work order, machine id -> ready, busy, result, cycle complete, fault | A polled gateway cannot carry a trigger or a pass/fail handshake; no heartbeat or echo; every signal "Not mapped" | **PLC / IO**: lane 10 PLC Interface Specification v1.0 (assemblies 150/100) with heartbeat, part/program/signature echo, result toggle and ack, challenge sequence and fault codes with corrective text; virtual PLC for commissioning; Modbus TCP mirror; Studio 5000 UDT export. The machine-contract idea stays useful for the PlantEdge data path |
| `/history` | 38 KB, 257 ms | Filter by program revision, part number and result; evidence thumbnails | Program filter lists 32 programs, mostly AUTO-*; `/api/captures` returns only 20 records; `/api/reviews` returns the same 536 KB for limit 1000, 2000, all and default | **Results**: server-side paging and filters (total, program, source, date, test/challenge), compact rows, details and overlays on demand, CSV export |
| `/insights` "Score baselines" | 218 KB, 0.8 s | Good vs Bad score distributions and cycle times before changing limits | Right idea; built on uncontrolled images, so the baselines describe the room as much as the part | Teach report shows OK/NG values and the margin per check; Run shows cycle-time p50/p95 |
| `/why` "Why it failed" | 15 KB | Follows the newest failed part with enlarged evidence | Good operator feature | Run shows the first failing check, its reason, the corrective action and the overlay; result detail lists every check against its limits |
| `/parts` "Parts & CAD" | 33 KB + 615 KB 3D viewer bundle | Drawing upload, immutable source files, 3D reader views, detection references, "Start recipe from drawing" | Good and aligned with Release 1 (new-part launch from the drawing) | Not replicated; stays on the evidence side (synthesis section 3.6), linked by part number |
| `/admin` | 74 KB (inline images) | Username/password login for engineering and infrastructure | Protected endpoints do return 401 (for example `/api/validation-thresholds`); whether every engineering and delete endpoint enforces the session was not tested (no POSTs) | This build selects users without passwords (named accounts are R0 work); every action is in a hash-chained audit log with chain verification |

## Payloads (measured)

| Request | Size | Note |
|---|---|---|
| GET /review | 884 KB | the landing page |
| GET /live-stream | 344 KB | |
| GET /api/advanced/status | 4.9 MB | 2.07 MB is embedded recent captures |
| GET /api/status | about 595 KB | earlier review; about 260 KB embedded captures |
| GET /api/captures | 870 KB for 20 records | about 22 KB per record, mostly embedded review data |
| GET /api/reviews (any limit) | 536 KB | limit and offset are ignored |
| GET /api/programs | 302 KB | |
| /assets/part-library.bundle.js | 615 KB | 3D viewer |

## Data export (what the new app imported)

* 434 images: 44 the old system called GOOD, 60 BAD, 1 unclassified, and 329 close-up evidence crops (clips, codes,
  labels, optics). 119 images matched to legacy capture metadata (verdict, note, recipe, part number).
* Both sets come mostly from the USB PTZ camera (GOOD 84 %, BAD 92 %) on a prototype bench under room light with
  automatic exposure, white balance and focus. The verdicts are imported as metadata only; library labels start empty
  and an engineer labels images before they enter a regression set (research lane 07: development data only).
* The active recipe (Fender LH Forest Green, legacy program 32) became draft program 101 with the same three checks and
  placeholder ROIs. Its automatic approval was not carried over.

## If the legacy app keeps running: the first ten fixes

1. Fix stream teardown (CLOSE_WAIT) and stop polling multi-megabyte status payloads; serve thumbnails separately.
2. Make `/` an operator run page; move engineering and admin controls off the run workflow.
3. Remove "Save to Active Recipe": imaging changes create a draft revision.
4. Turn off auto-approval (all three policies); require a named approver who is not the author.
5. Stop creating AUTO-* programs from discovery, or keep them out of program lists.
6. Identify cameras by serial (or by device path for development webcams) and refuse to run on the wrong one.
7. Anchor tool regions to a located part pose instead of fixed image percentages.
8. Run discovery on demand and log one audit event per change, not per scan.
9. Honour limit/offset on the history and review APIs.
10. Map the equipment contract to a real handshake (trigger, ready, busy, result, ack, heartbeat) before using it inline.
