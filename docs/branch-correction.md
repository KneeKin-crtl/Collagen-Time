# Fiber correction and width review

Select the fiber with Shift-click or choose its Object ID, then open **Fiber
Correction Mode**. Both image panes display the same centerline and respond to
the same tools at any zoom. **Show surrounding detections** reveals neighboring
overlays when you need more context.

1. Use **Remove Section** to mark an unwanted branch in red.
2. Use **Snip Fiber** to add a white marker anywhere along the centerline and
   make two sections independently selectable. Add more snips as needed.
3. Use **Keep Section** to mark a section in green. Cyan sections are also
   retained. Click with the opposite tool to change a mark.
4. Click **Apply Correction** to save the revised mask and recalculate its
   measurements and quality flags.
5. Click **Cancel** to return to review, then inspect and accept or reject the
   corrected measurement. Cancel discards any unapplied edits.

The previous editor could only select terminal arms in the analysis pane and
only allowed removal when the contrast check classified the arm as unsupported.
The current editor applies the researcher's section choices to the exact selected
mask. It removes pixels closer to the marked centerline than to a retained
section, preserving shared junction points and the pixels of recorded neighboring
masks. Corrections can only subtract from the existing mask. Use the outline
workflow when the detection missed part of the desired fiber.

Each saved revision uses the existing skeleton-based length and approximate
diameter measurement, original-image verification, and screening rules. Length
is available once the remaining centerline is connected and unbranched with
exactly two endpoints. If the geometry is still invalid, the editor explains
why and you can continue editing. A saved correction requires explicit approval
and must pass the existing eligibility checks to enter the accepted dataset.

**Undo** and **Redo** move through draft edits first. With a clean draft, they
can replay the latest saved action for the selected fiber when it is at the top
of the review history. Use the review toolbar for intervening review decisions.
**Reset** returns to the original detection and its saved review state. Draft
edits are temporary and are cleared when a saved revision is restored. The QC
archive preserves original and revised geometry, removed section coordinates,
parent IDs and manual labels in `branch_corrections.json`, and mask pixels and
bounding boxes in `branch_masks.npz` and the JSON. The accepted CSV uses the
current eligible version of each corrected detection.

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

The synthetic regression checks cover multi-section mask edits, disconnected
corrections, connected crossings, unsupported arms and extensions, width
variation, and audit export. The browser workflow checks colors and tools in
both panes at multiple zoom levels, draft and saved history, reset and cancel,
remeasurement, and acceptance and rejection from the image.

A synthetic image with 350 dark bars paired across two-pixel gaps produced 350
measured candidates on both versions with closing disabled. A closing radius of
three previously joined them into 175 candidates. The guarded closing retained
350. Median analysis time across three local runs was about 1.33 s before and
1.37 s after with closing disabled, and 0.91 s before and 1.32 s after with
closing enabled. The enabled comparison includes twice as many measured
candidates in the updated run. Thresholds and real-image accuracy still need
validation on independently annotated microscope images.
