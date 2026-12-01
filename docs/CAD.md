# CAD / drawing tools: locate.cad and inspect.silhouette

These tools bring the original station's (Neo) CAD capability into the new station. The station lines the
customer's drawing up with the part in the picture. It tells a left-hand part from a right-hand part, draws the
drawing on the result image and checks the part's outline against the drawing for short shots and flash.

| Tool | What it answers | Category |
|---|---|---|
| **locate.cad** | Which drawing is this (part number, LH / RH)? Where is it (x, y, angle, scale)? It gives the part position to the other tools (fixture). | locate |
| **inspect.silhouette** | Is material missing at the edge (short shot)? Is there material outside the drawing (flash)? Is the part fully in view? | defect |

## Operator guide

### What you see
* **Green / red outline:** the drawing, placed where the station found the part. Its label is the part number,
  the hand and the score, for example "PT01356769 RH 0.83". Green means the part passes and red means it fails.
* **Small circles:** the mounting holes of the drawing.
* **Silhouette check:** the blue outline is the drawing, and orange areas are differences. A dot labelled
  "missing 3.2 %" marks the biggest missing region.

### Reasons you may see
| Tool | Reason | Meaning | What to do |
|---|---|---|---|
| locate.cad | 1 score out of limits | The drawing does not fit the part well. The part may be missing, it may be another part or it may be badly seated. | Reseat the part and check the lighting. |
| locate.cad | 2 contrast out of limits | The outline lies on the background, not on the part. | Check that the part is in view and seated. |
| locate.cad | 3 hand margin out of limits | Left and right hand look too alike in this picture. | Check the part number on the part. |
| locate.cad | 21 wrong part or wrong hand | The part found is not the expected part number. | Take the part out. |
| locate.cad | 94 not taught | The tool has no taught drawing view. | Teach the tool (see below). |
| inspect.silhouette | 1 out_of_view_pct | The part is partly out of the picture. This is *not* counted as a short shot. | Reseat the part or check the camera aim. |
| inspect.silhouette | 2 missing_pct / 4 largest_missing_pct | Short shot: material is missing at the edge. | Check the moulding and keep the part for quality. |
| inspect.silhouette | 3 extra_pct | Flash or foreign material on the edge. | Check the moulding. |
| inspect.silhouette | 22 no CAD locator | The fixture is not a taught locate.cad tool. | Fix the program (engineer). |

### Teaching (Studio, tool, Teach)
1. Put the part's drawing (<part>.npz + <part>.json) in the CAD folder (see the engineer section). For handed
   parts, put both hands there.
2. **locate.cad:** draw the ROI round the whole part on the first OK image and set part_numbers to the drawings
   to look for (for example the LH and RH numbers). Set expected_part to the part on the OK images. That is the
   part that must be found in production (leave it empty to accept any of the drawings). Then press Teach with
   3 or more OK images. Teach first lines up the drawing in 3D. This takes about 10-20 s once. Teach then
   learns where OK parts lie (the pose hint) and the score limits. Check the report: "pose_from", "fit" and the
   found hands.
3. **inspect.silhouette:** set the fixture to the locate.cad tool, then press Teach with the same OK images.
   The upper limits for missing, flash and largest region come from the OK images.

## Engineer guide

### Files and resources
* CAD folder: resources.cad.library, else the environment variable CLCV_CAD_DIR, else <data dir>/cad_models.
  Each drawing is <part>.npz (exactly three numeric arrays: vertices N x 3 float in mm, faces M x 3 int, basis
  3 x 3) plus <part>.json (part_number, hand LH / RH, revision, mesh_sha256, mounting_holes [{id, center [x,y,z],
  radius}]). An optional cad_feature_sites.json (Neo format) adds named sites. Loading is strict. Archives open
  with allow_pickle=False, any other key or a non-numeric array is refused, metadata must be plain numbers and
  text, and part numbers must be plain identifiers (no paths). The mesh checksum must match mesh_sha256: a
  changed drawing is refused instead of silently moving every taught position. The Neo cad_part_models export
  loads as is.
* Program resources:
  * cad: {library?, part_numbers: [...], pose_hints?: {part: {rvec, tvec, f}}}. A pose hint, for example the Neo
    recorded cad_pose, skips the 3D view search at teach.
  * cad_views.<tool id>: written by teach. It holds image_size, px_per_mm, taught_part and views [{part_number,
    hand, pose {rvec, tvec, f}, outline [[x, y]...], ref [x, y], holes [[x, y]...]}], plus hint {x, y,
    angle_deg, scale}. Everything is plain numbers, so the program signature covers it.

### How locate.cad works
1. **Teach, 3D, once** (clcvision/cad/register.py, cad/teach.py). The part is segmented inside the ROI with
   GrabCut. Its outline is compared with the drawing's outline from 360 evenly spread viewing directions
   (moment-normalised 64 x 64 silhouettes, the original station's outline_locator idea). Each candidate view is
   pulled onto the segmentation by least squares on a distance transform: the drawing's silhouette boundary
   points are tied to 3D vertices, so the residual is smooth in the 6 pose parameters. The segmentation can
   leak into background of a similar colour, so the candidates are ranked by the run-time measure itself (edge
   support of the projected outline). The best two are then pulled onto real image edges near the outline.
   With a pose hint, the search is replaced by the hint and its edge-refined version.
2. **Views.** Teach renders the taught part's outline (filled outer silhouette, through-holes filled) with a
   silhouette-edge renderer. That renderer draws the mesh edges whose two triangles face opposite ways, then
   flood-fills the outside: 94 k triangles take about 45 ms, where a triangle loop takes 130 ms. For a
   mirror-image twin (the LH / RH meshes differ by one negated model axis, which teach detects), teach uses the
   pose R' = Fx R D, t' = Fx t. That pose renders the twin as the exact mirror image of the taught outline,
   which is how the other hand looks in the same presentation.
3. **Run time, 2D** (clcvision/cad/match2d.py). A shape-based matcher searches the stored outlines:
   * Gradients come from the colour channel with the strongest edge.
   * Polarity-free orientation agreement: cos(2 x angle difference), weighted by edge strength. This is linear
     in a doubled-angle field, so the exhaustive coarse search is one FFT correlation per (angle, scale) on a
     pyramid level where the part is about 60 px across.
   * Pattern-search refinement then runs down to half resolution.
   * Verification gives edge support (score) and boundary contrast (the Lab step across the outline, which
     rejects cabinet-door edges).
   * The hand is the best-ranking drawing, and hand_margin is its lead over the other drawing.
   With search = auto, the tool first searches round the taught pose hint (+/- hint_margin_px, +/-
   hint_angle_deg, +/-4 % scale). If that fails the score limit, it searches the whole image (or the ROI) over
   +/- angle_range_deg and scale_min..scale_max.
4. **Fixture pose:** Pose2D(x_px, y_px, angle, px_per_mm x scale). The part frame origin is the centroid of the
   taught outline on the master image, and its axes are the image axes at teach. Fixtured tools follow
   position, rotation and scale. A mirror cannot be expressed by a 2D pose, so tools taught on an RH part do
   not mirror onto an LH part. Use one program per hand, or expected_part to reject the other hand.

### Values added on 2026-11-25 (lane STABLE)

* **locate.cad pose_margin**: the score lead of the chosen pose over the second-best pose found by the multi-start refinement. A small value means two poses fit almost equally (the part's outline does not fix its position well from this view). **alt_x_px / alt_y_px / alt_angle_deg / alt_scale** give that second pose. The locator refines several starting poses in a fixed order plus the taught pose; when two fit within a small margin, the taught pose is kept, so near-identical pictures give the same pose.
* **inspect.silhouette largest_extra_pct**: the largest single region of extra material (flash), in % of the part's area, next to the total extra_pct. Use it to catch one flash blob that the total would hide.
* **inspect.silhouette local_align** (option, default off): re-fit the drawing's pose locally against the part's outline before measuring. On the real arch panel it did not make the measurement steadier (the scatter comes from separating a dark part from a dark background), so it is off.
* **One-click builder**: if the teaching rounds show two poses fitting about equally, the outline limits are learned over both poses, or the check is marked "Position not unique here" and left out - never a limit the other pose would break.

### How inspect.silhouette works
The drawing outline of the part number found by the locator is placed by the locator pose. In a band round it,
the part is segmented with a colour model learned on the same image. The model is a 16-level BGR histogram of
the inside of the drawing (eroded) against a ring just outside it, so paint colour and lighting need no
re-teach. Components touching the part core are kept and holes are filled: labels, holes and clips inside the
part are not "missing", and a short shot starts at the edge. Next comes a tolerance band (tolerance_mm, at
least min_tolerance_px) along the drawing outline, where nothing is judged.
* missing = drawing without material and extra = material outside the drawing (within band_mm). Both are
  given in % of the visible drawing area, and specks under min_region_px are ignored.
* The largest missing region is reported with its area (% and mm2) and its image position.
* out_of_view_pct is the share of the drawing outside the image. It is judged first (reason 1). Only the
  visible part is compared, so a part partly out of frame is never reported as a short shot.
The check works at work_px (default 520 px for the part's longer side) and takes about 15-40 ms.

### Limits of the method (read before relying on it)
* Hand discrimination assumes the part shows the same face to the camera as on the taught images. A nest
  presents parts that way. A mirror-image part turned over has the same outline: add a check on a one-sided
  feature (a clip tower) if parts can arrive upside down.
* The run-time search covers rotation in the image plane and scale. A part tilted strongly out of the taught
  view (for example standing upright instead of lying) still gets located, but with lower score and a looser
  outline. Teach a separate tool or program for each presentation.
* Teach without a pose hint relies on GrabCut seeded by the ROI. Draw the ROI tightly round the part. If the
  report shows a low "fit", give a pose hint or re-teach on a cleaner image.

### Taught good-part outline (lane FLASH, 2026-11-26)

The drawing and the real part differ all round (No.102: a 6-7 % band of "extra" and a 2-4 % largest extra region on
the GOOD part), so the drawing compare needs loose limits and a 110 x 70 px moulding flash passed it. Like a
Keyence-class station, inspect.silhouette now also judges flash and short shots against the GOOD PART:

- **Teaching** (Studio Teach of the tool, the program builder's rounds, Studio **Teach outline** = POST
  `/api/studio/programs/{n}/teach-outline`, engineer+, audited `program.outline_taught`): every good picture's
  silhouette (the same segmentation as the drawing compare) is mapped into the CAD locator's part frame (mm), lined up
  with the others (robust edge fit - similarity, truncated so a blob does not pull it) and stacked into an occupancy
  map. Stored in `resources["good_outline"][tool id][part number]` as three polygon sets in part mm: `mean` (material
  on at least half the pictures; used to line the reference up), `envelope` (material on at least one good picture;
  from 80 pictures on, on at least 2.5 %) and `core` (material on all). About 300 points each, ~15 KB of JSON; the
  program signature (SHA-256 of the program) covers it.
- **Run**: the mean outline is placed with the locator's pose and lined up with this part's silhouette (this absorbs
  the locator's scale / angle jitter - No.102 jumps between two poses 1.3 deg and 1.3 % apart); then extra material
  outside the envelope (+ `good_band_mm`) and missing material inside the core (- `good_band_mm`), after an opening
  of `good_open_px`, give `flash_mm2 / flash_px / flash_x_px / flash_y_px / flash_where` and the same for `short_*`,
  plus `good_fit_mm`. Boxes on the result picture; the message speaks plain words: *Extra material (flash?) 412 mm2
  at the lower edge, allowed up to 189 mm2* (reason 15 "Against the good part") / *Material missing (short shot?) ...*
  (reason 16); a drawing-compare failure in the same check keeps its own reason code. About 10-18 ms
  per check at No.102's size on a busy PC (the segmentation itself is ~200 ms). Without a taught outline the tool
  works exactly as before; the drawing values are computed the same way in both cases.
- **Limits** (`auto_limits.good_outline_limits`): every teaching picture is compared with the outline learned from
  the others (leave-one-out, the run's own code); limit = worst x 1.5 + max(0.2 % of the part's area, 20 mm2). From 10
  pictures on, the single worst is treated as a one-off (its picture is in the envelope now) and the limit rests on the
  second worst. "Set limits from good results" leaves these two limits alone (a taught picture always reads 0).
- **Builder**: with 2+ rounds the outline check learns its good outline; when the locator's position is not unique the
  check is no longer left out - its drawing values get wide limits (worst round + 10 points: wrong part, big shape
  errors) and the good-part compare does the fine work.
- **Limits of the method**: it sees what the segmentation sees. Dark-on-dark edges (No.102's right side against the
  dark rail) show no flash at all; a flash that sticks out further than `band_mm` (25 mm) beyond the drawing can be cut
  off as background by the segmentation and vanish (also for the drawing compare); a shadow taken for part on one good
  picture reads like a flash until that picture is taught (No.102: 316 mm2 once in 37 pictures).
  Offline proof on No.102's 37 good results: lane-flash/REPORT.md.

## Proof on the original station's samples (neo-assets/samples, 2026-11-21)
The scripts are in the lane's scratch folder and are not committed. The numbers below come from them.
* Program: locate.cad (part_numbers PT01356769 RH and PT01356768 LH, ROI round the part on the first image) plus
  inspect.silhouette fixtured on it, px_per_mm 1. Taught on 6 Half Dome good RH captures. The pose hint is the
  original's recorded cad_pose of the first capture.
* **Location vs the original's recorded pose** (Half Dome good, 14 captures): the hand matched the original 14/14
  (12 RH lying, 2 LH mirrored, 1 LH standing upright). Overlap (IoU) of our drawing outline with the original's
  part polygon: median 0.968 (range 0.841-0.983). For the 11 RH lying captures: median 0.976, minimum 0.908.
  Centroid offset: median 32 px on 1920 px frames. The upright capture (another 3D view) still located: IoU
  0.84, angle about 60 deg.
* **LH / RH:** Half Dome bad captures where the original recorded a hand: 8/8 agree. The other recipes (Glacier
  White, Fender, AUTO-*): 9/9 agree. The hand margin is median 0.33 on goods (0.15 minimum).
* **Time per image** (1920 x 1080 BGR, this PC): cold full search (+/-180 deg, 0.9-1.1 scale, both hands) median
  1.48 s (1.26-1.62). With the taught pose hint: median 231 ms (199-307 when the part is where it was taught).
  The original recorded 2-40 s for its registration. Teach: 12 s with a pose hint, about 20 s CAD-only.
* **Silhouette** (taught on the same 6 RH goods; about 9 % of the outline learned as not judged):
  * Every RH good passes.
  * Synthetic short shot (2.4-2.5 % of the part cut off at the far corner, painted over with background):
    flagged on 3 of 4 images, with the largest missing region 40-90 px from the cut.
  * The miss (65e7f82b) gave 0.16 % missing: the cut fell where teach had learned "not judged" area.
  * Partial view (part moved 25-33 % out of frame): the locator still finds it (visible_pct 75-79), and the
    silhouette check reports reason 1, out_of_view_pct 12-16 % - not a short shot.
  * The LH goods fail the silhouette check (12-16 % missing) because the not-judged regions were taught on RH
    images only. Teach the silhouette with OK images of every hand.
  * The Half Dome "bad" captures are clip / registration failures, not mould defects, so the silhouette check
    is not expected to reject them.
* **CAD-only teach (no pose hint)** on this bench: GrabCut leaks into the brown cabinet behind the grey part, so
  the view search picked a wrong view (fit 0.63). Teach now refuses this case (median OK score < 0.6, or the
  part found outside the ROI) instead of teaching a wrong view. Give a pose hint, or teach on a plain matt
  background.


### Qualify left/right and orientation on new CAD programs

CAD is optional. For image-only teaching, use **Inspect → Program** with the
orientation view check on. The instructions below apply only when you choose
**Build from CAD**. Confirm the part number and visible face if Identify cannot
distinguish the two.
The full builder finds resolved mounting holes on the overview: at least three
well-separated, non-collinear sites must agree with the same pose. It uses them
before placing inspection windows or moving the camera for close-ups. A nearby
pose correction is allowed, but independent searches that slide each hole to
a different feature are not. An equally plausible reflected or rotated pattern,
too little geometry, or a turn outside the taught ±12° presentation cannot pass.
A fresh matching Data Matrix is a separate requirement, even if the physical
orientation passes. Neither check can be switched off in Review.

In **Program Studio → Regression**:

1. Add good captures at different legitimate placements (at least 8 image
   pixels of displacement or 3° of rotation between two passing positions).
   Include other good units and the extremes of the actual fixture tolerance.
2. Add separate physical captures of the opposite hand and the wrong
   orientation/face. Mark them NG, select **Opposite hand** and **Wrong
   orientation**, respectively, save and run **Verify (formal)**. The
   orientation check must cause each rejection; an unreadable label or missing
   image does not count. Duplicate images do not count as distinct challenges.
3. Keep a normal-pose, bad or unreadable label challenge for the independent
   label gate. Check the other defect requirements separately.

If the opposite hand can pass the same hole pattern, expose more distinctive
holes or molded geometry with a better overview or a keyed fixture before
releasing the program. A visual check cannot distinguish physical features
hidden from the camera. Existing recipes are not silently retaught or approved;
their actual orientation tolerance must be qualified with physical samples.
