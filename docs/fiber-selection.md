# Calibrated fiber selection and fast review

Detection, measurement and eligibility are separate. Threshold segmentation and
the existing centerline/distance-transform methods still run at original resolution.
Selection evaluates retained measurements; it never deletes an instance or changes
its length, diameter, endpoints or mask. Filtering and calibration changes preserve
the existing review identity and fiber IDs. Changing segmentation/QC parameters can
create different instances, as before.

## Configure selection

Open **Fiber selection and measurement eligibility** under **Advanced** in Analysis settings,
then select **Run Analysis** to apply the submitted settings. **Minimum Fiber
Length (nm)** and **Original Image Verification** update the current results live.

| Setting | Initial value | Meaning |
| --- | --- | --- |
| Research diameter range | Disabled; 150–335 nm when enabled | Inclusive range for this research question, not a definition of a valid fiber |
| Minimum Fiber Length (nm) | 200 nm | Exclude calibrated trace lengths below this value. Set it to 0 to turn off this screen |
| Minimum component area | 0 µm² | `area_px × calibration²`; independent of diameter |
| Minimum reliable mean width | 3 pixels | `mean_diameter_um / calibration_um_per_px`; configurable sampling screen |
| Border exclusion | Enabled | Exclude truncated objects from measurements |
| Crossing/merge policy | Require review | Or exclude automatically while retaining the object and QC flags |

The earlier **Minimum accepted area (pixels)** baseline QC setting remains separate
and is recorded in analysis parameters. Neither area setting is a fiber diameter.
Zero disables a minimum size screen; the research range has its own enable switch.
All physical conversions use the entered, verified isotropic calibration.

You can lower the minimum below 200 nm for other use cases. A trace with a
length equal to the cutoff passes this screen. Length uses the existing weighted
skeleton path, converted from pixels using the original image calibration.
Changing the cutoff reuses those measurements and reapplies eligibility.
Short exclusions cannot be accepted or rejected manually. Open **Overlay options**, enable **Automatically excluded artifacts**, and use
**Show short excluded fibers** to toggle these masks. The summary records their count, and `length_exclusions.csv` records the
measured length and cutoff in nm. The per-fiber results, accepted dataset and
measurement statistics omit these detections.

Three pixels is a configurable mean-width heuristic, not a proven resolution limit.
The minimum is applied to the mean of retained local width samples, not the thinnest
point along a fiber. The UI warns when part of the selected research range falls
below that screen. Even finely sampled images may be limited by optical resolution,
focus or segmentation. This application cannot establish that 150–335 nm fibers are
resolvable from calibration alone. Distance-transform diameter remains an approximate
manual perpendicular edge-to-edge width; real-image validation is still required.

## Categories and overrides

| Category | Meaning |
| --- | --- |
| Accepted | Selected measurable fiber; included in measurements |
| Rejected | Human rejection or automatic image boundary exclusion |
| Out of Range | Measurable candidate outside the enabled research diameter range |
| Too Small to Measure | Fails a configured length, area or mean-width screen |
| Ambiguous | Intermediate original-image evidence, uncertain geometry, a crossing/merge or an excluded region |
| Noise | Low original-image confidence, morphology exclusion or an unvalidated classifier suggestion |

Original image verification uses a heuristic 0–100 quality score. Intermediate
evidence stays available for manual verification. Low confidence locks the
candidate out of measurement eligibility while the verification gate applies.
[Original image verification settings and audit](original-image-verification.md)

Guided review queues eligible and ambiguous candidates. Manual review supports
crossing review, outline repair, and human overrides of research-range or
classifier suggestions. The recorded human label drives the review color.
Measurement inclusion still requires usable geometry and the configured width,
length, region, and original-image checks. The viewer explains exclusions for
manually accepted fibers.

Set **Boundary exclusion margin (pixels)** to 0 to exclude any full-resolution
mask with a pixel on one of the four image edges. Raising the margin excludes
masks whose nearest pixel is that many pixels from an edge or closer. The
threshold mask preserves edge contact before morphological opening or closing.
An excluded mask is never skeletonized or measured, and it cannot be accepted,
rejected, or retraced as a partial operational measurement.

The viewer shows these objects in light red and identifies them as
**Excluded: Image Boundary Contact** on hover or click. Their count appears in
the analysis summary. The separate `boundary_exclusions.csv` reports the fiber ID,
closest edge distance, qualifying edges, and configured margin. The per-fiber
CSV and measurement statistics omit these objects. Original pixels, segmentation
and mask labels remain in the QC archive.

Crossing/merged objects without usable geometry remain unmeasurable in either
crossing policy. The “exclude” option removes them from the review-only view.


## Review controls and saved decisions

- Left-click accepts and right-click rejects the exact detected object. Select
  **Left click toggles** for the earlier behavior; background never snaps to a neighbor.
- Shift-click inspects a mask without classifying it. Choose an ID in
  **Fibers at this pixel** when recorded masks overlap.
- A/R accept/reject the selected object. N/Right Arrow advances through unreviewed
  objects in the current view; P/Left Arrow goes back. Click the image to give it
  keyboard focus, or disable shortcuts with the checkbox.
- Undo/Ctrl+Z and Redo/Ctrl+Y (also Ctrl+Shift+Z) preserve append-only history and
  restore the same IDs and masks. A fresh correction invalidates the redo branch.
- **Hide automatic exclusions** and **Only requiring manual review** change only
  visibility. QC exports retain the detections and separate boundary, length,
  morphology and original-image verification logs.
- Progress reports reviewed, accepted, rejected, pending and selected measurable
  fibers. The viewer shows the measured length distribution and the mean length
  and diameter. Eligible measured fibers have numeric callouts matching exported `fiber_id` values.
  Green review approval is exported separately as `review_approved` and does not
  fill missing measurements or change eligibility.

Colors/counts update locally while saves are queued. Pending colors/counts are
clearly provisional; wait for **All corrections saved** before exporting, changing
images/settings or closing. A failed/stale save restores confirmed decisions and
cancels dependent queued previews with a visible error. The browser warns before
closing a tab with pending saves. Queues are bounded at 128 pending actions; further
input is refused with a message until saves catch up.

Only accepted/rejected requests enter saved corrections and the existing training
workflow. Do not manually label a real fiber as a non-fiber solely because its
diameter is outside a research range; use the range filter for that selection.

## Exports and persistence

Existing per-fiber fields are retained. Additional fields include:

- `selection_category`, `automatic_category`, `automatic_exclusion_reason`,
  `exclusion_reason`, `selection_override`, `requires_manual_review`;
- `area_um2`, `mean_width_px`, `mean_diameter_nm`, `diameter_sd_nm`;
- `quality_flags` and `filter_thresholds` (JSON), alongside existing QC flags and
  `included_in_measurement_statistics`.

`automatic_classification` retains the original binary rules/model suggestion;
`automatic_category` adds selection filters before the manual decision. The final
category determines website measurement inclusion. An override retains its original
automatic exclusion reason. No numerical “confidence” is invented from a width screen.

The QC ZIP includes applied selection settings, the per-fiber audit,
`accepted_measurements.csv`, the original image, unchanged
segmentation/baseline labels, reviewed labels, annotated TIFFs, ID mapping and manual
masks. Saved correction history also records the active filter/calibration context.
Old SQLite reviews migrate additively; existing masks, models and events are retained.
Reopened images restore corrections, while selection settings must be reapplied as
appropriate; exported parameters provide the reproducible settings record.

## Why review is faster

Previously each click waited for full-image normalization, annotation/ID layout,
PNG encoding and browser reloads across Streamlit reruns. Geometry was already cached,
but display reconstruction still delayed visible feedback.

The editor now keeps immutable source/identity layers in a bounded browser cache,
projects one object's pending decision, and redraws its bounding region and ID
sprite. Server messages update decision records and missing sprites; acknowledged
image layers are referenced instead of repeatedly transmitted. A cache miss requests
the original layers again. Source, calibrated baseline and review measurements are
reused; detailed annotations render only when opened/exported. Only a newly drawn
outline requires new geometry.

Benchmark both visual feedback and save acknowledgment separately:

```bash
python -m pip install -e '.[browser]'
python tools/benchmark_review.py --python /path/to/environment/python --output-dir review-benchmark
```

Use installed Chrome on Windows or pass `--browser-executable` for a local Chromium.
The tool generates a 4096 × 3072 image with 400 isolated objects, uses an isolated
temporary feedback database, and records eight click samples to `latency.json`.
Visual latency runs from `pointerup` to the animation frame after the changed object
pixel is observed. Save acknowledgment is a separate metric. No timing assertions
make normal tests dependent on machine speed. See the recorded before/after report
in [review-speed-benchmark.md](review-speed-benchmark.md).

## Morphology screening

**Fiber Morphology and Exclusion Criteria** starts with a minimum aspect ratio
of 2, a maximum circularity of 0.75, and a minimum centerline length-to-width
ratio of 3. Aspect ratio uses the fitted moment ellipse. Circularity uses a
Crofton perimeter estimate. Local direction compares successive short chords
along the connected skeleton. A sufficiently long, coherent trace can pass even
when the entire mask is compact. Crossings with ambiguous geometry remain
available for free-form review and outline repair. The defaults are tuning
values and need independent validation on representative microscopy.

Dot-like and other non-fibrous exclusions have separate switches. Boundary
exclusion is enabled by default. Turning it off can include visible traces
that stop at the edge, so those lengths may be partial. The reset button
restores the default thresholds and all three switches.

The overlay uses green for eligible fibers, red for exclusions, yellow for
unreviewed ambiguous masks, and blue for the guided target. Click an excluded
mask to see its reason and shape measurements. Use **Hide automatic exclusions**
to inspect the image without those masks. In free-form review, select a
shape-excluded object and explicitly accept it to record an override. Minimum
length, enabled boundary exclusion, and the reliable-geometry gates still apply.
The QC archive includes the shape measurements and recorded overrides in
`morphology_exclusions.csv`. Candidate size alone does not establish biological
fragmentation.
