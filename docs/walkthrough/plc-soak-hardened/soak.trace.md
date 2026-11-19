# Soak: repeated cycles, latency statistics, lost / duplicated results by PartSeq echo

7918 events; t = ms since start. PLC->VIS = written by the master (write confirmed); VIS->PLC = seen in the input assembly (poll time); PLC = AOI decision; SIM = step or check. HR = holding registers (outputs), IR = input registers; 'HR 0.1' = register 0 bit 1.
3441 heartbeat counter ticks (PLC_Heartbeat, HeartbeatEcho, VisionHeartbeat) are in the CSV only.

| t ms | dir | tag | old -> new | registers | meaning | note |
|---:|---|---|---|---|---|---|
| 0.0 | SIM |  |  |  |  | **scenario soak: Soak: repeated cycles, latency statistics, lost / duplicated results by PartSeq echo** |
| 0.0 | VIS->PLC | SystemReady |  -> 1 | IR 0.0 | Start-up complete. | state at scenario start |
| 0.0 | VIS->PLC | Online |  -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). | state at scenario start |
| 0.0 | VIS->PLC | TriggerReady |  -> 1 | IR 0.2 | A trigger now will be inspected. | state at scenario start |
| 0.0 | VIS->PLC | CmdReady |  -> 1 | IR 0.12 | Ready for a command. | state at scenario start |
| 0.0 | VIS->PLC | PLCHeartbeatOK |  -> 1 | IR 1.11 | PLC heartbeat is changing. | state at scenario start |
| 0.1 | VIS->PLC | StorageOK |  -> 1 | IR 1.13 | Evidence storage OK. | state at scenario start |
| 0.1 | VIS->PLC | VisionStatePackML |  -> 6 | IR 6-7 | EXECUTE | state at scenario start |
| 0.1 | VIS->PLC | HeartbeatEcho |  -> 2 | IR 8-9 | Copy of PLC_Heartbeat. | state at scenario start |
| 0.1 | VIS->PLC | VisionHeartbeat |  -> 371 | IR 10-11 | Counter incremented every 100 ms by the device. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramNumber |  -> 1 | IR 12-13 | Active program number. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramRevision |  -> 1 | IR 14-15 | Active program revision. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramSignature |  -> -1693032660 | IR 16-17 | 16#9B165F2C | state at scenario start |
| 0.1 | VIS->PLC | Cnt.ChallengeLastPassAge_min |  -> -1 | IR 168-169 | Minutes since the last challenge window passed. | state at scenario start |
| 0.1 | VIS->PLC | Cnt.CameraStatusMask |  -> 1 | IR 172-173 | Bit per camera slot: OK. | state at scenario start |
| 0.1 | VIS->PLC | CameraRequiredMask |  -> 1 | IR 176-177 | Camera slots used by the active program. | state at scenario start |
| 0.1 | VIS->PLC | CameraIdentityOKMask |  -> 1 | IR 178-179 | Slot serial matches the station manifest (binding). | state at scenario start |
| 0.1 | VIS->PLC | InterfaceVersion |  -> 256 | IR 198-199 | 16#0100 | state at scenario start |
| 0.1 | PLC->VIS | TriggerEnable |  -> 1 | HR 0.0 | Arms acquisition (hardware line or bit). 0 = inhibit. | state at scenario start |
| 0.4 | PLC->VIS | PLC_Heartbeat |  -> 2 | HR 2-3 | PLC increments it every 100-250 ms. | state at scenario start |
| 0.4 | PLC->VIS | ProgramNumberReq |  -> 1 | HR 4-5 | Requested program number 0-999. | state at scenario start |
| 0.9 | PLC->VIS | InterfaceVersionExpected |  -> 256 | HR 62-63 | 16#0100 | state at scenario start |
| 33.1 | SIM |  |  |  |  | **120 cycles back to back** |
| 34.1 | PLC->VIS | PartSeq | 0 -> 1 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 1: PartSeq written before the trigger |
| 34.9 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 1: Trigger |
| 44.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 44.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 44.5 | VIS->PLC | AcqCount | 0 -> 1 | IR 32-33 | Increments per exposure. |  |
| 44.5 | VIS->PLC | LatchedPartSeq | 0 -> 1 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 47.7 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 1: drop Trigger after TriggerAck |
| 71.5 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 71.5 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 71.5 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 501.9 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 1247.3 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 1247.3 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 1247.3 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 1247.3 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 1247.3 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 1247.3 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 1247.3 | VIS->PLC | Res.PartSeqEcho | 0 -> 1 | IR 36-37 | PartSeq of the presented result. |  |
| 1247.3 | VIS->PLC | Res.InspectionID | 0 -> 76 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 1247.3 | VIS->PLC | Res.ProgramNumber | 0 -> 1 | IR 40-41 | Program that produced the result. |  |
| 1247.3 | VIS->PLC | Res.ProgramSignature | 0 -> -1693032660 | IR 42-43 | 16#9B165F2C |  |
| 1247.3 | VIS->PLC | Res.TotalStatusCode | 0 -> 6 | IR 46-47 | TEST |  |
| 1247.3 | VIS->PLC | Res.CycleTime_ms | 0 -> 1093 | IR 56-57 | Trigger to result. |  |
| 1247.3 | VIS->PLC | Res.ProcessTime_ms | 0 -> 328 | IR 58-59 | Processing time. |  |
| 1247.3 | VIS->PLC | Res.Timestamp_us | 0 -> 1795097870242000 | IR 60-63 | 2026-11-19T14:17:50.242+00:00 |  |
| 1247.3 | VIS->PLC | Res.PoseX_mm | 0 -> 912 | IR 72-73 | Part pose X. |  |
| 1247.3 | VIS->PLC | Res.PoseY_mm | 0 -> 822 | IR 74-75 | Part pose Y. |  |
| 1247.3 | VIS->PLC | Res.PoseTheta_deg | 0 -> -0.008983 | IR 76-77 | Part pose angle. |  |
| 1247.3 | VIS->PLC | Res.PoseScore | 0 -> 0.993 | IR 78-79 | Locator score. |  |
| 1247.3 | VIS->PLC | Res.CheckStatus | [] -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=OK, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=OK, 32=OK |  |
| 1247.3 | VIS->PLC | Res.CheckValue | [] -> [102.1,0.993] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 1249.7 | VIS->PLC | Res.CheckValue | [102.1,0.993] -> [102.1,0.993,718,167,161,538,102,66,57,54,215,74,78,413,123,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 1249.7 | VIS->PLC | Cnt.ResultQueueDepth | 0 -> 1 | IR 166-167 | Results waiting for delivery. |  |
| 1249.7 | VIS->PLC | Res_CameraMask | 0 -> 1 | IR 182-183 | Slots that contributed to the presented result. |  |
| 1249.9 | PLC | **result latched** |  -> 76 |  |  | **part 1: REJECT (TotalStatusCode 6 TEST, inspection 76)** |
| 1250.3 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 1261.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 1261.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 1261.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 1261.8 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 1276.7 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 1276.7 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 1277.3 | PLC->VIS | PartSeq | 1 -> 2 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 2: PartSeq written before the trigger |
| 1278.3 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 2: Trigger |
| 1295.0 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 1295.0 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 1295.0 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 1295.0 | VIS->PLC | AcqCount | 1 -> 2 | IR 32-33 | Increments per exposure. |  |
| 1295.0 | VIS->PLC | LatchedPartSeq | 1 -> 2 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 1301.9 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 2: drop Trigger after TriggerAck |
| 1318.8 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 1318.8 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 1318.8 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 1509.1 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 2211.8 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 2211.8 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 2211.8 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 2211.8 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 2211.8 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 2211.8 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 2211.8 | VIS->PLC | Res.PartSeqEcho | 1 -> 2 | IR 36-37 | PartSeq of the presented result. |  |
| 2211.8 | VIS->PLC | Res.InspectionID | 76 -> 77 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 2211.8 | VIS->PLC | Res.CycleTime_ms | 1093 -> 849 | IR 56-57 | Trigger to result. |  |
| 2211.8 | VIS->PLC | Res.ProcessTime_ms | 328 -> 319 | IR 58-59 | Processing time. |  |
| 2211.8 | VIS->PLC | Res.Timestamp_us | 1795097870242000 -> 1795097871253000 | IR 60-63 | 2026-11-19T14:17:51.253+00:00 |  |
| 2211.8 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 2211.8 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 2211.8 | VIS->PLC | Res.PoseTheta_deg | -0.008983 -> -0.008502 | IR 76-77 | Part pose angle. |  |
| 2211.8 | VIS->PLC | Res.PoseScore | 0.993 -> 0.9931 | IR 78-79 | Locator score. |  |
| 2211.8 | VIS->PLC | Res.CheckValue | [102.1,0.993,718,167,161,538,102,66,57,54,215,74,78,413,123,39] -> [102.1,0.9931,718,167,161,538,102,66,57,54,215,74,78,413,123,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 2213.1 | VIS->PLC | Res.CheckValue | [102.1,0.9931,718,167,161,538,102,66,57,54,215,74,78,413,123,39] -> [102.1,0.9931,715,170,161,531,108,64,58,58,212,75,78,408,120,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 2213.2 | PLC | **result latched** |  -> 77 |  |  | **part 2: REJECT (TotalStatusCode 6 TEST, inspection 77)** |
| 2214.3 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 2220.5 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 2220.5 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 2220.5 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 2221.1 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 2233.8 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 2233.8 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 2234.4 | PLC->VIS | PartSeq | 2 -> 3 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 3: PartSeq written before the trigger |
| 2235.2 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 3: Trigger |
| 2256.0 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 2256.0 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 2256.0 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 2256.0 | VIS->PLC | AcqCount | 2 -> 3 | IR 32-33 | Increments per exposure. |  |
| 2256.0 | VIS->PLC | LatchedPartSeq | 2 -> 3 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 2261.5 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 3: drop Trigger after TriggerAck |
| 2281.5 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 2281.5 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 2281.5 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 2342.2 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 3073.8 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 3073.8 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 3073.8 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 3073.8 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 3073.8 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 3073.8 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 3073.8 | VIS->PLC | Res.PartSeqEcho | 2 -> 3 | IR 36-37 | PartSeq of the presented result. |  |
| 3073.8 | VIS->PLC | Res.InspectionID | 77 -> 78 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 3073.8 | VIS->PLC | Res.CycleTime_ms | 849 -> 727 | IR 56-57 | Trigger to result. |  |
| 3073.8 | VIS->PLC | Res.ProcessTime_ms | 319 -> 314 | IR 58-59 | Processing time. |  |
| 3073.8 | VIS->PLC | Res.Timestamp_us | 1795097871253000 -> 1795097872089000 | IR 60-63 | 2026-11-19T14:17:52.089+00:00 |  |
| 3073.8 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 3073.8 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 3073.8 | VIS->PLC | Res.PoseTheta_deg | -0.008502 -> -0.008559 | IR 76-77 | Part pose angle. |  |
| 3073.8 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.9931 | IR 78-79 | Locator score. |  |
| 3073.8 | VIS->PLC | Res.CheckValue | [102.1,0.9931,715,170,161,531,108,64,58,58,212,75,78,408,120,40] -> [102.3,0.9931,715,170,161,531,108,64,58,58,212,75,78,408,120,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 3074.7 | VIS->PLC | Res.CheckValue | [102.3,0.9931,715,170,161,531,108,64,58,58,212,75,78,408,120,40] -> [102.3,0.9931,716,170,163,529,101,64,57,56,224,74,80,426,119,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 3074.8 | PLC | **result latched** |  -> 78 |  |  | **part 3: REJECT (TotalStatusCode 6 TEST, inspection 78)** |
| 3075.2 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 3093.9 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 3093.9 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 3093.9 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 3094.4 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 3110.0 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 3110.0 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 3110.5 | PLC->VIS | PartSeq | 3 -> 4 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 4: PartSeq written before the trigger |
| 3111.5 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 4: Trigger |
| 3126.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 3126.5 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 3126.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 3126.5 | VIS->PLC | AcqCount | 3 -> 4 | IR 32-33 | Increments per exposure. |  |
| 3126.5 | VIS->PLC | LatchedPartSeq | 3 -> 4 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 3137.5 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 4: drop Trigger after TriggerAck |
| 3140.6 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 3140.6 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 3140.6 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 3385.1 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 4231.3 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 4231.3 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 4231.3 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 4231.3 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 4231.3 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 4231.3 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 4231.3 | VIS->PLC | Res.PartSeqEcho | 3 -> 4 | IR 36-37 | PartSeq of the presented result. |  |
| 4231.3 | VIS->PLC | Res.InspectionID | 78 -> 79 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 4231.3 | VIS->PLC | Res.CycleTime_ms | 727 -> 987 | IR 56-57 | Trigger to result. |  |
| 4231.3 | VIS->PLC | Res.ProcessTime_ms | 314 -> 384 | IR 58-59 | Processing time. |  |
| 4231.3 | VIS->PLC | Res.Timestamp_us | 1795097872089000 -> 1795097873228000 | IR 60-63 | 2026-11-19T14:17:53.228+00:00 |  |
| 4231.3 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 4231.3 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 4231.3 | VIS->PLC | Res.PoseTheta_deg | -0.008559 -> -0.008238 | IR 76-77 | Part pose angle. |  |
| 4231.3 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.9931 | IR 78-79 | Locator score. |  |
| 4231.3 | VIS->PLC | Res.CheckValue | [102.3,0.9931,716,170,163,529,101,64,57,56,224,74,80,426,119,41] -> [102.3,0.9931,716,170,163,529,101,64,57,56,224,74,80,426,119,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 4232.8 | VIS->PLC | Res.CheckValue | [102.3,0.9931,716,170,163,529,101,64,57,56,224,74,80,426,119,41] -> [102.3,0.9931,714,173,165,526,101,65,53,57,214,73,77,421,120,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 4233.1 | PLC | **result latched** |  -> 79 |  |  | **part 4: REJECT (TotalStatusCode 6 TEST, inspection 79)** |
| 4233.6 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 4240.9 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 4240.9 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 4240.9 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 4242.2 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 4256.1 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 4256.1 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 4256.9 | PLC->VIS | PartSeq | 4 -> 5 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 5: PartSeq written before the trigger |
| 4257.7 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 5: Trigger |
| 4271.2 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 4271.2 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 4271.2 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 4271.2 | VIS->PLC | AcqCount | 4 -> 5 | IR 32-33 | Increments per exposure. |  |
| 4271.2 | VIS->PLC | LatchedPartSeq | 4 -> 5 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 4272.6 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 5: drop Trigger after TriggerAck |
| 4286.9 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 4286.9 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 4286.9 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 4392.6 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 5181.6 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 5181.6 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 5181.6 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 5181.6 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 5181.6 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 5181.6 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 5181.6 | VIS->PLC | Res.PartSeqEcho | 4 -> 5 | IR 36-37 | PartSeq of the presented result. |  |
| 5181.6 | VIS->PLC | Res.InspectionID | 79 -> 80 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 5181.6 | VIS->PLC | Res.CycleTime_ms | 987 -> 786 | IR 56-57 | Trigger to result. |  |
| 5181.6 | VIS->PLC | Res.ProcessTime_ms | 384 -> 331 | IR 58-59 | Processing time. |  |
| 5181.6 | VIS->PLC | Res.Timestamp_us | 1795097873228000 -> 1795097874176000 | IR 60-63 | 2026-11-19T14:17:54.176+00:00 |  |
| 5181.6 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 5181.6 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 5181.6 | VIS->PLC | Res.PoseTheta_deg | -0.008238 -> -0.008201 | IR 76-77 | Part pose angle. |  |
| 5181.6 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.9932 | IR 78-79 | Locator score. |  |
| 5181.6 | VIS->PLC | Res.CheckValue | [102.3,0.9931,714,173,165,526,101,65,53,57,214,73,77,421,120,38] -> [102,0.9932,714,173,165,526,101,65,53,57,214,73,77,421,120,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 5182.9 | VIS->PLC | Res.CheckValue | [102,0.9932,714,173,165,526,101,65,53,57,214,73,77,421,120,38] -> [102,0.9932,715,171,159,523,103,62,59,59,223,70,82,397,108,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 5183.1 | PLC | **result latched** |  -> 80 |  |  | **part 5: REJECT (TotalStatusCode 6 TEST, inspection 80)** |
| 5183.4 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 5198.7 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 5198.7 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 5198.7 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 5199.4 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 5214.4 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 5214.4 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 5215.1 | PLC->VIS | PartSeq | 5 -> 6 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 6: PartSeq written before the trigger |
| 5216.2 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 6: Trigger |
| 5230.4 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 5230.4 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 5230.4 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 5230.4 | VIS->PLC | AcqCount | 5 -> 6 | IR 32-33 | Increments per exposure. |  |
| 5230.4 | VIS->PLC | LatchedPartSeq | 5 -> 6 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 5241.1 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 6: drop Trigger after TriggerAck |
| 5257.9 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 5257.9 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 5257.9 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 5409.3 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 6221.9 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 6221.9 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 6221.9 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 6221.9 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 6221.9 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 6221.9 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 6221.9 | VIS->PLC | Res.PartSeqEcho | 5 -> 6 | IR 36-37 | PartSeq of the presented result. |  |
| 6221.9 | VIS->PLC | Res.InspectionID | 80 -> 81 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 6221.9 | VIS->PLC | Res.CycleTime_ms | 786 -> 852 | IR 56-57 | Trigger to result. |  |
| 6221.9 | VIS->PLC | Res.ProcessTime_ms | 331 -> 310 | IR 58-59 | Processing time. |  |
| 6221.9 | VIS->PLC | Res.Timestamp_us | 1795097874176000 -> 1795097875196000 | IR 60-63 | 2026-11-19T14:17:55.196+00:00 |  |
| 6221.9 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 6221.9 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 6221.9 | VIS->PLC | Res.PoseTheta_deg | -0.008201 -> -0.007826 | IR 76-77 | Part pose angle. |  |
| 6221.9 | VIS->PLC | Res.PoseScore | 0.9932 -> 0.993 | IR 78-79 | Locator score. |  |
| 6221.9 | VIS->PLC | Res.CheckValue | [102,0.9932,715,171,159,523,103,62,59,59,223,70,82,397,108,41] -> [102.3,0.993,715,171,159,523,103,62,59,59,223,70,82,397,108,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 6223.7 | VIS->PLC | Res.CheckValue | [102.3,0.993,715,171,159,523,103,62,59,59,223,70,82,397,108,41] -> [102.3,0.993,717,170,161,540,105,63,58,54,216,77,85,409,117,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 6223.9 | PLC | **result latched** |  -> 81 |  |  | **part 6: REJECT (TotalStatusCode 6 TEST, inspection 81)** |
| 6224.4 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 6228.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 6228.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 6228.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 6228.9 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 6242.9 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 6242.9 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 6243.7 | PLC->VIS | PartSeq | 6 -> 7 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 7: PartSeq written before the trigger |
| 6244.9 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 7: Trigger |
| 6261.0 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 6261.0 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 6261.0 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 6261.0 | VIS->PLC | AcqCount | 6 -> 7 | IR 32-33 | Increments per exposure. |  |
| 6261.0 | VIS->PLC | LatchedPartSeq | 6 -> 7 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 6333.4 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 7: drop Trigger after TriggerAck |
| 6335.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 6335.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 6368.1 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 6497.9 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 7292.6 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 7292.6 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 7292.6 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 7292.6 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 7292.6 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 7292.6 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 7292.6 | VIS->PLC | Res.PartSeqEcho | 6 -> 7 | IR 36-37 | PartSeq of the presented result. |  |
| 7292.6 | VIS->PLC | Res.InspectionID | 81 -> 82 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 7292.6 | VIS->PLC | Res.CycleTime_ms | 852 -> 884 | IR 56-57 | Trigger to result. |  |
| 7292.6 | VIS->PLC | Res.ProcessTime_ms | 310 -> 364 | IR 58-59 | Processing time. |  |
| 7292.6 | VIS->PLC | Res.Timestamp_us | 1795097875196000 -> 1795097876320000 | IR 60-63 | 2026-11-19T14:17:56.320+00:00 |  |
| 7292.6 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 7292.6 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 7292.6 | VIS->PLC | Res.PoseTheta_deg | -0.007826 -> -0.008679 | IR 76-77 | Part pose angle. |  |
| 7292.6 | VIS->PLC | Res.PoseScore | 0.993 -> 0.9931 | IR 78-79 | Locator score. |  |
| 7292.6 | VIS->PLC | Res.CheckValue | [102.3,0.993,717,170,161,540,105,63,58,54,216,77,85,409,117,40] -> [102.2,0.9931,717,170,161,540,105,63,58,54,216,77,85,409,117,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 7294.9 | VIS->PLC | Res.CheckValue | [102.2,0.9931,717,170,161,540,105,63,58,54,216,77,85,409,117,40] -> [102.2,0.9931,716,166,163,524,103,65,56,57,209,76,77,396,115,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 7295.0 | PLC | **result latched** |  -> 82 |  |  | **part 7: REJECT (TotalStatusCode 6 TEST, inspection 82)** |
| 7295.8 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 7297.6 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 7297.6 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 7297.6 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 7298.2 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 7312.5 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 7312.5 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 7313.1 | PLC->VIS | PartSeq | 7 -> 8 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 8: PartSeq written before the trigger |
| 7315.2 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 8: Trigger |
| 7330.3 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 7330.3 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 7330.3 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 7330.3 | VIS->PLC | AcqCount | 7 -> 8 | IR 32-33 | Increments per exposure. |  |
| 7330.3 | VIS->PLC | LatchedPartSeq | 7 -> 8 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 7341.3 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 8: drop Trigger after TriggerAck |
| 7343.9 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 7343.9 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 7343.9 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 7541.2 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 8259.1 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 8259.1 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 8259.1 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 8259.1 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 8259.1 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 8259.1 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 8259.1 | VIS->PLC | Res.PartSeqEcho | 7 -> 8 | IR 36-37 | PartSeq of the presented result. |  |
| 8259.1 | VIS->PLC | Res.InspectionID | 82 -> 83 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 8259.1 | VIS->PLC | Res.CycleTime_ms | 884 -> 822 | IR 56-57 | Trigger to result. |  |
| 8259.1 | VIS->PLC | Res.ProcessTime_ms | 364 -> 324 | IR 58-59 | Processing time. |  |
| 8259.1 | VIS->PLC | Res.Timestamp_us | 1795097876320000 -> 1795097877266000 | IR 60-63 | 2026-11-19T14:17:57.266+00:00 |  |
| 8259.1 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 8259.1 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 8259.1 | VIS->PLC | Res.PoseTheta_deg | -0.008679 -> -0.008079 | IR 76-77 | Part pose angle. |  |
| 8259.1 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.9931 | IR 78-79 | Locator score. |  |
| 8259.1 | VIS->PLC | Res.CheckValue | [102.2,0.9931,716,166,163,524,103,65,56,57,209,76,77,396,115,40] -> [102.1,0.9931,716,166,163,524,103,65,56,57,209,76,77,396,115,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 8260.1 | VIS->PLC | Res.CheckValue | [102.1,0.9931,716,166,163,524,103,65,56,57,209,76,77,396,115,40] -> [102.1,0.9931,718,169,165,509,107,64,55,56,218,78,79,410,119,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 8260.2 | PLC | **result latched** |  -> 83 |  |  | **part 8: REJECT (TotalStatusCode 6 TEST, inspection 83)** |
| 8260.9 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 8279.5 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 8279.5 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 8279.5 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 8280.0 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 8295.5 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 8295.5 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 8296.8 | PLC->VIS | PartSeq | 8 -> 9 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 9: PartSeq written before the trigger |
| 8298.0 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 9: Trigger |
| 8312.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 8312.5 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 8312.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 8312.5 | VIS->PLC | AcqCount | 8 -> 9 | IR 32-33 | Increments per exposure. |  |
| 8312.5 | VIS->PLC | LatchedPartSeq | 8 -> 9 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 8319.9 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 9: drop Trigger after TriggerAck |
| 8338.8 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 8338.8 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 8338.8 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 8562.3 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 9292.6 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 9292.6 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 9292.6 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 9292.6 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 9292.6 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 9292.6 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 9292.6 | VIS->PLC | Res.PartSeqEcho | 8 -> 9 | IR 36-37 | PartSeq of the presented result. |  |
| 9292.6 | VIS->PLC | Res.InspectionID | 83 -> 84 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 9292.6 | VIS->PLC | Res.CycleTime_ms | 822 -> 880 | IR 56-57 | Trigger to result. |  |
| 9292.6 | VIS->PLC | Res.Timestamp_us | 1795097877266000 -> 1795097878301000 | IR 60-63 | 2026-11-19T14:17:58.301+00:00 |  |
| 9292.6 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 9292.6 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 9292.6 | VIS->PLC | Res.PoseTheta_deg | -0.008079 -> -0.00837 | IR 76-77 | Part pose angle. |  |
| 9292.6 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.9932 | IR 78-79 | Locator score. |  |
| 9292.6 | VIS->PLC | Res.CheckValue | [102.1,0.9931,718,169,165,509,107,64,55,56,218,78,79,410,119,40] -> [102.3,0.9932,718,169,165,509,107,64,55,56,218,78,79,410,119,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 9293.4 | VIS->PLC | Res.CheckValue | [102.3,0.9932,718,169,165,509,107,64,55,56,218,78,79,410,119,40] -> [102.3,0.9932,717,169,163,552,102,64,53,54,223,76,80,410,127,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 9293.5 | PLC | **result latched** |  -> 84 |  |  | **part 9: REJECT (TotalStatusCode 6 TEST, inspection 84)** |
| 9294.0 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 9306.5 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 9306.5 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 9306.5 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 9307.1 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 9323.3 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 9323.3 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 9324.0 | PLC->VIS | PartSeq | 9 -> 10 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 10: PartSeq written before the trigger |
| 9325.8 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 10: Trigger |
| 9341.1 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 9341.1 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 9341.1 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 9341.1 | VIS->PLC | AcqCount | 9 -> 10 | IR 32-33 | Increments per exposure. |  |
| 9341.1 | VIS->PLC | LatchedPartSeq | 9 -> 10 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 9341.7 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 10: drop Trigger after TriggerAck |
| 9357.7 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 9357.7 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 9357.7 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 9556.1 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 10412.0 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 10412.0 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 10412.0 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 10412.0 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 10412.0 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 10412.0 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 10412.0 | VIS->PLC | Res.PartSeqEcho | 9 -> 10 | IR 36-37 | PartSeq of the presented result. |  |
| 10412.0 | VIS->PLC | Res.InspectionID | 84 -> 85 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 10412.0 | VIS->PLC | Res.CycleTime_ms | 880 -> 950 | IR 56-57 | Trigger to result. |  |
| 10412.0 | VIS->PLC | Res.ProcessTime_ms | 324 -> 382 | IR 58-59 | Processing time. |  |
| 10412.0 | VIS->PLC | Res.Timestamp_us | 1795097878301000 -> 1795097879406000 | IR 60-63 | 2026-11-19T14:17:59.406+00:00 |  |
| 10412.0 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 10412.0 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 10412.0 | VIS->PLC | Res.PoseTheta_deg | -0.00837 -> -0.008127 | IR 76-77 | Part pose angle. |  |
| 10412.0 | VIS->PLC | Res.PoseScore | 0.9932 -> 0.9931 | IR 78-79 | Locator score. |  |
| 10412.0 | VIS->PLC | Res.CheckValue | [102.3,0.9932,717,169,163,552,102,64,53,54,223,76,80,410,127,38] -> [102.1,0.9931,717,169,163,552,102,64,53,54,223,76,80,410,127,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 10413.7 | VIS->PLC | Res.CheckValue | [102.1,0.9931,717,169,163,552,102,64,53,54,223,76,80,410,127,38] -> [102.1,0.9931,714,172,163,527,106,64,56,51,219,69,82,398,119,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 10413.8 | PLC | **result latched** |  -> 85 |  |  | **part 10: REJECT (TotalStatusCode 6 TEST, inspection 85)** |
| 10414.2 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 10428.5 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 10428.5 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 10428.5 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 10429.1 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 10443.0 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 10443.0 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 10443.7 | PLC->VIS | PartSeq | 10 -> 11 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 11: PartSeq written before the trigger |
| 10444.7 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 11: Trigger |
| 10470.4 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 10470.4 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 10470.4 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 10470.4 | VIS->PLC | AcqCount | 10 -> 11 | IR 32-33 | Increments per exposure. |  |
| 10470.4 | VIS->PLC | LatchedPartSeq | 10 -> 11 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 10472.2 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 11: drop Trigger after TriggerAck |
| 10474.8 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 10474.8 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 10474.8 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 10582.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 11261.7 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 11261.7 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 11261.7 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 11261.7 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 11261.7 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 11261.7 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 11261.7 | VIS->PLC | Res.PartSeqEcho | 10 -> 11 | IR 36-37 | PartSeq of the presented result. |  |
| 11261.7 | VIS->PLC | Res.InspectionID | 85 -> 86 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 11261.7 | VIS->PLC | Res.CycleTime_ms | 950 -> 689 | IR 56-57 | Trigger to result. |  |
| 11261.7 | VIS->PLC | Res.ProcessTime_ms | 382 -> 317 | IR 58-59 | Processing time. |  |
| 11261.7 | VIS->PLC | Res.Timestamp_us | 1795097879406000 -> 1795097880264000 | IR 60-63 | 2026-11-19T14:18:00.264+00:00 |  |
| 11261.7 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 11261.7 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 11261.7 | VIS->PLC | Res.PoseTheta_deg | -0.008127 -> -0.007936 | IR 76-77 | Part pose angle. |  |
| 11261.7 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.993 | IR 78-79 | Locator score. |  |
| 11261.7 | VIS->PLC | Res.CheckValue | [102.1,0.9931,714,172,163,527,106,64,56,51,219,69,82,398,119,38] -> [102.2,0.993,714,172,163,527,106,64,56,51,219,69,82,398,119,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 11262.7 | VIS->PLC | Res.CheckValue | [102.2,0.993,714,172,163,527,106,64,56,51,219,69,82,398,119,38] -> [102.2,0.993,717,168,161,521,101,63,54,59,215,68,83,414,120,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 11262.9 | PLC | **result latched** |  -> 86 |  |  | **part 11: REJECT (TotalStatusCode 6 TEST, inspection 86)** |
| 11263.3 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 11270.0 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 11270.0 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 11270.0 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 11270.8 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 11285.4 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 11285.4 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 11286.2 | PLC->VIS | PartSeq | 11 -> 12 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 12: PartSeq written before the trigger |
| 11287.3 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 12: Trigger |
| 11310.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 11310.5 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 11310.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 11310.5 | VIS->PLC | AcqCount | 11 -> 12 | IR 32-33 | Increments per exposure. |  |
| 11310.5 | VIS->PLC | LatchedPartSeq | 11 -> 12 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 11316.6 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 12: drop Trigger after TriggerAck |
| 11318.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 11318.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 11343.2 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 11611.9 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 12339.4 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 12339.4 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 12339.4 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 12339.4 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 12339.4 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 12339.4 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 12339.4 | VIS->PLC | Res.PartSeqEcho | 11 -> 12 | IR 36-37 | PartSeq of the presented result. |  |
| 12339.4 | VIS->PLC | Res.InspectionID | 86 -> 87 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 12339.4 | VIS->PLC | Res.CycleTime_ms | 689 -> 922 | IR 56-57 | Trigger to result. |  |
| 12339.4 | VIS->PLC | Res.ProcessTime_ms | 317 -> 311 | IR 58-59 | Processing time. |  |
| 12339.4 | VIS->PLC | Res.Timestamp_us | 1795097880264000 -> 1795097881340000 | IR 60-63 | 2026-11-19T14:18:01.340+00:00 |  |
| 12339.4 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 12339.4 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 12339.4 | VIS->PLC | Res.PoseTheta_deg | -0.007936 -> -0.007719 | IR 76-77 | Part pose angle. |  |
| 12339.4 | VIS->PLC | Res.PoseScore | 0.993 -> 0.9931 | IR 78-79 | Locator score. |  |
| 12339.4 | VIS->PLC | Res.CheckValue | [102.2,0.993,717,168,161,521,101,63,54,59,215,68,83,414,120,38] -> [102.1,0.9931,717,168,161,521,101,63,54,59,215,68,83,414,120,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 12340.3 | VIS->PLC | Res.CheckValue | [102.1,0.9931,717,168,161,521,101,63,54,59,215,68,83,414,120,38] -> [102.1,0.9931,714,170,163,516,104,65,63,61,217,77,81,407,122,37] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 12340.4 | PLC | **result latched** |  -> 87 |  |  | **part 12: REJECT (TotalStatusCode 6 TEST, inspection 87)** |
| 12340.7 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 12360.1 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 12360.1 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 12360.1 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 12360.6 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 12375.9 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 12375.9 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 12376.3 | PLC->VIS | PartSeq | 12 -> 13 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 13: PartSeq written before the trigger |
| 12377.2 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 13: Trigger |
| 12399.2 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 12399.2 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 12399.2 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 12399.2 | VIS->PLC | AcqCount | 12 -> 13 | IR 32-33 | Increments per exposure. |  |
| 12399.2 | VIS->PLC | LatchedPartSeq | 12 -> 13 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 12407.7 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 13: drop Trigger after TriggerAck |
| 12411.5 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 12411.5 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 12433.1 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 12603.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 13391.0 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 13391.0 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 13391.0 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 13391.0 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 13391.0 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 13391.0 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 13391.0 | VIS->PLC | Res.PartSeqEcho | 12 -> 13 | IR 36-37 | PartSeq of the presented result. |  |
| 13391.0 | VIS->PLC | Res.InspectionID | 87 -> 88 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 13391.0 | VIS->PLC | Res.CycleTime_ms | 922 -> 876 | IR 56-57 | Trigger to result. |  |
| 13391.0 | VIS->PLC | Res.ProcessTime_ms | 311 -> 343 | IR 58-59 | Processing time. |  |
| 13391.0 | VIS->PLC | Res.Timestamp_us | 1795097881340000 -> 1795097882387000 | IR 60-63 | 2026-11-19T14:18:02.387+00:00 |  |
| 13391.0 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 13391.0 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 13391.0 | VIS->PLC | Res.PoseTheta_deg | -0.007719 -> -0.007846 | IR 76-77 | Part pose angle. |  |
| 13391.0 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.993 | IR 78-79 | Locator score. |  |
| 13391.0 | VIS->PLC | Res.CheckValue | [102.1,0.9931,714,170,163,516,104,65,63,61,217,77,81,407,122,37] -> [102.1,0.993,714,170,163,516,104,65,63,61,217,77,81,407,122,37] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 13393.5 | VIS->PLC | Res.CheckValue | [102.1,0.993,714,170,163,516,104,65,63,61,217,77,81,407,122,37] -> [102.1,0.993,720,172,160,535,108,62,59,56,215,74,81,406,116,42] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 13393.6 | PLC | **result latched** |  -> 88 |  |  | **part 13: REJECT (TotalStatusCode 6 TEST, inspection 88)** |
| 13394.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 13410.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 13410.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 13410.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 13411.0 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 13426.6 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 13426.6 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 13427.3 | PLC->VIS | PartSeq | 13 -> 14 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 14: PartSeq written before the trigger |
| 13428.9 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 14: Trigger |
| 13444.6 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 13444.6 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 13444.6 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 13444.6 | VIS->PLC | AcqCount | 13 -> 14 | IR 32-33 | Increments per exposure. |  |
| 13444.6 | VIS->PLC | LatchedPartSeq | 13 -> 14 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 13449.7 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 14: drop Trigger after TriggerAck |
| 13458.9 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 13458.9 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 13458.9 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 13579.2 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 14272.9 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 14272.9 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 14272.9 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 14272.9 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 14272.9 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 14272.9 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 14272.9 | VIS->PLC | Res.PartSeqEcho | 13 -> 14 | IR 36-37 | PartSeq of the presented result. |  |
| 14272.9 | VIS->PLC | Res.InspectionID | 88 -> 89 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 14272.9 | VIS->PLC | Res.CycleTime_ms | 876 -> 715 | IR 56-57 | Trigger to result. |  |
| 14272.9 | VIS->PLC | Res.ProcessTime_ms | 343 -> 291 | IR 58-59 | Processing time. |  |
| 14272.9 | VIS->PLC | Res.Timestamp_us | 1795097882387000 -> 1795097883276000 | IR 60-63 | 2026-11-19T14:18:03.276+00:00 |  |
| 14272.9 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 14272.9 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 14272.9 | VIS->PLC | Res.PoseTheta_deg | -0.007846 -> -0.008183 | IR 76-77 | Part pose angle. |  |
| 14272.9 | VIS->PLC | Res.PoseScore | 0.993 -> 0.9931 | IR 78-79 | Locator score. |  |
| 14272.9 | VIS->PLC | Res.CheckValue | [102.1,0.993,720,172,160,535,108,62,59,56,215,74,81,406,116,42] -> [102.3,0.9931,720,172,160,535,108,62,59,56,215,74,81,406,116,42] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 14274.3 | VIS->PLC | Res.CheckValue | [102.3,0.9931,720,172,160,535,108,62,59,56,215,74,81,406,116,42] -> [102.3,0.9931,715,170,164,522,99,66,55,58,220,74,79,407,115,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 14274.4 | PLC | **result latched** |  -> 89 |  |  | **part 14: REJECT (TotalStatusCode 6 TEST, inspection 89)** |
| 14275.8 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 14290.7 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 14290.7 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 14290.7 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 14291.2 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 14306.4 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 14306.4 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 14307.2 | PLC->VIS | PartSeq | 14 -> 15 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 15: PartSeq written before the trigger |
| 14307.9 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 15: Trigger |
| 14322.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 14322.5 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 14322.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 14322.5 | VIS->PLC | AcqCount | 14 -> 15 | IR 32-33 | Increments per exposure. |  |
| 14322.5 | VIS->PLC | LatchedPartSeq | 14 -> 15 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 14324.3 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 15: drop Trigger after TriggerAck |
| 14338.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 14338.4 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 14338.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 14600.2 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 15287.8 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 15287.8 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 15287.8 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 15287.8 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 15287.8 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 15287.8 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 15287.8 | VIS->PLC | Res.PartSeqEcho | 14 -> 15 | IR 36-37 | PartSeq of the presented result. |  |
| 15287.8 | VIS->PLC | Res.InspectionID | 89 -> 90 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 15287.8 | VIS->PLC | Res.CycleTime_ms | 715 -> 858 | IR 56-57 | Trigger to result. |  |
| 15287.8 | VIS->PLC | Res.ProcessTime_ms | 291 -> 284 | IR 58-59 | Processing time. |  |
| 15287.8 | VIS->PLC | Res.Timestamp_us | 1795097883276000 -> 1795097884295000 | IR 60-63 | 2026-11-19T14:18:04.295+00:00 |  |
| 15287.8 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 15287.8 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 15287.8 | VIS->PLC | Res.PoseTheta_deg | -0.008183 -> -0.007976 | IR 76-77 | Part pose angle. |  |
| 15287.8 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.9932 | IR 78-79 | Locator score. |  |
| 15287.8 | VIS->PLC | Res.CheckValue | [102.3,0.9931,715,170,164,522,99,66,55,58,220,74,79,407,115,41] -> [102.1,0.9932,715,170,164,522,99,66,55,58,220,74,79,407,115,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 15288.6 | VIS->PLC | Res.CheckValue | [102.1,0.9932,715,170,164,522,99,66,55,58,220,74,79,407,115,41] -> [102.1,0.9932,717,171,160,540,102,65,56,59,208,73,81,418,125,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 15288.7 | PLC | **result latched** |  -> 90 |  |  | **part 15: REJECT (TotalStatusCode 6 TEST, inspection 90)** |
| 15289.0 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 15303.1 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 15303.1 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 15303.1 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 15304.3 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 15319.0 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 15319.0 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 15319.5 | PLC->VIS | PartSeq | 15 -> 16 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 16: PartSeq written before the trigger |
| 15320.0 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 16: Trigger |
| 15334.1 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 15334.1 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 15334.1 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 15334.1 | VIS->PLC | AcqCount | 15 -> 16 | IR 32-33 | Increments per exposure. |  |
| 15334.1 | VIS->PLC | LatchedPartSeq | 15 -> 16 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 15338.7 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 16: drop Trigger after TriggerAck |
| 15359.6 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 15359.6 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 15359.6 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 15554.6 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 16346.3 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 16346.3 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 16346.3 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 16346.3 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 16346.3 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 16346.3 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 16346.3 | VIS->PLC | Res.PartSeqEcho | 15 -> 16 | IR 36-37 | PartSeq of the presented result. |  |
| 16346.3 | VIS->PLC | Res.InspectionID | 90 -> 91 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 16346.3 | VIS->PLC | Res.CycleTime_ms | 858 -> 895 | IR 56-57 | Trigger to result. |  |
| 16346.3 | VIS->PLC | Res.ProcessTime_ms | 284 -> 327 | IR 58-59 | Processing time. |  |
| 16346.3 | VIS->PLC | Res.Timestamp_us | 1795097884295000 -> 1795097885341000 | IR 60-63 | 2026-11-19T14:18:05.341+00:00 |  |
| 16346.3 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 16346.3 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 16346.3 | VIS->PLC | Res.PoseTheta_deg | -0.007976 -> -0.008147 | IR 76-77 | Part pose angle. |  |
| 16346.3 | VIS->PLC | Res.PoseScore | 0.9932 -> 0.9933 | IR 78-79 | Locator score. |  |
| 16346.3 | VIS->PLC | Res.CheckValue | [102.1,0.9932,717,171,160,540,102,65,56,59,208,73,81,418,125,40] -> [102.4,0.9933,717,171,160,540,102,65,56,59,208,73,81,418,125,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 16347.1 | VIS->PLC | Res.CheckValue | [102.4,0.9933,717,171,160,540,102,65,56,59,208,73,81,418,125,40] -> [102.4,0.9933,720,171,160,525,101,64,56,60,219,77,75,433,117,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 16347.1 | PLC | **result latched** |  -> 91 |  |  | **part 16: REJECT (TotalStatusCode 6 TEST, inspection 91)** |
| 16347.4 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 16359.8 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 16359.8 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 16359.8 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 16360.2 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 16375.3 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 16375.3 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 16376.2 | PLC->VIS | PartSeq | 16 -> 17 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 17: PartSeq written before the trigger |
| 16377.3 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 17: Trigger |
| 16394.6 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 16394.6 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 16394.6 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 16394.6 | VIS->PLC | AcqCount | 16 -> 17 | IR 32-33 | Increments per exposure. |  |
| 16394.6 | VIS->PLC | LatchedPartSeq | 16 -> 17 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 16399.8 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 17: drop Trigger after TriggerAck |
| 16417.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 16417.4 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 16417.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 16559.6 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 17212.3 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 17212.3 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 17212.3 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 17212.3 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 17212.3 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 17212.3 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 17212.3 | VIS->PLC | Res.PartSeqEcho | 16 -> 17 | IR 36-37 | PartSeq of the presented result. |  |
| 17212.3 | VIS->PLC | Res.InspectionID | 91 -> 92 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 17212.3 | VIS->PLC | Res.CycleTime_ms | 895 -> 739 | IR 56-57 | Trigger to result. |  |
| 17212.3 | VIS->PLC | Res.ProcessTime_ms | 327 -> 284 | IR 58-59 | Processing time. |  |
| 17212.3 | VIS->PLC | Res.Timestamp_us | 1795097885341000 -> 1795097886242000 | IR 60-63 | 2026-11-19T14:18:06.242+00:00 |  |
| 17212.3 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 17212.3 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 17212.3 | VIS->PLC | Res.PoseTheta_deg | -0.008147 -> -0.007703 | IR 76-77 | Part pose angle. |  |
| 17212.3 | VIS->PLC | Res.PoseScore | 0.9933 -> 0.9932 | IR 78-79 | Locator score. |  |
| 17212.3 | VIS->PLC | Res.CheckValue | [102.4,0.9933,720,171,160,525,101,64,56,60,219,77,75,433,117,39] -> [102.4,0.9932,720,171,160,525,101,64,56,60,219,77,75,433,117,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 17214.4 | VIS->PLC | Res.CheckValue | [102.4,0.9932,720,171,160,525,101,64,56,60,219,77,75,433,117,39] -> [102.4,0.9932,719,172,162,529,99,64,61,59,222,71,80,430,116,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 17214.5 | PLC | **result latched** |  -> 92 |  |  | **part 17: REJECT (TotalStatusCode 6 TEST, inspection 92)** |
| 17215.9 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 17229.4 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 17229.4 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 17229.4 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 17230.1 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 17245.5 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 17245.5 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 17246.2 | PLC->VIS | PartSeq | 17 -> 18 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 18: PartSeq written before the trigger |
| 17247.2 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 18: Trigger |
| 17261.9 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 17261.9 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 17261.9 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 17261.9 | VIS->PLC | AcqCount | 17 -> 18 | IR 32-33 | Increments per exposure. |  |
| 17261.9 | VIS->PLC | LatchedPartSeq | 17 -> 18 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 17266.8 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 18: drop Trigger after TriggerAck |
| 17289.2 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 17289.2 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 17289.2 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 17372.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 18307.9 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 18307.9 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 18307.9 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 18307.9 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 18307.9 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 18307.9 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 18307.9 | VIS->PLC | Res.PartSeqEcho | 17 -> 18 | IR 36-37 | PartSeq of the presented result. |  |
| 18307.9 | VIS->PLC | Res.InspectionID | 92 -> 93 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 18307.9 | VIS->PLC | Res.CycleTime_ms | 739 -> 864 | IR 56-57 | Trigger to result. |  |
| 18307.9 | VIS->PLC | Res.ProcessTime_ms | 284 -> 326 | IR 58-59 | Processing time. |  |
| 18307.9 | VIS->PLC | Res.Timestamp_us | 1795097886242000 -> 1795097887236000 | IR 60-63 | 2026-11-19T14:18:07.236+00:00 |  |
| 18307.9 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 18307.9 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 18307.9 | VIS->PLC | Res.PoseTheta_deg | -0.007703 -> -0.007995 | IR 76-77 | Part pose angle. |  |
| 18307.9 | VIS->PLC | Res.PoseScore | 0.9932 -> 0.9931 | IR 78-79 | Locator score. |  |
| 18307.9 | VIS->PLC | Res.CheckValue | [102.4,0.9932,719,172,162,529,99,64,61,59,222,71,80,430,116,41] -> [102.3,0.9931,719,172,162,529,99,64,61,59,222,71,80,430,116,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 18308.9 | VIS->PLC | Res.CheckValue | [102.3,0.9931,719,172,162,529,99,64,61,59,222,71,80,430,116,41] -> [102.3,0.9931,718,171,160,528,101,63,56,59,197,76,85,405,118,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 18309.0 | PLC | **result latched** |  -> 93 |  |  | **part 18: REJECT (TotalStatusCode 6 TEST, inspection 93)** |
| 18309.4 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 18320.3 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 18320.3 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 18320.3 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 18321.8 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 18335.3 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 18335.3 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 18335.6 | PLC->VIS | PartSeq | 18 -> 19 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 19: PartSeq written before the trigger |
| 18336.6 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 19: Trigger |
| 18352.0 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 18352.0 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 18352.0 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 18352.0 | VIS->PLC | AcqCount | 18 -> 19 | IR 32-33 | Increments per exposure. |  |
| 18352.0 | VIS->PLC | LatchedPartSeq | 18 -> 19 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 18357.2 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 19: drop Trigger after TriggerAck |
| 18376.1 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 18376.1 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 18376.1 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 18485.5 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 19172.1 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 19172.1 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 19172.1 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 19172.1 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 19172.1 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 19172.1 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 19172.1 | VIS->PLC | Res.PartSeqEcho | 18 -> 19 | IR 36-37 | PartSeq of the presented result. |  |
| 19172.1 | VIS->PLC | Res.InspectionID | 93 -> 94 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 19172.1 | VIS->PLC | Res.CycleTime_ms | 864 -> 745 | IR 56-57 | Trigger to result. |  |
| 19172.1 | VIS->PLC | Res.ProcessTime_ms | 326 -> 273 | IR 58-59 | Processing time. |  |
| 19172.1 | VIS->PLC | Res.Timestamp_us | 1795097887236000 -> 1795097888208000 | IR 60-63 | 2026-11-19T14:18:08.208+00:00 |  |
| 19172.1 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 19172.1 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 19172.1 | VIS->PLC | Res.PoseTheta_deg | -0.007995 -> -0.00778 | IR 76-77 | Part pose angle. |  |
| 19172.1 | VIS->PLC | Res.PoseScore | 0.9931 -> 0.9932 | IR 78-79 | Locator score. |  |
| 19172.1 | VIS->PLC | Res.CheckValue | [102.3,0.9931,718,171,160,528,101,63,56,59,197,76,85,405,118,40] -> [102.5,0.9932,718,171,160,528,101,63,56,59,197,76,85,405,118,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 19173.0 | VIS->PLC | Res.CheckValue | [102.5,0.9932,718,171,160,528,101,63,56,59,197,76,85,405,118,40] -> [102.5,0.9932,718,171,165,550,99,63,58,55,229,79,82,410,120,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 19173.1 | PLC | **result latched** |  -> 94 |  |  | **part 19: REJECT (TotalStatusCode 6 TEST, inspection 94)** |
| 19174.6 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 19191.5 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 19191.5 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 19191.5 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 19191.8 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 19205.0 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 19205.0 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 19205.8 | PLC->VIS | PartSeq | 19 -> 20 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 20: PartSeq written before the trigger |
| 19207.1 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 20: Trigger |
| 19223.2 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 19223.2 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 19223.2 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 19223.2 | VIS->PLC | AcqCount | 19 -> 20 | IR 32-33 | Increments per exposure. |  |
| 19223.2 | VIS->PLC | LatchedPartSeq | 19 -> 20 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 19236.3 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 20: drop Trigger after TriggerAck |
| 19238.8 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 19238.8 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 19266.0 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 19467.1 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 20181.6 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 20181.6 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 20181.6 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 20181.6 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 20181.6 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 20181.6 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 20181.6 | VIS->PLC | Res.PartSeqEcho | 19 -> 20 | IR 36-37 | PartSeq of the presented result. |  |
| 20181.6 | VIS->PLC | Res.InspectionID | 94 -> 95 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 20181.6 | VIS->PLC | Res.CycleTime_ms | 745 -> 872 | IR 56-57 | Trigger to result. |  |
| 20181.6 | VIS->PLC | Res.ProcessTime_ms | 273 -> 264 | IR 58-59 | Processing time. |  |
| 20181.6 | VIS->PLC | Res.Timestamp_us | 1795097888208000 -> 1795097889210000 | IR 60-63 | 2026-11-19T14:18:09.210+00:00 |  |
| 20181.6 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 20181.6 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 20181.6 | VIS->PLC | Res.PoseTheta_deg | -0.00778 -> -0.008094 | IR 76-77 | Part pose angle. |  |
| 20181.6 | VIS->PLC | Res.PoseScore | 0.9932 -> 0.9933 | IR 78-79 | Locator score. |  |
| 20181.6 | VIS->PLC | Res.CheckValue | [102.5,0.9932,718,171,165,550,99,63,58,55,229,79,82,410,120,38] -> [102.4,0.9933,718,171,165,550,99,63,58,55,229,79,82,410,120,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 20182.8 | VIS->PLC | Res.CheckValue | [102.4,0.9933,718,171,165,550,99,63,58,55,229,79,82,410,120,38] -> [102.4,0.9933,714,170,163,532,103,64,59,60,220,76,74,411,128,35] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 20183.0 | PLC | **result latched** |  -> 95 |  |  | **part 20: REJECT (TotalStatusCode 6 TEST, inspection 95)** |
| 20184.2 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 20201.0 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 20201.0 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 20201.0 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 20202.1 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 20215.0 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 20215.0 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 20215.9 | PLC->VIS | PartSeq | 20 -> 21 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 21: PartSeq written before the trigger |
| 20217.0 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 21: Trigger |
| 20231.7 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 20231.7 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 20231.7 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 20231.7 | VIS->PLC | AcqCount | 20 -> 21 | IR 32-33 | Increments per exposure. |  |
| 20231.7 | VIS->PLC | LatchedPartSeq | 20 -> 21 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 20236.2 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 21: drop Trigger after TriggerAck |
| 20260.8 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 20260.8 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 20260.8 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 20464.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 21174.6 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 21174.6 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 21174.6 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 21174.6 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 21174.6 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 21174.6 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 21174.6 | VIS->PLC | Res.PartSeqEcho | 20 -> 21 | IR 36-37 | PartSeq of the presented result. |  |
| 21174.6 | VIS->PLC | Res.InspectionID | 95 -> 96 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 21174.6 | VIS->PLC | Res.CycleTime_ms | 872 -> 859 | IR 56-57 | Trigger to result. |  |
| 21174.6 | VIS->PLC | Res.ProcessTime_ms | 264 -> 287 | IR 58-59 | Processing time. |  |
| 21174.6 | VIS->PLC | Res.Timestamp_us | 1795097889210000 -> 1795097890203000 | IR 60-63 | 2026-11-19T14:18:10.203+00:00 |  |
| 21174.6 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 21174.6 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 21174.6 | VIS->PLC | Res.PoseTheta_deg | -0.008094 -> -0.008435 | IR 76-77 | Part pose angle. |  |
| 21174.6 | VIS->PLC | Res.PoseScore | 0.9933 -> 0.9932 | IR 78-79 | Locator score. |  |
| 21174.6 | VIS->PLC | Res.CheckValue | [102.4,0.9933,714,170,163,532,103,64,59,60,220,76,74,411,128,35] -> [102.3,0.9932,714,170,163,532,103,64,59,60,220,76,74,411,128,35] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 21175.4 | VIS->PLC | Res.CheckValue | [102.3,0.9932,714,170,163,532,103,64,59,60,220,76,74,411,128,35] -> [102.3,0.9932,719,171,163,521,106,66,58,57,222,75,80,413,127,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 21175.5 | PLC | **result latched** |  -> 96 |  |  | **part 21: REJECT (TotalStatusCode 6 TEST, inspection 96)** |
| 21175.8 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 21196.5 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 21196.5 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |

... 3677 more rows in the CSV.
