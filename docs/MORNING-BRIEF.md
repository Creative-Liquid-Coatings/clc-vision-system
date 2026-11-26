# Morning brief - CLC Vision (next), 19 Nov 2026

*Jarvis, overnight 18-19 Nov. Everything below was run and checked on CLC03-IT017; numbers are measured, not estimated.*

## The short version

- **A new vision application is running at http://127.0.0.1:8780.** Open it in your browser on this PC.
  Your legacy app is untouched on 8765: I could not stop it from my account (see "Blocked").
- I still had no access to your code (the Shared folder stayed empty and the tray node was offline), so I could not
  fix the old app line by line. Instead I built the target system from the research plan, clean-room, and reviewed
  the old app page by page from what it serves (`docs/LEGACY-REVIEW.md`).
- **Size:** about 14,700 lines of Python, 4,100 lines of browser code and 470 automated tests (all passing), all in git.
  It was built by five parallel build lanes against contracts I wrote first, then integrated, run end to end and
  checked page by page in a headless browser at 1366x768 and 1920x1080.

## What it does today (verified)

| Area | Evidence |
|---|---|
| Demo program on a synthetic part camera | Taught from images, then verified **26/26**: 12 good parts accepted; 14 defects each rejected by the intended check (clip 1, clip 2, wrong paint, bare hole, missing label, unseated part, scratch). Blurred images give **NOT EVALUATED**, never a guess. |
| Live loop | 23 simulated triggers: 19 OK, 4 NG, each NG caught by the right check. Cycle 770 ms median, 881 ms p95, in three similar parts: rendering the synthetic image (200-300 ms), the inspection itself (250-350 ms, almost all of it the pattern locator) and writing the lossless evidence image (160-230 ms). |
| Program Studio | Draw ROIs on the image, Teach limits from OK and NG images, see value-vs-limit bars and margins live, run the regression set, Save > Verify > Approve (never by the author) > Activate, revision diff. Geometry self-test 87/87 against the Python engine. |
| PLC Interface v1.0 | Full handshake against the virtual PLC: load program with signature check, trigger, TriggerAck in 16 ms, result with part-number echo, ack. Simulation results go out as code 6 (TEST) and the PLC logic rejects them. Studio 5000 UDTs export at exactly 128 and 400 bytes. Modbus TCP mirror on 127.0.0.1:1502. |
| Challenge parts (IATF 16949 10.2.4) | Production is blocked with reasons (shift start, program activation, camera change); red rabbits CH-101 to CH-103 each fail on the expected check; practice runs are kept apart from live runs. |
| Cameras | Identity by serial; binding states PENDING > CALIBRATED > CHALLENGED > VERIFIED; pypylon 26.10 (pylon 12.5) ready and tested against Basler's camera emulator; GenTL needs a producer. |
| Audit | Every change is in a hash-chained log; the chain verifies. |
| Your data | 434 legacy images imported (119 matched to the old verdicts and notes); the active Fender LH recipe is draft **P101**, opened on your real photos. Its automatic approval ("approved_by: new-part-form") was not carried over. |

## Found and fixed during the page-by-page check

The lanes were built in parallel, so the first full run exposed real integration bugs. All fixed and re-checked:
PLC page showed no assemblies and a lost heartbeat (shape mismatch); a bound camera showed as "unbound";
cycle time was blank; the Challenge page crashed on load; the audit time column was empty; Studio opened on the
wrong image set; the demo seed's colour catalogue depended on the locator; a label regex bug rejected every good label;
and Teach proposed two-sided limits for presence checks (a perfectly seated clip would have failed). The Teach rule
now puts the limit midway between the OK and NG populations, never tighter than the statistical limit, and presence
checks are one-sided. Studio's Teach button benefits too.

## Decisions worth your review

1. **Locator score limit 0.45** instead of the taught 0.78: a part with a missing label scored 0.65 because the label
   is inside the template, so the operator would have read "part not found" instead of "label missing". Position and
   rotation limits guard against false matches.
2. **Whole-frame focus is content-dependent**: a part without its label looked "blurry". Production stations should
   measure focus on a fixed fiducial (QA 13b condition a).
3. **Two whites are only 3.9 dE00 apart** in the synthetic catalogue; colour ID warns it may reject them as ambiguous.
   Expect the same with two near-identical factory whites on real parts.
4. Simulation and setup results never count as production; a fresh install starts in setup mode.
5. The demo program was approved by the seed's "demo-quality" user so the demo runs end to end. The audit log says
   it is demo content; nothing real is approved automatically.
6. USB webcam discovery is off on this instance so nothing in my session touches the camera your app uses.

## The legacy app, page by page (details in docs/LEGACY-REVIEW.md)

The landing page (`/review`) is 884 KB with 180 buttons and every role's controls; the live page can
"Save to Active Recipe" (changes a released recipe without approval); 27 of 32 programs were auto-created and all
approvals were automatic; tool regions are fixed image rectangles that do not follow the part; cameras are indices
with null serials; `/api/advanced/status` returns 4.9 MB; review pagination is ignored; background discovery
writes an audit event every few seconds. The review ends with the first ten fixes if the legacy app stays in use.

## Blocked / not done

- **Stopping the old app:** it runs under your Windows account and has no shutdown endpoint; I cannot stop another
  user's process. Close it from its window or tray icon, or reconnect the OpenClaw tray app and I will do it.
- **Your code:** still no access, so the legacy fixes are documented, not applied.
- **Speed:** the station stores and publishes a result only after writing the evidence image, so the PLC waits
  160-230 ms for a file write. The fix is to publish first and write evidence in the background, with a fault if the
  write fails. I left it for daylight because it touches the station, the evidence store and the Run page. The pattern
  locator also takes about 110 ms in a standalone process but 260-300 ms inside the server; I have not found why yet.
- No industrial camera attached, no EtherNet/IP adapter yet, users are not authenticated, and no human has clicked
  through the UI yet (headless browser only).
- The running instance lives in my agent session: it stops if the PC restarts. Restart with `scripts\start.ps1`
  (my account) or install your own copy from the bundle in the Shared folder.

## Suggested next steps

1. Click through http://127.0.0.1:8780 for ten minutes (README has the tour). Tell me what to change.
2. Give me code access (the paste command from last night, or reconnect the tray app): I apply the legacy fixes or
   we decide to move to this app.
3. Approve pricing of the launch kit (a2A2448-23gcPRO + lens + light) so a real camera can be bound and challenged.
4. Teach P101 on controlled images of the real Fender LH part (the legacy photos are uncontrolled).
5. Decide the EtherNet/IP route (OpENer on a small Linux box, or a comms card) and named log-in.

## Where things are

- Code: `C:\Users\W4-E9\code\clc-vision-next` (git). A copy for you: `C:\Users\W4-E9\Shared\clc-vision-next-2026-11-19\`
  (git bundle, docs, screenshots). Install: `git clone clc-vision-next.bundle`, then the README steps.
- Data and logs: `C:\Users\W4-E9\code\clc-vision-data` (database, evidence, library, logs).
- Research: synthesis v1.0 with all three fact-check passes folded in; lane 10 fault table v1.1.
