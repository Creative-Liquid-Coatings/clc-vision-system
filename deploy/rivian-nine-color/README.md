# Rivian three-part, nine-color station drafts

These are nine **uncommissioned draft recipes** for one inspection cycle containing a left-hand piece, a right-hand piece, and a center piece. One recipe expects the same paint on all three pieces. Confirm that fixture rule before teaching. The program numbers are 701–709; the installer refuses to overwrite an existing number.

| Program | Rivian code | Color |
| --- | --- | --- |
| 701 | 1AW | Midnight |
| 702 | 2AW | Glacier White |
| 703 | 2AS | High Gloss Black |
| 704 | 5AW | Forest Green |
| 705 | A7E | Esker Silver |
| 706 | 9AW | Launch Green |
| 707 | A9E | Half Dome |
| 708 | L8E | Catalina Blue |
| 709 | V9G | Borealis Purple |

Each recipe has 18 separate, enabled verdict checks: image quality; presence, identity and position of each of the three pieces; two individual clips and two individual label-code reads on the left and right pieces; left and right label text and hand; paint identity on each of the three pieces; and a separate overspray check beyond the paint boundary for each piece. All checks are declared required. A good result requires each required check to return OK. A missed image or untaught paint produces **Not evaluated**.

The original paint swatches are included for identification on the screen. They are **not camera references**. Every color must be taught from this station's camera and lighting. The overspray checks use that same taught color code; they cannot use an unrelated color sample. Every inspection region is deliberately unset until a real image from the new PC defines it. There are no approved programs or accepted production thresholds in this bundle.

## New PC installation

1. Install the matching vision-system source and confirm the app starts. Bind the actual camera serial to the `main` role and establish stable lighting, exposure, focus and image scale. If multiple cameras are needed, remap the roles and retest all recipes.
2. From the repository on the new PC, preview the bundle: `python scripts/import_rivian_nine_color.py`. To install the nine drafts into that PC's vision data folder, run `python scripts/import_rivian_nine_color.py --apply --data "<vision data folder>"`. No draft is activated. Stop if program numbers 701–709 already contain other work.
3. Capture several known-good examples of **each color and each of the three pieces**, under normal fixture and lighting variation. Capture the actual left and right label layouts and part numbers. Mark the three locating regions; mark each individual clip, each label, each clean paint patch, and each **forbidden** overspray edge. Keep the overspray region off the normally painted surface. Teach camera geometry and all locators before teaching dependent regions.
4. Teach the nine paint entries in the shared station catalogue using at least three real images per paint. Check that similar dark, gray and green colors separate with margin under normal light changes. Run `python scripts/sync_rivian_nine_color_paints.py --data "<vision data folder>"` to check readiness, then repeat with `--apply` to copy the same taught catalogue into all nine drafts. The copy stops if colors overlap or a draft is no longer editable. Program copies are frozen at approval. Teach the overspray area limit from clean edge examples and examples with real overspray. Its starting zero-percent limit is a strict placeholder, not an accepted production tolerance.
5. Set each label code's expected format and pattern from actual labels. Set the left and right text expectations to the real part numbers and hand. Confirm the code content and printed text agree for the same piece. If color is printed in the code, enable a verified label-to-paint cross-check. If labels do not print LH/RH, replace that placeholder expectation with the corresponding confirmed part-number check.
6. Build a regression set with known-good three-piece cycles and **isolated** bad examples: wrong or missing left/right/center piece; each of the four clips missing separately; each label code unreadable or wrong; each printed label wrong; one wrong-color piece at a time; and overspray on one edge at a time. Test blurred, dark and overexposed images separately: they must be **Not evaluated**, never pass. Verify all nine recipes, have independent Quality approval, and only then activate the required recipe and test the PLC trigger and pass/fail behavior on the actual cell.

The full program contract protects the individual checks from being disabled, converted to report-only, or removed while editing. Verification requires each part-defect check to reject an isolated bad example. Image quality is required on every good run but is tested as an imaging fault rather than as a defective part.
