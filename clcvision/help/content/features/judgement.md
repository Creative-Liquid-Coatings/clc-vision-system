---
id: feature.judgement
title: Judgement and output
kind: feature
tip: How a part becomes OK or NG: gating and report-only tools, limits, NG reasons and what the PLC receives.
keywords: judgement, gating, report-only, limits, reasons, plc, fail mask, check number, ok, ng, not evaluated
path: /programs
order: 26
---
Each tool measures values. Values with limits are **judged**: inside the limits OK, outside NG. The part is OK only when every gating tool is OK.

## Settings
### Gating
tip: A gating tool decides OK / NG. A report-only tool is measured and logged but never fails the part.
- New checks often start report-only until enough data shows good limits.

### Enabled
tip: A disabled tool does not run at all (and is not reported).

### Limits
tip: Lower and upper limit of a judged value; leave one empty for a one-sided limit. The bar shows the last value against the band.

### NG reasons
tip: Code (1-99), the text the operator sees, and the corrective action. The PLC receives check number x 100 + code.

### Control-plan characteristic
tip: The control-plan item this check verifies (for example CP-104), shown in reports and records.

### Check number
tip: The tool's position in the program (T001 = check 1). The PLC uses it; moving a tool changes it, renaming does not.

### PLC outputs
tip: Checks 1-32 send a status and a fail-mask bit; checks 1-16 also send their main value.

## Results
### OK
tip: Every gating check inside its limits.

### NG
tip: At least one gating check outside its limits (or a part that must be rejected).

### Not evaluated
tip: The station could not judge the part (bad picture, tool error). Treated as not OK: the part is never released.
