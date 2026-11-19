# Heartbeat loss (4.1.3): PLC heartbeat stops, device faults 1001, recovery

183 events; t = ms since start. PLC->VIS = written by the master (write confirmed); VIS->PLC = seen in the input assembly (poll time); PLC = AOI decision; SIM = step or check. HR = holding registers (outputs), IR = input registers; 'HR 0.1' = register 0 bit 1.
60 heartbeat counter ticks (PLC_Heartbeat, HeartbeatEcho, VisionHeartbeat) are in the CSV only.

| t ms | dir | tag | old -> new | registers | meaning | note |
|---:|---|---|---|---|---|---|
| 0.0 | SIM |  |  |  |  | **scenario heartbeat-loss: Heartbeat loss (4.1.3): PLC heartbeat stops, device faults 1001, recovery** |
| 0.0 | VIS->PLC | SystemReady |  -> 1 | IR 0.0 | Start-up complete. | state at scenario start |
| 0.0 | VIS->PLC | Online |  -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). | state at scenario start |
| 0.0 | VIS->PLC | ExposureComplete |  -> 1 | IR 0.4 | Image acquired; the part may move. | state at scenario start |
| 0.0 | VIS->PLC | ResultToggle |  -> 1 | IR 0.7 | Inverts with every new result. | state at scenario start |
| 0.0 | VIS->PLC | CmdReady |  -> 1 | IR 0.12 | Ready for a command. | state at scenario start |
| 0.0 | VIS->PLC | PLCHeartbeatOK |  -> 1 | IR 1.11 | PLC heartbeat is changing. | state at scenario start |
| 0.0 | VIS->PLC | StorageOK |  -> 1 | IR 1.13 | Evidence storage OK. | state at scenario start |
| 0.0 | VIS->PLC | NotReadyReasons |  -> 256 | IR 2-3 | result buffer full | state at scenario start |
| 0.1 | VIS->PLC | VisionStatePackML |  -> 6 | IR 6-7 | EXECUTE | state at scenario start |
| 0.1 | VIS->PLC | HeartbeatEcho |  -> 122 | IR 8-9 | Copy of PLC_Heartbeat. | state at scenario start |
| 0.1 | VIS->PLC | VisionHeartbeat |  -> 1122 | IR 10-11 | Counter incremented every 100 ms by the device. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramNumber |  -> 1 | IR 12-13 | Active program number. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramRevision |  -> 1 | IR 14-15 | Active program revision. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramSignature |  -> 1249865816 | IR 16-17 | 16#4A7F7058 | state at scenario start |
| 0.1 | VIS->PLC | AcqCount |  -> 11 | IR 32-33 | Increments per exposure. | state at scenario start |
| 0.1 | VIS->PLC | LatchedPartSeq |  -> 12 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. | state at scenario start |
| 0.1 | VIS->PLC | Res.PartSeqEcho |  -> 12 | IR 36-37 | PartSeq of the presented result. | state at scenario start |
| 0.1 | VIS->PLC | Res.InspectionID |  -> 14 | IR 38-39 | Unique, increasing; key to the evidence images. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProgramNumber |  -> 1 | IR 40-41 | Program that produced the result. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProgramSignature |  -> 1249865816 | IR 42-43 | 16#4A7F7058 | state at scenario start |
| 0.1 | VIS->PLC | Res.TotalStatusCode |  -> 6 | IR 46-47 | TEST | state at scenario start |
| 0.1 | VIS->PLC | Res.CycleTime_ms |  -> 1020 | IR 56-57 | Trigger to result. | state at scenario start |
| 0.1 | VIS->PLC | Res.ProcessTime_ms |  -> 399 | IR 58-59 | Processing time. | state at scenario start |
| 0.1 | VIS->PLC | Res.Timestamp_us |  -> 1795097323662000 | IR 60-63 | 2026-11-19T14:08:43.662+00:00 | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseX_mm |  -> 912 | IR 72-73 | Part pose X. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseY_mm |  -> 822 | IR 74-75 | Part pose Y. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseTheta_deg |  -> -0.005641 | IR 76-77 | Part pose angle. | state at scenario start |
| 0.1 | VIS->PLC | Res.PoseScore |  -> 0.9942 | IR 78-79 | Locator score. | state at scenario start |
| 0.1 | VIS->PLC | Res.CheckStatus |  -> [1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1] | IR 80-95 | 1=OK, 2=OK, 3=OK, 4=OK, 5=OK, 6=OK, 7=OK, 8=OK, 9=OK, 10=OK, 11=OK, 12=OK, 13=OK, 14=OK, 15=OK, 16=OK, 17=OK, 18=OK, 19=OK, 20=OK, 21=OK, 22=OK, 23=OK, 24=OK, 25=OK, 26=OK, 27=OK, 28=OK, 29=OK, 30=OK, 31=OK, 32=OK | state at scenario start |
| 0.2 | VIS->PLC | Res.CheckValue |  -> [102.1,0.9942,719,172,163,546,104,63,57,57,213,78,78,394,113,37] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. | state at scenario start |
| 0.2 | VIS->PLC | Cnt.MissedTriggerCount |  -> 1 | IR 158-159 | Triggers while not ready. | state at scenario start |
| 0.2 | VIS->PLC | Cnt.ChallengeLastPassAge_min |  -> -1 | IR 168-169 | Minutes since the last challenge window passed. | state at scenario start |
| 0.2 | VIS->PLC | Cnt.CameraStatusMask |  -> 1 | IR 172-173 | Bit per camera slot: OK. | state at scenario start |
| 0.2 | VIS->PLC | CameraRequiredMask |  -> 1 | IR 176-177 | Camera slots used by the active program. | state at scenario start |
| 0.2 | VIS->PLC | CameraIdentityOKMask |  -> 1 | IR 178-179 | Slot serial matches the station manifest (binding). | state at scenario start |
| 0.2 | VIS->PLC | Res_CameraMask |  -> 1 | IR 182-183 | Slots that contributed to the presented result. | state at scenario start |
| 0.2 | VIS->PLC | InterfaceVersion |  -> 256 | IR 198-199 | 16#0100 | state at scenario start |
| 0.2 | PLC->VIS | TriggerEnable |  -> 1 | HR 0.0 | Arms acquisition (hardware line or bit). 0 = inhibit. | state at scenario start |
| 0.4 | PLC->VIS | PLC_Heartbeat |  -> 122 | HR 2-3 | PLC increments it every 100-250 ms. | state at scenario start |
| 0.4 | PLC->VIS | ProgramNumberReq |  -> 1 | HR 4-5 | Requested program number 0-999. | state at scenario start |
| 0.5 | PLC->VIS | PartSeq |  -> 12 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | state at scenario start |
| 0.6 | PLC->VIS | InterfaceVersionExpected |  -> 256 | HR 62-63 | 16#0100 | state at scenario start |
| 12.5 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 12.5 | VIS->PLC | NotReadyReasons | 256 -> 0 | IR 2-3 | ready (no reason) |  |
| 12.6 | SIM |  |  |  |  | **1. stop the PLC heartbeat (PLC logic frozen: connection open, outputs unchanged)** |
| 12.6 | SIM |  |  |  |  | **heartbeat stopped (PLC logic frozen, connection still open)** |
| 991.1 | VIS->PLC | Online | 1 -> 0 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 991.1 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 991.1 | VIS->PLC | Fault | 0 -> 1 | IR 1.3 | A fault is active; see FaultCode. |  |
| 991.1 | VIS->PLC | PLCHeartbeatOK | 1 -> 0 | IR 1.11 | PLC heartbeat is changing. |  |
| 991.1 | VIS->PLC | NotReadyReasons | 0 -> 1536 | IR 2-3 | fault active; PLC heartbeat lost |  |
| 991.1 | VIS->PLC | OfflineReason | 0 -> 6 | IR 4-5 | comms/heartbeat lost |  |
| 991.1 | VIS->PLC | VisionStatePackML | 6 -> 11 | IR 6-7 | HELD |  |
| 991.1 | VIS->PLC | FaultCode | 0 -> 1001 | IR 20-21 | 1001 PLC heartbeat lost |  |
| 991.1 | VIS->PLC | ActiveFaultCount | 0 -> 1 | IR 24-25 | Number of queued faults. |  |
| 991.2 | SIM | **PASS** |  |  |  | **CHECK PASS: device declares the heartbeat lost after its 1000 ms timeout (1013 ms after the last heartbeat write)** |
| 992.4 | SIM | **PASS** |  |  |  | **CHECK PASS: Fault with FaultCode 1001 (PLC heartbeat lost) (1001 PLC heartbeat lost)** |
| 992.4 | SIM | **PASS** |  |  |  | **CHECK PASS: not ready: TriggerReady 0, Online 0, OfflineReason 6, NotReadyReasons 'PLC heartbeat lost' (fault active; PLC heartbeat lost)** |
| 1052.5 | SIM | **PASS** |  |  |  | **CHECK PASS: the app shows it: /api/plc heartbeat not OK + fault 1001, station not ready 'PLC heartbeat lost' (station NOT_READY: ['PLC heartbeat lost'])** |
| 1052.5 | SIM |  |  |  |  | **2. FaultReset while the heartbeat is still stopped (cause persists)** |
| 1053.2 | PLC->VIS | FaultReset | 0 -> 1 | HR 0.6 | Clears latched faults whose cause is gone. Faults are queued. | F: FaultReset (clears faults whose cause is gone) |
| 3056.3 | PLC->VIS | FaultReset | 1 -> 0 | HR 0.6 | Clears latched faults whose cause is gone. Faults are queued. | F: drop FaultReset |
| 3056.4 | PLC | **fault reset** |  -> 1001 |  |  | **fault reset still active: 1001 PLC heartbeat lost** |
| 3056.4 | SIM | **PASS** |  |  |  | **CHECK PASS: fault stays active while the cause persists (FaultCode 1001 after 2002.9 ms)** |
| 3056.4 | SIM |  |  |  |  | **3. resume the heartbeat** |
| 3056.4 | SIM |  |  |  |  | **heartbeat running again** |
| 3104.4 | VIS->PLC | PLCHeartbeatOK | 0 -> 1 | IR 1.11 | PLC heartbeat is changing. |  |
| 3104.4 | VIS->PLC | NotReadyReasons | 1536 -> 512 | IR 2-3 | fault active |  |
| 3104.4 | VIS->PLC | OfflineReason | 6 -> 5 | IR 4-5 | fault |  |
| 3104.6 | SIM | **PASS** |  |  |  | **CHECK PASS: PLCHeartbeatOK returns (48 ms after resuming)** |
| 3104.6 | SIM | **PASS** |  |  |  | **CHECK PASS: fault stays latched until FaultReset (no silent recovery)** |
| 3105.3 | PLC->VIS | FaultReset | 0 -> 1 | HR 0.6 | Clears latched faults whose cause is gone. Faults are queued. | F: FaultReset (clears faults whose cause is gone) |
| 3157.0 | VIS->PLC | Online | 0 -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 3157.0 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 3157.0 | VIS->PLC | Fault | 1 -> 0 | IR 1.3 | A fault is active; see FaultCode. |  |
| 3157.0 | VIS->PLC | NotReadyReasons | 512 -> 0 | IR 2-3 | ready (no reason) |  |
| 3157.0 | VIS->PLC | OfflineReason | 5 -> 0 | IR 4-5 | online |  |
| 3157.0 | VIS->PLC | VisionStatePackML | 11 -> 6 | IR 6-7 | EXECUTE |  |
| 3157.0 | VIS->PLC | FaultCode | 1001 -> 0 | IR 20-21 | none |  |
| 3157.0 | VIS->PLC | ActiveFaultCount | 1 -> 0 | IR 24-25 | Number of queued faults. |  |
| 3157.7 | PLC->VIS | FaultReset | 1 -> 0 | HR 0.6 | Clears latched faults whose cause is gone. Faults are queued. | F: drop FaultReset |
| 3157.8 | PLC | **fault reset** |  -> 0 |  |  | **fault reset cleared** |
| 3157.8 | SIM | **PASS** |  |  |  | **CHECK PASS: FaultReset clears 1001 (held 52.5 ms)** |
| 3158.5 | SIM | **PASS** |  |  |  | **CHECK PASS: TriggerReady again (1 ms after the reset)** |
| 3161.7 | PLC->VIS | PartSeq | 12 -> 13 | HR 8-9 | Part sequence/tracking number; the PLC increments it per part; 0 = unknown. | C: part 13: PartSeq written before the trigger |
| 3163.5 | PLC->VIS | Trigger | 0 -> 1 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 13: Trigger |
| 3183.0 | VIS->PLC | TriggerAck | 0 -> 1 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 3183.0 | VIS->PLC | ExposureComplete | 1 -> 0 | IR 0.4 | Image acquired; the part may move. |  |
| 3183.0 | VIS->PLC | Busy | 0 -> 1 | IR 0.5 | Inspection in progress. |  |
| 3183.0 | VIS->PLC | AcqCount | 11 -> 12 | IR 32-33 | Increments per exposure. |  |
| 3183.0 | VIS->PLC | LatchedPartSeq | 12 -> 13 | IR 34-35 | PartSeq captured at the last trigger, written before TriggerAck. |  |
| 3188.5 | PLC->VIS | Trigger | 1 -> 0 | HR 0.1 | Software trigger. Rising edge while TriggerReady; hold until TriggerAck. | C: part 13: drop Trigger after TriggerAck |
| 3196.5 | VIS->PLC | TriggerReady | 1 -> 0 | IR 0.2 | A trigger now will be inspected. |  |
| 3196.5 | VIS->PLC | TriggerAck | 1 -> 0 | IR 0.3 | Trigger latched (also for refused triggers). |  |
| 3196.5 | VIS->PLC | NotReadyReasons | 0 -> 8192 | IR 2-3 | acquisition in progress (normal) |  |
| 3361.9 | VIS->PLC | ExposureComplete | 0 -> 1 | IR 0.4 | Image acquired; the part may move. |  |
| 4105.9 | VIS->PLC | Busy | 1 -> 0 | IR 0.5 | Inspection in progress. |  |
| 4105.9 | VIS->PLC | ResultValid | 0 -> 1 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 4105.9 | VIS->PLC | ResultToggle | 1 -> 0 | IR 0.7 | Inverts with every new result. |  |
| 4105.9 | VIS->PLC | ResultNG | 0 -> 1 | IR 0.9 | Reject (only when valid). |  |
| 4105.9 | VIS->PLC | ResultIsTest | 0 -> 1 | IR 1.14 | The presented result is a test or challenge result. |  |
| 4105.9 | VIS->PLC | NotReadyReasons | 8192 -> 256 | IR 2-3 | result buffer full |  |
| 4105.9 | VIS->PLC | Res.PartSeqEcho | 12 -> 13 | IR 36-37 | PartSeq of the presented result. |  |
| 4105.9 | VIS->PLC | Res.InspectionID | 14 -> 15 | IR 38-39 | Unique, increasing; key to the evidence images. |  |
| 4105.9 | VIS->PLC | Res.CycleTime_ms | 1020 -> 824 | IR 56-57 | Trigger to result. |  |
| 4105.9 | VIS->PLC | Res.ProcessTime_ms | 399 -> 352 | IR 58-59 | Processing time. |  |
| 4105.9 | VIS->PLC | Res.Timestamp_us | 1795097323662000 -> 1795097327808000 | IR 60-63 | 2026-11-19T14:08:47.808+00:00 |  |
| 4105.9 | VIS->PLC | Res.PoseX_mm | 912 -> 912 | IR 72-73 | Part pose X. |  |
| 4105.9 | VIS->PLC | Res.PoseY_mm | 822 -> 822 | IR 74-75 | Part pose Y. |  |
| 4105.9 | VIS->PLC | Res.PoseTheta_deg | -0.005641 -> -0.005363 | IR 76-77 | Part pose angle. |  |
| 4105.9 | VIS->PLC | Res.PoseScore | 0.9942 -> 0.9942 | IR 78-79 | Locator score. |  |
| 4105.9 | VIS->PLC | Res.CheckValue | [102.1,0.9942,719,172,163,546,104,63,57,57,213,78,78,394,113,37] -> [102.1,0.9942,719,172,163,546,104,63,57,57,213,78,78,394,113,37] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 4107.1 | VIS->PLC | Res.CheckValue | [102.1,0.9942,719,172,163,546,104,63,57,57,213,78,78,394,113,37] -> [102.1,0.9942,722,170,163,531,105,64,58,58,207,74,82,400,105,38] | IR 96-127 | Primary value of checks 1-16; valid only if CheckStatus is 1, 2 or 4. |  |
| 4107.1 | VIS->PLC | Cnt.ResultQueueDepth | 0 -> 1 | IR 166-167 | Results waiting for delivery. |  |
| 4107.2 | PLC | **result latched** |  -> 15 |  |  | **part 13: REJECT (TotalStatusCode 6 TEST, inspection 15)** |
| 4107.7 | PLC->VIS | ResultAck | 0 -> 1 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.7 ResultAck |
| 4114.0 | VIS->PLC | ResultValid | 1 -> 0 | IR 0.6 | Result block DINT 18-74 is valid; frozen until ResultAck. |  |
| 4114.0 | VIS->PLC | ResultNG | 1 -> 0 | IR 0.9 | Reject (only when valid). |  |
| 4114.0 | VIS->PLC | ResultIsTest | 1 -> 0 | IR 1.14 | The presented result is a test or challenge result. |  |
| 4114.5 | PLC->VIS | ResultAck | 1 -> 0 | HR 0.2 | Acknowledges the presented result. Drop it after ResultValid drops. | B.9 drop ResultAck |
| 4114.6 | SIM | **PASS** |  |  |  | **CHECK PASS: a cycle after recovery: accepted, echo and signature OK (part 13 -> inspection 15, code 6, program 1)** |
| 4134.1 | SIM | **PASS** |  |  |  | **CHECK PASS: the app shows the PLC healthy again (/api/plc heartbeat OK, no fault) (owner 'modbus')** |
