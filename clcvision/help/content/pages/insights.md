---
id: page.insights
title: Insights
kind: page
tip: Per program: how OK and NG parts spread for each check, current and suggested limits with their margins, red flags and cycle-time phases.
keywords: insights, limits, margin, distribution, suggested limits, cycle time, auto select program
page: insights
path: /insights
order: 7
---
Insights helps engineers set limits from real data instead of guesses.

## On this screen
### Distributions
tip: Per check: min, median, 5th and 95th percentile and a histogram of OK parts and NG parts.

### Suggested limits
tip: Limits computed from the good parts with a safety margin. Apply them only after Quality agrees.

### Red flags
tip: Checks that are close to their limits on good parts, or that never fail (maybe not checking anything).

### Cycle time
tip: Where the time goes per part: picture, locating, each tool.

### Automatic program identification
tip: In Test mode the station can recognise which program a part belongs to at each trigger.

## Usual steps
1. Pick the program; run enough good parts (25 or more) first.
2. Look for checks with little margin between the OK range and the limit.
3. Change limits in Studio (a new revision), then trial and approve as usual.
