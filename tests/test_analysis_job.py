import json
from threading import Event

import numpy as np
from pandas.testing import assert_frame_equal

from collagen import analysis_job, pipeline
from collagen.analysis_job import AnalysisJob, AnalysisProgress
from collagen.analysis_ui import preview_payload
from collagen.feedback import FeedbackStore
from collagen.segmentation import ThresholdSegmenter
from collagen.selection import SelectionFilters


def fixture():
    image = np.full((82, 160), 170, np.uint8)
    image[25:32, 12:140] = 35
    image[47:54, 20:130] = 35
    return image


def make_job(image, use_cache=None):
    return AnalysisJob(image, 'progress-test.png', 'source',
                       dict(calibration=.02, scale_bar_review='no_proposal'),
                       'plan', 'pixel', dict(segmentation={'bright': False}, sigma=0,
                                             min_area=20, exclusion_px=2, exclusion_regions=[]),
                       SelectionFilters(), cached_pixels=use_cache)


class RecordingProgress(AnalysisProgress):
    def __init__(self):
        super().__init__()
        self.stages = []
        self.layers = []

    def begin(self, stage):
        super().begin(stage)
        self.stages.append(stage)

    def image_layer(self, array, kind, count=None):
        self.layers.append((array, kind, count))
        super().image_layer(array, kind, count)

    def classification(self, fiber_id, category):
        assert self.stage == 'classify' and 'verify' in self.stages
        super().classification(fiber_id, category)


def test_monitor_publishes_actual_masks_and_keeps_identical_results(tmp_path, monkeypatch):
    store = FeedbackStore(tmp_path)
    monkeypatch.setattr(analysis_job, 'FeedbackStore', lambda: store)
    image = fixture()
    pixels = pipeline.analyze_pixels(image, 'progress-test.png', ThresholdSegmenter(bright=False))
    observed = make_job(image)
    observed.progress = RecordingProgress()
    observed.thread.start()
    assert observed.progress.finished.wait(20)
    assert observed.progress.state == 'complete', observed.error
    recorded = observed.progress
    assert recorded.stages == ['preprocess', 'threshold', 'detect', 'geometry', 'screen',
                               'verify', 'neighbors', 'baseline', 'review', 'classify', 'prepare']
    np.testing.assert_array_equal(recorded.layers[0][0], pixels.mask)
    np.testing.assert_array_equal(recorded.layers[1][0], pixels.labels)
    assert recorded.layers[1][2] == 2
    finished = recorded.snapshot(visual=True)
    assert finished['processed'] == finished['detected'] == 2
    assert finished['counts']['accepted'] == 2
    payload = preview_payload(observed, finished, {})
    assert payload['original'].startswith('data:image/png;')
    assert payload['raster'].startswith('data:image/png;')
    ack = {'job': observed.id, 'raster': finished['raster_revision']}
    delivered = preview_payload(observed, finished, ack)
    assert delivered['raster'] is delivered['original'] is None
    # Geometry coordinates may be NumPy scalars even though the Streamlit
    # component requires a JSON-serializable payload.
    provisional = {**finished, 'trace': (1, np.array([[2, 3]]), [(np.int64(2), np.int64(3))],
                                         np.array([[2, 3]]), 10., 2., 'px')}
    json.dumps(preview_payload(observed, provisional, ack))
    assert recorded.snapshot(visual=False)['raster'] is None

    unobserved = make_job(image, use_cache=pixels)
    unobserved.thread.start()
    assert unobserved.progress.finished.wait(20)
    assert unobserved.progress.state == 'complete', unobserved.error
    np.testing.assert_array_equal(unobserved.output.review.result.labels, observed.output.review.result.labels)
    assert_frame_equal(unobserved.output.review.result.table, observed.output.review.result.table)
    assert 'geometry' not in unobserved.progress.snapshot()['durations']


def test_cancel_is_cooperative_and_preserves_saved_review(tmp_path, monkeypatch):
    store = FeedbackStore(tmp_path)
    monkeypatch.setattr(analysis_job, 'FeedbackStore', lambda: store)
    complete = make_job(fixture())
    complete.thread.start()
    assert complete.progress.finished.wait(20)
    review = complete.output.review
    review.correct(1, 'rejected', 'training')
    review.refresh()
    original = complete.image.copy()
    entered, proceed = Event(), Event()
    preprocess = pipeline.preprocess

    def blocking_preprocess(*args, **kwargs):
        entered.set()
        assert proceed.wait(10)
        return preprocess(*args, **kwargs)

    monkeypatch.setattr(pipeline, 'preprocess', blocking_preprocess)
    canceled = make_job(complete.image)
    canceled.thread.start()
    assert entered.wait(10)
    canceled.progress.request_cancel()
    assert canceled.progress.snapshot()['stage'] == 'preprocess'
    assert not canceled.progress.finished.is_set()
    proceed.set()
    assert canceled.progress.finished.wait(20)
    assert canceled.progress.state == 'canceled'
    assert canceled.output is None
    assert store.objects(review.analysis_key)[0]['manual_classification'] == 'rejected'
    np.testing.assert_array_equal(complete.image, original)
