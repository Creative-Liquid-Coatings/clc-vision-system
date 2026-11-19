# PLC over Modbus TCP - test-client run 2026-11-19T09:17:48

- Target: Modbus TCP 127.0.0.1:1502, web API http://127.0.0.1:8780
- Station: station-1, mode test, program 1 rev 1 16#9B165F2C
- Result: **ALL CHECKS PASSED** (18/18 checks), 119.2 s

| scenario | result | checks | key measurements | trace |
|---|---|---:|---|---|
| startup | PASS | 6/6 | program 1 16#9B165F2C load 44 ms | startup.trace.md, startup.trace.csv (54 events) |
| soak | PASS | 12/12 | 120/120 results, 0 lost, 0 duplicated, 60.6 cycles/min; trigger->ack p50 16.5 / p95 23.9 / max 31.2 ms; trigger->result p50 950.6 / p95 1182.0 / max 1403.2 ms | soak.trace.md, soak.trace.csv (7918 events) |

## startup: Start-up (4.1.5 A): take the output assembly, heartbeat, program select + signature check, arm

- [PASS] first write accepted: this master owns the output assembly
- [PASS] PLCHeartbeatOK after the first heartbeat changes - 24 ms
- [PASS] InterfaceVersion 16#0100 - 16#0100
- [PASS] program 1 loaded, number and signature verified (approved signature from the program list) - program 1 rev 1 16#9B165F2C verified
- [PASS] TriggerReady after TriggerEnable - 15 ms
- [PASS] web API reports owner 'modbus' - owner 'modbus'

## soak: Soak: repeated cycles, latency statistics, lost / duplicated results by PartSeq echo

- [PASS] zero lost results (every accepted part got its result) - 120/120 results
- [PASS] zero duplicated results (PartSeq echo and InspectionID unique)
- [PASS] zero PLC-side errors (echo / signature / timing) - []
- [PASS] every trigger accepted (AcqCount +1, no MissedTrigger) - 120/120
- [PASS] TriggerAck within 200 ms - max 31.2 ms
- [PASS] every result echoes its PartSeq (Res.PartSeqEcho, LatchedPartSeq) - 120 echoes OK
- [PASS] InspectionID unique and increasing - 76..195
- [PASS] exactly one of ResultOK / ResultNG per result
- [PASS] fail closed: ResultOK only with TotalStatusCode 1 and not a test result
- [PASS] test mode: every result is TEST (code 6, ResultIsTest 1) and the AOI rejects it - 6 TEST
- [PASS] ResultValid dropped after every ResultAck - max 22.6 ms
- [PASS] the station stored exactly one result per cycle - +120 results in the station counters

| latency (ms) | n | min | p50 | p95 | max | mean |
|---|---:|---:|---:|---:|---:|---:|
| trigger_ack_ms | 120 | 10.0 | 16.53 | 23.9 | 31.17 | 17.42 |
| trigger_result_ms | 120 | 715.38 | 950.61 | 1182.05 | 1403.24 | 959.02 |
| ack_drop_ms | 120 | 2.68 | 13.61 | 19.48 | 22.57 | 12.9 |
| cycle_ms | 120 | 731.68 | 964.23 | 1201.05 | 1419.55 | 973.85 |
| device_cycle_ms | 120 | 630.0 | 836.0 | 1007.0 | 1269.0 | 837.88 |
| ready_wait_ms | 120 | 0.55 | 14.78 | 16.37 | 17.26 | 14.57 |

## Master (this test client)

- heartbeat period 100.0 ms, 1190 heartbeat writes, 1797 writes, 30364 polls; max HeartbeatEcho lag 1 counts; max VisionHeartbeat gap 189.5 ms
- t = poll / write-confirm time on the master: latency includes the Modbus round trips (about 1 ms on localhost) and the device scan.
