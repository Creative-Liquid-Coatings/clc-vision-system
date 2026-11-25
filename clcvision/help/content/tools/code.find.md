---
id: tool.code.find
title: Code finder
kind: tool
tip: Finds where a code or its label sits on the part, so an aimed close-up shot can be taken of it.
keywords: data matrix, barcode, label, find, locate, sticker, aim, close-up
---
Looks over its window for labels and code-like patches (the fine black-and-white texture of a Data Matrix or a barcode) and reports where the best one is. It does not read the code: it gives a **position** (a pose) that a later aimed shot or a [Code reader](help:tool.code.read) uses.

## When to use it
- The label is not always in the same place, and a PTZ or zoom camera must aim at it before reading.
- Several stickers sit on the part and you need the second or third one (use **rank** and **exclude_tools**).
- Use [Code reader](help:tool.code.read) instead when the code is always in the same window and big enough to read in the overview.

## Parameters
### min_score
tip: How code-like (0 to 1) a patch must look to count as a candidate.
- Typical: 0.1 (default). Raise to 0.2-0.3 when moulded texture or print is taken for a code.
- Too high: real labels are missed (count 0, the tool is NG). Too low: grain, text or clips are picked.

### kinds
tip: Which candidates count: labels and bare code-like texture ("any"), or paper labels only.
- **any**: a code printed straight on the part also counts.
- **labels**: only bright paper labels; use it when the part has moulded texture that looks like a code.

### order
tip: How candidates are ranked: by code-likeness (labels first) or by position from top to bottom.
- **score**: the most code-like first (usual).
- **position**: top to bottom, so "rank 2" is always the lower of two labels.

### rank
tip: Which candidate gives the position: 1 = the first in the chosen order, 2 = the second, and so on.
- Typical: 1. Use 2 or 3 to aim at a second sticker.
- When fewer candidates are found than the rank, the tool is NG.

### min_area_mm2
tip: Smallest candidate area in square millimetres; stops shiny metal clips from counting as labels.
- Typical: 0 (off), or about a quarter of the label's area, for example 100 mm2 for a 20 x 20 mm label.
- Too high: small labels are ignored. Needs a scale (px/mm) on the camera role.

### exclude_tools
tip: Earlier Code finder tools whose spot must be skipped, so two finders never land on the same label.
- Example: the date-sticker finder lists the Data Matrix finder's tool id.
- Leave empty when there is only one label.

## Common problems
- **Count 0 on a good part**: the label is too small or dark in the picture; check focus and exposure, lower min_score.
- **Lands on the wrong sticker**: use order = position with a rank, or exclude_tools.
- **Lands on a metal clip**: set min_area_mm2 or kinds = labels.
