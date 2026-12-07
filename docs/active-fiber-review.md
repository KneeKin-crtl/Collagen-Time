# Active fiber review

In **Review fibers** mode, left-click an analysis mask to accept it and right-click
to reject it. The decision applies to the fiber ID at the clicked original-image
pixel, including when a different fiber is selected. Direct decisions keep the
clicked fiber selected so you can inspect or reverse the decision in place.

Shift-click, click the original image, or use **Object ID** to inspect a fiber
before deciding. When recorded masks share a pixel, choose an ID in **Fibers at
this pixel**, then use the toolbar or keyboard. A crossing detected as one
connected mask has one ID. Use **Outline selected fiber** to trace an individual
fiber when the displayed geometry supports an outline.

A blue outline follows the exact selected mask. The centerline, endpoint rings
and gold diameter samples show the measurement geometry for that ID. The toolbar
and Object ID dropdown share the target. **Show segmentation overlay** switches
the analysis pane to source pixels and keeps the location marker.

## Guided review

**Guided review** starts with an unreviewed target. A toolbar or keyboard
accept/reject advances to the next eligible unreviewed fiber. Press **N** or
**Right Arrow** to advance. Use **P** or **Left Arrow** to go back. Background
clicks clear the selection, and entering Outline mode switches clicks to adding
vertices. A completed guided queue clears the target. Select any visible
reviewable fiber to change its previous decision.

The browser converts clicks using the displayed canvas bounds and the original
resolution label map. The server verifies the original pixel and ID for direct
hits. Every queued decision carries its own fiber ID. Blue edges and measurement
markers use a pointer-transparent layer in the same source coordinates. This
layer follows zoom, scroll and resize and stays out of exported overlays.

The browser previews each decision immediately. The confirmation names its fiber ID
after SQLite acknowledges the correction. A failed save restores the confirmed
decision and target. Saved decisions restore when the same original and exact masks
are reopened. [Review states and measurement exports](approval-highlights.md)

## Verification

Run the source browser harness with its isolated test image and database.

```bash
python tools/check_feedback_browser.py --network-latency-ms 250 --output-dir active-review-results
```

Use `--executable` to run the same check on the packaged Windows application.
The generated fixtures cover first-click decisions, image-coordinate mapping,
overlapping masks, undo, reopened sessions and exports.
