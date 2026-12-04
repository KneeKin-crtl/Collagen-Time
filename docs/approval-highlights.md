# Manual review decisions and measurement eligibility

In guided review, the earlier image click handler routed the first click on a
different fiber to selection. The blue selection fill also covered the underlying
classification tint. A direct left or right click now saves the chosen decision
for the exact hit mask, and a separate blue outline marks selection.

| Review state | Analysis overlay |
| --- | --- |
| Automatically accepted | Light green |
| Manually accepted | Dark green |
| Requires manual review | Yellow |
| Automatically rejected | Light red |
| Manually rejected | Dark red |
| Selected fiber | Blue outline |

The viewer combines the current automatic decision and the saved manual label.
A manual label takes precedence for reviewable masks. Previously saved labels
remain in the audit history when an exclusion setting changes or a newer outline
supersedes the mask.

The reviewed counter counts each reviewed fiber once. Repeating the same saved
label leaves the correction history intact. Undo and redo follow changed decisions
and saved outlines. If reprocessing changes a detected mask or reuses an ID for
different pixels, the existing corrections remain associated with their original
masks. Reopening the matching analysis restores those corrections.

## Measurement results

Review acceptance records a human judgment about the mask. Measurement eligibility
still requires the configured length and width criteria, original-image verification,
and usable geometry and calibration. The viewer reports the reason for an accepted
fiber with unavailable measurements. Boundary, minimum-length and low-confidence
verification exclusions retain their existing locks.

The viewer updates accepted, rejected, reviewed and pending counts along with
the mean length, approximate mean diameter, and measured length distribution.
The preview reflects queued decisions, and the page table and downloads refresh
from the saved result. Wait for **All corrections saved** before downloading.

- **Download measurable accepted fibers CSV** and the QC ZIP's
  `accepted_measurements.csv` contain only measurement-eligible accepted fibers.
- The per-fiber review audit includes `original_classification`, `manual_classification`,
  `effective_classification`, `manual_reviewed` and the exclusion fields.
  `review_approved` records the display approval and `included_in_measurement_statistics`
  records numerical inclusion.
- `review_overlay.tiff` uses the same review palette as the viewer and
  `count_overlay.tiff` shows measurement inclusion. Both include measured-fiber IDs.

## Diagnostics

**Click diagnostics** records the last 40 local events, including browser and
original-image coordinates, detected IDs, mask redraws and save confirmations.
The browser harness checks these against the saved decisions and accepted export
using generated fixtures.
