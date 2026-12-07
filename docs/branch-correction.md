# Fiber correction and width review

Select a branched mask with Shift-click or choose its Object ID. Open **Fiber
Correction Mode** and click an arm in the analysis pane. Endpoints are white,
junctions are magenta, and the selected arm is yellow. The selected mask and arm
are located in both panes using original pixel coordinates.

The editor inspects terminal paths from endpoints to junctions. Removable arms
must have usable local background on both sides and lack the configured intensity
evidence. Supported and uncertain arms stay protected. Several supported arms
can indicate a crossing. For crossings or ambiguous connections, inspect the
original and use the existing outline workflow to trace a separable fiber.

Confirm removal to create a revised mask. The edit is limited to the selected
mask and protects pixels closer to its retained skeleton. The editor checks that
the mask stays connected and loses a terminal arm. Repeat after inspecting the
new mask. Each saved revision regenerates the skeleton, geometry, quality flags
and eligibility. Exit correction mode to accept or reject the result. A connected
open trace with two endpoints and zero junctions is required for length.

**Undo** and **Redo** replay the review history. **Restore original detection**
returns to the root mask and its review state. The QC archive includes
`branch_corrections.json` with object IDs, parent IDs, centerline coordinates,
removed branches, stored geometry and manual labels. `branch_masks.npz` holds
the corresponding masks in their recorded bounding boxes. The accepted CSV uses
the current eligible version of each corrected detection.

## Segmentation and width checks

Thresholding, smoothing and optional background correction can produce connected
foreground in a weak gap. Closing previously could also join separate thresholded
objects. The closing guard keeps additions within individual pre-closing
components and preserves within-component repairs such as hole filling. The
skeleton graph still suppresses redundant diagonal edges. Original-image
verification routes an otherwise supported path with a long, two-sided loss of
contrast to review.

Diameter CV is the diameter standard deviation divided by the mean and
multiplied by 100. **Maximum diameter CV for automatic acceptance (%)** defaults
to 40% and uses at least eight retained width samples. Exceeding this value
requires manual review for otherwise eligible fibers. Set it to 0 to disable
screening. The default is a starting point for tuning on representative images.

## Validation

The synthetic regression checks cover connected crossings, unsupported arms and
extensions, width variation, undo, redo, restoration, and accepted-only export.
The existing suite covers isolated and curved fibers, boundaries, short traces,
dots, halos and background artifacts. The browser check exercises branch
selection, cancellation, measurement refresh and explicit approval.

A synthetic image with 350 dark bars paired across two-pixel gaps produced 350
measured candidates on both versions with closing disabled. A closing radius of
three previously joined them into 175 candidates. The guarded closing retained
350. Median analysis time across three local runs was about 1.33 s before and
1.37 s after with closing disabled, and 0.91 s before and 1.32 s after with
closing enabled. The enabled comparison includes twice as many measured
candidates in the updated run. Thresholds and real-image accuracy still need
validation on independently annotated microscope images.
