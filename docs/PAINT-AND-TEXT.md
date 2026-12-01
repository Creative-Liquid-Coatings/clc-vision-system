# Paint identification and label text (lane PAINT-OCR, 2026-11-21)

Two tools ported from the original station's ideas (not its code) into the new station:

| Tool | Module | What it answers |
|---|---|---|
| `color.paint` | clcvision/tools/paint.py (+ engine/teach_paint.py, web/routes/paints.py) | Which named paint is this part, how sure, and is it the one it must be? |
| `text.read` | clcvision/tools/text.py | What does the printed label say (dates, times, lot text), and is it in the expected form? |

Both register through `clcvision/tools/__init__.py` (one import line). `color.paint` teaching is one line in `engine/teach.py`.

## 1. Paint catalogue

A catalogue entry: `name`, `code`, `kind` (paint | substrate), `refs` (one or more L\*a\*b\* colours), `tolerance` (dE00), `display_hex`, `taught`, `n`, `source`.

* **Where it lives.** The station keeps one shared, editable file: `<data dir>/paints/catalogue.json`
  (served by `GET/PUT /api/paints`; until it is first saved it holds the original station's nine paints as
  untaught swatches). Programs carry their own copy in `resources["paints"]`, so an approved program never changes
  when the shared file is edited (the program signature covers the copy). Studio copies the shared catalogue in.
* **The original nine.** 1AW Midnight, 2AW Glacier White, 2AS High Gloss Black, 5AW Forest Green, A7E Esker Silver,
  9AW Launch Green, A9E Half Dome, L8E Catalina Blue, V9G Borealis Purple (from quick_inspection.DEFAULT_COLOR_CATALOG).
  Their swatches are display colours, not camera colours: on the real captures none of them matches (section 4).
* **Teaching.** From OK images (Studio teach on a `color.paint` tool whose `expected` names the paint) or from one measured
  patch (`POST /api/paints/teach` with an image and a box; `/api/paints/measure` only measures). Tolerance =
  max(4, 1.5 x spread + 2) dE00, at most 20, where spread = largest dE00 of a taught colour from their mean. At most six
  refs are kept (medoid + farthest-point picks) so several lighting/exposure states survive. Teaching warns when another
  entry is closer than tolerance + margin ("parts may be reported as ambiguous") and lists entries still untaught.
* **Bare plastic.** Teach it as an entry of kind `substrate` (e.g. "Bare plastic"). Spots nearest to a substrate entry
  never vote for a paint; a part that shows only substrate is reported "bare plastic" (NG 24 in must_be).

## 2. color.paint

1. **Spots.** `spots` = x, y pairs in part mm (through the fixture, like every ROI) with `spot_radius_mm`; empty = a
   `grid` x `grid` split of the ROI.
2. **Usable pixels per spot.** Dropped: clipped pixels (any channel >= `glare_level`, default 250), very dark pixels, and
   specular highlights (L\* above the spot median by max(6, 3 robust sigma) AND less chroma than the median). A spot with
   fewer than 12 usable pixels is skipped; no usable spot at all is ERROR 22.
3. **Light correction (optional).** `white_roi` = a matt white / grey patch in the same picture ([cx, cy, w, h] part mm;
   label paper, a white tile). Teach records its colour in `white_lab`; at run time per-channel gains in linear light
   bring the patch back to that colour (von Kries) and the same gains are applied to the paint pixels. An overexposed
   (>30 % clipped), too dark or missing patch is ERROR 26 - never silently skipped.
4. **Robust colour.** Median L\*a\*b\* per spot; substrate spots set aside; median over the paint spots.
5. **Nearest paint.** CIEDE2000 to every ref of every paint (`lightness_weight` = kL; 2 makes lightness count half).
   `margin` = dE00(second) - dE00(best). `confidence` = posterior share of the best paint (Gaussian likelihood, sigma =
   tolerance / 2, so a close runner-up shares the probability) x `agreement` (share of paint spots that name the same paint).
6. **Decision.** identified when dE00 <= tolerance of that paint, margin >= `min_margin` (2), confidence >= `min_confidence` (0.6)
   and at least `min_spots` spots agree; else **unknown** (NG 20) or **ambiguous** (NG 23).
   `check = must_be`: NG 21 when identified but not `expected` (name or code; empty = any known paint).
   `check = report`: never NG on the paint; values only (measurement ERRORs still show).
7. **Label cross-check.** `label_tool` = an earlier code.read / text.read. Its text is searched for a catalogue paint code as
   a separate word, or with `label_regex` (group 1 = code, case-insensitive; for packed Data Matrix payloads). A code that
   differs from the identified paint is NG 25. By default a label without a recognisable code is not a failure
   (`label_code` empty); set `require_label_match` for the gated workflow in section 6.

Values: de, margin, confidence, agreement, spots_used, bare_spots, glare_pct, L, a, b, white_gain; paint, code, second,
label_code, decision. Time per run: 3-4 ms on 1920 x 1080 with two spots (median 3.8 ms on the real captures).

## 3. text.read

Pipeline (all views in ONE Tesseract call):

1. **Crop** to the ROI (aimed close-up or fixtured ROI).
2. **Regions.** `search = roi`: the ROI is one block; its text-line angle comes from the row-profile contrast of the print
   (coarse 3 deg, fine 0.5 deg) and the crop is deskewed. `search = labels`: paper labels are found on a 1/4-size Otsu
   mask; a blob that fills its minimum-area rectangle is one label; an X of crossed labels is split by turning the blob
   in 5 deg steps and keeping the widest straight bands, accepted largest first only when 40 % of a band is paper not
   yet covered by an accepted label.
3. **Orientation.** Each region is turned upright along its long side / text line; `orientation = auto` reads 0 and 180 deg
   (and 90/270 when the line angle is unclear), `upright` reads as seen, `all` reads 0/90/180/270.
4. **Clean-up.** Median (paper grain), upscale so capitals are ~`char_height_px` (32) tall (char height measured from the
   print's connected components, 12-70 % of the patch height), CLAHE, adaptive threshold, speck removal, white border.
   Without the grain/speck steps the grey labels came out covered in noise and OCR took 2 s instead of 0.3 s.
5. **OCR.** Views stacked with white gaps -> `tesseract stdin stdout --psm 6 -l eng [-c tessedit_char_whitelist=..] tsv`
   through subprocess with `timeout_s` (5 s). Words are assigned back to their view by their box. Missing Tesseract,
   non-zero exit or timeout = ERROR 22. Nothing is cached.
6. **Per region** the reading that matches `pattern` wins, else the more confident one.
7. **Pattern** any | date (m/d/yyyy, real calendar date) | time (h:mm[:ss] AM/PM) | date_time | regex (searched with and
   without spaces). **latest** = newest date-time over all labels; **latest_complete** = "no" when a label gave no date
   (the newest may be hidden) or a same-day label has no time.

Charset presets: any, dates (0-9 / : A P M), digits, alnum, label; `allow` overrides. Reasons: 20 no text, 21 not in the
expected form, 22 OCR unavailable / failed / timeout (ERROR), 23 no label in the ROI. `presence = if_present` makes "no text"
OK (label tours).

**Aimed close-ups.** Exactly like code.read: give text.read the aimed camera role (`CameraRole(role="zoom", aim=AimSpec(target_tool="find", ...))`)
whose target is a `code.find` (kinds = labels) on the overview; the executor runs the target first, the runtime aims and grabs
the close-up, and text.read reads it. No close-up = ERROR, never a pass (tests/test_text_read.py). Caveat: code.find
(kinds = labels) does not recognise the crossed-sticker X as a label (it is not a rectangle); aim such a spot from a
fixtured position or code.find kinds = any.

## 4. Measured on real data

Offline evaluation: `python scripts/paint_ocr_eval.py` (read-only). The original's recorded paint spots
(`advanced_inspection_json.color.regions_pct`) stand in for fixtured spots so both stations measure the same pixels.

* **Half Dome recipe, 14 good captures, leave-one-out** (taught from the other 13): **13/14 Half Dome**, conf 0.99-1.00,
  margin 13-17 dE00. The miss is the over-exposed capture 72559abf (L\* 81 vs 57-61): reported **unknown**, not another
  paint. The original named all 14 A9E with confidence 0.55-0.69, measured on the moulded body beside the label.
* **Nominal swatches only** (nothing taught): 14/14 **unknown** - camera colour is not spec colour; teach first.
* **Forest Green (5AW) capture a6850ac1**: its spots are neutral grey (L\* 36.8, a\* 1.0, b\* 0.3) and only 1.0 dE00 from the
  two Half Dome LH captures. Taught side by side, teach warns and all three come out **ambiguous** (conf 0.00-0.53).
  These captures cannot tell Forest Green from Half Dome; the original's 5AW call (conf 0.67) came from white-balancing
  on label paper, not from visible green.
* **Lighting robustness** (Half Dome taught from the 11 standard RH captures, tolerance 5.4 dE00): brightness -20 % /
  +20 %, cooler and warmer light (linear gains 1.15 / 0.87) -> plain 11/11 still named but max dE00 5.1 / 4.0 / 5.3 / 5.0
  (right at the tolerance); with a reference patch (matt wood drawer in the same frame) max dE00 1.0 / 0.9 / 0.6 / 0.6.
  The white filter at the bottom of these frames is 38-75 % clipped and is refused as a reference.
* **Black arch panel close-up** (black-label-z14000.png): 3 labels found (two crossed and half covered); top label read
  "9/8/2026 9:08:23PM" -> latest **9/8/2026 9:08:23 PM**, latest_complete **no** (the bottom label's date is covered).
  Time per read 450-480 ms, of which the single Tesseract call is 300-390 ms and label finding ~25 ms.

## 5. Limits and next steps

* Real paint identification needs spots on painted surface and a matt reference patch in the frame; the available
  captures show mostly bare or overspray-thin plastic. Teach every paint on the station camera before relying on it.
* Tesseract costs ~0.2 s per process start; one call per tool run. If a station needs several text tools per cycle,
  combine them into one ROI or accept ~0.3 s each.
* The `dates` allow-list makes Tesseract force CLC into digits/APM (harmless junk); use `label` when other text matters.

## 6. V2 requirement: independent label-to-edge paint verification

For an inspection recipe that requires paint verification, a readable label is not sufficient. Require the paint
measured on the part to independently match the paint code from the same part's label. Thin overspray is supporting
evidence only at explicitly taught sites. If it cannot distinguish the required paint from substrate and likely
substitutes, require a painted face, another view or a separate qualified measurement; do not accept on the label alone.

- **Overview and sites:** Locate the part and verify the label. Scan the full *visible* perimeter inside the fixtured
  contour for candidate bands. Teach representative regions on known-good parts: begin with the outer top lip and label-side
  mounting flange; consider the long lower flange as a secondary site. Exclude the background, mounting holes, clips,
  label material, shadows, clipped glare and known substrate. Review each ROI overlay and teach substrate separately.
- **Optical close-up:** If the overview cannot support a verdict, aim once at the best taught site. Save the overview pose
  before moving. Verify lens/pose read-back **and** capture a fresh, optically settled image before measuring. Use a fixed
  fixture and controlled lighting with a taught matte neutral reference in view. Validate the minimum agreeing sites,
  matching tolerance and runner-up separation from independent good, wrong-color and bare/low-coverage samples.
- **Decision:** Configure `color.paint` as a gating tool in `must_be` mode with `require_label_match: true`, an
  upstream `label_tool` and the recipe's approved decoding rule. The strict option requires a successful label tool,
  an actual paint code, a taught reference and the full configured minimum number of agreeing spots. A confirmed mismatch
  is NG; missing, unreadable, insufficient or ambiguous evidence must not pass. Do not use nominal display swatches as
  production references. Existing recipes retain their previous behavior until they opt in.
- **Return and timing:** Restore the overview in the cleanup path, including on timeout or failed evaluation, and verify
  the return in pixels against part landmarks, not only motor read-back. Qualify the pixel tolerance against the recipe's
  tightest ROI. The complete cycle target is **under 6 s** including overview, label, motion, settle, capture, paint decision,
  return and required durable evidence. Keep the close-up budget bounded; if time or return verification fails, report the
  issue and do not publish a pass. If one optical round trip cannot fit the complete budget, use a dedicated fixed
  close-up camera or change the fixture before qualifying the recipe.
- **Traceability:** Record observed label code, paint/site and reference revision, usable and rejected pixels, dE00,
  margin, verdict, camera and image identifiers, requested and measured poses, alignment error and stage timings.

### Bench observations (Mac, Test mode)

A manually traced 5–26 px inward band on the 1920×1080 overview covered **69,300 pixels** across five visible perimeter
zones. The image showed a glossy dark top lip and a reflective strip near the label-side mount. The lower flange was
darker but had more diffuse variation, and the right rim and inner return included bright narrow reflections and
mixed surfaces. These are candidate sites, not evidence that the measured paint is Midnight. Warm lighting, unknown
substrate, reflections and no approved master prevent an independent color verdict from these images.

Five single-site optical round trips with image-settle checks took **4.03–5.59 s** (median **4.49 s**).
Read-back returned to the original pan/tilt/zoom on all five; phase correlation of the same 1070×740 overview area
estimated **0.35–2.39 px** residual translation. This is bench evidence, not a production repeatability guarantee.
The timing excludes integrated label parsing, paint judgment and inspection-record persistence. A four-to-six-second
mechanical round trip leaves limited time for everything else; avoid a multi-stop optical sweep on every inspection.

### Corner overspray and part rotation

Teach the label-side mounting corner in the part's coordinate frame, not at a screen coordinate. For parts with consistent
landmarks, select the pattern locator's `keypoints` method and mask the template to the part, excluding movable labels
and background. A rejected alignment prevents dependent paint tools from measuring. The selected corner must still be
visible, in frame, and resolved; a rotation in the image cannot recover a hidden surface.

Use `color.paint` with `check: measure` and **report only** to commission a patch without a qualified catalogue. It
records L*a*b*, usable pixels, rejected glare and, when available, the paint code from a successful label read. It does
not identify the physical paint, even if the label names it. Keep the upper lip as a separate supporting measurement,
not an average with the corner. Promote a site to a gating match only after checking approved paint and substrate
references in the same lighting and camera geometry.

### Mixed parts and moving labels

Qualify the overview on both physical part designs, including their maximum footprint and allowed placement
variation. Select geometry/checks by part identity, not by paint, and allow all approved color variants per part.
Find label candidates within the located part's surface rather than fixed screen coordinates. Keep candidate
detection separate from verification: confirm the intended label by expected part/paint fields or payload;
secondary stickers, clips and unreadable candidates cannot satisfy the identity gate. Aim one close-up at the
best candidate when resolution is insufficient, retaining the complete overview for other checks. Qualify
both part designs with alternate label positions/orientations, multiple stickers, missing/wrong labels,
and representative color variants; inspect any surfaces not visible in the overview from a separate view.
