# Insights and the AI interface

Ported from the original station (gige_qc_station: `station_insights.py`, the `/why`, `/insights`,
`/api/insights/*`, `/api/ai/*` and recipe auto-select handlers in `webapp.py`). The ideas came across; the
architecture did not. Everything here reads the results store and the stored evidence. It never moves a camera and
never changes a program. There is one write: the optional auto-select setting. It is behind roles and audited.

| Module | What it does |
|---|---|
| `clcvision/insights/stats.py` | percentile (the original's linear definition), summary, histogram, normalised margin |
| `clcvision/insights/baselines.py` | per-check OK / NG distributions, suggested limits, red flags, cycle-time phases |
| `clcvision/insights/failure.py` | "why it failed": headline, failing checks, colour swatches |
| `clcvision/insights/crops.py` | zoomed crop of a check's region, rendered from the evidence image |
| `clcvision/insights/report.py` | per-program report: baselines, timing, findings, suggested changes |
| `clcvision/insights/manifest.py` | the AI manifest (every endpoint an assistant needs) |
| `clcvision/insights/identify.py` | automatic program identification (locators only, coarse to fine) |
| `clcvision/runtime/autoselect.py` | optional auto-select-program-on-trigger (OFF by default) |
| `clcvision/web/routes/insights.py` | HTTP API and the `/why` and `/insights` pages |

## Why it failed

- Page: `/why` (latest NG) and `/why/<inspection id>`. It is linked from the Run screen, each row of Results and
  the Result page whenever the verdict is not OK.
- API: `GET /api/insights/failure?id=<id>`. Omit the id, or pass `latest`, for the latest NG.
- Crop: `GET /api/insights/failure/<id>/crop/<tool_id>.jpg`. The longer side is 360 px. Crops are cached; evidence
  never changes for an inspection id.

What the report contains:
- **headline**: one plain-English sentence.
  - It names the first failing check, the measured value, the limit and what good parts measure.
  - Example: "Rejected because Clip 1 seated measured 140 px but needs 1800 to 4200 px (good parts 2460 to 2790 px),
    and 1 other check failed."
  - Other verdicts have their own sentences: Not judged (station fault or tool error), timeout, aborted, challenge, OK.
- **failing**: one entry per failing gating check. Each entry has:
  - every limited value: measured, limit, side, and the good-part range (p5 to p95 of OK results of this program,
    once 3 or more are on record);
  - the tool's message and action;
  - the crop URL;
  - for colour checks, expected and measured swatches (hex plus L\*a\*b\*) and delta E against its limit.
    - Expected colour: color.id's catalogue entry, color.area's reference, or a single-entry colour table.
    - Measured colour: the tool's own L\*a\*b\*, or the mean of the ROI in the evidence image (same pixel set the
      tools use; glare excluded).
- **skipped**: checks that did not run because their fixture failed. They are summarised, not listed as separate
  failures: one root cause, not ten symptoms.
- **passed**, **identification** (the auto-select decision, if one was recorded) and **links**.

Crop region: the tool's own overlays (image px, so a fixtured ROI sits exactly where the part was). Without
overlays, the ROI is placed through the stored fixture pose. The crop is padded and slides inside the image, so it
keeps its size at the image edges.

## Baselines and insights

- Page: `/insights?program=N` (in the navigation as "Insights").
- APIs:
  - `GET /api/insights/baselines?program=N[&revision=R][&limit=2000]`
  - `GET /api/insights/cycle-times[?program=N]`

For every check (tool id + value name; limits = program limits merged over the tool type's defaults):
- Distributions on OK results, on NG results where this check failed, and on other NG results (kept apart: a part
  rejected for a missing clip says nothing about its edge). Each has count, min, p5, median, p95, max, plus a
  12-bin histogram on shared edges, with the limits drawn in.
- The current limits and a suggested limit per side, with the margin to the good side and to the rejected side.
  - With 3 or more rejects on a side and a clean separation: halfway between the weakest good parts and the closest
    rejects.
  - When they overlap: no suggestion. The view or the reference has to improve first.
  - With too few rejects: half a good-part spread beyond the weakest good part.
  - Fewer than 5 good parts: no suggestion. These are the original station's rules.
  - Each suggestion states its effect on the record (good parts it would reject, rejects it would pass).
- Red flags:
  - a good part within 10 % of a limit (the Studio's "near" scale; ids listed);
  - good and rejected ranges overlapping;
  - good parts outside the current limits (judged under an older revision);
  - a limit inside the normal good-part variation;
  - too few results.
- Cycle-time phases, median and p90: settings (changeover only), grab, identify, aim, process, evidence and cycle,
  with plain notes. Example: "the checks take only 20 % of the cycle".

Challenge results are excluded. Test-mode results are included: they are real parts measured with this program.

## AI interface

- `GET /api/ai/manifest`: conventions (auth cookie `clcv_user=name|role`, roles, 409 error shape, safety rule),
  every endpoint and workflows. The endpoints are grouped: station, look, test, results, insights, setup. Each
  endpoint lists its method, path, purpose, effect (read/write), least role, parameters and body.
  - A test proves every listed path is a real route (OpenAPI) and every path parameter is documented.
  - Another test proves every write endpoint refuses an operator.
- `GET /api/ai/program-report?number=N`: baselines, timing, findings (bad, then warn, then info), suggested changes
  with their effect on the record, identification readiness, and how to apply a change.
  - Suggestions are proposals only. Changing a program still goes through the Studio: draft, verify, approve
    (quality), activate.
- Writes stay behind the existing roles. The manifest grants nothing.

## Automatic program identification

`POST /api/identify` takes `{image_id}` (library) or `{result_id: <id> | "latest"}` (the stored evidence). It also
accepts `role`, `programs`, `include_drafts` (engineer) and `stop_score`. It stores nothing.

1. Candidates: every program with an active revision. Each program's locator is its first enabled pose-providing
   tool without a fixture, preferring the one most tools hang on.
2. Coarse: every locator runs on a reduced copy of the image (longest side 640 px; px per mm scaled, so the locate
   tool resamples its own template). They run in parallel on a 4-thread pool. Probes are cached per program content
   hash; pattern models are cached by the locate tool.
3. Fine: the best 3 are re-scored at full resolution, searched in a window around the coarse pose (or in their own
   ROI search area). Only full-resolution scores decide.
4. Confidence = score term × margin term.
   - Score term: absolute locator score, 0 at 0.5 and 1 at 0.9. It is absolute, not relative to each program's
     limit: a wrong program's weak locator passing just above its own low limit is not evidence.
   - Margin term: lead over the runner-up, full at 0.10.
   - Pass/fail-only locators (blob, code) count at most 0.5.
5. Colour variants share a shape, so their locators tie. Only then, and only for the tied candidates, the program's
   colour check runs as a tie-breaker. If exactly one passes, it wins (margin term 0.9).

The response gives best, confidence, margin, decided_by, every candidate (score, stage, pose, time), skipped
programs with a reason, `confident` (at least the station's minimum confidence), and a one-line text.

### Auto-select program on trigger (station setting)

- `GET` / `POST /api/identify/settings` with `{enabled, min_confidence, allow_in_production}`.
  - It is shown on the Insights page and needs the engineer role.
  - **OFF by default.**
  - **Refused in Production mode** unless `allow_in_production` is set. Setting it needs the quality role.
- On each trigger, auto-select identifies the part in the frame just grabbed:
  - **switched**: another program matches with at least `min_confidence` (default 0.6). That program is selected
    through the normal `load_program` path (approval state, signature integrity, readiness) and judges the part.
    - The frame is reused only when both programs use the same camera roles with identical settings and no aimed
      shots. Otherwise the new settings are written and the part is grabbed again.
  - **confirmed**: the current program is the best match.
  - **kept**: not confident, or the match cannot judge. The current program judges.
  - **refused**: Production without permission, or a setup trial is selected.
- Challenge parts never auto-select.
- The decision is stored with the result as a non-gating, report-only pseudo tool `_identify` (action, programs,
  confidence, margin, top candidates). It also adds `timings_ms["identify"]`. It never changes OK/NG by itself.
- Switches are audited (`station.program_select` by user `auto-select`). Setting changes are audited too
  (`station.auto_select`).
- Production note: the PLC normally selects the program. With auto-select allowed in Production, the result's
  program number and signature are the auto-selected program's.

### Measured on the 82 real captures (neo-assets/samples)

Six programs were built offline with the Auto-detect scanner from 2-3 good images of each recipe that has at least
2 good images. Every capture was then identified against all six. Ground truth is the recipe folder: the original
station's own recipe for that capture.

| Mode | Good images: top-1 | Confident (>= 0.6) and correct | Confident and wrong | Median time |
|---|---|---|---|---|
| Full resolution only | 30 / 40 | 28 | **0** | 1.68 s |
| Coarse 640 px + fine top-3 (default) | 30 / 40 | 28 | **0** | 1.68 s |
| 640 px only (no fine pass) | 28 / 40 | 28 | 7 | 0.31 s |
| 1280 px only | - | - | 5 | 0.78 s |

- On the 42 bad images (many are wrong-colour or untaught parts), the default mode is confident twice:
  - a Fender LH Forest Green panel (a recipe with no program) matched the Half Dome LH program;
  - one AUTO-77F1F12B67 bad image went to a sibling program on the colour tie-break.
- The first formula (score relative to each program's limit) gave 9 confident wrong answers. That led to the
  absolute score term above.
- Time: the auto-built programs use whole-frame locators (templates up to 1856 × 1016 px, ±10°). Identification
  costs about as much as the slowest locator at full resolution. With typical locators the cost is a few tens of
  ms per program; see LANE-REPORT.md for the synthetic measurement.
- The original station records no comparable per-capture resolution result in the samples, so the recipe folder is
  the reference.
