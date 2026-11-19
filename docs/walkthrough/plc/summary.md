# PLC over Modbus TCP - test-client run 2026-11-19T09:08:31

- Target: Modbus TCP 127.0.0.1:1502, web API http://127.0.0.1:8780
- Station: station-1, mode test, program 1 rev 1 16#4A7F7058
- Result: **ALL CHECKS PASSED** (48/48 checks), 76.4 s

| scenario | result | checks | key measurements | trace |
|---|---|---:|---|---|
| startup | PASS | 6/6 | program 1 16#4A7F7058 load 58 ms | startup.trace.md, startup.trace.csv (55 events) |
| handshake | PASS | 8/8 | trigger->ack p50 15.0 / p95 24.5 / max 24.5 ms; trigger->result p50 944.1 / p95 1199.8 / max 1199.8 ms | handshake.trace.md, handshake.trace.csv (698 events) |
| changeover | PASS | 11/11 |  | changeover.trace.md, changeover.trace.csv (224 events) |
| heartbeat-loss | PASS | 11/11 | loss detected after 1013 ms; heartbeat OK 48 ms after resume | heartbeat-loss.trace.md, heartbeat-loss.trace.csv (183 events) |
| soak | PASS | 12/12 | 60/60 results, 0 lost, 0 duplicated, 60.1 cycles/min; trigger->ack p50 16.1 / p95 22.9 / max 32.6 ms; trigger->result p50 956.9 / p95 1227.4 / max 1284.7 ms | soak.trace.md, soak.trace.csv (4030 events) |

## startup: Start-up (4.1.5 A): take the output assembly, heartbeat, program select + signature check, arm

- [PASS] first write accepted: this master owns the output assembly
- [PASS] PLCHeartbeatOK after the first heartbeat changes - 26 ms
- [PASS] InterfaceVersion 16#0100 - 16#0100
- [PASS] program 1 loaded, number and signature verified (approved signature from the program list) - program 1 rev 1 16#4A7F7058 verified
- [PASS] TriggerReady after TriggerEnable - 15 ms
- [PASS] web API reports owner 'modbus' - owner 'modbus'

## handshake: Handshake (4.1.5 B/C): trigger with PartSeq, result, verify, acknowledge

- [PASS] every trigger accepted (AcqCount +1, no MissedTrigger) - 10/10
- [PASS] TriggerAck within 200 ms - max 24.5 ms
- [PASS] every result echoes its PartSeq (Res.PartSeqEcho, LatchedPartSeq) - 10 echoes OK
- [PASS] InspectionID unique and increasing - 4..13
- [PASS] exactly one of ResultOK / ResultNG per result
- [PASS] fail closed: ResultOK only with TotalStatusCode 1 and not a test result
- [PASS] test mode: every result is TEST (code 6, ResultIsTest 1) and the AOI rejects it - 6 TEST
- [PASS] ResultValid dropped after every ResultAck - max 19.5 ms

| latency (ms) | n | min | p50 | p95 | max | mean |
|---|---:|---:|---:|---:|---:|---:|
| trigger_ack_ms | 10 | 9.43 | 14.97 | 24.46 | 24.46 | 15.81 |
| trigger_result_ms | 10 | 901.89 | 944.13 | 1199.8 | 1199.8 | 985.61 |
| ack_drop_ms | 10 | 6.94 | 14.6 | 19.49 | 19.49 | 14.66 |
| cycle_ms | 10 | 918.72 | 961.51 | 1208.2 | 1208.2 | 1002.21 |
| device_cycle_ms | 10 | 773.0 | 834.0 | 1084.0 | 1084.0 | 864.0 |
| ready_wait_ms | 10 | 0.48 | 15.18 | 16.1 | 16.1 | 13.65 |

## changeover: Changeover (4.1.5 D): missing program, program switch, wrong signature (3003) and recovery

- [PASS] program 999: ProgramLoadFailed with device fault 3001 - ProgramLoadFailed: 3001 Program number not found
- [PASS] FaultReset clears 3001 - held 51.7 ms
- [PASS] PLC (AOI) raises fault 3003: echoed signature is not the approved one - program 1: echo 16#4A7F7058 != approved 16#41D28055; triggers inhibited
- [PASS] TriggerEnable stays off (triggers inhibited)
- [PASS] device: TriggerReady 0 with NotReadyReasons 'TriggerEnable off' - TriggerEnable off
- [PASS] refused: TriggerAck answered, MissedTrigger latched, AcqCount unchanged - TriggerAck after 12.0 ms
- [PASS] WarningCode 2101 (trigger while not ready) - 2101 Missed trigger
- [PASS] no result presented for the refused trigger
- [PASS] FaultReset clears the AOI fault, the MissedTrigger latch and the warning
- [PASS] program verified, TriggerEnable back on - program 1 rev 1 16#4A7F7058 verified
- [PASS] a cycle after recovery: accepted, echo, program and signature OK - part 12 -> inspection 14, code 6, program 1

## heartbeat-loss: Heartbeat loss (4.1.3): PLC heartbeat stops, device faults 1001, recovery

- [PASS] device declares the heartbeat lost after its 1000 ms timeout - 1013 ms after the last heartbeat write
- [PASS] Fault with FaultCode 1001 (PLC heartbeat lost) - 1001 PLC heartbeat lost
- [PASS] not ready: TriggerReady 0, Online 0, OfflineReason 6, NotReadyReasons 'PLC heartbeat lost' - fault active; PLC heartbeat lost
- [PASS] the app shows it: /api/plc heartbeat not OK + fault 1001, station not ready 'PLC heartbeat lost' - station NOT_READY: ['PLC heartbeat lost']
- [PASS] fault stays active while the cause persists - FaultCode 1001 after 2002.9 ms
- [PASS] PLCHeartbeatOK returns - 48 ms after resuming
- [PASS] fault stays latched until FaultReset (no silent recovery)
- [PASS] FaultReset clears 1001 - held 52.5 ms
- [PASS] TriggerReady again - 1 ms after the reset
- [PASS] a cycle after recovery: accepted, echo and signature OK - part 13 -> inspection 15, code 6, program 1
- [PASS] the app shows the PLC healthy again (/api/plc heartbeat OK, no fault) - owner 'modbus'

## soak: Soak: repeated cycles, latency statistics, lost / duplicated results by PartSeq echo

- [PASS] zero lost results (every accepted part got its result) - 60/60 results
- [PASS] zero duplicated results (PartSeq echo and InspectionID unique)
- [PASS] zero PLC-side errors (echo / signature / timing) - []
- [PASS] every trigger accepted (AcqCount +1, no MissedTrigger) - 60/60
- [PASS] TriggerAck within 200 ms - max 32.6 ms
- [PASS] every result echoes its PartSeq (Res.PartSeqEcho, LatchedPartSeq) - 60 echoes OK
- [PASS] InspectionID unique and increasing - 16..75
- [PASS] exactly one of ResultOK / ResultNG per result
- [PASS] fail closed: ResultOK only with TotalStatusCode 1 and not a test result
- [PASS] test mode: every result is TEST (code 6, ResultIsTest 1) and the AOI rejects it - 6 TEST
- [PASS] ResultValid dropped after every ResultAck - max 21.1 ms
- [PASS] the station stored exactly one result per cycle - +60 results in the station counters

| latency (ms) | n | min | p50 | p95 | max | mean |
|---|---:|---:|---:|---:|---:|---:|
| trigger_ack_ms | 60 | 12.21 | 16.07 | 22.85 | 32.58 | 16.99 |
| trigger_result_ms | 60 | 756.4 | 956.85 | 1227.37 | 1284.66 | 965.92 |
| ack_drop_ms | 60 | 4.0 | 14.93 | 18.96 | 21.09 | 13.58 |
| cycle_ms | 60 | 776.88 | 974.28 | 1254.49 | 1303.07 | 982.72 |
| device_cycle_ms | 60 | 633.0 | 828.0 | 1072.0 | 1143.0 | 831.62 |
| ready_wait_ms | 60 | 0.71 | 14.48 | 16.45 | 16.58 | 14.36 |

## Master (this test client)

- heartbeat period 100.0 ms, 732 heartbeat writes, 1123 writes, 19023 polls; max HeartbeatEcho lag 2 counts; max VisionHeartbeat gap 317.8 ms
- t = poll / write-confirm time on the master: latency includes the Modbus round trips (about 1 ms on localhost) and the device scan.
