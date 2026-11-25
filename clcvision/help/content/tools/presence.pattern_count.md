---
id: tool.presence.pattern_count
title: Pattern count
kind: tool
tip: Counts copies of a taught pattern (clips, fasteners) anywhere in its window.
keywords: count, pattern, clips, fasteners, template, matching
---
Uses the pattern taught in one or more [Pattern locate](help:tool.locate.pattern) tools and counts how many good matches lie in the window. Reports the count, the lowest match score and the positions.

## When to use it
- Clips or fasteners that look alike and must all be present.
- Teach the pattern on one clip with a Pattern locate tool (it can be report-only) and point model to it.

## Parameters
### model
tip: Tool id(s) of the Pattern locate tool(s) that hold the pattern; several examples separated by commas.
- Teach two or three examples when clips look different (side lit, other colour).

### min_score
tip: Least match score (0-1) for a copy to count.
- Typical: 0.6-0.8. Too high: tilted or shaded clips are not counted. Too low: look-alike shapes are counted.

### angle_range_deg
tip: How far (± degrees) a copy may be turned from the taught pattern.
- Typical: 10-20.

### max_count
tip: The most copies looked for.
- Set it a little above the expected count (for 6 clips: 8).

### pyramid_levels
tip: How many times the picture is halved for the coarse search; empty chooses automatically.

## Common problems
- **Count changes between good parts**: lowest score near min_score; teach more examples or improve the light.
