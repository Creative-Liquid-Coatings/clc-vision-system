# CLC Vision System - next

A clean-room build of the target system from the machine-vision research (`research/machine-vision/00-synthesis.md` v1.0).
It is a vision *device*: cameras identified by serial number; programs that are taught, verified, approved and signed;
fail-closed judgement; red-rabbit challenge parts; the PLC Interface Specification v1.0 with a virtual PLC. On top sits
a web UI for operators, technicians, engineers and Quality.

Built overnight 18-19 Nov 2026. **Prototype.** It runs end to end on a synthetic camera and on replayed images. The
Basler driver is tested against pylon's camera emulator only, there is no fieldbus adapter yet, and users are selected,
not authenticated. Not for production release.

## Start

On CLC03-IT017 it is already running at **http://127.0.0.1:8780** (the legacy app keeps port 8765).

```powershell
.\scripts\start.ps1      # background server, opens the browser; options -Port, -Data, -Uvc
.\scripts\stop.ps1       # stops the python server on 8780
```

On a fresh machine (Python 3.11 via uv):

```powershell
uv venv .venv --python 3.11
uv pip install -e ".[cameras,dev]"
.venv\Scripts\python -m clcvision serve                        # the first start seeds the demo program
.venv\Scripts\python -m clcvision import-legacy <export folder> # read-only import of a legacy export
.venv\Scripts\python -m clcvision check                        # drivers, bindings, programs, audit chain
.venv\Scripts\python -m pytest                                 # 470 tests
```

Settings (environment): `CLCV_DATA` (default `~/code/clc-vision-data`), `CLCV_PORT` (8780), `CLCV_HOST` (127.0.0.1),
`CLCV_STATION` (station-1), `CLCV_MODBUS_PORT` (1502), `CLCV_UVC=0` to skip USB webcam discovery.

### macOS: external USB cameras (Test mode)

Install the native capture extra, then start locally from Terminal:

```sh
uv venv --python 3.11
uv pip install -e '.[mac-camera,dev]'
CLCV_DEV_CAMERAS=1 .venv/bin/python -m clcvision serve
```

Allow the launcher in **System Settings → Privacy & Security → Camera** if prompted by a capture application.
The Cameras page lists attached USB cameras without opening them, and refreshes on plug/unplug.
Select **Use for this station** to bind the desired camera. V2 opens it by its macOS device ID, not its
position in the device list. The built-in webcam and Continuity Camera are excluded from this USB path.
For cameras that expose standard USB Video Class lens controls, **Live view** shows the hardware Zoom,
Autofocus and manual Focus controls, with ranges and read-back from the camera. The video stream stays in
AVFoundation; the control backend does not claim or detach the OS camera interface. Windows-specific
controls and format selection are not available on this backend. USB webcam frames remain non-production.

## Ten-minute tour

1. **Run** (operator screen): a big OK / NG tile, the image with overlays, every check's value against its limits,
   the first failing check with its corrective action, counters and cycle time. In simulation mode a technician can
   press **Trigger** (F5); every fifth synthetic part has a defect.
2. **Programs > P1 > Studio**: the demo program has a locator, two clips, a hole plug, the paint colour (CIEDE2000
   against a 9-paint catalogue), a Data Matrix and a paint-surface check. Click a tool, drag its ROI, press **Teach**
   on OK / NG images and watch the limits and margins. **Regression** runs the program over its 12 OK and 14 NG
   images. The revision bar goes Save draft > Verify > Approve (never by the author) > Activate.
3. **Programs > P101**: the legacy "Fender LH Forest Green" recipe, imported as a draft on the real legacy photos.
   Its locator is not taught yet, so Studio answers NOT EVALUATED and says what to do next.
4. **Results**: every inspection with judgement, first fail, reason code and flags; open one for its evidence.
5. **Challenge**: why production is blocked (shift start, program activation, camera change), the red-rabbit
   catalogue and the records (IATF 16949 clause 10.2.4).
6. **PLC / IO**: start the virtual PLC, load program 1 with its signature, trigger part numbers and watch the
   handshake trace. Download the Studio 5000 UDTs and the tag map. A Modbus TCP mirror listens on 127.0.0.1:1502.
7. **Cameras**: drivers (pylon ready; GenTL needs a producer), cameras with identity strength, and bindings that
   move PENDING > CALIBRATED > CHALLENGED > VERIFIED.
8. **Diagnostics**: every ready condition with the reason and the fix.
9. **Library / Audit**: 498 images (demo and legacy import), and the hash-chained audit log with chain verification.

Switch user (top right) to see what each role may do. `/static/selftest.html` checks the Studio's geometry against
the Python engine (87 checks).

## What is real and what is demo

| Real | Demo or not yet |
|---|---|
| Engine, 11 tool types, teach, executor and fail-closed judgement | A synthetic camera and replay folders stand in for industrial cameras |
| Program revisions, verify, approval rules, signatures, audit chain | Demo program 1 was approved by the seed's "demo-quality" user so the demo runs; the audit log says so |
| Station state machine, one stored result per trigger, evidence, counters | The station runs in **simulation** mode: results are TEST and never count as production |
| PLC interface v1.0 data map, handshake, virtual PLC, Modbus mirror, UDT export | No EtherNet/IP adapter yet (OpENer on a Linux box or a comms card) |
| Camera fleet: identity by serial, binding states, health metrics | The pylon driver is tested on the emulator only; GenTL is untested |
| Legacy import: 434 images with legacy metadata, P101 draft | Users are selected, not authenticated |

## Documents

- `docs/ARCHITECTURE.md`: rules, geometry conventions, module map, the inspection loop.
- `docs/LEGACY-REVIEW.md`: page-by-page review of the legacy app, mapped to this one.
- `docs/MORNING-BRIEF.md`: what was built overnight, what was verified, what comes next.
- `docs/REQUESTS-FOR-IT.md`: what IT has to change on the station PC (camera network card, firewall, shift-report
  share, start-up task, power settings), step by step, with how to check each change.

## Layout

```
clcvision/
  model/        contracts: status codes, geometry, cameras, programs, results
  acquisition/  drivers: pylon, GenTL, UVC (development), replay, synthetic part camera
  fleet/        camera registry, bindings and their states, health
  tools/        inspection tools          engine/   executor, teach, overlays
  store/        SQLite + codec            runtime/  programs, station, challenge parts, audit
  plc/          interface v1.0 map, handshake engine, virtual PLC, Modbus mirror, UDT export
  library/      image library             importer/ legacy import
  web/          FastAPI app, pages, Program Studio
  seed.py       demo content              app_context.py, __main__.py
tests/          470 tests                 scripts/  start.ps1, stop.ps1
```


## Setting up a part (2026-11-19)

Station modes are Test and Production. New part (left menu) goes from the live camera to a taught program in a few minutes: capture good-part pictures, mark the part, Auto-detect, create, try it. The full real-camera walkthrough, with PLC connectivity over Modbus TCP, is in docs/WALKTHROUGH-REAL-CAMERA.md. The PLC test client (python -m clcvision.plc.testclient) acts as a line PLC; see docs/PLC-MODBUS-TEST.md.

