---
id: page.reports
title: Reports
kind: page
tip: Shift, day and custom reports: parts, OK / NG, yield, NG causes ranked (Pareto), Cp / Cpk of measured values, trends, worst NG pictures, CSV and PDF export.
keywords: reports, shift report, pareto, cp, cpk, yield, ng rate, trend, csv, pdf, spc
page: reports
path: /reports
order: 18
---
Reports are for supervisors, quality and engineers (Technician and above; shift times are edited by Engineers). The station also writes each shift's report by itself at the end of the shift.

## On this screen
### Period
tip: This shift, last shift, today, yesterday, this week or your own dates. Shifts: 1st 06:00-14:00, 2nd 14:00-22:00, 3rd 22:00-06:00 unless changed.

### Filters
tip: Program and revision, production / test / challenge results, camera.

### KPI tiles
tip: Parts, OK, NG (every part that was not OK), yield and NG rate for the period.

### Pareto
tip: NG causes ranked: which check and reason caused the most NG parts, in plain words.

### Cp / Cpk table
tip: Process capability of every measured value against its program limits. Green 1.33 and above, yellow 1.00-1.33, red below 1.00, grey: not enough data (under 25 parts).
- Click a value for its histogram with the limits and its trend. See [Cp / Cpk](help:glossary#e-cp-cpk).

### Hourly trend
tip: Parts and NG rate per hour, to see when a problem started.

### Cycle time
tip: Average, 95th percentile and longest processing time per part.

### Worst NG pictures
tip: The NG parts to look at first; click to open the inspection record.

### Export
tip: CSV (one row per part with every value, and the summary) or PDF (printable report).

### Saved shift reports
tip: The reports written automatically at the end of each shift (kept 90 days; optional copy to a network folder).

### Shift times
tip: Engineers can change the shift start and end times.

## Usual steps
1. Pick the period (usually last shift) and the program.
2. Read the Pareto: the top one or two causes are where to act.
3. Check Cp / Cpk of key dimensions: red or yellow means the process is close to the limits.
4. Export a PDF for the shift meeting.
