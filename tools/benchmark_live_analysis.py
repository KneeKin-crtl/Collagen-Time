"""Compare paired scientific runs and the cost of preparing live previews."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import numpy as np
from pandas.testing import assert_frame_equal

# Permit running the benchmark from a clean source checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from check_live_analysis_browser import microscope_grid
from collagen.analysis_job import AnalysisJob
from collagen.analysis_ui import preview_payload
from collagen.editor import image_url
from collagen.selection import SelectionFilters


def run(image, live):
    image_url.clear()
    with TemporaryDirectory(prefix='collagen-live-benchmark-') as directory, patch.dict(
            os.environ, {'COLLAGEN_FEEDBACK_DIR': directory}):
        job = AnalysisJob(
            image, 'benchmark.png', 'benchmark', {'calibration': .02, 'scale_bar_review': 'no_proposal'},
            'benchmark', 'benchmark', {'segmentation': {'bright': False}, 'sigma': 0,
                                      'min_area': 20, 'exclusion_px': 2, 'exclusion_regions': []},
            SelectionFilters())
        job.thread.start()
        previews, overhead, acknowledged = 0, 0., {}
        while not job.progress.finished.wait(.4):
            if live:
                started = perf_counter()
                packet = preview_payload(job, job.progress.snapshot(visual=True), acknowledged)
                if packet['original'] or packet['raster']:
                    acknowledged = {'job': job.id, 'raster': packet['raster_revision']}
                overhead += perf_counter() - started
                previews += 1
        job.thread.join()
        done = job.progress.snapshot()
        assert done['state'] == 'complete', job.error
        return job.output.review.result, dict(seconds=done['elapsed'], stages=done['durations'],
                                               preview_seconds=overhead, preview_frames=previews)


def main():
    report = {}
    for count, width, height in [(12, 960, 360), (360, 2560, 650), (1440, 2560, 2300)]:
        image = microscope_grid(count, width, height)
        report[count] = []
        for order in [(False, True), (True, False)]:
            first, a = run(image, order[0])
            second, b = run(image, order[1])
            np.testing.assert_array_equal(first.original, second.original)
            np.testing.assert_array_equal(first.labels, second.labels)
            assert_frame_equal(first.table, second.table)
            assert len(first.table) == count
            report[count].append({'off' if not order[0] else 'on': a,
                                  'off' if not order[1] else 'on': b})
        print(f'{count} candidates, masks and tables identical', file=sys.stderr, flush=True)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
