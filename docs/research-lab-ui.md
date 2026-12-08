# Fiber analysis workstation

The workstation runs in the existing Streamlit app with the local canvas editor.
The four tabs share the current image, calibration, analysis, and review state.

- **Image Setup** holds the original-image upload, source preview, and quick start.
- **Fiber Detection** shows the settings applied to the current detection and the detailed mask and QC views.
- **Review & Correction** opens the synchronized microscope viewer, selected-fiber measurements, correction tools, and saved review status. Independent reference annotation, dataset roles, model evaluation, and backups are in the expandable panels below.
- **Results & Export** shows counts, distributions, measurement statistics, and the row-level review audit. The **Export results** button opens this tab. The accepted CSV, review CSV, exclusion logs, and QC archive remain available here. The QC archive contains images and analysis metadata. ImageJ comparison and workbook tools are on this tab.

## Settings

Basic mode displays calibration, the adjustable 200 nm minimum, verification sensitivity, the automatic exclusions, and the run and reset controls. Advanced shows thresholding, morphology, reliability, verification, and region controls. Switching modes preserves all entered settings.

Calibration, segmentation, image regions, and advanced measurement-selection settings are applied by **Run Analysis**. The sidebar flags pending changes to these settings. Length, boundary enablement, morphology screens, and verification controls apply live. **Restore Defaults** restores processing defaults and retains the current image's calibration and region review. Dismiss or resize the sidebar using Streamlit's native controls where available.

## Inspection and review

The images share original-pixel coordinates and a calibrated scale bar. Use **Fit Image**, the zoom buttons, the scrollbars, or Space plus drag to inspect the image. A middle-button drag also pans. **Image view** switches among comparison, overlay on the original, and original only. **Overlay options** includes opacity, split width, candidate visibility, and measurement marks. Artifacts and IDs start hidden. Narrow comparison layouts stack the panes.

Left-click accepts, right-click rejects, and Shift-click inspects. A, R, and N act on the selected fiber when an image has keyboard focus. Ctrl+Z and Ctrl+Y use the available history. Use **Correct** to edit branches and **Outline** to trace a missed or merged fiber. The image and selected-fiber panel show the current candidate, its status and measurement eligibility, and the positions used for its measurements when available. **Technical Details** shows topology and original-image evidence. The workspace uses gray for automatic exclusions and cyan for the selected fiber. The exported QC images keep their established palette.

The manual review progress indicator counts reviewable candidates with a saved or pending human decision. The six totals summarize active detections, including the eligible subset; superseded detections remain in the audit. Wait for the saved indicator before downloading results. Visibility controls only change the display. Review decisions and applied corrections persist in the existing local store. Unapplied outline and branch drafts are retained when navigating within the browser session.

## Validation

Run tests from the repository root.

```bash
python -m pytest -q
python tools/check_lab_browser.py --output-dir lab-ui-results
python tools/check_feedback_browser.py --network-latency-ms 250
python tools/check_branch_browser.py --output-dir branch-ui-results
python tools/check_scientific_browser.py --network-latency-ms 250
```

The browser checks use generated images and isolated review databases. Pass `--executable /path/to/CollagenFiberAnalyzer.exe` to exercise a packaged Windows build. Fullscreen and the sidebar resize handle depend on the host browser and window size. Approximate diameter and the scientific limitations documented for the existing analysis still apply. Browser tests on synthetic fixtures do not establish accuracy on real microscopy images.
