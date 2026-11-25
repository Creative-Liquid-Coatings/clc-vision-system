---
id: page.plc
title: PLC / IO
kind: page
tip: The live link to the PLC: who is master, the signals in both directions, heartbeats, a timeline of the handshake, a virtual PLC panel and the tag lists.
keywords: plc, io, ethernet/ip, modbus, handshake, trigger, ack, heartbeat, tags, fail mask
page: plc
path: /plc
order: 9
---
The PLC selects the program, triggers the inspection and reads the result. This page shows each signal live (1 s).

## On this screen
### Assemblies
tip: The live values sent and received: program number, trigger, result, check status, fail mask, values.

### Handshake timeline
tip: A logic-analyser view of trigger, busy, result and acknowledge, to see where a cycle stalls.

### Virtual PLC panel
tip: Buttons that act like the PLC (Load program, Trigger, Ack result ...) for testing without a PLC. Test mode only.

### Check map
tip: Which check number, status bit, fail-mask bit and value slot each tool of a program uses (download as CSV).

### Tag list
tip: The PLC tag names to give to the PLC programmer (tags.csv).

## Good to know
- Check numbers follow the tool order in the program (T001 = check 1). Moving a tool changes its number; renaming does not.
- Reason code sent to the PLC = check number x 100 + the tool's reason code.
- See [Judgement and output](help:feature.judgement).
