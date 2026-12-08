# Live analysis and progress

**Run Analysis** opens the Fiber Detection tab while the image is processing. The dashboard shows the current stage, elapsed time, provisional candidate counts, and progress for stages with a known number of candidates. Overall progress is indeterminate when the remaining work cannot be counted. A classification-stage estimate can appear after enough rows have been processed. A completed run opens **Review & Correction** and makes the existing measurements and exports available.

**Live Analysis Visualization** starts enabled. The preview shows the actual threshold mask and labeled candidates once those whole-image operations finish. During geometry and verification, cyan identifies the active candidate. The most recently sampled trace can show the measured centerline, endpoints, and approximate diameter sampling positions. Values in pixels are uncalibrated geometry previews. Green, amber, and muted red appear as final eligibility rules process the candidates after original-image and neighbor verification. Saved human decisions remain separate from automatic counts.

Use the preview controls to switch between the original image and analysis overlay, pan, zoom, and change which marks are visible. The preview uses a reduced-resolution display. Switch to the full-resolution review workspace when the run completes. Turn off visualization to avoid preparing and sending preview layers. This setting and the refresh interval affect the display only. The default interval is 400 ms, with 250 ms and 500 ms alternatives.

## Processing and cancellation

The worker runs the existing scientific pipeline with a snapshot of the processing settings. Streamlit polls a small thread-safe snapshot while the worker continues at its normal pace. The browser reuses the source and label rasters and paints the preview at the poll rate. Very fast stages may finish between screen updates. No synthetic per-fiber events are generated for whole-image operations. The exact source pixels and calibrated measurements remain in the pipeline at original resolution.

**Cancel Analysis** requests a stop between stages or candidates. A native image operation, a verification profile, or a database write already in progress can finish before the worker stops. The dashboard labels its last preview incomplete. The app retains the uploaded image, settings, and prior completed result. Manual review, segmentation editing, and quantitative exports become available when there is a completed result to use. Pause and resume are unavailable.

In guided review, Undo and Redo update the review history and the next visible, unreviewed fiber selection together. If verification temporarily closes the review workspace, it reopens with that fiber selected as long as the fiber remains eligible.

**Analysis Performance** shows stage durations, time spent skeletonizing and measuring, time in original-image verification, preview preparation time, and total elapsed processing time. Preview preparation runs on the UI thread and can overlap worker time. Its duration is not an estimate of the extra time added to an analysis.

## Measured performance

Two paired source runs per fixture, with the order reversed between pairs. The table reports the observed wall-clock range and Python preview preparation time. All paired masks and measurement tables matched.

| Candidates | Visualization off | Visualization on | Preview preparation |
|---:|---:|---:|---:|
| 12 | 0.42–0.52 s | 0.38–0.69 s | 0–119 ms |
| 360 | 4.90–5.77 s | 5.34–5.48 s | 21–31 ms |
| 1,440 | 19.01–19.22 s | 18.51–18.92 s | 27–37 ms |

Original-image verification dominated the dense runs at about 16 s for 1,440 candidates. Geometry and preparation each took about 1–1.3 s. The wall-clock differences varied across runs. One small run finished before the first poll.

## Verification

Run from the repository root.

```bash
python -m pytest -q
python tools/check_live_analysis_browser.py --output-dir live-browser-results
python tools/benchmark_live_analysis.py
```

The browser check uses a dense synthetic image to exercise live controls, cancellation, restoration of prior results, and CSV equality with the visualization enabled or disabled. The benchmark alternates run order and compares original pixels, masks, and complete result tables. It measures Python preview preparation and worker elapsed time. Browser paint, network transport, and packaged Windows performance are separate from those timings. Synthetic testing does not quantify accuracy on real microscopy images.
