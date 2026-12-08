# Fiber segmentation editing

In **Review & Correction**, use **Interaction Mode** above the images to choose **Fiber Segmentation & Editing**. Click the fiber in either pane. The editor selects **Split fiber** so you can drag a short line across both edges and then choose **Confirm split**. A valid cut previews the resulting masks in different colors. If the line leaves connected material, extend it past both edges or move it to a narrower part. Use **Separate disconnected components** for a single ID that already contains separate pieces.

## Other tools

- **Remove segment** highlights the piece under the pointer after a cut. Click to remove it from the draft. **Restore segment** puts the last removed piece back. Undo or redo saved edits to revisit a previous committed state.
- **Merge segments** lets you click the masks to combine. The preview uses their existing pixels. A disconnected merge has no measurable continuous centerline. If the original image supports a connection, use the boundary brush to draw it explicitly and review the newly measured object.
- **Add to fiber boundary** and **Remove from fiber boundary** use original-pixel brush coordinates. Change **Brush radius** in the toolbar and **Overlay opacity** in Overlay options. An edit that overlaps a different fiber is blocked until you explicitly select the masks for merging.
- **Restore original segmentation** previews the original masks for the whole edited family, including siblings from earlier splits. **Save corrections** commits that restoration. **Cancel changes** clears the unsaved draft.
- **Advanced centerline correction** opens the existing Snip Fiber, section selection, small-branch cleanup and lock controls. To edit the mask of a locked centerline, unlock it using **Correct** in Fiber Review first.

**Fiber Review** remains the default. **Manual Fiber Outline** draws a separated boundary. **Measurement Inspection** displays values and evidence on click without applying classification actions. Switching stages or interaction modes retains an unapplied mask draft for the current session. Save before closing the browser.

## Measurement and history

Snip Fiber survived the workstation redesign under **Correct**. It splits a centerline into selectable sections. Applying a legacy edit saves one replacement mask and requires a usable centerline editing section. That operation could remove branches but could not create multiple independent measurements from one detection. The segmentation editor cuts the mask itself and checks connectivity before accepting a split.

A confirmed mask edit is one SQLite history transaction. Each resulting object receives its own fiber ID and geometry. The old objects leave the active results, while original masks, operations in original pixel coordinates, and parent IDs remain in the QC archive. Recalculation reuses the saved masks and centerlines. It applies the configured boundary, length, morphology and original-image checks, and requires a new review decision before edited geometry can contribute measurements. Length follows the weighted centerline, and diameter remains an approximation based on the distance transform. Disconnected or branched geometry stays out of measurement statistics.

Running analysis again with the same detection settings restores saved edits. If the detection settings produce a different analysis, the app warns that the edited analysis remains saved under its previous settings. Restore those settings and run analysis to reopen it.

## Validation

The Python tests cover an unbranched mask bridging a visible gap, disconnected masks assigned one ID, adjacent curved fibers, single and multiple artificial branches, short children, boundary exclusions, approval and audit behavior, and saved edits across recalibration and reopening. The workstation check draws a cut in both panes, including at 400% zoom, and checks the preview, persisted IDs, undo/redo, original pixels and audit export.

```bash
python -m pytest -q
python tools/check_segmentation_browser.py --network-latency-ms 250
python tools/check_branch_browser.py
```

These checks use generated images. Representative independently annotated microscope images are needed to quantify real-image accuracy.
