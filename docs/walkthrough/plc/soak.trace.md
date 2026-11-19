# Soak: repeated cycles, latency statistics, lost / duplicated results by PartSeq echo

4030 events; t = ms since start. PLC->VIS = written by the master (write confirmed); VIS->PLC = seen in the input assembly (poll time); PLC = AOI decision; SIM = step or check. HR = holding registers (outputs), IR = input registers; 'HR 0.1' = register 0 bit 1.
1736 heartbeat counter ticks (PLC_Heartbeat, HeartbeatEcho, VisionHeartbeat) are in the CSV only.

| t ms | dir | tag | old -> new | registers | meaning | note |
|---:|---|---|---|---|---|---|
| 0.0 | SIM |  |  |  |  | **scenario soak: Soak: repeated cycles, latency statistics, lost / duplicated results by PartSeq echo** |
| 0.0 | VIS->PLC | SystemReady |  -> 1 | IR 0.0 | Start-up complete. | state at scenario start |
| 0.0 | VIS->PLC | Online |  -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). | state at scenario start |
| 0.0 | VIS->PLC | TriggerReady |  -> 1 | IR 0.2 | A trigger now will be inspected. | state at scenario start |
| 0.0 | VIS->PLC | ExposureComplete |  -> 1 | IR 0.4 | Image acquired; the part may move. | state at scenario start |
| 0.0 | VIS->PLC | CmdReady |  -> 1 | IR 0.12 | Ready for a command. | state at scenario start |
| 0.0 | VIS->PLC | PLCHeartbeatOK |  -> 1 | IR 1.11 | PLC heartbeat is changing. | state at scenario start |
| 0.0 | VIS->PLC | StorageOK |  -> 1 | IR 1.13 | Evidence storage OK. | state at scenario start |
| 0.1 | VIS->PLC | VisionStatePackML |  -> 6 | IR 6-7 | EXECUTE | state at scenario start |
| 0.1 | VIS->PLC | HeartbeatEcho |  -> 133 | IR 8-9 | Copy of PLC_Heartbeat. | state at scenario start |
| 0.1 | VIS->PLC | VisionHeartbeat |  -> 1160 | IR 10-11 | Counter incremented every 100 ms by the device. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramNumber |  -> 1 | IR 12-13 | Active program number. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramRevision |  -> 1 | IR 14-15 | Active program revision. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramSignature |  -> 1249865816 | IR 16-17 | 16#4A7F7058 | state at scenario start |
| 0.1 | VIS->PLC | AcqCount |  -> 12 | IR 32-33 | Increments per exposure. | state at scenario start |
| 0.1 | VIS->PLC | LatchedPartSeq |  -> 13 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. | state at scenario start |
| 0.1 | VIS->PLC | Res.PartSeqEcho |  -> 13 | IR 36-37 | PartSeq of the presented result. | state at scenario start |
| 0.1 | VIS->PLC | Res.InspectionID |  -> 15 | IR 38-39 | Unique, increasing; key to the evidence images. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProgramNumber |  -> 1 | IR 40-41 | Program that produced the result. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProgramSignature |  -> 1249865816 | IR 42-43 | 16#4A7F7058 | state at scenario start |
| 0.1 | VIS->PLC | Res.TotalStatusCode |  -> 6 | IR 46-47 | TEST | state at scenario start |
| 0.1 | VIS->PLC | Res.CycleTime_ms |  -> 824 | IR 56-57 | Trigger to result. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProcessTime_ms |  -> 352 | IR 58-59 | Processing time. | state at scenario start |
| 0.1 | VIS->PLC | Res.Timestamp_us |  -> 1795097327808000 | IR 60-63 | 2026-11-19T14:08:47.808+00:00 | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseX_mm |  -> 912 | IR 72-73 | Part pose X. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseY_mm |  -> 822 | IR 74-75 | Part pose Y. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseTheta_deg |  -> -0.005363 | IR 76-77 | Part pose angle. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseScore |  -> 0.9942 | IR 78-79 | Locator score. | state at scenario start |
| 0.2 | VIS->PLC | Res.CheckStatus |  -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=OK, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=OK, 32=OK | state at scenario start |
| 0.2 | VIS->PLC | Res.CheckValue |  -> [102.1,0.9942,722,170,163,531,105,64,58,58,207,74,82,400,105,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. | state at scenario start |
| 0.2 | VIS->PLC | Cnt.MissedTriggerCount |  -> 1 | IR 158-159 | Triggers while not ready. | state at scenario start |
| 0.2 | VIS->PLC | Cnt.ChallengeLastPassAge_min |  -> -1 | IR 168-169 | Minutes since the last challenge window passed. | state at scenario start |
| 0.2 | VIS->PLC | Cnt.CameraStatusMask |  -> 1 | IR 172-173 | Bit per camera slot: OK. | state at scenario start |
| 0.2 | VIS->PLC | CameraRequiredMask |  -> 1 | IR 176-177 | Camera slots used by the active program. | state at scenario start |
| 0.2 | VIS->PLC | CameraIdentityOKMask |  -> 1 | IR 178-179 | Slot serial matches the station manifest (binding). | state at scenario start |
| 0.2 | VIS->PLC | Res_CameraMask |  -> 1 | IR 182-183 | Slots that contributed to the presented result. | state at scenario start |
| 0.2 | VIS->PLC | InterfaceVersion |  -> 256 | IR 198-199 | 16#0100 | state at scenario start |
| 0.2 | PLC->VIS | TriggerEnable |  -> 1 | HR 0.0 | Arms acquisition (hardware line or bit). 0 = inhibit. | state at scenario start |
| 0.5 | PLC->VIS | PLC_Heartbeat |  -> 133 | HR 2-3 | PLC increments it every 100-250 ms. | state at scenario start |
| 0.5 | PLC->VIS | ProgramNumberReq |  -> 1 | HR 4-5 | Requested program number 0-999. | state at scenario start |
| 0.5 | PLC->VIS | PartSeq |  -> 13 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | state at scenario start |
| 0.7 | PLC->VIS | InterfaceVersionExpected |  -> 256 | HR 62-63 | 16#0100 | state at scenario start |
| 32.7 | SIM |  |  |  |  | **60 cycles back to back** |
| 33.9 | PLC->VIS | PartSeq | 13 -> 14 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 14: PartSeq written before the trigger |
| 34.8 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 14: Trigger |
| 46.6 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 46.6 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 46.6 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 46.6 | VIS->PLC | AcqCount | 12 -> 13 | IR 32-33 | Increments per exposure. |  |
| 46.6 | VIS->PLC | LatchedPartSeq | 13 -> 14 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 48.8 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 14: drop Trigger after TriggerAck |
| 64.0 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 64.0 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 64.0 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 381.2 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 1123.5 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 1123.5 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 1123.5 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 1123.5 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 1123.5 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 1123.5 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 1123.5 | VIS->PLC | Res.PartSeqEcho | 13 -> 14 | IR 36-37 | PartSeq of the presented result. |  |
| 1123.5 | VIS->PLC | Res.InspectionID | 15 -> 16 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 1123.5 | VIS->PLC | Res.CycleTime_ms | 824 -> 952 | IR 56-57 | Trigger to result. |  |
| 1123.5 | VIS->PLC | Res.ProcessTime_ms | 352 -> 336 | IR 58-59 | Processing time. |  |
| 1123.5 | VIS->PLC | Res.Timestamp_us | 1795097327808000 -> 1795097328927000 | IR 60-63 | 2026-11-19T14:08:48.927+00:00 |  |
| 1123.5 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 1123.5 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 1123.5 | VIS->PLC | Res.PoseTheta_deg | -0.005363 -> -0.005106 | IR 76-77 | Part pose angle. |  |
| 1123.5 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 1123.5 | VIS->PLC | Res.CheckValue | [102.1,0.9942,722,170,163,531,105,64,58,58,207,74,82,400,105,38] -> [102.6,0.9942,722,170,163,531,105,64,58,58,207,74,82,400,105,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 1124.6 | VIS->PLC | Res.CheckValue | [102.6,0.9942,722,170,163,531,105,64,58,58,207,74,82,400,105,38] -> [102.6,0.9942,720,172,163,522,104,63,60,57,229,74,85,404,118,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 1124.6 | VIS->PLC | Cnt.ResultQueueDepth | 0 -> 1 | IR 166-167 | Results waiting for delivery. |  |
| 1124.7 | PLC | **result latched** |  -> 16 |  |  | **part 14: REJECT (TotalStatusCode 6 TEST, inspection 16)** |
| 1125.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 1144.0 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 1144.0 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 1144.0 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 1144.7 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 1159.5 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 1159.5 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 1160.1 | PLC->VIS | PartSeq | 14 -> 15 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 15: PartSeq written before the trigger |
| 1161.0 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 15: Trigger |
| 1176.9 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 1176.9 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 1176.9 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 1176.9 | VIS->PLC | AcqCount | 13 -> 14 | IR 32-33 | Increments per exposure. |  |
| 1176.9 | VIS->PLC | LatchedPartSeq | 14 -> 15 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 1183.1 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 15: drop Trigger after TriggerAck |
| 1192.0 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 1192.0 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 1192.0 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 1462.3 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 2287.0 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 2287.0 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 2287.0 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 2287.0 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 2287.0 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 2287.0 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 2287.0 | VIS->PLC | Res.PartSeqEcho | 14 -> 15 | IR 36-37 | PartSeq of the presented result. |  |
| 2287.0 | VIS->PLC | Res.InspectionID | 16 -> 17 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 2287.0 | VIS->PLC | Res.CycleTime_ms | 952 -> 983 | IR 56-57 | Trigger to result. |  |
| 2287.0 | VIS->PLC | Res.ProcessTime_ms | 336 -> 351 | IR 58-59 | Processing time. |  |
| 2287.0 | VIS->PLC | Res.Timestamp_us | 1795097328927000 -> 1795097330101000 | IR 60-63 | 2026-11-19T14:08:50.101+00:00 |  |
| 2287.0 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 2287.0 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 2287.0 | VIS->PLC | Res.PoseTheta_deg | -0.005106 -> -0.004675 | IR 76-77 | Part pose angle. |  |
| 2287.0 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9941 | IR 78-79 | Locator score. |  |
| 2287.0 | VIS->PLC | Res.CheckValue | [102.6,0.9942,720,172,163,522,104,63,60,57,229,74,85,404,118,39] -> [102.9,0.9941,720,172,163,522,104,63,60,57,229,74,85,404,118,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 2288.3 | VIS->PLC | Res.CheckValue | [102.9,0.9941,720,172,163,522,104,63,60,57,229,74,85,404,118,39] -> [102.9,0.9941,721,168,162,552,109,67,56,61,208,76,80,420,106,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 2288.5 | PLC | **result latched** |  -> 17 |  |  | **part 15: REJECT (TotalStatusCode 6 TEST, inspection 17)** |
| 2288.9 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 2304.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 2304.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 2304.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 2305.9 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 2320.7 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 2320.7 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 2321.2 | PLC->VIS | PartSeq | 15 -> 16 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 16: PartSeq written before the trigger |
| 2321.8 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 16: Trigger |
| 2336.2 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 2336.2 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 2336.2 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 2336.2 | VIS->PLC | AcqCount | 14 -> 15 | IR 32-33 | Increments per exposure. |  |
| 2336.2 | VIS->PLC | LatchedPartSeq | 15 -> 16 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 2337.7 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 16: drop Trigger after TriggerAck |
| 2354.8 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 2354.8 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 2354.8 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 2494.5 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 3305.2 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 3305.2 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 3305.2 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 3305.2 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 3305.2 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 3305.2 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 3305.2 | VIS->PLC | Res.PartSeqEcho | 15 -> 16 | IR 36-37 | PartSeq of the presented result. |  |
| 3305.2 | VIS->PLC | Res.InspectionID | 17 -> 18 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 3305.2 | VIS->PLC | Res.FailMask | 0 -> 262144 | IR 48-49 | NG: check 19 |  |
| 3305.2 | VIS->PLC | Res.FirstFailCheck | 0 -> 19 | IR 52-53 | 1-based; 0 = none. |  |
| 3305.2 | VIS->PLC | Res.ReasonCode | 0 -> 1902 | IR 54-55 | check x 100 + reason, e.g. 301. |  |
| 3305.2 | VIS->PLC | Res.CycleTime_ms | 983 -> 779 | IR 56-57 | Trigger to result. |  |
| 3305.2 | VIS->PLC | Res.ProcessTime_ms | 351 -> 366 | IR 58-59 | Processing time. |  |
| 3305.2 | VIS->PLC | Res.Timestamp_us | 1795097330101000 -> 1795097331060000 | IR 60-63 | 2026-11-19T14:08:51.060+00:00 |  |
| 3305.2 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 3305.2 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 3305.2 | VIS->PLC | Res.PoseTheta_deg | -0.004675 -> -0.004371 | IR 76-77 | Part pose angle. |  |
| 3305.2 | VIS->PLC | Res.PoseScore | 0.9941 -> 0.9936 | IR 78-79 | Locator score. |  |
| 3305.2 | VIS->PLC | Res.CheckStatus | [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1] -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,2,1,1,1,1,1,1,1,1,1,1,1,1,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=NG, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=OK, 32=OK |  |
| 3305.2 | VIS->PLC | Res.CheckValue | [102.9,0.9941,721,168,162,552,109,67,56,61,208,76,80,420,106,39] -> [103.1,0.9936,721,168,162,552,109,67,56,61,208,76,80,420,106,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 3306.7 | VIS->PLC | Res.CheckValue | [103.1,0.9936,721,168,162,552,109,67,56,61,208,76,80,420,106,39] -> [103.1,0.9936,722,170,164,565,105,65,56,60,226,76,85,430,119,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 3306.9 | PLC | **result latched** |  -> 18 |  |  | **part 16: REJECT (TotalStatusCode 6 TEST, inspection 18)** |
| 3307.6 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 3319.9 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 3319.9 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 3319.9 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 3320.4 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 3335.5 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 3335.5 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 3336.2 | PLC->VIS | PartSeq | 16 -> 17 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 17: PartSeq written before the trigger |
| 3337.1 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 17: Trigger |
| 3351.8 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 3351.8 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 3351.8 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 3351.8 | VIS->PLC | AcqCount | 15 -> 16 | IR 32-33 | Increments per exposure. |  |
| 3351.8 | VIS->PLC | LatchedPartSeq | 16 -> 17 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 3359.9 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 17: drop Trigger after TriggerAck |
| 3365.7 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 3365.7 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 3365.7 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 3503.7 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 4144.9 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 4144.9 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 4144.9 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 4144.9 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 4144.9 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 4144.9 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 4144.9 | VIS->PLC | Res.PartSeqEcho | 16 -> 17 | IR 36-37 | PartSeq of the presented result. |  |
| 4144.9 | VIS->PLC | Res.InspectionID | 18 -> 19 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 4144.9 | VIS->PLC | Res.FailMask | 262144 -> 1074004992 | IR 48-49 | NG: check 11, 19, 31 |  |
| 4144.9 | VIS->PLC | Res.FirstFailCheck | 19 -> 11 | IR 52-53 | 1-based; 0 = none. |  |
| 4144.9 | VIS->PLC | Res.ReasonCode | 1902 -> 1102 | IR 54-55 | check x 100 + reason, e.g. 301. |  |
| 4144.9 | VIS->PLC | Res.CycleTime_ms | 779 -> 702 | IR 56-57 | Trigger to result. |  |
| 4144.9 | VIS->PLC | Res.ProcessTime_ms | 366 -> 314 | IR 58-59 | Processing time. |  |
| 4144.9 | VIS->PLC | Res.Timestamp_us | 1795097331060000 -> 1795097331996000 | IR 60-63 | 2026-11-19T14:08:51.996+00:00 |  |
| 4144.9 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 4144.9 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 4144.9 | VIS->PLC | Res.PoseTheta_deg | -0.004371 -> -0.004266 | IR 76-77 | Part pose angle. |  |
| 4144.9 | VIS->PLC | Res.PoseScore | 0.9936 -> 0.9936 | IR 78-79 | Locator score. |  |
| 4144.9 | VIS->PLC | Res.CheckStatus | [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,2,1,1,1,1,1,1,1,1,1,1,1,1,1] -> [1,1,1,1,1,1,1,1,1,1,2,1,1,1,1,1,1,1,2,1,1,1,1,1,1,1,1,1,1,1,2,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=NG, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=NG, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=NG, 32=OK |  |
| 4144.9 | VIS->PLC | Res.CheckValue | [103.1,0.9936,722,170,164,565,105,65,56,60,226,76,85,430,119,40] -> [103.7,0.9936,722,170,164,565,105,65,56,60,226,76,85,430,119,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 4145.8 | VIS->PLC | Res.CheckValue | [103.7,0.9936,722,170,164,565,105,65,56,60,226,76,85,430,119,40] -> [103.7,0.9936,723,173,163,568,113,64,58,60,254,76,80,430,93,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 4145.9 | PLC | **result latched** |  -> 19 |  |  | **part 17: REJECT (TotalStatusCode 6 TEST, inspection 19)** |
| 4146.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 4161.0 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 4161.0 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 4161.0 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 4162.2 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 4176.8 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 4176.8 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 4178.1 | PLC->VIS | PartSeq | 17 -> 18 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 18: PartSeq written before the trigger |
| 4180.6 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 18: Trigger |
| 4195.1 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 4195.1 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 4195.1 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 4195.1 | VIS->PLC | AcqCount | 16 -> 17 | IR 32-33 | Increments per exposure. |  |
| 4195.1 | VIS->PLC | LatchedPartSeq | 17 -> 18 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 4201.2 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 18: drop Trigger after TriggerAck |
| 4215.1 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 4215.1 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 4215.1 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 4310.6 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 5059.0 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 5059.0 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 5059.0 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 5059.0 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 5059.0 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 5059.0 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 5059.0 | VIS->PLC | Res.PartSeqEcho | 17 -> 18 | IR 36-37 | PartSeq of the presented result. |  |
| 5059.0 | VIS->PLC | Res.InspectionID | 19 -> 20 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 5059.0 | VIS->PLC | Res.FailMask | 1074004992 -> 1074003968 | IR 48-49 | NG: check 19, 31 |  |
| 5059.0 | VIS->PLC | Res.FirstFailCheck | 11 -> 19 | IR 52-53 | 1-based; 0 = none. |  |
| 5059.0 | VIS->PLC | Res.ReasonCode | 1102 -> 1902 | IR 54-55 | check x 100 + reason, e.g. 301. |  |
| 5059.0 | VIS->PLC | Res.CycleTime_ms | 702 -> 795 | IR 56-57 | Trigger to result. |  |
| 5059.0 | VIS->PLC | Res.ProcessTime_ms | 314 -> 294 | IR 58-59 | Processing time. |  |
| 5059.0 | VIS->PLC | Res.Timestamp_us | 1795097331996000 -> 1795097332925000 | IR 60-63 | 2026-11-19T14:08:52.925+00:00 |  |
| 5059.0 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 5059.0 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 5059.0 | VIS->PLC | Res.PoseTheta_deg | -0.004266 -> -0.005025 | IR 76-77 | Part pose angle. |  |
| 5059.0 | VIS->PLC | Res.PoseScore | 0.9936 -> 0.9941 | IR 78-79 | Locator score. |  |
| 5059.0 | VIS->PLC | Res.CheckStatus | [1,1,1,1,1,1,1,1,1,1,2,1,1,1,1,1,1,1,2,1,1,1,1,1,1,1,1,1,1,1,2,1] -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,2,1,1,1,1,1,1,1,1,1,1,1,2,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=NG, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=NG, 32=OK |  |
| 5059.0 | VIS->PLC | Res.CheckValue | [103.7,0.9936,723,173,163,568,113,64,58,60,254,76,80,430,93,38] -> [104,0.9941,723,173,163,568,113,64,58,60,254,76,80,430,93,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 5060.7 | VIS->PLC | Res.CheckValue | [104,0.9941,723,173,163,568,113,64,58,60,254,76,80,430,93,38] -> [104,0.9941,721,168,166,602,104,65,60,62,227,78,82,422,122,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 5060.8 | PLC | **result latched** |  -> 20 |  |  | **part 18: REJECT (TotalStatusCode 6 TEST, inspection 20)** |
| 5061.6 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 5076.8 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 5076.8 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 5076.8 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 5077.3 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 5092.0 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 5092.0 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 5092.6 | PLC->VIS | PartSeq | 18 -> 19 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 19: PartSeq written before the trigger |
| 5094.1 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 19: Trigger |
| 5108.0 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 5108.0 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 5108.0 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 5108.0 | VIS->PLC | AcqCount | 17 -> 18 | IR 32-33 | Increments per exposure. |  |
| 5108.0 | VIS->PLC | LatchedPartSeq | 18 -> 19 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 5114.5 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 19: drop Trigger after TriggerAck |
| 5123.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 5123.4 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 5123.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 5372.6 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 6088.4 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 6088.4 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 6088.4 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 6088.4 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 6088.4 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 6088.4 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 6088.4 | VIS->PLC | Res.PartSeqEcho | 18 -> 19 | IR 36-37 | PartSeq of the presented result. |  |
| 6088.4 | VIS->PLC | Res.InspectionID | 20 -> 21 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 6088.4 | VIS->PLC | Res.FailMask | 1074003968 -> 1107558400 | IR 48-49 | NG: check 19, 26, 31 |  |
| 6088.4 | VIS->PLC | Res.CycleTime_ms | 795 -> 900 | IR 56-57 | Trigger to result. |  |
| 6088.4 | VIS->PLC | Res.ProcessTime_ms | 294 -> 352 | IR 58-59 | Processing time. |  |
| 6088.4 | VIS->PLC | Res.Timestamp_us | 1795097332925000 -> 1795097333951000 | IR 60-63 | 2026-11-19T14:08:53.951+00:00 |  |
| 6088.4 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 6088.4 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 6088.4 | VIS->PLC | Res.PoseTheta_deg | -0.005025 -> -0.005343 | IR 76-77 | Part pose angle. |  |
| 6088.4 | VIS->PLC | Res.PoseScore | 0.9941 -> 0.9942 | IR 78-79 | Locator score. |  |
| 6088.4 | VIS->PLC | Res.CheckStatus | [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,2,1,1,1,1,1,1,1,1,1,1,1,2,1] -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,2,1,1,1,1,1,1,2,1,1,1,1,2,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=NG, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=NG, 27=OK, 28=OK, 29=OK, 30=OK, 31=NG, 32=OK |  |
| 6088.4 | VIS->PLC | Res.CheckValue | [104,0.9941,721,168,166,602,104,65,60,62,227,78,82,422,122,41] -> [103.9,0.9942,721,168,166,602,104,65,60,62,227,78,82,422,122,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 6089.7 | VIS->PLC | Res.CheckValue | [103.9,0.9942,721,168,166,602,104,65,60,62,227,78,82,422,122,41] -> [103.9,0.9942,723,173,165,566,109,66,59,59,235,79,81,416,131,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 6089.9 | PLC | **result latched** |  -> 21 |  |  | **part 19: REJECT (TotalStatusCode 6 TEST, inspection 21)** |
| 6090.2 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 6106.7 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 6106.7 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 6106.7 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 6108.4 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 6122.2 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 6122.2 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 6122.9 | PLC->VIS | PartSeq | 19 -> 20 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 20: PartSeq written before the trigger |
| 6124.1 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 20: Trigger |
| 6145.8 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 6145.8 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 6145.8 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 6145.8 | VIS->PLC | AcqCount | 18 -> 19 | IR 32-33 | Increments per exposure. |  |
| 6145.8 | VIS->PLC | LatchedPartSeq | 19 -> 20 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 6147.1 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 20: drop Trigger after TriggerAck |
| 6160.6 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 6160.6 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 6160.6 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 6367.9 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 7047.5 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 7047.5 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 7047.5 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 7047.5 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 7047.5 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 7047.5 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 7047.5 | VIS->PLC | Res.PartSeqEcho | 19 -> 20 | IR 36-37 | PartSeq of the presented result. |  |
| 7047.5 | VIS->PLC | Res.InspectionID | 21 -> 22 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 7047.5 | VIS->PLC | Res.FailMask | 1107558400 -> 0 | IR 48-49 | NG: none |  |
| 7047.5 | VIS->PLC | Res.FirstFailCheck | 19 -> 34 | IR 52-53 | 1-based; 0 = none. |  |
| 7047.5 | VIS->PLC | Res.ReasonCode | 1902 -> 3402 | IR 54-55 | check x 100 + reason, e.g. 301. |  |
| 7047.5 | VIS->PLC | Res.CycleTime_ms | 900 -> 799 | IR 56-57 | Trigger to result. |  |
| 7047.5 | VIS->PLC | Res.ProcessTime_ms | 352 -> 297 | IR 58-59 | Processing time. |  |
| 7047.5 | VIS->PLC | Res.Timestamp_us | 1795097333951000 -> 1795097334871000 | IR 60-63 | 2026-11-19T14:08:54.871+00:00 |  |
| 7047.5 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 7047.5 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 7047.5 | VIS->PLC | Res.PoseTheta_deg | -0.005343 -> -0.004796 | IR 76-77 | Part pose angle. |  |
| 7047.5 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 7047.5 | VIS->PLC | Res.CheckStatus | [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,2,1,1,1,1,1,1,2,1,1,1,1,2,1] -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=OK, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=OK, 32=OK |  |
| 7047.5 | VIS->PLC | Res.CheckValue | [103.9,0.9942,723,173,165,566,109,66,59,59,235,79,81,416,131,38] -> [103.4,0.9942,723,173,165,566,109,66,59,59,235,79,81,416,131,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 7049.4 | VIS->PLC | Res.CheckValue | [103.4,0.9942,723,173,165,566,109,66,59,59,235,79,81,416,131,38] -> [103.4,0.9942,721,167,163,555,105,62,56,62,230,75,80,401,116,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 7049.5 | PLC | **result latched** |  -> 22 |  |  | **part 20: REJECT (TotalStatusCode 6 TEST, inspection 22)** |
| 7049.8 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 7068.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 7068.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 7068.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 7068.7 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 7081.6 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 7081.6 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 7082.1 | PLC->VIS | PartSeq | 20 -> 21 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 21: PartSeq written before the trigger |
| 7082.9 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 21: Trigger |
| 7099.8 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 7099.8 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 7099.8 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 7099.8 | VIS->PLC | AcqCount | 19 -> 20 | IR 32-33 | Increments per exposure. |  |
| 7099.8 | VIS->PLC | LatchedPartSeq | 20 -> 21 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 7105.9 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 21: drop Trigger after TriggerAck |
| 7125.0 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 7125.0 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 7125.0 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 7191.0 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 7844.0 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 7844.0 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 7844.0 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 7844.0 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 7844.0 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 7844.0 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 7844.0 | VIS->PLC | Res.PartSeqEcho | 20 -> 21 | IR 36-37 | PartSeq of the presented result. |  |
| 7844.0 | VIS->PLC | Res.InspectionID | 22 -> 23 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 7844.0 | VIS->PLC | Res.FirstFailCheck | 34 -> 0 | IR 52-53 | 1-based; 0 = none. |  |
| 7844.0 | VIS->PLC | Res.ReasonCode | 3402 -> 0 | IR 54-55 | check x 100 + reason, e.g. 301. |  |
| 7844.0 | VIS->PLC | Res.CycleTime_ms | 799 -> 633 | IR 56-57 | Trigger to result. |  |
| 7844.0 | VIS->PLC | Res.ProcessTime_ms | 297 -> 267 | IR 58-59 | Processing time. |  |
| 7844.0 | VIS->PLC | Res.Timestamp_us | 1795097334871000 -> 1795097335667000 | IR 60-63 | 2026-11-19T14:08:55.667+00:00 |  |
| 7844.0 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 7844.0 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 7844.0 | VIS->PLC | Res.PoseTheta_deg | -0.004796 -> -0.005526 | IR 76-77 | Part pose angle. |  |
| 7844.0 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 7844.0 | VIS->PLC | Res.CheckValue | [103.4,0.9942,721,167,163,555,105,62,56,62,230,75,80,401,116,39] -> [102.9,0.9942,721,167,163,555,105,62,56,62,230,75,80,401,116,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 7845.8 | VIS->PLC | Res.CheckValue | [102.9,0.9942,721,167,163,555,105,62,56,62,230,75,80,401,116,39] -> [102.9,0.9942,722,167,164,552,105,64,57,60,232,76,83,412,118,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 7845.9 | PLC | **result latched** |  -> 23 |  |  | **part 21: REJECT (TotalStatusCode 6 TEST, inspection 23)** |
| 7846.3 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 7862.6 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 7862.6 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 7862.6 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 7863.9 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 7879.3 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 7879.3 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 7879.9 | PLC->VIS | PartSeq | 21 -> 22 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 22: PartSeq written before the trigger |
| 7880.8 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 22: Trigger |
| 7894.1 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 7894.1 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 7894.1 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 7894.1 | VIS->PLC | AcqCount | 20 -> 21 | IR 32-33 | Increments per exposure. |  |
| 7894.1 | VIS->PLC | LatchedPartSeq | 21 -> 22 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 7895.6 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 22: drop Trigger after TriggerAck |
| 7924.7 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 7924.7 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 7924.7 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 8005.8 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 8837.0 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 8837.0 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 8837.0 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 8837.0 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 8837.0 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 8837.0 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 8837.0 | VIS->PLC | Res.PartSeqEcho | 21 -> 22 | IR 36-37 | PartSeq of the presented result. |  |
| 8837.0 | VIS->PLC | Res.InspectionID | 23 -> 24 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 8837.0 | VIS->PLC | Res.CycleTime_ms | 633 -> 846 | IR 56-57 | Trigger to result. |  |
| 8837.0 | VIS->PLC | Res.ProcessTime_ms | 267 -> 313 | IR 58-59 | Processing time. |  |
| 8837.0 | VIS->PLC | Res.Timestamp_us | 1795097335667000 -> 1795097336678000 | IR 60-63 | 2026-11-19T14:08:56.678+00:00 |  |
| 8837.0 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 8837.0 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 8837.0 | VIS->PLC | Res.PoseTheta_deg | -0.005526 -> -0.006074 | IR 76-77 | Part pose angle. |  |
| 8837.0 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 8837.0 | VIS->PLC | Res.CheckValue | [102.9,0.9942,722,167,164,552,105,64,57,60,232,76,83,412,118,39] -> [102.5,0.9942,722,167,164,552,105,64,57,60,232,76,83,412,118,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 8838.2 | VIS->PLC | Res.CheckValue | [102.5,0.9942,722,167,164,552,105,64,57,60,232,76,83,412,118,39] -> [102.5,0.9942,719,169,164,536,105,64,59,59,221,73,83,409,107,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 8838.3 | PLC | **result latched** |  -> 24 |  |  | **part 22: REJECT (TotalStatusCode 6 TEST, inspection 24)** |
| 8838.7 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 8842.6 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 8842.6 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 8842.6 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 8843.1 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 8859.5 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 8859.5 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 8859.9 | PLC->VIS | PartSeq | 22 -> 23 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 23: PartSeq written before the trigger |
| 8860.7 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 23: Trigger |
| 8876.1 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 8876.1 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 8876.1 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 8876.1 | VIS->PLC | AcqCount | 21 -> 22 | IR 32-33 | Increments per exposure. |  |
| 8876.1 | VIS->PLC | LatchedPartSeq | 22 -> 23 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 8886.5 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 23: drop Trigger after TriggerAck |
| 8898.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 8898.4 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 8898.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 9039.1 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 9756.4 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 9756.4 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 9756.4 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 9756.4 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 9756.4 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 9756.4 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 9756.4 | VIS->PLC | Res.PartSeqEcho | 22 -> 23 | IR 36-37 | PartSeq of the presented result. |  |
| 9756.4 | VIS->PLC | Res.InspectionID | 24 -> 25 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 9756.4 | VIS->PLC | Res.CycleTime_ms | 846 -> 767 | IR 56-57 | Trigger to result. |  |
| 9756.4 | VIS->PLC | Res.ProcessTime_ms | 313 -> 290 | IR 58-59 | Processing time. |  |
| 9756.4 | VIS->PLC | Res.Timestamp_us | 1795097336678000 -> 1795097337583000 | IR 60-63 | 2026-11-19T14:08:57.583+00:00 |  |
| 9756.4 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 9756.4 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 9756.4 | VIS->PLC | Res.PoseTheta_deg | -0.006074 -> -0.006124 | IR 76-77 | Part pose angle. |  |
| 9756.4 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9941 | IR 78-79 | Locator score. |  |
| 9756.4 | VIS->PLC | Res.CheckValue | [102.5,0.9942,719,169,164,536,105,64,59,59,221,73,83,409,107,40] -> [102.1,0.9941,719,169,164,536,105,64,59,59,221,73,83,409,107,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 9757.7 | VIS->PLC | Res.CheckValue | [102.1,0.9941,719,169,164,536,105,64,59,59,221,73,83,409,107,40] -> [102.1,0.9941,718,170,165,520,108,63,59,59,203,74,81,415,110,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 9757.8 | PLC | **result latched** |  -> 25 |  |  | **part 23: REJECT (TotalStatusCode 6 TEST, inspection 25)** |
| 9758.4 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 9772.8 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 9772.8 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 9772.8 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 9773.4 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 9789.9 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 9789.9 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 9791.4 | PLC->VIS | PartSeq | 23 -> 24 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 24: PartSeq written before the trigger |
| 9792.3 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 24: Trigger |
| 9806.9 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 9806.9 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 9806.9 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 9806.9 | VIS->PLC | AcqCount | 22 -> 23 | IR 32-33 | Increments per exposure. |  |
| 9806.9 | VIS->PLC | LatchedPartSeq | 23 -> 24 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 9814.0 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 24: drop Trigger after TriggerAck |
| 9835.7 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 9835.7 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 9835.7 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 10226.3 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 11076.4 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 11076.4 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 11076.4 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 11076.4 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 11076.4 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 11076.4 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 11076.4 | VIS->PLC | Res.PartSeqEcho | 23 -> 24 | IR 36-37 | PartSeq of the presented result. |  |
| 11076.4 | VIS->PLC | Res.InspectionID | 25 -> 26 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 11076.4 | VIS->PLC | Res.CycleTime_ms | 767 -> 1134 | IR 56-57 | Trigger to result. |  |
| 11076.4 | VIS->PLC | Res.ProcessTime_ms | 290 -> 327 | IR 58-59 | Processing time. |  |
| 11076.4 | VIS->PLC | Res.Timestamp_us | 1795097337583000 -> 1795097338878000 | IR 60-63 | 2026-11-19T14:08:58.878+00:00 |  |
| 11076.4 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 11076.4 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 11076.4 | VIS->PLC | Res.PoseTheta_deg | -0.006124 -> -0.00484 | IR 76-77 | Part pose angle. |  |
| 11076.4 | VIS->PLC | Res.PoseScore | 0.9941 -> 0.9942 | IR 78-79 | Locator score. |  |
| 11076.4 | VIS->PLC | Res.CheckValue | [102.1,0.9941,718,170,165,520,108,63,59,59,203,74,81,415,110,41] -> [102.2,0.9942,718,170,165,520,108,63,59,59,203,74,81,415,110,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 11078.5 | VIS->PLC | Res.CheckValue | [102.2,0.9942,718,170,165,520,108,63,59,59,203,74,81,415,110,41] -> [102.2,0.9942,724,169,164,554,103,66,57,57,206,75,86,415,114,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 11078.7 | PLC | **result latched** |  -> 26 |  |  | **part 24: REJECT (TotalStatusCode 6 TEST, inspection 26)** |
| 11079.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 11093.7 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 11093.7 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 11093.7 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 11094.9 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 11108.9 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 11108.9 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 11110.2 | PLC->VIS | PartSeq | 24 -> 25 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 25: PartSeq written before the trigger |
| 11111.9 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 25: Trigger |
| 11134.1 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 11134.1 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 11134.1 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 11134.1 | VIS->PLC | AcqCount | 23 -> 24 | IR 32-33 | Increments per exposure. |  |
| 11134.1 | VIS->PLC | LatchedPartSeq | 24 -> 25 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 11138.8 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 25: drop Trigger after TriggerAck |
| 11140.5 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 11140.5 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 11140.5 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 11243.3 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 12122.3 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 12122.3 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 12122.3 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 12122.3 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 12122.3 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 12122.3 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 12122.3 | VIS->PLC | Res.PartSeqEcho | 24 -> 25 | IR 36-37 | PartSeq of the presented result. |  |
| 12122.3 | VIS->PLC | Res.InspectionID | 26 -> 27 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 12122.3 | VIS->PLC | Res.CycleTime_ms | 1134 -> 859 | IR 56-57 | Trigger to result. |  |
| 12122.3 | VIS->PLC | Res.ProcessTime_ms | 327 -> 392 | IR 58-59 | Processing time. |  |
| 12122.3 | VIS->PLC | Res.Timestamp_us | 1795097338878000 -> 1795097339927000 | IR 60-63 | 2026-11-19T14:08:59.927+00:00 |  |
| 12122.3 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 12122.3 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 12122.3 | VIS->PLC | Res.PoseTheta_deg | -0.00484 -> -0.005268 | IR 76-77 | Part pose angle. |  |
| 12122.3 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 12122.3 | VIS->PLC | Res.CheckValue | [102.2,0.9942,724,169,164,554,103,66,57,57,206,75,86,415,114,41] -> [102.7,0.9942,724,169,164,554,103,66,57,57,206,75,86,415,114,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 12124.0 | VIS->PLC | Res.CheckValue | [102.7,0.9942,724,169,164,554,103,66,57,57,206,75,86,415,114,41] -> [102.7,0.9942,720,169,160,541,103,65,57,57,223,76,81,426,117,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 12124.1 | PLC | **result latched** |  -> 27 |  |  | **part 25: REJECT (TotalStatusCode 6 TEST, inspection 27)** |
| 12124.5 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 12128.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 12128.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 12128.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 12128.9 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 12143.4 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 12143.4 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 12144.2 | PLC->VIS | PartSeq | 25 -> 26 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 26: PartSeq written before the trigger |
| 12145.5 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 26: Trigger |
| 12161.6 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 12161.6 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 12161.6 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 12161.6 | VIS->PLC | AcqCount | 24 -> 25 | IR 32-33 | Increments per exposure. |  |
| 12161.6 | VIS->PLC | LatchedPartSeq | 25 -> 26 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 12171.3 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 26: drop Trigger after TriggerAck |
| 12188.2 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 12188.2 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 12188.2 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 12337.3 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 13061.7 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 13061.7 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 13061.7 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 13061.7 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 13061.7 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 13061.7 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 13061.7 | VIS->PLC | Res.PartSeqEcho | 25 -> 26 | IR 36-37 | PartSeq of the presented result. |  |
| 13061.7 | VIS->PLC | Res.InspectionID | 27 -> 28 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 13061.7 | VIS->PLC | Res.CycleTime_ms | 859 -> 774 | IR 56-57 | Trigger to result. |  |
| 13061.7 | VIS->PLC | Res.ProcessTime_ms | 392 -> 326 | IR 58-59 | Processing time. |  |
| 13061.7 | VIS->PLC | Res.Timestamp_us | 1795097339927000 -> 1795097340876000 | IR 60-63 | 2026-11-19T14:09:00.876+00:00 |  |
| 13061.7 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 13061.7 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 13061.7 | VIS->PLC | Res.PoseTheta_deg | -0.005268 -> -0.005104 | IR 76-77 | Part pose angle. |  |
| 13061.7 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 13061.7 | VIS->PLC | Res.CheckValue | [102.7,0.9942,720,169,160,541,103,65,57,57,223,76,81,426,117,39] -> [102.1,0.9942,720,169,160,541,103,65,57,57,223,76,81,426,117,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 13063.7 | VIS->PLC | Res.CheckValue | [102.1,0.9942,720,169,160,541,103,65,57,57,223,76,81,426,117,39] -> [102.1,0.9942,719,167,166,535,105,62,58,61,217,75,76,404,110,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 13063.8 | PLC | **result latched** |  -> 28 |  |  | **part 26: REJECT (TotalStatusCode 6 TEST, inspection 28)** |
| 13064.2 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 13075.4 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 13075.4 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 13075.4 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 13076.0 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 13091.1 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 13091.1 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 13091.8 | PLC->VIS | PartSeq | 26 -> 27 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 27: PartSeq written before the trigger |
| 13093.2 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 27: Trigger |
| 13108.3 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 13108.3 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 13108.3 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 13108.3 | VIS->PLC | AcqCount | 25 -> 26 | IR 32-33 | Increments per exposure. |  |
| 13108.3 | VIS->PLC | LatchedPartSeq | 26 -> 27 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 13113.7 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 27: drop Trigger after TriggerAck |
| 13139.3 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 13139.3 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 13139.3 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 13305.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 14091.7 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 14091.7 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 14091.7 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 14091.7 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 14091.7 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 14091.7 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 14091.7 | VIS->PLC | Res.PartSeqEcho | 26 -> 27 | IR 36-37 | PartSeq of the presented result. |  |
| 14091.7 | VIS->PLC | Res.InspectionID | 28 -> 29 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 14091.7 | VIS->PLC | Res.CycleTime_ms | 774 -> 852 | IR 56-57 | Trigger to result. |  |
| 14091.7 | VIS->PLC | Res.ProcessTime_ms | 326 -> 301 | IR 58-59 | Processing time. |  |
| 14091.7 | VIS->PLC | Res.Timestamp_us | 1795097340876000 -> 1795097341898000 | IR 60-63 | 2026-11-19T14:09:01.898+00:00 |  |
| 14091.7 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 14091.7 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 14091.7 | VIS->PLC | Res.PoseTheta_deg | -0.005104 -> -0.005575 | IR 76-77 | Part pose angle. |  |
| 14091.7 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 14091.7 | VIS->PLC | Res.CheckValue | [102.1,0.9942,719,167,166,535,105,62,58,61,217,75,76,404,110,39] -> [102.3,0.9942,719,167,166,535,105,62,58,61,217,75,76,404,110,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 14098.0 | VIS->PLC | Res.CheckValue | [102.3,0.9942,719,167,166,535,105,62,58,61,217,75,76,404,110,39] -> [102.3,0.9942,721,173,164,536,107,62,55,58,213,76,81,418,116,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 14098.2 | PLC | **result latched** |  -> 29 |  |  | **part 27: REJECT (TotalStatusCode 6 TEST, inspection 29)** |
| 14098.7 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 14102.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 14102.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 14102.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 14103.1 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 14116.2 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 14116.2 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 14116.8 | PLC->VIS | PartSeq | 27 -> 28 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 28: PartSeq written before the trigger |
| 14118.0 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 28: Trigger |
| 14133.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 14133.5 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 14133.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 14133.5 | VIS->PLC | AcqCount | 26 -> 27 | IR 32-33 | Increments per exposure. |  |
| 14133.5 | VIS->PLC | LatchedPartSeq | 27 -> 28 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 14139.9 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 28: drop Trigger after TriggerAck |
| 14177.7 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 14177.7 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 14177.7 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 14563.1 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 15344.5 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 15344.5 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 15344.5 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 15344.5 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 15344.5 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 15344.5 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 15344.5 | VIS->PLC | Res.PartSeqEcho | 27 -> 28 | IR 36-37 | PartSeq of the presented result. |  |
| 15344.5 | VIS->PLC | Res.InspectionID | 29 -> 30 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 15344.5 | VIS->PLC | Res.CycleTime_ms | 852 -> 1035 | IR 56-57 | Trigger to result. |  |
| 15344.5 | VIS->PLC | Res.ProcessTime_ms | 301 -> 385 | IR 58-59 | Processing time. |  |
| 15344.5 | VIS->PLC | Res.Timestamp_us | 1795097341898000 -> 1795097343103000 | IR 60-63 | 2026-11-19T14:09:03.103+00:00 |  |
| 15344.5 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 15344.5 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 15344.5 | VIS->PLC | Res.PoseTheta_deg | -0.005575 -> -0.005809 | IR 76-77 | Part pose angle. |  |
| 15344.5 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9941 | IR 78-79 | Locator score. |  |
| 15344.5 | VIS->PLC | Res.CheckValue | [102.3,0.9942,721,173,164,536,107,62,55,58,213,76,81,418,116,41] -> [102.1,0.9941,721,173,164,536,107,62,55,58,213,76,81,418,116,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 15358.4 | VIS->PLC | Res.CheckValue | [102.1,0.9941,721,173,164,536,107,62,55,58,213,76,81,418,116,41] -> [102.1,0.9941,720,169,162,523,104,63,57,58,206,76,82,405,118,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 15358.6 | PLC | **result latched** |  -> 30 |  |  | **part 28: REJECT (TotalStatusCode 6 TEST, inspection 30)** |
| 15363.5 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 15370.7 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 15370.7 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 15370.7 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 15371.8 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 15385.9 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 15385.9 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 15387.5 | PLC->VIS | PartSeq | 28 -> 29 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 29: PartSeq written before the trigger |
| 15389.5 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 29: Trigger |
| 15408.8 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 15408.8 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 15408.8 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 15408.8 | VIS->PLC | AcqCount | 27 -> 28 | IR 32-33 | Increments per exposure. |  |
| 15408.8 | VIS->PLC | LatchedPartSeq | 28 -> 29 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 15410.1 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 29: drop Trigger after TriggerAck |
| 15432.5 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 15432.5 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 15432.5 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 15528.8 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 16285.5 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 16285.5 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 16285.5 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 16285.5 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 16285.5 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 16285.5 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 16285.5 | VIS->PLC | Res.PartSeqEcho | 28 -> 29 | IR 36-37 | PartSeq of the presented result. |  |
| 16285.5 | VIS->PLC | Res.InspectionID | 30 -> 31 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 16285.5 | VIS->PLC | Res.CycleTime_ms | 1035 -> 659 | IR 56-57 | Trigger to result. |  |
| 16285.5 | VIS->PLC | Res.ProcessTime_ms | 385 -> 272 | IR 58-59 | Processing time. |  |
| 16285.5 | VIS->PLC | Res.Timestamp_us | 1795097343103000 -> 1795097343996000 | IR 60-63 | 2026-11-19T14:09:03.996+00:00 |  |
| 16285.5 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 16285.5 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 16285.5 | VIS->PLC | Res.PoseTheta_deg | -0.005809 -> -0.005386 | IR 76-77 | Part pose angle. |  |
| 16285.5 | VIS->PLC | Res.PoseScore | 0.9941 -> 0.9943 | IR 78-79 | Locator score. |  |
| 16285.5 | VIS->PLC | Res.CheckValue | [102.1,0.9941,720,169,162,523,104,63,57,58,206,76,82,405,118,40] -> [102,0.9943,720,169,162,523,104,63,57,58,206,76,82,405,118,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 16301.1 | VIS->PLC | Res.CheckValue | [102,0.9943,720,169,162,523,104,63,57,58,206,76,82,405,118,40] -> [102,0.9943,718,169,162,521,103,62,57,61,200,75,81,408,106,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 16301.3 | PLC | **result latched** |  -> 31 |  |  | **part 29: REJECT (TotalStatusCode 6 TEST, inspection 31)** |
| 16302.6 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 16318.5 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 16318.5 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 16318.5 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 16319.0 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 16333.0 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 16333.0 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 16333.5 | PLC->VIS | PartSeq | 29 -> 30 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 30: PartSeq written before the trigger |
| 16334.4 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 30: Trigger |
| 16352.6 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 16352.6 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 16352.6 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 16352.6 | VIS->PLC | AcqCount | 28 -> 29 | IR 32-33 | Increments per exposure. |  |
| 16352.6 | VIS->PLC | LatchedPartSeq | 29 -> 30 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 16359.8 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 30: drop Trigger after TriggerAck |
| 16367.9 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 16367.9 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 16367.9 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 16568.9 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 17403.5 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 17403.5 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 17403.5 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 17403.5 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 17403.5 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 17403.5 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 17403.5 | VIS->PLC | Res.PartSeqEcho | 29 -> 30 | IR 36-37 | PartSeq of the presented result. |  |
| 17403.5 | VIS->PLC | Res.InspectionID | 31 -> 32 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 17403.5 | VIS->PLC | Res.CycleTime_ms | 659 -> 793 | IR 56-57 | Trigger to result. |  |
| 17403.5 | VIS->PLC | Res.ProcessTime_ms | 272 -> 297 | IR 58-59 | Processing time. |  |
| 17403.5 | VIS->PLC | Res.Timestamp_us | 1795097343996000 -> 1795097345088000 | IR 60-63 | 2026-11-19T14:09:05.088+00:00 |  |
| 17403.5 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 17403.5 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 17403.5 | VIS->PLC | Res.PoseTheta_deg | -0.005386 -> -0.006149 | IR 76-77 | Part pose angle. |  |
| 17403.5 | VIS->PLC | Res.PoseScore | 0.9943 -> 0.9942 | IR 78-79 | Locator score. |  |
| 17403.5 | VIS->PLC | Res.CheckValue | [102,0.9943,718,169,162,521,103,62,57,61,200,75,81,408,106,40] -> [102,0.9942,718,169,162,521,103,62,57,61,200,75,81,408,106,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 17419.0 | VIS->PLC | Res.CheckValue | [102,0.9942,718,169,162,521,103,62,57,61,200,75,81,408,106,40] -> [102,0.9942,715,171,163,522,107,66,59,56,195,76,76,397,117,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 17419.2 | PLC | **result latched** |  -> 32 |  |  | **part 30: REJECT (TotalStatusCode 6 TEST, inspection 32)** |
| 17424.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 17435.2 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 17435.2 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 17435.2 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 17435.8 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 17449.2 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 17449.2 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 17450.0 | PLC->VIS | PartSeq | 30 -> 31 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 31: PartSeq written before the trigger |
| 17451.0 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 31: Trigger |
| 17464.7 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 17464.7 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 17464.7 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 17464.7 | VIS->PLC | AcqCount | 29 -> 30 | IR 32-33 | Increments per exposure. |  |
| 17464.7 | VIS->PLC | LatchedPartSeq | 30 -> 31 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 17466.0 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 31: drop Trigger after TriggerAck |
| 17499.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 17499.4 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 17499.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 17654.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 18321.6 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 18321.6 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 18321.6 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 18321.6 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 18321.6 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 18321.6 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 18321.6 | VIS->PLC | Res.PartSeqEcho | 30 -> 31 | IR 36-37 | PartSeq of the presented result. |  |
| 18321.6 | VIS->PLC | Res.InspectionID | 32 -> 33 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 18321.6 | VIS->PLC | Res.CycleTime_ms | 793 -> 746 | IR 56-57 | Trigger to result. |  |
| 18321.6 | VIS->PLC | Res.ProcessTime_ms | 297 -> 276 | IR 58-59 | Processing time. |  |
| 18321.6 | VIS->PLC | Res.Timestamp_us | 1795097345088000 -> 1795097346149000 | IR 60-63 | 2026-11-19T14:09:06.149+00:00 |  |
| 18321.6 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 18321.6 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 18321.6 | VIS->PLC | Res.PoseTheta_deg | -0.006149 -> -0.005616 | IR 76-77 | Part pose angle. |  |
| 18321.6 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 18321.6 | VIS->PLC | Res.CheckValue | [102,0.9942,715,171,163,522,107,66,59,56,195,76,76,397,117,40] -> [102.1,0.9942,715,171,163,522,107,66,59,56,195,76,76,397,117,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 18329.4 | VIS->PLC | Res.CheckValue | [102.1,0.9942,715,171,163,522,107,66,59,56,195,76,76,397,117,40] -> [102.1,0.9942,719,168,163,531,106,63,54,59,218,74,79,404,121,37] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 18329.6 | PLC | **result latched** |  -> 33 |  |  | **part 31: REJECT (TotalStatusCode 6 TEST, inspection 33)** |
| 18333.9 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 18344.9 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 18344.9 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 18344.9 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 18345.5 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 18360.7 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 18360.7 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 18361.3 | PLC->VIS | PartSeq | 31 -> 32 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 32: PartSeq written before the trigger |
| 18362.6 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 32: Trigger |
| 18379.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 18379.5 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 18379.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 18379.5 | VIS->PLC | AcqCount | 30 -> 31 | IR 32-33 | Increments per exposure. |  |
| 18379.5 | VIS->PLC | LatchedPartSeq | 31 -> 32 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 18387.2 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 32: drop Trigger after TriggerAck |
| 18394.8 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 18394.8 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 18394.8 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 18910.1 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 19621.1 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 19621.1 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 19621.1 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 19621.1 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 19621.1 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 19621.1 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 19621.1 | VIS->PLC | Res.PartSeqEcho | 31 -> 32 | IR 36-37 | PartSeq of the presented result. |  |
| 19621.1 | VIS->PLC | Res.InspectionID | 33 -> 34 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 19621.1 | VIS->PLC | Res.CycleTime_ms | 746 -> 1129 | IR 56-57 | Trigger to result. |  |
| 19621.1 | VIS->PLC | Res.ProcessTime_ms | 276 -> 356 | IR 58-59 | Processing time. |  |
| 19621.1 | VIS->PLC | Res.Timestamp_us | 1795097346149000 -> 1795097347452000 | IR 60-63 | 2026-11-19T14:09:07.452+00:00 |  |
| 19621.1 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 19621.1 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 19621.1 | VIS->PLC | Res.PoseTheta_deg | -0.005616 -> -0.005419 | IR 76-77 | Part pose angle. |  |
| 19621.1 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9943 | IR 78-79 | Locator score. |  |
| 19621.1 | VIS->PLC | Res.CheckValue | [102.1,0.9942,719,168,163,531,106,63,54,59,218,74,79,404,121,37] -> [102,0.9943,719,168,163,531,106,63,54,59,218,74,79,404,121,37] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 19624.6 | VIS->PLC | Res.CheckValue | [102,0.9943,719,168,163,531,106,63,54,59,218,74,79,404,121,37] -> [102,0.9943,722,173,164,551,104,65,55,59,201,77,76,389,109,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 19624.7 | PLC | **result latched** |  -> 34 |  |  | **part 32: REJECT (TotalStatusCode 6 TEST, inspection 34)** |
| 19625.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 19628.6 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 19628.6 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 19628.6 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 19629.0 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 19643.7 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 19643.7 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 19644.3 | PLC->VIS | PartSeq | 32 -> 33 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 33: PartSeq written before the trigger |
| 19645.4 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 33: Trigger |
| 19661.8 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 19661.8 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 19661.8 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 19661.8 | VIS->PLC | AcqCount | 31 -> 32 | IR 32-33 | Increments per exposure. |  |
| 19661.8 | VIS->PLC | LatchedPartSeq | 32 -> 33 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 19667.6 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 33: drop Trigger after TriggerAck |
| 19674.6 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 19674.6 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 19674.6 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 19778.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 20497.8 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 20497.8 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 20497.8 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 20497.8 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 20497.8 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 20497.8 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 20497.8 | VIS->PLC | Res.PartSeqEcho | 32 -> 33 | IR 36-37 | PartSeq of the presented result. |  |
| 20497.8 | VIS->PLC | Res.InspectionID | 34 -> 35 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 20497.8 | VIS->PLC | Res.CycleTime_ms | 1129 -> 700 | IR 56-57 | Trigger to result. |  |
| 20497.8 | VIS->PLC | Res.ProcessTime_ms | 356 -> 316 | IR 58-59 | Processing time. |  |
| 20497.8 | VIS->PLC | Res.Timestamp_us | 1795097347452000 -> 1795097348302000 | IR 60-63 | 2026-11-19T14:09:08.302+00:00 |  |
| 20497.8 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 20497.8 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 20497.8 | VIS->PLC | Res.PoseTheta_deg | -0.005419 -> -0.005924 | IR 76-77 | Part pose angle. |  |
| 20497.8 | VIS->PLC | Res.PoseScore | 0.9943 -> 0.9942 | IR 78-79 | Locator score. |  |
| 20497.8 | VIS->PLC | Res.CheckValue | [102,0.9943,722,173,164,551,104,65,55,59,201,77,76,389,109,39] -> [102.1,0.9942,722,173,164,551,104,65,55,59,201,77,76,389,109,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 20500.0 | VIS->PLC | Res.CheckValue | [102.1,0.9942,722,173,164,551,104,65,55,59,201,77,76,389,109,39] -> [102.1,0.9942,717,168,162,542,110,66,59,58,220,75,83,397,104,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 20500.1 | PLC | **result latched** |  -> 35 |  |  | **part 33: REJECT (TotalStatusCode 6 TEST, inspection 35)** |
| 20500.5 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 20514.9 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 20514.9 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |

... 1494 more rows in the CSV.
