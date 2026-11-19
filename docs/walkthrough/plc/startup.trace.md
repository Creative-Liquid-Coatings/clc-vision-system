# Start-up (4.1.5 A): take the output assembly, heartbeat, program select + signature check, arm

55 events; t = ms since start. PLC->VIS = written by the master (write confirmed); VIS->PLC = seen in the input assembly (poll time); PLC = AOI decision; SIM = step or check. HR = holding registers (outputs), IR = input registers; 'HR 0.1' = register 0 bit 1.
5 heartbeat counter ticks (PLC_Heartbeat, HeartbeatEcho, VisionHeartbeat) are in the CSV only.

| t ms | dir | tag | old -> new | registers | meaning | note |
|---:|---|---|---|---|---|---|
| 0.0 | SIM |  |  |  |  | **scenario startup: Start-up (4.1.5 A): take the output assembly, heartbeat, program select + signature check, arm** |
| 0.0 | VIS->PLC | SystemReady |  -> 1 | IR 0.0 | Start-up complete. | state at scenario start |
| 0.1 | VIS->PLC | CmdReady |  -> 1 | IR 0.12 | Ready for a command. | state at scenario start |
| 0.1 | VIS->PLC | StorageOK |  -> 1 | IR 1.13 | Evidence storage OK. | state at scenario start |
| 0.1 | VIS->PLC | NotReadyReasons |  -> 3076 | IR 2-3 | TriggerEnable off; PLC heartbeat lost; interface version mismatch | state at scenario start |
| 0.1 | VIS->PLC | OfflineReason |  -> 2 | IR 4-5 | editing/setup | state at scenario start |
| 0.1 | VIS->PLC | VisionStatePackML |  -> 2 | IR 6-7 | STOPPED | state at scenario start |
| 0.1 | VIS->PLC | VisionHeartbeat |  -> 1014 | IR 10-11 | Counter incremented every 100 ms by the device. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramNumber |  -> 1 | IR 12-13 | Active program number. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramRevision |  -> 1 | IR 14-15 | Active program revision. | state at scenario start |
| 0.1 | VIS->PLC | ActiveProgramSignature |  -> 1249865816 | IR 16-17 | 16#4A7F7058 | state at scenario start |
| 0.1 | VIS->PLC | Cnt.ChallengeLastPassAge_min |  -> -1 | IR 168-169 | Minutes since the last challenge window passed. | state at scenario start |
| 0.1 | VIS->PLC | Cnt.CameraStatusMask |  -> 1 | IR 172-173 | Bit per camera slot: OK. | state at scenario start |
| 0.1 | VIS->PLC | CameraRequiredMask |  -> 1 | IR 176-177 | Camera slots used by the active program. | state at scenario start |
| 0.1 | VIS->PLC | CameraIdentityOKMask |  -> 1 | IR 178-179 | Slot serial matches the station manifest (binding). | state at scenario start |
| 0.1 | VIS->PLC | InterfaceVersion |  -> 256 | IR 198-199 | 16#0100 | state at scenario start |
| 0.6 | PLC->VIS | InterfaceVersionExpected |  -> 256 | HR 62-63 | 16#0100 | state at scenario start |
| 0.6 | SIM |  |  |  |  | **device before: Online 0, TriggerEnable off; PLC heartbeat lost; interface version mismatch; web owner before: None** |
| 1.3 | PLC->VIS | InterfaceVersionExpected | 0 -> 256 | HR 62-63 | 16#0100 | A: take the output assembly (InterfaceVersionExpected 16#0100, heartbeat, TriggerEnable 0) |
| 28.6 | VIS->PLC | Online | 0 -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 28.6 | VIS->PLC | PLCHeartbeatOK | 0 -> 1 | IR 1.11 | PLC heartbeat is changing. |  |
| 28.6 | VIS->PLC | NotReadyReasons | 3076 -> 4 | IR 2-3 | TriggerEnable off |  |
| 28.6 | VIS->PLC | OfflineReason | 2 -> 0 | IR 4-5 | online |  |
| 28.6 | VIS->PLC | VisionStatePackML | 2 -> 4 | IR 6-7 | IDLE |  |
| 30.1 | SIM | **PASS** |  |  |  | **CHECK PASS: first write accepted: this master owns the output assembly** |
| 30.1 | SIM | **PASS** |  |  |  | **CHECK PASS: PLCHeartbeatOK after the first heartbeat changes (26 ms)** |
| 30.9 | SIM | **PASS** |  |  |  | **CHECK PASS: InterfaceVersion 16#0100 (16#0100)** |
| 32.4 | PLC->VIS | ProgramNumberReq | 0 -> 1 | HR 4-5 | Requested program number 0-999. | D.2 ProgramNumberReq = 1 |
| 32.8 | PLC->VIS | ProgramLoadReq | 0 -> 1 | HR 0.5 | Load ProgramNumberReq. Only accepted when not Busy. | D.2 ProgramLoadReq (program 1) |
| 49.2 | VIS->PLC | Online | 1 -> 0 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 49.2 | VIS->PLC | ProgramLoading | 0 -> 1 | IR 1.0 | Program load in progress. |  |
| 49.2 | VIS->PLC | NotReadyReasons | 4 -> 12 | IR 2-3 | TriggerEnable off; no program / loading |  |
| 49.2 | VIS->PLC | OfflineReason | 0 -> 4 | IR 4-5 | program loading |  |
| 49.2 | VIS->PLC | VisionStatePackML | 4 -> 2 | IR 6-7 | STOPPED |  |
| 90.1 | VIS->PLC | Online | 0 -> 1 | IR 0.1 | Device online (run mode, not SetOffline, no fault). |  |
| 90.1 | VIS->PLC | ProgramLoading | 1 -> 0 | IR 1.0 | Program load in progress. |  |
| 90.1 | VIS->PLC | ProgramLoadDone | 0 -> 1 | IR 1.1 | Program loaded and verified. |  |
| 90.1 | VIS->PLC | NotReadyReasons | 12 -> 4 | IR 2-3 | TriggerEnable off |  |
| 90.1 | VIS->PLC | OfflineReason | 4 -> 0 | IR 4-5 | online |  |
| 90.1 | VIS->PLC | VisionStatePackML | 2 -> 4 | IR 6-7 | IDLE |  |
| 90.3 | PLC | **program verified** |  |  |  | **program 1 rev 1 16#4A7F7058 verified** |
| 90.9 | PLC->VIS | ProgramLoadReq | 1 -> 0 | HR 0.5 | Load ProgramNumberReq. Only accepted when not Busy. | D.5 drop ProgramLoadReq |
| 105.8 | VIS->PLC | ProgramLoadDone | 1 -> 0 | IR 1.1 | Program loaded and verified. |  |
| 106.1 | PLC->VIS | TriggerEnable | 0 -> 1 | HR 0.0 | Arms acquisition (hardware line or bit). 0 = inhibit. | D.7 re-arm: TriggerEnable on |
| 106.2 | SIM | **PASS** |  |  |  | **CHECK PASS: program 1 loaded, number and signature verified (approved signature from the program list) (program 1 rev 1 16#4A7F7058 verified)** |
| 121.3 | VIS->PLC | TriggerReady | 0 -> 1 | IR 0.2 | A trigger now will be inspected. |  |
| 121.3 | VIS->PLC | NotReadyReasons | 4 -> 0 | IR 2-3 | ready (no reason) |  |
| 121.3 | VIS->PLC | VisionStatePackML | 4 -> 6 | IR 6-7 | EXECUTE |  |
| 121.4 | SIM | **PASS** |  |  |  | **CHECK PASS: TriggerReady after TriggerEnable (15 ms)** |
| 140.3 | SIM | **PASS** |  |  |  | **CHECK PASS: web API reports owner 'modbus' (owner 'modbus')** |
