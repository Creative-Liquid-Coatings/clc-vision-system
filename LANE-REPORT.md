# LANE-REPORT - PAINT-OCR (branch lane/paint-ocr, 2026-11-21)

Brings the ORIGINAL station's paint-colour identification and label text reading into the new station. Full design,
pipelines and parameters: docs/PAINT-AND-TEXT.md.

## What was built

| File | What |
|---|---|
| clcvision/tools/paint.py | Paint catalogue (entries: name, code, kind paint/substrate, L*a*b* refs, dE00 tolerance; the original's nine paints as untaught defaults; parse/validate, teach_entry, measure_patch) and tool **color.paint** |
| clcvision/engine/teach_paint.py | Teach color.paint from OK images (learns the white reference too); registered with one line in engine/teach.py |
| clcvision/web/routes/paints.py | Shared station catalogue: GET/PUT /api/paints, POST /api/paints/measure, POST /api/paints/teach (patch). Auto-mounted router |
| clcvision/tools/text.py | Tool **text.read**: Tesseract CLI (subprocess, timeout), label finding incl. crossed labels, deskew, 0/90/180/270, CLAHE + adaptive threshold, allow-lists, date/time/regex patterns, latest-date summary |
| clcvision/tools/__init__.py | one import line (registration) |
| scripts/paint_ocr_eval.py | Read-only offline evaluation on the real captures (numbers below) |
| tests/test_paint_catalogue.py (15), tests/test_paint_tool.py (19), tests/test_paint_api.py (2), tests/test_text_read.py (22) | 58 new tests |
| docs/PAINT-AND-TEXT.md | How it works, how to use it, measured results |

## How to use it

* **Paint:** copy the station catalogue (GET /api/paints) into the program's resources.paints; add a color.paint tool on the
  part with spots on painted surface (part mm) and expected = the paint (name or code); optionally white_roi on a matt
  white patch; optionally label_tool = the code.read/text.read that reads the label (paint code cross-check); teach from
  3+ OK parts. Teach bare plastic as kind "substrate". check = report gives a report-only colour.
* **Text:** text.read with search = labels (stickers) or roi (plain print), charset = dates, pattern = date_time (or regex
  with expected_regex). On an aimed close-up give it the aimed camera role whose target is a code.find (kinds = labels),
  exactly like code.read.

## Tests

* New: 58 (all pass). Full suite: **650 passed** in 112.7 s (baseline 592). One earlier full run stopped printing at ~37 %
  with no failure shown (output truncated, cause not identified); the re-run with faulthandler passed completely.
* ruff on the new files: only rule types the existing tool files also carry (RUF012 class-level PARAMS/REASONS, ISC004,
  RUF046 int(round())).

## Measured on the real samples (scripts/paint_ocr_eval.py)

Paint (the original's recorded paint spots stand in for fixtured spots, so both stations measure the same pixels):
* Half Dome recipe good captures, leave-one-out: **13/14 Half Dome** (conf 0.99-1.00, margin 13-17 dE00). Miss = the
  over-exposed capture 72559abf, reported **unknown** (never another paint). Original: 14/14 A9E at conf 0.55-0.69,
  taken from the bare moulded body beside the label.
* Nominal swatches only (untaught): 14/14 unknown -> camera colour is not spec colour; teaching is required.
* Forest Green capture a6850ac1 (original said 5AW, conf 0.67): its spots are neutral grey, 1.0 dE00 from the Half Dome LH
  captures. With both taught: teach warns, and all three are **ambiguous**. These captures cannot tell the two paints apart.
* Lighting (Half Dome taught from 11 standard RH captures, tolerance 5.4): brightness -/+20 %, cooler/warmer light ->
  without reference 11/11 named but max dE00 5.1 / 4.0 / 5.3 / 5.0 (at the tolerance edge); with a reference patch in
  the frame max dE00 1.0 / 0.9 / 0.6 / 0.6. The bright white filter in these frames is 38-75 % clipped: refused as a
  reference (ERROR 26), as designed.
* Speed: color.paint 3.8 ms median (4.4 ms max) per run on 1920 x 1080.

Text (black-label-z14000.png): 3 labels found (two crossed, half covered); top label "9/8/2026 9:08:23PM" -> latest
**9/8/2026 9:08:23 PM**, latest_complete = no (the bottom label's date is covered). **450-480 ms per read**: one
Tesseract call 300-390 ms (process start ~200 ms), label finding ~25 ms. Synthetic labels read at 0/35/90/160/200/270 deg;
plain print deskewed at 12/-20/180 deg. Before the paper-grain fix the same read took 2 s.

## Known gaps and next steps

* text.read exceeds the 50 ms tool target by design (Tesseract process); it runs once per tool and only on the crop.
  If several text checks per cycle are needed, merge them into one ROI.
* code.find (kinds = labels) does not see the crossed-sticker X as a label; aim those from a fixed position or kinds = any.
* No Studio UI page for the catalogue yet (API only); Studio's resource editor can paste the catalogue into a program.
* Real paint identification still needs captures with spots on painted surface and a matt reference patch in frame; the
  available captures show mostly bare/thinly oversprayed plastic. Teach every paint on the station camera.
* The middle/bottom crossed labels read only partially (8/25/2026 without its time; bottom unreadable): correct for what
  is visible, and reported via latest_complete.
