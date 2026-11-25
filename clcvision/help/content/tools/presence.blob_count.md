---
id: tool.presence.blob_count
title: Blob count
kind: tool
tip: Counts separate bright or dark spots of a size range: clips, holes, inserts, screws.
keywords: count, blob, clips, holes, inserts, screws, fasteners, presence
---
Splits the window into bright and dark (automatic or fixed threshold), finds the separate areas (blobs) and counts those inside the size range. Judge the count with limits, for example exactly 4.

## When to use it
- Number of clips, holes, inserts or screws in an area.
- When copies look alike but stand out poorly, use [Pattern count](help:tool.presence.pattern_count) instead.

## Parameters
### polarity
tip: Are the blobs brighter or darker than the background?

### threshold_mode
tip: otsu chooses the split automatically on every picture; fixed uses the threshold below.

### threshold
tip: The fixed grey level (0-255) between blob and background when threshold_mode is fixed.

### min_contrast
tip: Least separation between the two grey groups (otsu mode); below it nothing is counted.
- Typical: 10-30.

### min_area_mm2
tip: Smallest blob that is counted (mm2).
- About half the size of one real item: dust and specks below it are ignored.

### max_area_mm2
tip: Largest blob that is counted (mm2); empty means no upper limit.
- Set it so two items touching each other, or the background, do not count as one.

### exclude_border
tip: Ignore blobs that touch the edge of the window.
- Turn on when items cut by the window edge must not count.

## Common problems
- **Count too high**: dust and glare; raise min_area_mm2.
- **Two items counted as one**: they touch; lower max_area_mm2 or improve the light between them.
