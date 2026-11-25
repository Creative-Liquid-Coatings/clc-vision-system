---
id: tool.code.summary
title: Codes on the part
kind: tool
tip: Collects every code read by earlier Code reader tools and checks how many there are and that one matches.
keywords: codes, count, labels, summary, traceability
---
Takes the readings of earlier [Code reader](help:tool.code.read) tools (for example one per close-up of a label tour) and reports how many codes were read, their texts and formats. Use its **count** limit to require, say, exactly two labels.

## When to use it
- A part carries several labels, read in separate close-ups, and the part is OK only when all of them are there.
- Readers set to presence = if_present feed this tool, which makes the decision.

## Parameters
### tools
tip: Tool ids of the Code reader tools to collect; empty takes every Code reader before this tool.
- Typical: empty. List ids when only some readers belong to this check.

### expected_regex
tip: At least one of the collected codes must match this pattern; empty means any.
- Example: the part number pattern, so a part with only foreign labels is NG.

## Common problems
- **Count lower than expected**: one of the close-ups did not read; open that reader's result to see why.
- Put this tool **after** the readers in the tool list (it only sees tools that ran before it).
