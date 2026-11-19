# Changeover (4.1.5 D): missing program, program switch, wrong signature (3003) and recovery

224 events; t = ms since start. PLC->VIS = written by the master (write confirmed); VIS->PLC = seen in the input assembly (poll time); PLC = AOI decision; SIM = step or check. HR = holding registers (outputs), IR = input registers; 'HR 0.1' = register 0 bit 1.
50 heartbeat counter ticks (PLC_Heartbeat, HeartbeatEcho, VisionHeartbeat) are in the CSV only.

| t ms | dir | tag | old -> new | registers | meaning | note |
|---:|---|---|---|---|---|---|
| 0.0 | SIM |  |  |  |  | **scenario changeover: Changeover (4.1.5 D): missing program, program switch, wrong signature (3003) and recovery** |
| 0.0 | VIS->PLC | SystemReady |  -> 1 | IR 0.0 | Start-up complete. | state at scenario start |
| 0.0 | VIS->PLC | Online |  -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). | state at scenario start |
| 0.0 | VIS->PLC | ExposureComplete |  -> 1 | IR 0.4 | Image acquired; the part may move. | state at scenario start |
| 0.0 | VIS->PLC | CmdReady |  -> 1 | IR 0.12 | Ready for a command. | state at scenario start |
| 0.0 | VIS->PLC | PLCHeartbeatOK |  -> 1 | IR 1.11 | PLC heartbeat is changing. | state at scenario start |
| 0.0 | VIS->PLC | StorageOK |  -> 1 | IR 1.13 | Evidence storage OK. | state at scenario start |
| 0.0 | VIS->PLC | NotReadyReasons |  -> 256 | IR 2-3 | result buffer full | state at scenario start |
| 0.0 | VIS->PLC | VisionStatePackML |  -> 6 | IR 6-7 | EXECUTE | state at scenario start |
| 0.1 | VIS->PLC | HeartbeatEcho |  -> 103 | IR 8-9 | Copy of PLC_Heartbeat. | state at scenario start |
| 0.1 | VIS->PLC | VisionHeartbeat |  -> 1106 | IR 10-11 | Counter incremented every 100 ms by the device. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramNumber |  -> 1 | IR 12-13 | Active program number. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramRevision |  -> 1 | IR 14-15 | Active program revision. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramSignature |  -> 1249865816 | IR 16-17 | 16#4A7F7058 | state at scenario start |
| 0.1 | VIS->PLC | AcqCount |  -> 10 | IR 32-33 | Increments per exposure. | state at scenario start |
| 0.1 | VIS->PLC | LatchedPartSeq |  -> 10 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. | state at scenario start |
| 0.1 | VIS->PLC | Res.PartSeqEcho |  -> 10 | IR 36-37 | PartSeq of the presented result. | state at scenario start |
| 0.1 | VIS->PLC | Res.InspectionID |  -> 13 | IR 38-39 | Unique, increasing; key to the evidence images. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProgramNumber |  -> 1 | IR 40-41 | Program that produced the result. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProgramSignature |  -> 1249865816 | IR 42-43 | 16#4A7F7058 | state at scenario start |
| 0.1 | VIS->PLC | Res.TotalStatusCode |  -> 6 | IR 46-47 | TEST | state at scenario start |
| 0.1 | VIS->PLC | Res.CycleTime_ms |  -> 808 | IR 56-57 | Trigger to result. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProcessTime_ms |  -> 345 | IR 58-59 | Processing time. | state at scenario start |
| 0.1 | VIS->PLC | Res.Timestamp_us |  -> 1795097321866000 | IR 60-63 | 2026-11-19T14:08:41.866+00:00 | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseX_mm |  -> 912 | IR 72-73 | Part pose X. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseY_mm |  -> 822 | IR 74-75 | Part pose Y. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseTheta_deg |  -> -0.00571 | IR 76-77 | Part pose angle. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseScore |  -> 0.9941 | IR 78-79 | Locator score. | state at scenario start |
| 0.2 | VIS->PLC | Res.CheckStatus |  -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=OK, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=OK, 32=OK | state at scenario start |
| 0.2 | VIS->PLC | Res.CheckValue |  -> [102.4,0.9941,717,171,163,546,102,65,59,58,200,76,76,424,121,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. | state at scenario start |
| 0.2 | VIS->PLC | Cnt.ChallengeLastPassAge_min |  -> -1 | IR 168-169 | Minutes since the last challenge window passed. | state at scenario start |
| 0.2 | VIS->PLC | Cnt.CameraStatusMask |  -> 1 | IR 172-173 | Bit per camera slot: OK. | state at scenario start |
| 0.2 | VIS->PLC | CameraRequiredMask |  -> 1 | IR 176-177 | Camera slots used by the active program. | state at scenario start |
| 0.2 | VIS->PLC | CameraIdentityOKMask |  -> 1 | IR 178-179 | Slot serial matches the station manifest (binding). | state at scenario start |
| 0.2 | VIS->PLC | Res_CameraMask |  -> 1 | IR 182-183 | Slots that contributed to the presented result. | state at scenario start |
| 0.2 | VIS->PLC | InterfaceVersion |  -> 256 | IR 198-199 | 16#0100 | state at scenario start |
| 0.2 | PLC->VIS | TriggerEnable |  -> 1 | HR 0.0 | Arms acquisition (hardware line or bit). 0 = inhibit. | state at scenario start |
| 0.4 | PLC->VIS | PLC_Heartbeat |  -> 104 | HR 2-3 | PLC increments it every 100-250 ms. | state at scenario start |
| 0.4 | PLC->VIS | ProgramNumberReq |  -> 1 | HR 4-5 | Requested program number 0-999. | state at scenario start |
| 0.4 | PLC->VIS | PartSeq |  -> 10 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | state at scenario start |
| 0.6 | PLC->VIS | InterfaceVersionExpected |  -> 256 | HR 62-63 | 16#0100 | state at scenario start |
| 0.6 | SIM |  |  |  |  | **1. request program 999, which does not exist on the station** |
| 1.7 | PLC->VIS | TriggerEnable | 1 -> 0 | HR 0.0 | Arms acquisition (hardware line or bit). 0 = inhibit. | D.1 changeover to program 999: TriggerEnable off |
| 2.2 | PLC->VIS | ProgramNumberReq | 1 -> 999 | HR 4-5 | Requested program number 0-999. | D.2 ProgramNumberReq = 999 |
| 3.7 | PLC->VIS | ProgramLoadReq | 0 -> 1 | HR 0.5 | Load ProgramNumberReq. Only accepted when not Busy. | D.2 ProgramLoadReq (program 999) |
| 8.5 | VIS->PLC | Online | 1 -> 0 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 8.5 | VIS->PLC | ProgramLoading | 0 -> 1 | IR 1.0 | Program load in progress. |  |
| 8.5 | VIS->PLC | NotReadyReasons | 256 -> 12 | IR 2-3 | TriggerEnable off; no program / loading |  |
| 8.5 | VIS->PLC | OfflineReason | 0 -> 4 | IR 4-5 | program loading |  |
| 8.5 | VIS->PLC | VisionStatePackML | 6 -> 2 | IR 6-7 | STOPPED |  |
| 33.0 | VIS->PLC | ProgramLoading | 1 -> 0 | IR 1.0 | Program load in progress. |  |
| 33.0 | VIS->PLC | ProgramLoadFailed | 0 -> 1 | IR 1.2 | Program load failed; see FaultCode. |  |
| 33.0 | VIS->PLC | Fault | 0 -> 1 | IR 1.3 | A fault is active; see FaultCode. |  |
| 33.0 | VIS->PLC | NotReadyReasons | 12 -> 516 | IR 2-3 | TriggerEnable off; fault active |  |
| 33.0 | VIS->PLC | OfflineReason | 4 -> 5 | IR 4-5 | fault |  |
| 33.0 | VIS->PLC | VisionStatePackML | 2 -> 11 | IR 6-7 | HELD |  |
| 33.0 | VIS->PLC | FaultCode | 0 -> 3001 | IR 20-21 | 3001 Program number not found |  |
| 33.0 | VIS->PLC | ActiveFaultCount | 0 -> 1 | IR 24-25 | Number of queued faults. |  |
| 33.1 | PLC | **load failed** |  -> 3001 |  |  | **program 999 refused by the device: ProgramLoadFailed: 3001 Program number not found** |
| 33.5 | PLC->VIS | ProgramLoadReq | 1 -> 0 | HR 0.5 | Load ProgramNumberReq. Only accepted when not Busy. | D.5 drop ProgramLoadReq |
| 54.4 | VIS->PLC | ProgramLoadFailed | 1 -> 0 | IR 1.2 | Program load failed; see FaultCode. |  |
| 54.5 | SIM | **PASS** |  |  |  | **CHECK PASS: program 999: ProgramLoadFailed with device fault 3001 (ProgramLoadFailed: 3001 Program number not found)** |
| 55.1 | PLC->VIS | FaultReset | 0 -> 1 | HR 0.6 | Clears latched faults whose cause is gone. Faults are queued. | F: FaultReset (clears faults whose cause is gone) |
| 106.1 | VIS->PLC | Online | 0 -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 106.1 | VIS->PLC | Fault | 1 -> 0 | IR 1.3 | A fault is active; see FaultCode. |  |
| 106.1 | VIS->PLC | NotReadyReasons | 516 -> 4 | IR 2-3 | TriggerEnable off |  |
| 106.1 | VIS->PLC | OfflineReason | 5 -> 0 | IR 4-5 | online |  |
| 106.1 | VIS->PLC | VisionStatePackML | 11 -> 4 | IR 6-7 | IDLE |  |
| 106.1 | VIS->PLC | FaultCode | 3001 -> 0 | IR 20-21 | none |  |
| 106.1 | VIS->PLC | ActiveFaultCount | 1 -> 0 | IR 24-25 | Number of queued faults. |  |
| 106.5 | PLC->VIS | FaultReset | 1 -> 0 | HR 0.6 | Clears latched faults whose cause is gone. Faults are queued. | F: drop FaultReset |
| 106.6 | PLC | **fault reset** |  -> 0 |  |  | **fault reset cleared** |
| 106.6 | SIM | **PASS** |  |  |  | **CHECK PASS: FaultReset clears 3001 (held 51.7 ms)** |
| 106.6 | SIM |  |  |  |  | **2. skipped: no second approved program on the station (pass --alt-program N)** |
| 106.6 | SIM |  |  |  |  | **3. changeover to program 1 with a WRONG expected signature 16#41D28055** |
| 108.3 | PLC->VIS | ProgramNumberReq | 999 -> 1 | HR 4-5 | Requested program number 0-999. | D.2 ProgramNumberReq = 1 |
| 108.7 | PLC->VIS | ProgramLoadReq | 0 -> 1 | HR 0.5 | Load ProgramNumberReq. Only accepted when not Busy. | D.2 ProgramLoadReq (program 1) |
| 116.9 | VIS->PLC | Online | 1 -> 0 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 116.9 | VIS->PLC | ProgramLoading | 0 -> 1 | IR 1.0 | Program load in progress. |  |
| 116.9 | VIS->PLC | NotReadyReasons | 4 -> 12 | IR 2-3 | TriggerEnable off; no program / loading |  |
| 116.9 | VIS->PLC | OfflineReason | 0 -> 4 | IR 4-5 | program loading |  |
| 116.9 | VIS->PLC | VisionStatePackML | 4 -> 2 | IR 6-7 | STOPPED |  |
| 157.6 | VIS->PLC | Online | 0 -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 157.6 | VIS->PLC | ProgramLoading | 1 -> 0 | IR 1.0 | Program load in progress. |  |
| 157.6 | VIS->PLC | ProgramLoadDone | 0 -> 1 | IR 1.1 | Program loaded and verified. |  |
| 157.6 | VIS->PLC | NotReadyReasons | 12 -> 4 | IR 2-3 | TriggerEnable off |  |
| 157.6 | VIS->PLC | OfflineReason | 4 -> 0 | IR 4-5 | online |  |
| 157.6 | VIS->PLC | VisionStatePackML | 2 -> 4 | IR 6-7 | IDLE |  |
| 157.7 | PLC | **AOI fault 3003** |  -> 3003 |  |  | **program 1: echo 16#4A7F7058 != approved 16#41D28055; triggers inhibited** |
| 158.2 | PLC->VIS | ProgramLoadReq | 1 -> 0 | HR 0.5 | Load ProgramNumberReq. Only accepted when not Busy. | D.5 drop ProgramLoadReq |
| 179.9 | VIS->PLC | ProgramLoadDone | 1 -> 0 | IR 1.1 | Program loaded and verified. |  |
| 180.1 | SIM | **PASS** |  |  |  | **CHECK PASS: PLC (AOI) raises fault 3003: echoed signature is not the approved one (program 1: echo 16#4A7F7058 != approved 16#41D28055; triggers inhibited)** |
| 180.2 | SIM | **PASS** |  |  |  | **CHECK PASS: TriggerEnable stays off (triggers inhibited)** |
| 181.5 | SIM | **PASS** |  |  |  | **CHECK PASS: device: TriggerReady 0 with NotReadyReasons 'TriggerEnable off' (TriggerEnable off)** |
| 181.5 | SIM |  |  |  |  | **3b. a rogue trigger while inhibited: must be refused (no image, no result)** |
| 182.1 | PLC->VIS | PartSeq | 10 -> 11 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 11: PartSeq written before the trigger |
| 183.5 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 11: Trigger |
| 194.7 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 194.7 | VIS->PLC | MissedTrigger | 0 -> 1 | IR 0.11 | Trigger while not ready (latched). |  |
| 194.7 | VIS->PLC | Warning | 0 -> 1 | IR 1.4 | A warning is active; see WarningCode. |  |
| 194.7 | VIS->PLC | WarningCode | 0 -> 2101 | IR 22-23 | 2101 Missed trigger |  |
| 194.7 | VIS->PLC | LatchedPartSeq | 10 -> 11 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 195.3 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 11: drop Trigger after TriggerAck |
| 195.5 | PLC | **trigger refused** |  |  |  | **part 11: trigger refused (MissedTrigger, no image): part rejected** |
| 196.4 | VIS->PLC | Cnt.MissedTriggerCount | 0 -> 1 | IR 158-159 | Triggers while not ready. |  |
| 196.6 | SIM | **PASS** |  |  |  | **CHECK PASS: refused: TriggerAck answered, MissedTrigger latched, AcqCount unchanged (TriggerAck after 12.0 ms)** |
| 196.6 | SIM | **PASS** |  |  |  | **CHECK PASS: WarningCode 2101 (trigger while not ready) (2101 Missed trigger)** |
| 497.8 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 497.8 | SIM | **PASS** |  |  |  | **CHECK PASS: no result presented for the refused trigger** |
| 498.2 | PLC->VIS | FaultReset | 0 -> 1 | HR 0.6 | Clears latched faults whose cause is gone. Faults are queued. | F: FaultReset (clears faults whose cause is gone) |
| 549.7 | VIS->PLC | MissedTrigger | 1 -> 0 | IR 0.11 | Trigger while not ready (latched). |  |
| 549.7 | VIS->PLC | Warning | 1 -> 0 | IR 1.4 | A warning is active; see WarningCode. |  |
| 549.7 | VIS->PLC | WarningCode | 2101 -> 0 | IR 22-23 | none |  |
| 551.3 | PLC->VIS | FaultReset | 1 -> 0 | HR 0.6 | Clears latched faults whose cause is gone. Faults are queued. | F: drop FaultReset |
| 551.4 | PLC | **fault reset** |  -> 0 |  |  | **fault reset cleared** |
| 551.4 | SIM | **PASS** |  |  |  | **CHECK PASS: FaultReset clears the AOI fault, the MissedTrigger latch and the warning** |
| 551.4 | SIM |  |  |  |  | **4. recover: program 1 with the approved signature 16#4A7F7058** |
| 553.1 | PLC->VIS | ProgramLoadReq | 0 -> 1 | HR 0.5 | Load ProgramNumberReq. Only accepted when not Busy. | D.2 ProgramLoadReq (program 1) |
| 573.6 | VIS->PLC | Online | 1 -> 0 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 573.6 | VIS->PLC | ProgramLoading | 0 -> 1 | IR 1.0 | Program load in progress. |  |
| 573.6 | VIS->PLC | NotReadyReasons | 4 -> 12 | IR 2-3 | TriggerEnable off; no program / loading |  |
| 573.6 | VIS->PLC | OfflineReason | 0 -> 4 | IR 4-5 | program loading |  |
| 573.6 | VIS->PLC | VisionStatePackML | 4 -> 2 | IR 6-7 | STOPPED |  |
| 615.9 | VIS->PLC | Online | 0 -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 615.9 | VIS->PLC | ProgramLoading | 1 -> 0 | IR 1.0 | Program load in progress. |  |
| 615.9 | VIS->PLC | ProgramLoadDone | 0 -> 1 | IR 1.1 | Program loaded and verified. |  |
| 615.9 | VIS->PLC | NotReadyReasons | 12 -> 4 | IR 2-3 | TriggerEnable off |  |
| 615.9 | VIS->PLC | OfflineReason | 4 -> 0 | IR 4-5 | online |  |
| 615.9 | VIS->PLC | VisionStatePackML | 2 -> 4 | IR 6-7 | IDLE |  |
| 616.1 | PLC | **program verified** |  |  |  | **program 1 rev 1 16#4A7F7058 verified** |
| 616.6 | PLC->VIS | ProgramLoadReq | 1 -> 0 | HR 0.5 | Load ProgramNumberReq. Only accepted when not Busy. | D.5 drop ProgramLoadReq |
| 629.2 | VIS->PLC | ProgramLoadDone | 1 -> 0 | IR 1.1 | Program loaded and verified. |  |
| 629.8 | PLC->VIS | TriggerEnable | 0 -> 1 | HR 0.0 | Arms acquisition (hardware line or bit). 0 = inhibit. | D.7 re-arm: TriggerEnable on |
| 629.9 | SIM | **PASS** |  |  |  | **CHECK PASS: program verified, TriggerEnable back on (program 1 rev 1 16#4A7F7058 verified)** |
| 644.7 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 644.7 | VIS->PLC | NotReadyReasons | 4 -> 0 | IR 2-3 | ready (no reason) |  |
| 644.7 | VIS->PLC | VisionStatePackML | 4 -> 6 | IR 6-7 | EXECUTE |  |
| 645.0 | PLC->VIS | PartSeq | 11 -> 12 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 12: PartSeq written before the trigger |
| 646.3 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 12: Trigger |
| 661.0 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 661.0 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 661.0 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 661.0 | VIS->PLC | AcqCount | 10 -> 11 | IR 32-33 | Increments per exposure. |  |
| 661.0 | VIS->PLC | LatchedPartSeq | 11 -> 12 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 666.3 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 12: drop Trigger after TriggerAck |
| 688.1 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 688.1 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 688.1 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 894.7 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 1797.6 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 1797.6 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 1797.6 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 1797.6 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 1797.6 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 1797.6 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 1797.6 | VIS->PLC | Res.PartSeqEcho | 10 -> 12 | IR 36-37 | PartSeq of the presented result. |  |
| 1797.6 | VIS->PLC | Res.InspectionID | 13 -> 14 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 1797.6 | VIS->PLC | Res.CycleTime_ms | 808 -> 1020 | IR 56-57 | Trigger to result. |  |
| 1797.6 | VIS->PLC | Res.ProcessTime_ms | 345 -> 399 | IR 58-59 | Processing time. |  |
| 1797.6 | VIS->PLC | Res.Timestamp_us | 1795097321866000 -> 1795097323662000 | IR 60-63 | 2026-11-19T14:08:43.662+00:00 |  |
| 1797.6 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 1797.6 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 1797.6 | VIS->PLC | Res.PoseTheta_deg | -0.00571 -> -0.005641 | IR 76-77 | Part pose angle. |  |
| 1797.6 | VIS->PLC | Res.PoseScore | 0.9941 -> 0.9942 | IR 78-79 | Locator score. |  |
| 1797.6 | VIS->PLC | Res.CheckValue | [102.4,0.9941,717,171,163,546,102,65,59,58,200,76,76,424,121,40] -> [102.1,0.9942,717,171,163,546,102,65,59,58,200,76,76,424,121,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 1800.5 | VIS->PLC | Res.CheckValue | [102.1,0.9942,717,171,163,546,102,65,59,58,200,76,76,424,121,40] -> [102.1,0.9942,719,172,163,546,104,63,57,57,213,78,78,394,113,37] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 1800.5 | VIS->PLC | Cnt.ResultQueueDepth | 0 -> 1 | IR 166-167 | Results waiting for delivery. |  |
| 1800.6 | PLC | **result latched** |  -> 14 |  |  | **part 12: REJECT (TotalStatusCode 6 TEST, inspection 14)** |
| 1801.3 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 1816.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 1816.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 1816.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 1816.6 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 1816.6 | SIM | **PASS** |  |  |  | **CHECK PASS: a cycle after recovery: accepted, echo, program and signature OK (part 12 -> inspection 14, code 6, program 1)** |
