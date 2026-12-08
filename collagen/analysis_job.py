"""Background analysis and bounded snapshots for the workstation monitor."""
from contextlib import contextmanager
from collections import OrderedDict
from dataclasses import dataclass
import logging
import sqlite3
from threading import Event, Lock, Thread
from time import perf_counter
import uuid

from . import pipeline
from .feedback import FeedbackStore
from .quality import automatic_exclusion_rows
from .review import ReviewSession
from .segmentation import ThresholdSegmenter
from .selection import select_baseline

STAGES = {
    'preprocess': 'Image preprocessing',
    'background': 'Background suppression',
    'threshold': 'Initial segmentation',
    'cleanup': 'Mask cleanup and boundary preservation',
    'detect': 'Candidate identification',
    'geometry': 'Skeletonization, length and diameter sampling',
    'screen': 'Calibration, morphology and exclusion screening',
    'verify': 'Original-image verification',
    'neighbors': 'Neighbor and duplicate verification',
    'baseline': 'Baseline eligibility',
    'review': 'Preparing results and loading saved review',
    'classify': 'Final classification',
    'prepare': 'Preparing review and export data',
}


class CancelledAnalysis(Exception):
    """The operator canceled before the result could be published."""


class PixelCache:
    """Small process-local cache of fully completed immutable pixel results."""

    def __init__(self, limit=2):
        self.items = OrderedDict()
        self.lock = Lock()
        self.limit = limit

    def get(self, key):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        return None

    def put(self, key, pixels):
        with self.lock:
            self.items[key] = pixels
            self.items.move_to_end(key)
            while len(self.items) > self.limit:
                self.items.popitem(last=False)


class AnalysisProgress:
    """Latest-state mailbox. Never queue a full image or event per candidate."""

    def __init__(self):
        self.lock = Lock()
        self.cancelled = Event()
        self.finished = Event()
        self.started = perf_counter()
        self.ended = None
        self.stage = None
        self.stage_started = self.started
        self.durations = {}
        self.parts = {}
        self.visual_seconds = 0.
        self.stage_counts = None
        self.detected = None
        self.processed = 0
        self.active = None
        self.trace = None
        self.raster = None
        self.raster_revision = 0
        self.classes = {}
        self.counts = None
        self.last_sample = 0.
        self.version = 0
        self.state = 'running'

    def check(self):
        if self.cancelled.is_set():
            raise CancelledAnalysis

    def begin(self, stage):
        self.check()
        with self.lock:
            now = perf_counter()
            self._finish_stage(now)
            self.stage, self.stage_started = stage, now
            self.active = self.trace = self.stage_counts = None
            self.last_sample = 0.
            self.version += 1

    def _finish_stage(self, now):
        if self.stage:
            self.durations[self.stage] = self.durations.get(self.stage, 0.) + now - self.stage_started

    @contextmanager
    def time_part(self, name):
        start = perf_counter()
        try:
            yield
        finally:
            with self.lock:
                self.parts[name] = self.parts.get(name, 0.) + perf_counter() - start

    def image_layer(self, array, kind, count=None):
        self.check()
        with self.lock:
            # The producer only publishes arrays which it will no longer write.
            if self.raster is None or self.raster[0] is not array or self.raster[1] != kind:
                self.raster = (array, kind)
                self.raster_revision += 1
            self.version += 1
            if count is not None:
                self.detected = count

    def candidate(self, fiber_id, completed, total, *, traced=None):
        self.check()
        # Check cancellation each iteration. Sample the hot loop for the UI.
        now = perf_counter()
        if traced is not None:
            self.trace = (int(fiber_id), *traced)
        if completed not in (0, total) and now - self.last_sample < .05:
            return
        with self.lock:
            self.active = int(fiber_id)
            self.stage_counts = (completed, total)
            if self.stage == 'geometry':
                self.processed = completed
            self.last_sample = now
            self.version += 1

    def classification(self, fiber_id, category):
        with self.lock:
            self.classes[int(fiber_id)] = category

    def finalize(self, result):
        self.check()
        table = result.table
        manual = table.get('manual_classification')
        visible = table.get('visible_in_overlay')
        visible = table if visible is None else table.loc[visible]
        accepted = visible['included_in_measurement_statistics']
        automatic = accepted & (visible['manual_classification'].isna() if manual is not None else True)
        pending = visible['requires_manual_review'] & ~automatic
        excluded = automatic_exclusion_rows(visible) | visible['automatic_decision'].eq('rejected') | (
            visible['manual_classification'].eq('rejected') if manual is not None else False)
        excluded &= ~accepted & ~pending
        classes = {}
        for fid, auto, review, rejected in zip(visible.fiber_id, automatic, pending, excluded):
            classes[int(fid)] = 'accepted' if auto else 'review' if review else 'excluded' if rejected else 'waiting'
        with self.lock:
            if self.raster is None or self.raster[0] is not result.labels:
                self.raster = (result.labels, 'labels')
                self.raster_revision += 1
            self.classes = classes
            self.counts = dict(accepted=int(automatic.sum()), excluded=int(excluded.sum()), review=int(pending.sum()))
            self.detected = len(visible)
            self.processed = len(visible)
            self.stage_counts = None
            self.version += 1

    def snapshot(self, *, visual=False):
        with self.lock:
            now = self.ended or perf_counter()
            durations = dict(self.durations)
            if self.stage and self.ended is None:
                durations[self.stage] = durations.get(self.stage, 0.) + now - self.stage_started
            counts = self.counts
            if counts is None and self.classes:
                counts = {name: sum(kind == name for kind in self.classes.values())
                          for name in ('accepted', 'review', 'excluded')}
            return dict(state=self.state, stage=self.stage, stage_counts=self.stage_counts,
                        detected=self.detected, processed=self.processed, elapsed=now-self.started,
                        stage_elapsed=now-self.stage_started,
                        counts=counts, durations=durations, parts=dict(self.parts),
                        visual_seconds=self.visual_seconds, active=self.active, version=self.version,
                        raster=self.raster if visual else None, raster_revision=self.raster_revision,
                        trace=self.trace if visual else None, classes=dict(self.classes) if visual else {})

    def stop(self, state):
        with self.lock:
            if state == 'complete' and self.cancelled.is_set():
                state = 'canceled'
            self.ended = now = perf_counter()
            self._finish_stage(now)
            self.active = self.trace = None
            self.state = state
            self.version += 1
            self.finished.set()
        return state

    def request_cancel(self):
        with self.lock:
            if self.state == 'running':
                self.cancelled.set()


@dataclass
class AnalysisOutput:
    pixels: pipeline.PixelAnalysis
    baseline: pipeline.Analysis
    review: ReviewSession | None


class AnalysisJob:
    """Single run with immutable scientific inputs and cooperative cancellation."""

    def __init__(self, image, name, source_sha, request, plan_key, pixel_key,
                 settings, filters, *, cached_pixels=None):
        self.id = uuid.uuid4().hex
        self.image, self.request, self.plan_key, self.pixel_key = image, request, plan_key, pixel_key
        self.progress = AnalysisProgress()
        self.output = None
        self.error = None
        self.thread = Thread(target=self._run, args=(name, source_sha, settings, filters, cached_pixels),
                             name='collagen-analysis', daemon=True)

    def _run(self, name, source_sha, settings, filters, pixels):
        progress = self.progress
        try:
            if pixels is None:
                pixels = pipeline.analyze_pixels(
                    self.image, name, ThresholdSegmenter(**settings['segmentation']),
                    settings['sigma'], settings['min_area'], settings['exclusion_px'],
                    settings['exclusion_regions'], settings.get('boundary_margin_px', 0),
                    exclude_boundary=settings.get('exclude_boundary', True), progress=progress)
            else:
                progress.image_layer(pixels.labels, 'labels', len(pixels.table))
                with progress.lock:
                    progress.processed = len(pixels.table)
            baseline = pipeline.calibrate_analysis(pixels, self.request['calibration'], render=False,
                                                   verification=filters.verification, progress=progress)
            baseline.parameters.update(source_sha256=source_sha,
                                       calibration_source='entered by operator for this original image',
                                       scale_bar_review=self.request['scale_bar_review'])
            progress.begin('review')
            try:
                review = ReviewSession(baseline, FeedbackStore(), name, source_sha,
                                       filters=filters, render=False, progress=progress)
                result = review.result
            except (OSError, sqlite3.Error, ValueError):
                # Preserve the existing read-only baseline fallback.
                review = None
                progress.begin('classify')
                result = select_baseline(baseline, filters, progress=progress)
            progress.finalize(result)
            self.output = AnalysisOutput(pixels, baseline, review)
            state = 'complete'
        except CancelledAnalysis:
            state = 'canceled'
        except (TypeError, ValueError) as error:
            self.error = str(error)
            state = 'failed'
        except Exception:
            logging.getLogger(__name__).exception('Fiber analysis worker failed')
            self.error = 'Analysis could not finish. See the application log for details.'
            state = 'failed'
        finally:
            if progress.stop(state) != 'complete':
                self.output = None
