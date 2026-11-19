# Setting up a new part on the real camera: walkthrough (2026-11-19)

This is the step-by-step setup of a real part, done on the live station (CLC03-IT017) by driving the real app in a browser. It covers the camera, Auto-detect, creating and teaching the program, trying it, PLC tag names and a full PLC handshake over Modbus TCP. Every screenshot below comes from that run; nothing is simulated.

- **Part:** the grey automotive panel on the floor in front of the desk camera (ring with clips, white-tipped clips, vents, label).
- **Camera:** HD USB Camera (ELP, USB 32E4:9230, 1920 x 1080, wide angle). The old vision app still holds the USB device, so this run used it through the old app's live view (network camera NET-f699c01d8b). Once the old app is closed, the station opens the USB camera directly: 30 fps, with manual exposure, gain and focus saved with the program.
- **Station mode:** Test. Every result is flagged TEST and never releases a part. Production needs an approved program on a verified industrial camera.

## 1. Cameras

Cameras lists every camera by name, maker, resolution and connection (USB, network, GigE). Live view shows the live picture, the camera settings with their real ranges (exposure, gain, white balance, focus, video mode), and Use for this role. Settings are written to the camera, read back, and can be saved into a program.

![Cameras](walkthrough/01-cameras.jpg)
![Live view](walkthrough/02-live-view.jpg)

## 2. Run page before anything is set up

Test mode with no program shows a next-step card (Set up a new part) instead of a red Not ready banner.

![Run before](walkthrough/03-run-before.jpg)

## 3. Set up a new part (left menu: New part)

1. **Camera and part:** type the part name (Grey panel trial) and part number (TRIAL-001), check the live picture, then **Capture pictures of the good part**. Five pictures are saved without compression in the Library (collection grey-panel-trial-ok).
2. **Mark the part:** drag a box around the part (here 1100 x 519 px at 380, 560). Auto-detect looks only inside it, so the floor, the furniture and people walking by are ignored.
3. **Auto-detect:** every pixel inside the box is scanned for bright features (clips, tabs), dark features (holes, slots), vents and grilles, circles (plugs), straight edges and widths, labels, codes, colour regions and the best region for the part locator. Each candidate is scored by contrast over noise and by stability across the pictures. Result: **60 features**, 39 checks suggested and ticked (part locator, label, 16 clips, holes, slots, tabs, plug diameter, vents, part colour, image quality). The scan takes 2.3 to 2.6 s on 5 pictures.
4. **Create the program:** 8 s. The checks are built, taught on the pictures, and proven to pass on every picture. **Program 1 r1 “Grey panel trial”: 39 checks, every check passed, about 275 to 355 ms per inspection.** One feature (Tab 10) was left out because it was not stable across the pictures.

![Setup camera](walkthrough/04-setup-camera.jpg)
![Captured](walkthrough/05-captured.jpg)
![Part marked](walkthrough/06-part-marked.jpg)
![Auto-detect](walkthrough/07-auto-detect.jpg)
![Program created](walkthrough/08-program-created.jpg)

## 4. Try it on the station

**Try it now on the station** puts the draft on trial in Test mode; the Run page shows a TRIAL banner. Three software triggers on the real camera gave OK (TEST). Each cycle took 680 to 950 ms, including the wait for a fresh picture from the network camera.

![Run trial](walkthrough/09-run-trial.jpg)
![Run results](walkthrough/10-run-results.jpg)
![Studio](walkthrough/11-studio.jpg)
![Programs](walkthrough/12-programs.jpg)

## 5. Tags for your PLC project (changing tags)

PLC page, **Tags for your PLC project**:
- Type the I/O module name and the input and output tag names your PLC program uses (Studio 5000 naming rules are checked), then **Download tag list (tags.csv)**. Import the two UDT files (L5X) into Studio 5000, create the two tags with these names, and import tags.csv for the descriptions.
- **Check map:** pick the program. Check n is Res.CheckStatus[n-1], FailMask bit n-1, Res.CheckValue[n-1] (first 16 checks), and Res.FirstFailCheck = n. Download it as CSV for the HMI texts.
- Renaming a check in Program Studio changes only its text. Moving a check changes its bit, so download the check map again after editing a program.
- The program number is what the PLC requests (ProgramLoadReq), with the program signature as a check: a wrong signature gives fault 3003 and keeps triggers off.

![PLC tags and check map](walkthrough/13-plc-tags.jpg)

## 6. PLC connectivity over Modbus TCP

The PLC test client (python -m clcvision.plc.testclient) acted as the line PLC: a separate program connected to the station's Modbus TCP server (port 1502), took the output assembly and ran the PLC side of the handshake. Every tag change in both directions was recorded (walkthrough/plc/*.trace.csv and .md).

| Scenario | Result | What was proven |
|---|---|---|
| Start-up | 6/6 PASS | master owns the outputs, PLC heartbeat seen in 26 ms, interface version 16#0100, program 1 loaded and its signature verified, TriggerReady |
| Handshake, 10 parts | 8/8 PASS | trigger to TriggerAck within 25 ms, PartSeq echoed, unique InspectionIDs, every result TEST (code 6) in Test mode, ResultValid dropped after ResultAck |
| Changeover | 11/11 PASS | missing program gives fault 3001; wrong signature gives 3003 with triggers inhibited; a rogue trigger is refused (warning 2101, no result); recovery with the right signature |
| Heartbeat loss | 11/11 PASS | heartbeat lost after 1013 ms (fault 1001), station not ready, fault latched until reset, normal cycles after recovery |
| Soak, 60 parts | 12/12 PASS | 60/60 results, 0 lost, 0 duplicated; TriggerAck p50 16 ms, max 33 ms; trigger to result p50 957 ms |

The trigger-to-result time is dominated by the network camera (the old app's live view at a few frames per second). Direct USB, or an industrial camera with a hardware trigger, removes most of it.

![PLC page with the Modbus master connected](walkthrough/14-plc-modbus-master.jpg)
![Run page, PLC-triggered results](walkthrough/15-run-plc-triggered.jpg)
![Results](walkthrough/16-results.jpg)

## 7. What the run found, and what was changed

- **False rejects from lighting drift:** in the first 60-part soak, 5 good parts in a row were rejected while the picture was 1 to 2 % brighter (image mean 103.1 to 104.0 against 102.0 to 102.9). Clips read “too big”, holes and slots “too small”. Cause: limits taught from five almost identical pictures were tight and two-sided.
- **Fix:** Auto-detect presence checks now have a lower limit only, at 60 % of the taught area. A missing clip or a blocked hole removes most of the area; drift moves it a few percent. Vents checked by area keep a floor half a slot below the taught value, so one blocked slot still fails. The program was rebuilt from the same pictures (signature now 16#9B165F2C).
- **Re-test, 120 parts over Modbus:** 18/18 PLC checks PASS, 120/120 results, 0 lost, 0 duplicated, **119 OK and 1 NG**. The NG was the vent slot count (it read 5 of 6 slots once): a low-contrast vent under office light. Controlled lighting fixes it; for now that check can also be switched to an area check in Program Studio.
- Also fixed during the run: Test mode no longer shows Not ready for a new or swapped camera; the Run counters show the TEST results in Test mode; the top bar no longer flickers or raises a toast on every PLC cycle; the PLC test panel is off while a Modbus master owns the outputs, and it stops by itself when the station goes to Production.

## 8. Before this part goes to production

1. Close the old vision app, so the station uses the USB camera directly (30 fps, manual exposure saved with the program). Re-run Auto-detect then.
2. Fixed lighting and exposure; the office light varies.
3. Real bad parts: take a clip off, cover the label and so on, capture them in the Library labelled NG, and run Regression in Program Studio. Every NG must fail. This program has not yet seen a real defective part.
4. Verify in Studio, Quality approves, activate, then run the challenge (red-rabbit) parts.
5. Production needs an industrial camera with a serial number (GigE Vision / USB3 Vision). USB cameras stay Test-only unless you decide otherwise.
6. Connect the line PLC: set CLCV_MODBUS_HOST to the address of the network card on the PLC network, allow only the PLC through the firewall, and follow docs/PLC-MODBUS-TEST.md (register map, word order, heartbeat, handshake).

Files: screenshots in docs/walkthrough; PLC traces and summaries in docs/walkthrough/plc (first run) and docs/walkthrough/plc-soak-hardened (re-test); walk.json is the scripted run log.
