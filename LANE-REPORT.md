# LANE-REPORT - lane CAD (branch lane/cad)

Written 2026-11-21 20:13 (local time).

## Goal
Bring the original station's CAD and drawing capability into the new station as clean, fast, tested tools.

## Delivered
| Item | Where |
|---|---|
| Strict CAD model library: npz (allow_pickle=False, exactly vertices / faces / basis, numeric checks) + json (plain values, part-number identifiers, mesh_sha256 pin), per-process cache, LH/RH mirror-axis detection | clcvision/cad/model.py |
| Fast silhouette renderer (silhouette edges + flood fill, ~45 ms vs ~130 ms per triangle loop), projection, mirrored-twin pose | clcvision/cad/render.py |
| Teach-time 3D registration (GrabCut-seeded 360-view search + rigid least-squares refinement, edge refinement, pose-hint path) | clcvision/cad/register.py |
| Run-time 2D outline matcher (doubled-angle gradient FFT search, pyramid refinement, edge support + boundary contrast, visible-outline scoring) | clcvision/cad/match2d.py |
| Taught-view resources and prepared-model cache | clcvision/cad/views.py |
| locate.cad: part number / hand, score, contrast, hand margin, x / y / angle / scale, visible %, drawing outline and holes on the overlay; provides the fixture pose; hint / full / auto search; expected_part gives reason 21 (wrong part / hand) | clcvision/tools/cad_tools.py |
| inspect.silhouette: out_of_view_pct (judged first, reason 1), missing_pct (short shot), extra_pct (flash), largest missing region (%, mm2, x / y), iou, ignored_pct; drawing-seeded GrabCut; learned not-judged regions | clcvision/tools/cad_tools.py |
| Teach: locate.cad (view, twin views, pose hint, limits, refuses a poor fit) and inspect.silhouette (not-judged regions + numeric limits) | clcvision/cad/teach.py, engine/teach.py (+2 TEACHERS entries) |
| Registry: one import line in tools/__init__.py. Studio lists both tools automatically from the catalog (no front-end edit needed). | |
| Tests: 26 tests on real captures plus fixtures (2.4 MB: the RH drawing and 2 captures; the LH twin is generated at test time) | tests/test_cad_model.py, test_cad_locate.py, test_cad_silhouette.py, tests/fixtures/cad, clcvision/testing/cad.py |
| Guide for operators and engineers, with method, limits and proof numbers | docs/CAD.md |

## Proof (details in docs/CAD.md)
- **Location:** the hand matched the original's on all 14 Half Dome good captures. Our outline overlaps the original's polygon with IoU median 0.968 (0.976 on the 11 RH lying captures), and the centroid is off by a median of 32 px.
- **LH/RH:** also 8/8 on Half Dome bad captures and 9/9 on the other recipes.
- **Time per image (this PC):** cold full search median 1.48 s; with the taught pose hint median 231 ms. The original took 2-40 s.
- **Silhouette:** all RH goods pass. The synthetic 2.5 % corner cut was flagged on 3 of 4 images, at the cut. The miss happened because the cut fell inside a learned not-judged region. A part 25-33 % out of frame gives reason 1 (out of view), not a short shot.
- **Tests:** full suite 617 passed before the last guard change, then the CAD tests were re-run after it (see the commit log). The baseline was 592.

## Not done / limits (honest)
- **CAD-only teach:** on this cluttered bench (grey part on brown cabinets, white crate) it picks a wrong view. Teach now refuses rather than teaching garbage; a pose hint (resources cad.pose_hints, for example the original's cad_pose) or a plain backing is needed. A better segmentation (several GrabCut seeds, or an edge-based view score over more views) is the next step.
- **Hand discrimination:** it relies on the same face being presented as at teach. A turned-over mirror part has the same outline.
- **Fixtures across hands:** Pose2D cannot mirror, so fixtured tools taught on RH do not mirror onto LH. Use one program per hand, or expected_part.
- **inspect.silhouette speed:** about 136 ms. GrabCut dominates even at 240 px work size, so it is over the 50 ms check-tool budget. On this background ~9 % of the outline is learned as not judged.
- **Auto-detect proposals:** not added (not simple: they need a CAD library choice and an ROI). The original's mounting-hole landmark solver and clip-tower site checks were not ported. Holes are drawn on the overlay only.
