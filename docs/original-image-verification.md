# Original image verification

Use **Fiber Verification** in the sidebar. **Balanced** is the default.
**Lenient** lowers the evidence needed for automatic eligibility, and
**Strict** raises it. With the default advanced values, the presets require
4% contrast and 60% supported stations in Balanced, 2.5% and 45% in Lenient,
and 6% and 75% in Strict. The score thresholds for eligibility are 70, 62,
and 78, respectively. Coherent faint traces can stay in review.

Open **Original Image Verification** to see the advanced controls. Changes
reevaluate the retained masks and centerlines on the current original.
**Reset verification defaults** restores the preset and advanced values.
Saved labels and corrected centerlines persist when these settings change.

| Setting | Default | Effect |
| --- | --- | --- |
| Enable original image verification | On | Apply the original-pixel eligibility gate |
| Expected contrast polarity | Match thresholding | Look for dark or bright traces. The app's thresholding defaults to dark |
| Minimum local contrast | 0.04 | Require 4% signed contrast for high confidence |
| Minimum centerline evidence | 0.60 | Require support at 60% of sampled trace positions for high confidence |
| Minimum fiber confidence score | 70 | Minimum heuristic score for high confidence |
| Exclude below confidence score | 40 | Screening floor for candidates with partial evidence. A coherent faint ridge can still warrant review |
| Enable optical halo exclusion | On | Screen aligned shadows, halos and secondary edges |
| Enable duplicate fiber exclusion | On | Select one representative when close traces share one intensity profile |
| Neighboring fiber verification sensitivity | 0.50 | Higher values check farther apart and tolerate less consistent alignment |
| Hide automatically excluded detections | Off | Hide automatic exclusions in the comparison view |

## How the rule works

Thresholding and connected-component labeling produce the candidate masks and
IDs. Geometry describes the masks. A secondary edge can satisfy length and
shape rules when the detector produces a separate elongated component from it.

Verification reads the original grayscale or color luminance values at up to
48 positions along each retained simple trace. It samples outward across the
actual mask at each position and compares the centerline intensity with local
background on both sides. A flank stops at an image edge or another labeled
candidate. Contrast is the median signed difference on the weaker side, scaled
to local intensity. Centerline evidence is the fraction of positions with
two-sided support above local variation and a detectable transition near the
mask edge. Trace shape contributes to the heuristic quality score. Existing
width, width variation, elongation, and shape checks also govern eligibility.
Width variation can route a candidate to review.

The multiscale Sato filter supplies an additional alignment check. It samples
the response on and across the existing centerline in padded tiles of the
original image. Scale banks use Gaussian sigmas of 0.7–2, 1–5, 2–9, and
3–14 pixels for increasing apparent widths. Weak alignment can route an
otherwise eligible track to review. Ridge alignment also helps retain coherent
faint traces when the raw pixels support them. The raw-image and geometry gates
still apply at every setting.

For aligned neighbors, the verifier compares centerline distance, local
directions, known mask overlap and the intensity profiles in the space
between the traces. Two distinct ridges can both pass. When two masks share
one profile, the verifier evaluates the stronger representative. A single
shared profile with uncertain boundaries can leave that representative in
manual review. A track with weak independent support and stronger parallel
signals on both sides can be excluded as background between fibers. A long
gap with observed background on both sides, bracketed by supported portions,
can be excluded as an unsupported connection. When a broad mask covers two
stronger traces, the candidate stays in review for inspection or separation.
Crossings with unresolved paths stay flagged. All measurements use the stored
detected or manually corrected geometry.

## Review and export

The comparison pane reports **Eligible for review**, **Requires review**, or
**Automatically excluded**. High confidence meets the original-image gate.
Intermediate confidence waits for a manual decision when eligible for review.
Automatic exclusions stay out of measurement statistics. Earlier review decisions
remain in the audit history when eligibility changes.
An explicit manual approval of an intermediate candidate is recorded in
`selection_override`. Existing length, boundary, shape, width and calibration
rules still govern inclusion.

Click either pane to locate the same fiber ID in both views. The analysis pane
shows the exact mask, centerline and available measurement geometry. The original
pane marks the corresponding position. Use **Show segmentation overlay** to
compare source pixels side by side. Click a visible red exclusion to read its
quality score and reason without changing a saved review.

The results summary counts automatic verification exclusions and candidates
awaiting verification. **Original image verification audit** and the QC archive's
`original_image_verification.csv` record the score, local contrast, sample count,
centerline support, ridge alignment, fraction bracketed by stronger signals,
preset, related fiber ID where relevant, and decision reason. The archive also
records the settings in `analysis_parameters.json`. A candidate can
appear in multiple exclusion logs when it fails several checks.

## Validation and limitations

The annotated synthetic comparison preserved both intended fibers and moved
one misaligned background candidate out of the automatic measurement set for
both contrast polarities. Both retained fibers had mean centerline error at
most 0.33 px, absolute length error at most 0.094 µm, and absolute diameter
error at most 0.020 µm at the fixture calibration of 0.02 µm/pixel.
Segmented labels stayed available for audit.
Other regression fixtures cover close distinct fibers, optical halos, gaps,
crossings, short fibers, variable shapes, and border exclusion.

The 0–100 score is a heuristic evidence score. The scale banks and preset
thresholds are provisional pending independent annotations on representative
microscope images. Very wide traces and stations too close to the image edge
can lack ridge comparisons. Raw-pixel and existing eligibility checks still run.
See [Scientific Validation](scientific-validation.md) for the independent
reference annotation and comparison workflow.
