---
id: tool.color.id
title: Colour ID
kind: tool
tip: Names the colour of the window from the taught colour list and rejects colours it does not know.
keywords: colour, color, identify, catalogue, delta e, ciede2000
---
Measures the average colour of the window (darkest and brightest pixels trimmed away) and finds the nearest colour in the program's taught colour list. If the best match is too far away, or two list colours are too close to tell apart, the answer is "unknown" (NG): it never guesses.

## When to use it
- Check the part has the colour the program expects (expected).
- For named paints with glare, bare plastic and lighting drift handled, prefer [Paint identification](help:tool.color.paint).

## Parameters
### expected
tip: The colour the part must have; empty means any known colour is OK.
- Must be a name from the taught colour list.

### max_de
tip: Largest colour distance (ΔE00) to the best list colour that is still accepted.
- Typical: 4-8. Too high: an untaught colour is named as a near one. Too low: a good part reads "unknown" on a darker day.

### min_margin
tip: The best colour must be at least this much (ΔE00) closer than the second best.
- Typical: 1-2. Raise it when two list colours are similar (black and dark grey).

### trim_pct
tip: Share of the darkest and brightest pixels left out before averaging (shadows, glare).
- Typical: 5 %. Raise to 10-20 % on shiny or textured parts.

## Common problems
- **"Colour catalogue is empty"**: teach the colours on this station first (Studio, Teach).
- **Unknown on good parts**: re-teach after a light change; check exposure is not clipped.
