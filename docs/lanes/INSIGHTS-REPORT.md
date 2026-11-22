# LANE-REPORT: insights (branch lane/insights)

Topic: bring the original station's operator explanations, baselines, AI interface and automatic part
identification into the new station. Full description: docs/INSIGHTS-AND-AI.md.

## What I built

New modules (no new tool types):
- `clcvision/insights/`:
  - `stats.py`, `baselines.py`: per-check OK/NG distributions, suggested limits, red flags, cycle phases;
  - `failure.py`, `crops.py`: why it failed, crops, colour swatches;
  - `report.py`: program report;
  - `manifest.py`: AI manifest;
  - `identify.py`: program identification.
- `clcvision/runtime/autoselect.py`: auto-select program on trigger. OFF by default, audited, refused in Production
  unless quality allows it.
- `clcvision/web/routes/insights.py`: picked up by the existing router auto-discovery, so there is no app.py edit.
- Templates `why.html`, `insights.html`; scripts `page-why.js`, `page-insights.js`.

Endpoints:

| Method | Path | Effect |
|---|---|---|
| GET | `/api/insights/failure?id=<id or latest>` | read |
| GET | `/api/insights/failure/<id>/crop/<tool>.jpg` | read |
| GET | `/api/insights/baselines?program=N` | read |
| GET | `/api/insights/cycle-times[?program=N]` | read |
| GET | `/api/ai/manifest` | read |
| GET | `/api/ai/program-report?number=N` | read |
| POST | `/api/identify` | read: stores nothing |
| GET | `/api/identify/settings` | read |
| POST | `/api/identify/settings` | write: engineer; quality for production |

Pages: `/why`, `/why/<id>`, `/insights?program=N`.

Shared-file edits (small, append-only):
- `runtime/station.py`: import, `_Run.identified`, `self.auto_select`, and an 11-line hook in
  `_acquire_and_execute`.
- `templates/shell.html`: one nav entry.
- `static/css/base.css`: a 6-rule block.
- One "Why it failed" link each in `page-run.js`, `page-results.js` and `page-result.js`.

## How to use

- Operators: on any NG (Run screen, Results row "why?", Result page) open **Why it failed**. The page shows:
  - the headline sentence;
  - each failing check: measured value, limit, good-part range, zoomed crop;
  - colour swatches for colour checks.
- Engineers: **Insights** in the navigation, pick the program.
  - Read the red flags and suggested limits there. Apply changes in the Studio (draft, verify, approve, activate).
  - The auto-select setting is at the bottom of the same page.
- AI assistants: start at `GET /api/ai/manifest`, then `/api/ai/program-report?number=N`.

## Tests

- New: 72 tests, all passing:
  - test_insights_baselines.py: 14
  - test_insights_failure.py: 14
  - test_insights_web.py: 9
  - test_identify.py: 18 (including 9 station auto-select tests)
  - test_ai_manifest.py: 13
  - 4 more from the parametrised write-refusal test
- Full suite: **664 passed** (baseline 592). No existing test was changed.
- ruff: clean on the new files, except B008 `Body(...)` defaults, which follow the existing routes' convention.
  station.py's remaining findings were there before this lane.

## Measured: real samples (82 captures, neo-assets/samples)

Identification setup: six programs built offline with the Auto-detect scanner (2-3 good images per recipe that has
at least 2 good images). Every capture was identified against all six. Ground truth is the original station's recipe
folder for that capture.

- Default mode (coarse 640 px, then fine re-score of the top 3 at full resolution), on the 40 good images:
  - top-1 correct 30;
  - confident and correct 28;
  - **confident and wrong 0**.
  - Full resolution only gives exactly the same.
  - 640 px only: 7 confident and wrong. 1280 px only: 5.
  - The first confidence formula (relative to each program's limit) gave 9 confident wrong answers; it was
    replaced by the absolute-score ├ù margin formula.
- On the 42 bad images (many are wrong-colour or untaught parts) the default mode is confident twice:
  - the untaught Fender LH Forest Green matched Half Dome LH;
  - one 77F1 bad image matched a sibling program on the colour tie-break.
- The "kept" cases are safe: the active program then judges the part.
- Time on the real samples: median 1.68 s. These auto-built programs use whole-frame locators (templates up to
  1856 ├ù 1016, ┬▒10┬░), so identification costs about as much as the slowest locator.
- The original recorded no per-capture recipe-resolution result in the samples, so no side-by-side comparison of
  its resolver was possible.

## Measured: speed

Synthetic data on this (shared, loaded) machine:

| What | Time |
|---|---|
| Identify, 8 programs with typical 281 ├ù 201 px locators on 1920 ├ù 1080: coarse to fine | 195 ms |
| Same, full resolution only | 367 ms |
| One locator | 55-128 ms |
| Baselines over 2000 results ├ù 8 checks | 70 ms |
| Cycle phases over 2000 results | 4 ms |
| Failure report, given the baselines | 0.1 ms |
| Crop render + JPEG | 0.6 ms |
| Evidence PNG decode, 1080p | 9 ms |

- With auto-select OFF, the trigger path costs nothing (one settings read).

## Known gaps and next steps

- Identification is only as discriminating as the locators. Colour variants need a colour check for the
  tie-break. Programs whose locator is not a pattern locator count at most 0.5 on the score term.
- The locate tool's pattern-model cache holds 16 models. With more active programs, identification decodes
  templates again (a correctness no-op, but slower). Raising it is a one-line change in tools/locate.py, left to
  the owner of that file.
- Whole-frame locators make identification slow (about 1.7 s). A coarse-only fast path is not safe (7 confident
  wrong). A smaller locator per program is the real fix, and the Insights page says when a locator is weak.
- In Production with auto-select allowed, the PLC sees the auto-selected program number and signature in the result.
  The PLC-side handshake for an auto-switch (e.g. a status bit) is not designed yet.
- Baselines read up to 2000 newest results per request, cached until a newer result arrives. Very large histories
  could use a store-side aggregate.
- Process note: early on, a scratch folder was created by mistake at C:\Users\W4-E9\code\lanes\insights-tmp,
  outside the worktree (it held a test-runner script and the baseline output only). It was deleted within minutes.
  Nothing else outside the worktree was written except under %TEMP%.
