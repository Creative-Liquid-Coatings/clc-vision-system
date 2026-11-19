# PLC over Modbus TCP: connecting a real PLC or HMI, and the test evidence

This page is for the controls engineer who connects a line PLC (for example a CompactLogix with a Modbus TCP
client AOI), an HMI or any other Modbus master to CLC Vision. It covers the register map, the word order, the
heartbeat rule, the handshake step by step, a timing diagram, and the results we measured with the external PLC
test client. The interface itself is defined in the PLC interface spec v1.0 (research lane 10, sections 4.1-4.3).
The app is the Modbus TCP server; the PLC is the client (master).

Files:

- clcvision/plc/client.py: a PLC-side Modbus TCP client that runs the handshake by tag name (reference implementation).
- clcvision/plc/testclient.py: the external PLC test client (python -m clcvision.plc.testclient), scenarios and tag traces.
- Generated register map (always current, built from clcvision/plc/map.py): PLC / IO page, link
  "Modbus register map: CSV / Markdown", or GET /api/plc/export/modbus_register_map.csv and .md.
- Tests: tests/test_plc_client.py, tests/test_plc_client_sim.py.

## 1. Connect

- Address: the PC running CLC Vision, TCP port 1502 by default (setting CLCV_MODBUS_PORT). Unit id: any.
- Only ONE master may own the output assembly. The first accepted write makes the Modbus master the owner and
  starts heartbeat supervision. While another owner holds it (for example the built-in virtual PLC on the PLC / IO
  page), every write is refused with Modbus exception 04. Stop the virtual PLC first (PLC / IO page, Stop; or
  POST /api/plc/virtual with action "stop" as a technician). The test client does this for you.
- Reading is always allowed, so an HMI can watch the input assembly while a PLC owns the outputs.
- The PLC / IO page shows who the master is: owner, client address (host:port of every connected Modbus
  client), Modbus server endpoint, heartbeat counter, time since the heartbeat last changed, time since the last
  accepted write and the write count.

## 2. Wire rules

- Output assembly, PLC to vision: holding registers 0-63 (32 DINTs). Read FC3, write FC16. Write all 64 registers
  in one request so the device never sees a half-updated image, and write data words in an EARLIER request than
  the flag that uses them (PartSeq before Trigger, ProgramNumberReq before ProgramLoadReq).
- Input assembly, vision to PLC: input registers 0-199 (100 DINTs), read with FC4, at most 125 registers per
  request (for example 0-99 and 100-199). Registers 0-99 hold every handshake bit and the result header. The same
  data is mirrored read-only at holding registers 1000-1199 for masters that can only use FC3.
- DINT i = registers 2i and 2i+1, LOW word first (word order CDAB); the bytes inside each register are big-endian,
  as Modbus defines. REAL values are IEEE-754 singles with the same word order.
- BOOL at DINT d, bit b: register 2d + (b // 16), bit b % 16. Bits 16-31 of a DINT are in the HIGH word. Example:
  PLCHeartbeatOK is DINT 0 bit 27, so input register 1 bit 11.
- Text and SINT arrays: 4 elements per DINT; element 2j of a register pair is in bits 0-7, element 2j+1 in bits 8-15.
- Unused registers read 0; write 0 to spare output registers.

Output assembly (holding registers, R/W):

| Tag | Register | Meaning |
|---|---|---|
| TriggerEnable | HR 0 bit 0 | Arms acquisition. 0 = inhibit |
| Trigger | HR 0 bit 1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck |
| ResultAck | HR 0 bit 2 | Acknowledges the presented result; drop it after ResultValid drops |
| BufferResultsEnable | HR 0 bit 3 | 0 = strict lock-step (default); 1 = queue up to 8 results |
| CmdReq | HR 0 bit 4 | Execute CmdCode / CmdParam |
| ProgramLoadReq | HR 0 bit 5 | Load ProgramNumberReq; only accepted when not Busy |
| FaultReset | HR 0 bit 6 | Clears latched faults whose cause is gone |
| ClearExposureComplete | HR 0 bit 7 | Clears ExposureComplete |
| SetOffline | HR 0 bit 8 | PLC requests Offline |
| TestMode | HR 0 bit 9 | Results flagged test; ResultOK forced 0 |
| ChallengeMode | HR 0 bit 10 | Challenge (red-rabbit) verification |
| ResetCounters | HR 0 bit 11 | Clears the counters |
| AbortInspection | HR 0 bit 12 | Abort the current inspection (code 5) |
| LaunchMode | HR 0 bit 13 | Safe-launch period |
| PLC_Heartbeat | HR 2-3 | Increment every 100-250 ms |
| ProgramNumberReq | HR 4-5 | Requested program number 0-999 |
| VariantNumber | HR 6-7 | 0-255, applied at the next trigger |
| PartSeq | HR 8-9 | Part sequence number, +1 per part; 0 = unknown |
| CmdCode, CmdParam1-4 | HR 10-11, 12-19 | Command interface |
| ChallengePartID | HR 20-21 | Loaded challenge part |
| OperatorID | HR 22-23 | Badge / user number |
| PLC_StationState | HR 24-25 | Machine PackML state, for logging |
| PartIDLen, PartID | HR 26-27, 28-41 | MES lot or serial (28 characters) |
| InterfaceVersionExpected | HR 62-63 | 16#0100 |

Key input tags (input registers, R; the full list is in the generated map):

| Tag | Register | Meaning |
|---|---|---|
| SystemReady, Online, TriggerReady | IR 0 bits 0, 1, 2 | Start-up complete; online; a trigger now will be inspected |
| TriggerAck, ExposureComplete, Busy | IR 0 bits 3, 4, 5 | Trigger latched (also for refused triggers); image taken; inspecting |
| ResultValid, ResultToggle | IR 0 bits 6, 7 | Result block valid (frozen until ResultAck); inverts per result |
| ResultOK, ResultNG | IR 0 bits 8, 9 | Pass / reject (only when valid; never OK for test results) |
| MissedTrigger | IR 0 bit 11 | Trigger while not ready (latched until FaultReset) |
| ProgramLoading, ProgramLoadDone, ProgramLoadFailed | IR 1 bits 0, 1, 2 | Program change |
| Fault, Warning | IR 1 bits 3, 4 | See FaultCode / WarningCode |
| PLCHeartbeatOK | IR 1 bit 11 | The PLC heartbeat is changing |
| ResultIsTest | IR 1 bit 14 | The presented result is a test or challenge result |
| NotReadyReasons | IR 2-3 | Bit mask of reasons (bit 2 TriggerEnable off, bit 10 PLC heartbeat lost, ...) |
| OfflineReason | IR 4-5 | 0 online, 2 not in production / no owner, 4 loading, 5 fault, 6 comms or heartbeat lost |
| HeartbeatEcho, VisionHeartbeat | IR 8-9, 10-11 | Copy of PLC_Heartbeat; device counter, +1 every 100 ms |
| ActiveProgramNumber, Revision, Signature | IR 12-13, 14-15, 16-17 | Loaded program; signature = first 4 bytes of its SHA-256 |
| FaultCode, WarningCode | IR 20-21, 22-23 | Highest active fault; latest warning |
| AcqCount, LatchedPartSeq | IR 32-33, 34-35 | +1 per exposure; PartSeq captured at the trigger |
| Res.PartSeqEcho, Res.InspectionID | IR 36-37, 38-39 | Part of the presented result; unique increasing id |
| Res.ProgramNumber, Res.ProgramSignature | IR 40-41, 42-43 | Program that produced it |
| Res.TotalStatusCode | IR 46-47 | 1 OK, 2 NG, 3 not evaluated, 4 timeout, 5 aborted, 6 test, 7/8 challenge |
| Res.FailMask, Res.ErrorMask | IR 48-49, 50-51 | Bit n = check n+1 NG / not evaluated |
| Res.FirstFailCheck, Res.ReasonCode, Res.CycleTime_ms | IR 52-53, 54-55, 56-57 | Diagnostics |
| Res.CheckStatus | IR 80-95 | Per-check status, 32 SINTs |
| Cnt.ResultQueueDepth | IR 166-167 | Results waiting for delivery |
| InterfaceVersion | IR 198-199 | 16#0100 = v1.0 |

## 3. Heartbeat rule

- The PLC changes PLC_Heartbeat (HR 2-3) every 100-250 ms; the test client uses 100 ms.
- If it does not change for 1 s the device raises fault 1001 "PLC heartbeat lost": PLCHeartbeatOK 0, Online 0,
  OfflineReason 6, NotReadyReasons bit 10, TriggerReady 0, outputs treated as 0, results in flight discarded. The
  station's own status shows "PLC heartbeat lost".
- The fault stays latched after the heartbeat returns: FaultReset clears it (a reset while the heartbeat is still
  missing changes nothing).
- The PLC watches the device the same way: VisionHeartbeat must change (every 100 ms; alarm after 1 s) and
  HeartbeatEcho must follow PLC_Heartbeat.

## 4. The handshake, step by step

A. Start-up (once)

1. Write the whole output image with InterfaceVersionExpected = 16#0100, TriggerEnable = 0 and a changing
   PLC_Heartbeat. This first write makes the PLC the owner.
2. Wait for PLCHeartbeatOK = 1 (IR 1 bit 11) and check InterfaceVersion = 16#0100 (IR 198-199).
3. If Fault, Warning or MissedTrigger is set from before, do a fault reset (F).
4. Select and verify the program (D). Then set TriggerEnable = 1 and wait for TriggerReady = 1 (IR 0 bit 2).

D. Program select with the signature check

1. Wait for Busy = 0 and Cnt.ResultQueueDepth = 0, then TriggerEnable = 0.
2. Write ProgramNumberReq (HR 4-5); in a later write set ProgramLoadReq (HR 0 bit 5).
3. The device answers ProgramLoading, then ProgramLoadDone or ProgramLoadFailed (with FaultCode, e.g. 3001 not
   found, 3002 not approved).
4. On Done compare ActiveProgramNumber with the request and ActiveProgramSignature with the signature approved for
   that program in the PLC. A mismatch is PLC fault 3003: keep TriggerEnable = 0 and alarm.
5. Drop ProgramLoadReq; the device clears Done / Failed. Re-arm (TriggerEnable = 1) only after a good check.

C and B. One part

1. Wait for TriggerReady = 1. Write PartSeq (HR 8-9; +1 per part) and, if used, VariantNumber / PartID.
2. In the next write set Trigger (HR 0 bit 1) and hold it.
3. The device sets TriggerAck (IR 0 bit 3) within 200 ms, together with LatchedPartSeq = PartSeq and AcqCount + 1.
   If AcqCount did not move, the trigger was refused (MissedTrigger set, warning 2101): reject the part.
4. Drop Trigger. The device drops TriggerAck.
5. Wait for ResultValid = 1 with a new ResultToggle / Res.InspectionID. The result block is frozen until you
   acknowledge: read it (registers 0-99, plus 100-199 if you need check values or text).
6. Verify: Res.PartSeqEcho = the part's PartSeq (else fault 1202, reject), Res.ProgramNumber and
   Res.ProgramSignature = the verified program. The part PASSES only if ResultOK = 1, ResultNG = 0,
   Res.TotalStatusCode = 1 and ResultIsTest = 0. Everything else is a reject (fail closed).
7. Set ResultAck (HR 0 bit 2). The device drops ResultValid. Drop ResultAck. The next result (if any) follows.

F. Fault reset

Raise FaultReset (HR 0 bit 6) and hold it until Fault = 0, at most 2 s, then drop it. Faults whose cause persists
stay active. MissedTrigger and the warning are cleared by the same edge.

Test mode: in the station's Test mode (and with TestMode = 1) every result is TEST: Res.TotalStatusCode 6,
ResultIsTest 1, ResultOK 0, so a test result can never pass a part. Any PLC owner may drive a Test-mode station;
this is how a real PLC is commissioned against the synthetic camera.

## 5. Timing diagram (one part, measured on localhost)

    PLC  PartSeq     ==X==== N ========================================================
    PLC  Trigger     ____/~~~~~~~~\________________________________________________
    VIS  TriggerAck  _______/~~~~~~~~\_____________________________________________
    VIS  LatchedPartSeq ====X===== N ==============================================
    VIS  Busy        _______/~~~~~~~~~~~~~~~~~~~~~~~\______________________________
    VIS  ResultValid ________________________________/~~~~~~~~~~\__________________
    VIS  Res.*       ================================X result N (frozen) X=========
    PLC  ResultAck   _____________________________________/~~~~~~~~\_______________
    VIS  TriggerReady~~~\____________________________________________/~~~~~~~~~~~~~
                         |<-- 9.8 ms --->|                    |<-7.8->|
                         |<------------ 77 ms (p50) -------->|
                    Trigger write to TriggerAck p50 9.8 ms; to ResultValid p50 77 ms;
                    ResultAck to ResultValid drop p50 7.8 ms (300-cycle soak, Test mode).

## 6. CompactLogix notes

- Use a Modbus TCP client AOI or socket-based routine that runs cyclically: one FC16 write of 64 registers from an
  INT[64] buffer, and two FC4 reads (0-99, 100-199) into an INT[200] buffer, every 20-50 ms.
- Logix stores DINTs little-endian, so a COP of the output UDT / DINT[32] into INT[64] normally gives the LOW word
  first, which is the order the device expects; likewise COP from INT[200] into the input UDT. Verify with the
  generated register map (for example InterfaceVersion must read 16#0100 = 256 in IR 198, 0 in IR 199).
- The UDT and tag exports on the PLC / IO page (UDT_CLCVision_Out.L5X, UDT_CLCVision_In.L5X) have the same
  layout as the register blocks, so one COP per direction is enough.
- Keep the AOI rules: TriggerAck within 200 ms, echo checks, signature check after each load, PassCond as above.

## 7. The test client

    python -m clcvision.plc.testclient [handshake changeover heartbeat-loss soak hold | all] --out <folder>
        --host 127.0.0.1 --port 1502 --http http://127.0.0.1:8780 --program 1 --cycles 10 --soak-cycles 300

- Start-up always runs first. It stops the virtual PLC over HTTP (technician cookie), takes the output assembly,
  learns the approved signature from the program list (or --signature 16#XXXXXXXX), loads and arms.
- handshake: N cycles with all checks (ack time, echo, unique increasing ids, fail-closed result bits).
- changeover: missing program (device 3001), switch to --alt-program if the station has a second approved
  program, wrong signature (PLC 3003, triggers inhibited, a rogue trigger is refused), recovery.
- heartbeat-loss: stop the heartbeat with the connection open, measure detection, check the device and the web
  API, reset while the cause persists, resume, reset, one cycle.
- soak: N cycles, latency p50 / p95 / max, zero lost and zero duplicated results by part-seq echo, station result
  counters must grow by exactly N.
- hold: keep the master connected for --hold-s seconds (a cycle every --hold-cycle-s), for screenshots.
- Output in the folder: <scenario>.trace.csv and .trace.md (every tag change in both directions with time,
  register and decoded meaning; heartbeat ticks are in the CSV only), summary.json and summary.md. Exit code 0 =
  every check passed. --no-http runs Modbus only (the virtual PLC must already be stopped).

## 8. Measured results

Own app instance (temp data dir, port 8792 / Modbus 1512, station in Test mode, demo program 1 rev 1
16#36C2779A on the synthetic camera), master on the same PC, 2026-11-19. Evidence:
clc-vision-data/plc-trace (summary.md, *.trace.csv / .md, plc-page-modbus-master.png).

- All 48 checks passed in 36 s.
- Start-up: PLCHeartbeatOK 18 ms after the first write; program load 41 ms; TriggerReady 13 ms after arming.
- Handshake, 10 cycles: Trigger to TriggerAck p50 8.9 / p95 21.6 / max 21.6 ms; Trigger to ResultValid p50 68 /
  p95 109 ms; every echo correct; all results TEST (code 6) as Test mode requires.
- Changeover: program 999 refused with ProgramLoadFailed and fault 3001; wrong signature detected as PLC fault
  3003 with TriggerEnable kept off and NotReadyReasons "TriggerEnable off"; a rogue trigger got TriggerAck after
  4 ms but was refused (MissedTrigger, warning 2101, no image, no result); fault reset and recovery OK.
- Heartbeat loss: detected 1000 ms after the last heartbeat write (fault 1001, OfflineReason 6, station not ready
  "PLC heartbeat lost", web API heartbeat not OK); a reset while the heartbeat was still missing kept 1001; after
  resuming, PLCHeartbeatOK returned in 62 ms, the fault stayed latched until FaultReset (52 ms), TriggerReady 1 ms
  later, next cycle OK.
- Soak, 300 cycles: 300/300 results, 0 lost, 0 duplicated, 580 cycles/min. Trigger to TriggerAck p50 9.8 / p95
  17.7 / max 22.7 ms; Trigger to ResultValid p50 77 / p95 106 / max 143 ms; ResultAck to ResultValid drop p50 7.8 /
  p95 18.0 / max 19.7 ms; device cycle time p50 15 / p95 22 / max 70 ms; the station stored exactly 300 results.
- Master supervision: 100 ms heartbeat, HeartbeatEcho never more than 1 count behind, largest VisionHeartbeat gap
  375 ms (limit 1 s).
- Times are measured by the master: they include the Modbus round trips (about 1 ms on localhost) and the device
  scan. The in-process tests (fake station, 0.4 s heartbeat timeout) also prove a real switch between two approved
  programs (7 to 8).

## 9. Known limitations

- Ownership is per transport, not per client: every Modbus master is "modbus", so a second Modbus master can also
  write. Run one master.
- A Modbus master that disconnects stays the owner (the server is not told about the closed socket): the device
  shows fault 1001 and the virtual PLC cannot start until the app restarts or a new Modbus master resets the fault.
- Input changes are seen at poll time: a level shorter than the poll period would not show in the trace (the
  handshake only uses held levels, so none is missed).
- The live run had only one approved program on the station, so the program switch was proven in-process only.
