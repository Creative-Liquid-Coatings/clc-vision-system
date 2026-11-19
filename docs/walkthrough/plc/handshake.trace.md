# Handshake (4.1.5 B/C): trigger with PartSeq, result, verify, acknowledge

698 events; t = ms since start. PLC->VIS = written by the master (write confirmed); VIS->PLC = seen in the input assembly (poll time); PLC = AOI decision; SIM = step or check. HR = holding registers (outputs), IR = input registers; 'HR 0.1' = register 0 bit 1.
294 heartbeat counter ticks (PLC_Heartbeat, HeartbeatEcho, VisionHeartbeat) are in the CSV only.

| t ms | dir | tag | old -> new | registers | meaning | note |
|---:|---|---|---|---|---|---|
| 0.0 | SIM |  |  |  |  | **scenario handshake: Handshake (4.1.5 B/C): trigger with PartSeq, result, verify, acknowledge** |
| 0.0 | VIS->PLC | SystemReady |  -> 1 | IR 0.0 | Start-up complete. | state at scenario start |
| 0.0 | VIS->PLC | Online |  -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). | state at scenario start |
| 0.0 | VIS->PLC | TriggerReady |  -> 1 | IR 0.2 | A trigger now will be inspected. | state at scenario start |
| 0.0 | VIS->PLC | CmdReady |  -> 1 | IR 0.12 | Ready for a command. | state at scenario start |
| 0.1 | VIS->PLC | PLCHeartbeatOK |  -> 1 | IR 1.11 | PLC heartbeat is changing. | state at scenario start |
| 0.1 | VIS->PLC | StorageOK |  -> 1 | IR 1.13 | Evidence storage OK. | state at scenario start |
| 0.1 | VIS->PLC | VisionStatePackML |  -> 6 | IR 6-7 | EXECUTE | state at scenario start |
| 0.1 | VIS->PLC | HeartbeatEcho |  -> 2 | IR 8-9 | Copy of PLC_Heartbeat. | state at scenario start |
| 0.1 | VIS->PLC | VisionHeartbeat |  -> 1015 | IR 10-11 | Counter incremented every 100 ms by the device. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramNumber |  -> 1 | IR 12-13 | Active program number. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramRevision |  -> 1 | IR 14-15 | Active program revision. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramSignature |  -> 1249865816 | IR 16-17 | 16#4A7F7058 | state at scenario start |
| 0.1 | VIS->PLC | Cnt.ChallengeLastPassAge_min |  -> -1 | IR 168-169 | Minutes since the last challenge window passed. | state at scenario start |
| 0.1 | VIS->PLC | Cnt.CameraStatusMask |  -> 1 | IR 172-173 | Bit per camera slot: OK. | state at scenario start |
| 0.1 | VIS->PLC | CameraRequiredMask |  -> 1 | IR 176-177 | Camera slots used by the active program. | state at scenario start |
| 0.1 | VIS->PLC | CameraIdentityOKMask |  -> 1 | IR 178-179 | Slot serial matches the station manifest (binding). | state at scenario start |
| 0.1 | VIS->PLC | InterfaceVersion |  -> 256 | IR 198-199 | 16#0100 | state at scenario start |
| 0.2 | PLC->VIS | TriggerEnable |  -> 1 | HR 0.0 | Arms acquisition (hardware line or bit). 0 = inhibit. | state at scenario start |
| 0.4 | PLC->VIS | PLC_Heartbeat |  -> 2 | HR 2-3 | PLC increments it every 100-250 ms. | state at scenario start |
| 0.4 | PLC->VIS | ProgramNumberReq |  -> 1 | HR 4-5 | Requested program number 0-999. | state at scenario start |
| 0.6 | PLC->VIS | InterfaceVersionExpected |  -> 256 | HR 62-63 | 16#0100 | state at scenario start |
| 0.7 | SIM |  |  |  |  | **10 cycles: TriggerReady -> PartSeq -> Trigger -> TriggerAck -> drop Trigger -> ResultValid -> verify -> ResultAck -> ResultValid drops -> drop ResultAck** |
| 1.6 | PLC->VIS | PartSeq | 0 -> 1 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 1: PartSeq written before the trigger |
| 2.4 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 1: Trigger |
| 11.4 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 11.4 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 11.4 | VIS->PLC | AcqCount | 0 -> 1 | IR 32-33 | Increments per exposure. |  |
| 11.4 | VIS->PLC | LatchedPartSeq | 0 -> 1 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 20.3 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 1: drop Trigger after TriggerAck |
| 34.0 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 34.0 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 34.0 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 239.3 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 959.7 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 959.7 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 959.7 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 959.7 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 959.7 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 959.7 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 959.7 | VIS->PLC | Res.PartSeqEcho | 0 -> 1 | IR 36-37 | PartSeq of the presented result. |  |
| 959.7 | VIS->PLC | Res.InspectionID | 0 -> 4 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 959.7 | VIS->PLC | Res.ProgramNumber | 0 -> 1 | IR 40-41 | Program that produced the result. |  |
| 959.7 | VIS->PLC | Res.ProgramSignature | 0 -> 1249865816 | IR 42-43 | 16#4A7F7058 |  |
| 959.7 | VIS->PLC | Res.TotalStatusCode | 0 -> 6 | IR 46-47 | TEST |  |
| 959.7 | VIS->PLC | Res.CycleTime_ms | 0 -> 870 | IR 56-57 | Trigger to result. |  |
| 959.7 | VIS->PLC | Res.ProcessTime_ms | 0 -> 326 | IR 58-59 | Processing time. |  |
| 959.7 | VIS->PLC | Res.Timestamp_us | 0 -> 1795097312680000 | IR 60-63 | 2026-11-19T14:08:32.680+00:00 |  |
| 959.7 | VIS->PLC | Res.PoseX_mm | 0 -> 912 | IR 72-73 | Part pose X. |  |
| 959.7 | VIS->PLC | Res.PoseY_mm | 0 -> 822 | IR 74-75 | Part pose Y. |  |
| 959.7 | VIS->PLC | Res.PoseTheta_deg | 0 -> -0.00563 | IR 76-77 | Part pose angle. |  |
| 959.7 | VIS->PLC | Res.PoseScore | 0 -> 0.9942 | IR 78-79 | Locator score. |  |
| 959.7 | VIS->PLC | Res.CheckStatus | [] -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=OK, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=OK, 32=OK |  |
| 959.7 | VIS->PLC | Res.CheckValue | [] -> [101.8,0.9942] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 961.4 | VIS->PLC | Res.CheckValue | [101.8,0.9942] -> [101.8,0.9942,723,170,160,533,105,63,58,56,207,73,77,381,110,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 961.4 | VIS->PLC | Cnt.ResultQueueDepth | 0 -> 1 | IR 166-167 | Results waiting for delivery. |  |
| 961.4 | VIS->PLC | Res_CameraMask | 0 -> 1 | IR 182-183 | Slots that contributed to the presented result. |  |
| 961.6 | PLC | **result latched** |  -> 4 |  |  | **part 1: REJECT (TotalStatusCode 6 TEST, inspection 4)** |
| 962.2 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 977.0 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 977.0 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 977.0 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 977.5 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 991.3 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 991.3 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 992.0 | PLC->VIS | PartSeq | 1 -> 2 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 2: PartSeq written before the trigger |
| 993.2 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 2: Trigger |
| 1007.1 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 1007.1 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 1007.1 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 1007.1 | VIS->PLC | AcqCount | 1 -> 2 | IR 32-33 | Increments per exposure. |  |
| 1007.1 | VIS->PLC | LatchedPartSeq | 1 -> 2 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 1013.1 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 2: drop Trigger after TriggerAck |
| 1038.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 1038.4 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 1038.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 1235.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 1936.6 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 1936.6 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 1936.6 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 1936.6 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 1936.6 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 1936.6 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 1936.6 | VIS->PLC | Res.PartSeqEcho | 1 -> 2 | IR 36-37 | PartSeq of the presented result. |  |
| 1936.6 | VIS->PLC | Res.InspectionID | 4 -> 5 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 1936.6 | VIS->PLC | Res.CycleTime_ms | 870 -> 843 | IR 56-57 | Trigger to result. |  |
| 1936.6 | VIS->PLC | Res.ProcessTime_ms | 326 -> 280 | IR 58-59 | Processing time. |  |
| 1936.6 | VIS->PLC | Res.Timestamp_us | 1795097312680000 -> 1795097313653000 | IR 60-63 | 2026-11-19T14:08:33.653+00:00 |  |
| 1936.6 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 1936.6 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 1936.6 | VIS->PLC | Res.PoseTheta_deg | -0.00563 -> -0.005526 | IR 76-77 | Part pose angle. |  |
| 1936.6 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 1936.6 | VIS->PLC | Res.CheckValue | [101.8,0.9942,723,170,160,533,105,63,58,56,207,73,77,381,110,40] -> [102.1,0.9942,723,170,160,533,105,63,58,56,207,73,77,381,110,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 1937.7 | VIS->PLC | Res.CheckValue | [102.1,0.9942,723,170,160,533,105,63,58,56,207,73,77,381,110,40] -> [102.1,0.9942,721,170,162,529,106,64,56,56,213,74,81,387,113,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 1937.9 | PLC | **result latched** |  -> 5 |  |  | **part 2: REJECT (TotalStatusCode 6 TEST, inspection 5)** |
| 1938.3 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 1953.6 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 1953.6 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 1953.6 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 1954.1 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 1969.2 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 1969.2 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 1970.1 | PLC->VIS | PartSeq | 2 -> 3 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 3: PartSeq written before the trigger |
| 1970.9 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 3: Trigger |
| 1985.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 1985.5 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 1985.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 1985.5 | VIS->PLC | AcqCount | 2 -> 3 | IR 32-33 | Increments per exposure. |  |
| 1985.5 | VIS->PLC | LatchedPartSeq | 2 -> 3 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 1991.9 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 3: drop Trigger after TriggerAck |
| 2013.3 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 2013.3 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 2013.3 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 2075.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 2872.3 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 2872.3 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 2872.3 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 2872.3 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 2872.3 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 2872.3 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 2872.3 | VIS->PLC | Res.PartSeqEcho | 2 -> 3 | IR 36-37 | PartSeq of the presented result. |  |
| 2872.3 | VIS->PLC | Res.InspectionID | 5 -> 6 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 2872.3 | VIS->PLC | Res.CycleTime_ms | 843 -> 773 | IR 56-57 | Trigger to result. |  |
| 2872.3 | VIS->PLC | Res.ProcessTime_ms | 280 -> 315 | IR 58-59 | Processing time. |  |
| 2872.3 | VIS->PLC | Res.Timestamp_us | 1795097313653000 -> 1795097314555000 | IR 60-63 | 2026-11-19T14:08:34.555+00:00 |  |
| 2872.3 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 2872.3 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 2872.3 | VIS->PLC | Res.PoseTheta_deg | -0.005526 -> -0.006163 | IR 76-77 | Part pose angle. |  |
| 2872.3 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 2872.3 | VIS->PLC | Res.CheckValue | [102.1,0.9942,721,170,162,529,106,64,56,56,213,74,81,387,113,38] -> [101.8,0.9942,721,170,162,529,106,64,56,56,213,74,81,387,113,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 2874.2 | VIS->PLC | Res.CheckValue | [101.8,0.9942,721,170,162,529,106,64,56,56,213,74,81,387,113,38] -> [101.8,0.9942,719,172,165,544,102,63,60,58,189,75,83,396,115,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 2874.4 | PLC | **result latched** |  -> 6 |  |  | **part 3: REJECT (TotalStatusCode 6 TEST, inspection 6)** |
| 2875.4 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 2888.9 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 2888.9 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 2888.9 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 2889.3 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 2903.8 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 2903.8 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 2904.3 | PLC->VIS | PartSeq | 3 -> 4 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 4: PartSeq written before the trigger |
| 2905.3 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 4: Trigger |
| 2919.8 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 2919.8 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 2919.8 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 2919.8 | VIS->PLC | AcqCount | 3 -> 4 | IR 32-33 | Increments per exposure. |  |
| 2919.8 | VIS->PLC | LatchedPartSeq | 3 -> 4 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 2927.0 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 4: drop Trigger after TriggerAck |
| 2935.4 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 2935.4 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 2935.4 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 3091.6 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 3925.2 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 3925.2 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 3925.2 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 3925.2 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 3925.2 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 3925.2 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 3925.2 | VIS->PLC | Res.PartSeqEcho | 3 -> 4 | IR 36-37 | PartSeq of the presented result. |  |
| 3925.2 | VIS->PLC | Res.InspectionID | 6 -> 7 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 3925.2 | VIS->PLC | Res.CycleTime_ms | 773 -> 894 | IR 56-57 | Trigger to result. |  |
| 3925.2 | VIS->PLC | Res.ProcessTime_ms | 315 -> 360 | IR 58-59 | Processing time. |  |
| 3925.2 | VIS->PLC | Res.Timestamp_us | 1795097314555000 -> 1795097315618000 | IR 60-63 | 2026-11-19T14:08:35.618+00:00 |  |
| 3925.2 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 3925.2 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 3925.2 | VIS->PLC | Res.PoseTheta_deg | -0.006163 -> -0.006304 | IR 76-77 | Part pose angle. |  |
| 3925.2 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9941 | IR 78-79 | Locator score. |  |
| 3925.2 | VIS->PLC | Res.CheckValue | [101.8,0.9942,719,172,165,544,102,63,60,58,189,75,83,396,115,40] -> [101.9,0.9941,719,172,165,544,102,63,60,58,189,75,83,396,115,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 3926.1 | VIS->PLC | Res.CheckValue | [101.9,0.9941,719,172,165,544,102,63,60,58,189,75,83,396,115,40] -> [101.9,0.9941,716,167,159,546,105,66,55,56,202,78,80,402,109,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 3926.2 | PLC | **result latched** |  -> 7 |  |  | **part 4: REJECT (TotalStatusCode 6 TEST, inspection 7)** |
| 3926.4 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 3944.7 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 3944.7 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 3944.7 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 3945.4 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 3960.1 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 3960.1 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 3960.7 | PLC->VIS | PartSeq | 4 -> 5 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 5: PartSeq written before the trigger |
| 3961.8 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 5: Trigger |
| 3985.8 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 3985.8 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 3985.8 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 3985.8 | VIS->PLC | AcqCount | 4 -> 5 | IR 32-33 | Increments per exposure. |  |
| 3985.8 | VIS->PLC | LatchedPartSeq | 4 -> 5 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 3987.6 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 5: drop Trigger after TriggerAck |
| 4009.6 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 4009.6 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 4009.6 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 4112.8 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 4881.8 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 4881.8 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 4881.8 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 4881.8 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 4881.8 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 4881.8 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 4881.8 | VIS->PLC | Res.PartSeqEcho | 4 -> 5 | IR 36-37 | PartSeq of the presented result. |  |
| 4881.8 | VIS->PLC | Res.InspectionID | 7 -> 8 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 4881.8 | VIS->PLC | Res.CycleTime_ms | 894 -> 799 | IR 56-57 | Trigger to result. |  |
| 4881.8 | VIS->PLC | Res.ProcessTime_ms | 360 -> 337 | IR 58-59 | Processing time. |  |
| 4881.8 | VIS->PLC | Res.Timestamp_us | 1795097315618000 -> 1795097316578000 | IR 60-63 | 2026-11-19T14:08:36.578+00:00 |  |
| 4881.8 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 4881.8 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 4881.8 | VIS->PLC | Res.PoseTheta_deg | -0.006304 -> -0.005917 | IR 76-77 | Part pose angle. |  |
| 4881.8 | VIS->PLC | Res.PoseScore | 0.9941 -> 0.9942 | IR 78-79 | Locator score. |  |
| 4881.8 | VIS->PLC | Res.CheckValue | [101.9,0.9941,716,167,159,546,105,66,55,56,202,78,80,402,109,40] -> [101.8,0.9942,716,167,159,546,105,66,55,56,202,78,80,402,109,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 4885.1 | VIS->PLC | Res.CheckValue | [101.8,0.9942,716,167,159,546,105,66,55,56,202,78,80,402,109,40] -> [101.8,0.9942,722,170,161,540,107,63,59,61,200,76,76,382,105,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 4885.3 | PLC | **result latched** |  -> 8 |  |  | **part 5: REJECT (TotalStatusCode 6 TEST, inspection 8)** |
| 4886.7 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 4898.0 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 4898.0 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 4898.0 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 4898.6 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 4914.6 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 4914.6 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 4917.0 | PLC->VIS | PartSeq | 5 -> 6 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 6: PartSeq written before the trigger |
| 4918.1 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 6: Trigger |
| 4931.1 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 4931.1 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 4931.1 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 4931.1 | VIS->PLC | AcqCount | 5 -> 6 | IR 32-33 | Increments per exposure. |  |
| 4931.1 | VIS->PLC | LatchedPartSeq | 5 -> 6 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 4939.0 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 6: drop Trigger after TriggerAck |
| 4954.7 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 4954.7 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 4954.7 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 5375.2 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 6117.3 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 6117.3 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 6117.3 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 6117.3 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 6117.3 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 6117.3 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 6117.3 | VIS->PLC | Res.PartSeqEcho | 5 -> 6 | IR 36-37 | PartSeq of the presented result. |  |
| 6117.3 | VIS->PLC | Res.InspectionID | 8 -> 9 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 6117.3 | VIS->PLC | Res.CycleTime_ms | 799 -> 1084 | IR 56-57 | Trigger to result. |  |
| 6117.3 | VIS->PLC | Res.ProcessTime_ms | 337 -> 403 | IR 58-59 | Processing time. |  |
| 6117.3 | VIS->PLC | Res.Timestamp_us | 1795097316578000 -> 1795097317813000 | IR 60-63 | 2026-11-19T14:08:37.813+00:00 |  |
| 6117.3 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 6117.3 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 6117.3 | VIS->PLC | Res.PoseTheta_deg | -0.005917 -> -0.005803 | IR 76-77 | Part pose angle. |  |
| 6117.3 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 6117.3 | VIS->PLC | Res.CheckValue | [101.8,0.9942,722,170,161,540,107,63,59,61,200,76,76,382,105,38] -> [102,0.9942,722,170,161,540,107,63,59,61,200,76,76,382,105,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 6118.5 | VIS->PLC | Res.CheckValue | [102,0.9942,722,170,161,540,107,63,59,61,200,76,76,382,105,38] -> [102,0.9942,720,169,165,534,102,66,55,58,194,79,86,393,113,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 6118.6 | PLC | **result latched** |  -> 9 |  |  | **part 6: REJECT (TotalStatusCode 6 TEST, inspection 9)** |
| 6122.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 6125.5 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 6125.5 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 6125.5 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 6125.9 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 6141.2 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 6141.2 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 6141.6 | PLC->VIS | PartSeq | 6 -> 7 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 7: PartSeq written before the trigger |
| 6143.0 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 7: Trigger |
| 6159.5 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 6159.5 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 6159.5 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 6159.5 | VIS->PLC | AcqCount | 6 -> 7 | IR 32-33 | Increments per exposure. |  |
| 6159.5 | VIS->PLC | LatchedPartSeq | 6 -> 7 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 6169.7 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 7: drop Trigger after TriggerAck |
| 6170.8 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 6170.8 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 6170.8 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 6352.7 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 7047.0 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 7047.0 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 7047.0 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 7047.0 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 7047.0 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 7047.0 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 7047.0 | VIS->PLC | Res.PartSeqEcho | 6 -> 7 | IR 36-37 | PartSeq of the presented result. |  |
| 7047.0 | VIS->PLC | Res.InspectionID | 9 -> 10 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 7047.0 | VIS->PLC | Res.CycleTime_ms | 1084 -> 804 | IR 56-57 | Trigger to result. |  |
| 7047.0 | VIS->PLC | Res.ProcessTime_ms | 403 -> 317 | IR 58-59 | Processing time. |  |
| 7047.0 | VIS->PLC | Res.Timestamp_us | 1795097317813000 -> 1795097318766000 | IR 60-63 | 2026-11-19T14:08:38.766+00:00 |  |
| 7047.0 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 7047.0 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 7047.0 | VIS->PLC | Res.PoseTheta_deg | -0.005803 -> -0.00562 | IR 76-77 | Part pose angle. |  |
| 7047.0 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 7047.0 | VIS->PLC | Res.CheckValue | [102,0.9942,720,169,165,534,102,66,55,58,194,79,86,393,113,41] -> [102.2,0.9942,720,169,165,534,102,66,55,58,194,79,86,393,113,41] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 7048.3 | VIS->PLC | Res.CheckValue | [102.2,0.9942,720,169,165,534,102,66,55,58,194,79,86,393,113,41] -> [102.2,0.9942,720,169,164,549,104,64,61,59,215,73,75,386,124,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 7048.6 | PLC | **result latched** |  -> 10 |  |  | **part 7: REJECT (TotalStatusCode 6 TEST, inspection 10)** |
| 7049.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 7067.9 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 7067.9 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 7067.9 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 7068.6 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 7084.3 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 7084.3 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 7085.7 | PLC->VIS | PartSeq | 7 -> 8 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 8: PartSeq written before the trigger |
| 7086.7 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 8: Trigger |
| 7105.2 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 7105.2 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 7105.2 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 7105.2 | VIS->PLC | AcqCount | 7 -> 8 | IR 32-33 | Increments per exposure. |  |
| 7105.2 | VIS->PLC | LatchedPartSeq | 7 -> 8 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 7110.5 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 8: drop Trigger after TriggerAck |
| 7130.1 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 7130.1 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 7130.1 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 7371.3 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 8075.4 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 8075.4 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 8075.4 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 8075.4 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 8075.4 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 8075.4 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 8075.4 | VIS->PLC | Res.PartSeqEcho | 7 -> 8 | IR 36-37 | PartSeq of the presented result. |  |
| 8075.4 | VIS->PLC | Res.InspectionID | 10 -> 11 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 8075.4 | VIS->PLC | Res.CycleTime_ms | 804 -> 834 | IR 56-57 | Trigger to result. |  |
| 8075.4 | VIS->PLC | Res.ProcessTime_ms | 317 -> 307 | IR 58-59 | Processing time. |  |
| 8075.4 | VIS->PLC | Res.Timestamp_us | 1795097318766000 -> 1795097319748000 | IR 60-63 | 2026-11-19T14:08:39.748+00:00 |  |
| 8075.4 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 8075.4 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 8075.4 | VIS->PLC | Res.PoseTheta_deg | -0.00562 -> -0.005823 | IR 76-77 | Part pose angle. |  |
| 8075.4 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 8075.4 | VIS->PLC | Res.CheckValue | [102.2,0.9942,720,169,164,549,104,64,61,59,215,73,75,386,124,38] -> [102.1,0.9942,720,169,164,549,104,64,61,59,215,73,75,386,124,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 8077.3 | VIS->PLC | Res.CheckValue | [102.1,0.9942,720,169,164,549,104,64,61,59,215,73,75,386,124,38] -> [102.1,0.9942,718,169,166,535,105,63,58,60,208,77,81,398,109,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 8077.5 | PLC | **result latched** |  -> 11 |  |  | **part 8: REJECT (TotalStatusCode 6 TEST, inspection 11)** |
| 8079.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 8091.8 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 8091.8 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 8091.8 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 8092.6 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 8107.8 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 8107.8 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 8108.4 | PLC->VIS | PartSeq | 8 -> 9 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 9: PartSeq written before the trigger |
| 8111.1 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 9: Trigger |
| 8124.4 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 8124.4 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 8124.4 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 8124.4 | VIS->PLC | AcqCount | 8 -> 9 | IR 32-33 | Increments per exposure. |  |
| 8124.4 | VIS->PLC | LatchedPartSeq | 8 -> 9 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 8129.2 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 9: drop Trigger after TriggerAck |
| 8158.0 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 8158.0 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 8158.0 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 8389.6 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 9204.2 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 9204.2 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 9204.2 | VIS->PLC | ResultToggle | 0 -> 1 | IR 0.7 | Inverts with every new result. |  |
| 9204.2 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 9204.2 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 9204.2 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 9204.2 | VIS->PLC | Res.PartSeqEcho | 8 -> 9 | IR 36-37 | PartSeq of the presented result. |  |
| 9204.2 | VIS->PLC | Res.InspectionID | 11 -> 12 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 9204.2 | VIS->PLC | Res.CycleTime_ms | 834 -> 931 | IR 56-57 | Trigger to result. |  |
| 9204.2 | VIS->PLC | Res.ProcessTime_ms | 307 -> 334 | IR 58-59 | Processing time. |  |
| 9204.2 | VIS->PLC | Res.Timestamp_us | 1795097319748000 -> 1795097320858000 | IR 60-63 | 2026-11-19T14:08:40.858+00:00 |  |
| 9204.2 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 9204.2 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 9204.2 | VIS->PLC | Res.PoseTheta_deg | -0.005823 -> -0.00567 | IR 76-77 | Part pose angle. |  |
| 9204.2 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 9204.2 | VIS->PLC | Res.CheckValue | [102.1,0.9942,718,169,166,535,105,63,58,60,208,77,81,398,109,39] -> [102.2,0.9942,718,169,166,535,105,63,58,60,208,77,81,398,109,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 9205.3 | VIS->PLC | Res.CheckValue | [102.2,0.9942,718,169,166,535,105,63,58,60,208,77,81,398,109,39] -> [102.2,0.9942,719,170,163,538,102,64,56,61,207,77,79,402,113,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 9205.5 | PLC | **result latched** |  -> 12 |  |  | **part 9: REJECT (TotalStatusCode 6 TEST, inspection 12)** |
| 9205.8 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 9224.9 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 9224.9 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 9224.9 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 9225.2 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 9240.4 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 9240.4 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 9240.8 | PLC->VIS | PartSeq | 9 -> 10 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 10: PartSeq written before the trigger |
| 9243.3 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 10: Trigger |
| 9257.6 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 9257.6 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 9257.6 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 9257.6 | VIS->PLC | AcqCount | 9 -> 10 | IR 32-33 | Increments per exposure. |  |
| 9257.6 | VIS->PLC | LatchedPartSeq | 9 -> 10 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 9262.8 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 10: drop Trigger after TriggerAck |
| 9286.6 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 9286.6 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 9286.6 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 9379.4 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 10164.9 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 10164.9 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 10164.9 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 10164.9 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 10164.9 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 10164.9 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 10164.9 | VIS->PLC | Res.PartSeqEcho | 9 -> 10 | IR 36-37 | PartSeq of the presented result. |  |
| 10164.9 | VIS->PLC | Res.InspectionID | 12 -> 13 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 10164.9 | VIS->PLC | Res.CycleTime_ms | 931 -> 808 | IR 56-57 | Trigger to result. |  |
| 10164.9 | VIS->PLC | Res.ProcessTime_ms | 334 -> 345 | IR 58-59 | Processing time. |  |
| 10164.9 | VIS->PLC | Res.Timestamp_us | 1795097320858000 -> 1795097321866000 | IR 60-63 | 2026-11-19T14:08:41.866+00:00 |  |
| 10164.9 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 10164.9 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 10164.9 | VIS->PLC | Res.PoseTheta_deg | -0.00567 -> -0.00571 | IR 76-77 | Part pose angle. |  |
| 10164.9 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9941 | IR 78-79 | Locator score. |  |
| 10164.9 | VIS->PLC | Res.CheckValue | [102.2,0.9942,719,170,163,538,102,64,56,61,207,77,79,402,113,39] -> [102.4,0.9941,719,170,163,538,102,64,56,61,207,77,79,402,113,39] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 10165.7 | VIS->PLC | Res.CheckValue | [102.4,0.9941,719,170,163,538,102,64,56,61,207,77,79,402,113,39] -> [102.4,0.9941,717,171,163,546,102,65,59,58,200,76,76,424,121,40] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 10165.8 | PLC | **result latched** |  -> 13 |  |  | **part 10: REJECT (TotalStatusCode 6 TEST, inspection 13)** |
| 10166.1 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 10174.6 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 10174.6 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 10174.6 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 10175.0 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 10175.0 | SIM | **PASS** |  |  |  | **CHECK PASS: every trigger accepted (AcqCount +1, no MissedTrigger) (10/10)** |
| 10175.1 | SIM | **PASS** |  |  |  | **CHECK PASS: TriggerAck within 200 ms (max 24.5 ms)** |
| 10175.1 | SIM | **PASS** |  |  |  | **CHECK PASS: every result echoes its PartSeq (Res.PartSeqEcho, LatchedPartSeq) (10 echoes OK)** |
| 10175.1 | SIM | **PASS** |  |  |  | **CHECK PASS: InspectionID unique and increasing (4..13)** |
| 10175.1 | SIM | **PASS** |  |  |  | **CHECK PASS: exactly one of ResultOK / ResultNG per result** |
| 10175.1 | SIM | **PASS** |  |  |  | **CHECK PASS: fail closed: ResultOK only with TotalStatusCode 1 and not a test result** |
| 10175.1 | SIM | **PASS** |  |  |  | **CHECK PASS: test mode: every result is TEST (code 6, ResultIsTest 1) and the AOI rejects it (6 TEST)** |
| 10175.2 | SIM | **PASS** |  |  |  | **CHECK PASS: ResultValid dropped after every ResultAck (max 19.5 ms)** |
