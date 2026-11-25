---
id: page.studio
title: Program Studio
kind: page
tip: Build and edit a program: tools (checks) on the picture, their parameters and limits, test on stored pictures, save, approve and activate.
keywords: studio, program, tools, roi, window, teach, limits, regression, verify, approve, activate, setting navigator
page: studio
match: ^/programs/[0-9]+/studio
path: /programs
order: 14
---
Studio is the setting navigator of a program. The step bar runs 1 Image capture, 2 Master image, 3 Position adjustment, 4 Tool settings, 5 Judgement / output, 6 Test run. Left: the numbered tool list (T001 ...). Centre: the picture with the selected tool's window. Right: the selected tool's settings with the tabs **Region | Detection | Judgement | Output**.

## On this screen
### Step bar
tip: The six setup steps in order; each step shows what is left to do.

### Tool list
tip: The tools in run order (T001 runs first). Add tools by category with +, drag to reorder.

### Picture
tip: Draw and move the selected tool's window; mouse wheel zooms, Fit shows the whole picture.

### Region tab
tip: Where the tool looks: camera role, fixture (the locate tool it follows) and the window (ROI).

### Detection tab
tip: The tool's parameters. Every parameter has a "?" with its meaning and typical values.

### Judgement tab
tip: Gating (decides OK / NG or report-only), the judged values with lower / upper limits and the live value bar.

### Output tab
tip: What the PLC receives for this tool, NG reasons with the operator's action, and the control-plan characteristic.

### Teach
tip: Learns parameters and limits from the OK / NG pictures of the regression set.

### Auto-detect
tip: Proposes tools from the master picture (codes, labels, clips, holes ...).

### Save draft
tip: Saves a new draft revision. Drafts can be put on trial; they never run in Production.

### Verify
tip: Runs every picture of the regression set and shows which ones change result.

### Approve
tip: Quality approves the saved revision.

### Activate
tip: Makes the approved revision the one used in Production.

### Diff
tip: Shows what changed between two revisions.

### Settings
tip: Program number, name, part numbers, max cycle time, camera roles and challenge parts.
- See [Program settings](help:feature.program-settings).

## Usual steps
1. Add a locate tool first (position adjustment), then the checks.
2. For each check: draw the window, set parameters on the Detection tab, limits on the Judgement tab.
3. Test on the regression pictures (Images / Sets tabs) until every OK picture is OK and every NG picture is NG.
4. **Save draft**, put it on trial, then Quality approves.
