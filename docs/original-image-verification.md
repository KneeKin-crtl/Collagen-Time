# Original image verification

Open **Original Image Verification** in the sidebar after analyzing an image.
Changes reevaluate the retained masks and centerlines on the current original.
**Reset verification defaults** restores the settings below. Saved corrections
retain their image and fiber IDs when verification settings change.

| Setting | Default | Effect |
| --- | --- | --- |
| Enable original image verification | On | Apply the original-pixel eligibility gate |
| Expected contrast polarity | Match thresholding | Look for dark or bright traces. The app's thresholding defaults to dark |
| Minimum local contrast | 0.04 | Require 4% signed contrast for high confidence |
| Minimum centerline evidence | 0.60 | Require support at 60% of sampled trace positions for high confidence |
| Minimum fiber confidence score | 70 | Minimum heuristic score for high confidence |
| Exclude below confidence score | 40 | Minimum score for manual verification when partial evidence exists |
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
mask edge. Trace shape contributes to the heuristic quality score. Coherent
faint traces can qualify for review.

For aligned neighbors, the verifier compares centerline distance, local
directions, known mask overlap and the intensity profiles in the space
between the traces. Two distinct ridges can both pass. When two masks share
one profile, the verifier evaluates the stronger representative. A single
shared profile with uncertain boundaries can leave that representative in
manual review. The darker or brighter trace is evaluated according to the
configured polarity. All measurements continue to use the original detected or
manually outlined geometry.

## Review and export

High confidence meets the original-image gate. Intermediate confidence waits
for a manual decision when the candidate meets the other review criteria.
Low confidence stays out of the review queue, measurement CSV and aggregates,
even if an earlier review approved that detection under different settings.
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
centerline support, related fiber ID where relevant and decision reason. The
archive also records the settings in `analysis_parameters.json`. A candidate can
appear in multiple exclusion logs when it fails several checks.

## Validation and limitations

The synthetic tests cover a clear dark trace, a faint independent trace, optical
halos, secondary edges, duplicate tracks, two close real fibers, a smooth
illumination transition and a mask over featureless background. For the
illumination fixture, background correction produces the extra candidate at
thresholding. It passes the geometry and shape checks and the verifier removes
it from measurements. The tests also cover original-coordinate identity,
unchanged measurements, calibrated exclusion gates and saved review.

In the reported screenshot, fiber 5529 lies along the fringe of fiber 5492.
That appearance is consistent with a secondary edge. The exact settings,
unmodified source pixels and intermediate masks are needed to determine what
produced that label in the reported run. The 0–100 score is a quality
heuristic. Its thresholds require validation on representative microscope
images with independent annotations.
