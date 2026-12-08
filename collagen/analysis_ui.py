"""A read-only preview and polling fragment for an analysis worker."""
from math import ceil, isfinite
from time import perf_counter

import numpy as np
import streamlit as st
import streamlit.components.v1 as components

from .analysis_job import STAGES
from .editor import image_url
from .resources import resource_root
from .visualization import display_rgb

live_canvas = components.declare_component(
    'live_analysis', path=str(resource_root() / 'assets' / 'fiber_editor' / 'monitor'))


def _trace_preview(trace):
    if trace is None:
        return None
    fid, points, ends, samples, length, diameter, unit = trace

    def sample(values):
        if values is None:
            return []
        return values[::max(1, ceil(len(values) / 1200))].tolist()

    return dict(id=fid, points=sample(points), ends=[(int(y), int(x)) for y, x in ends], samples=sample(samples),
                length=round(float(length), 4) if isfinite(length) else None,
                diameter=round(float(diameter), 4) if isfinite(diameter) else None, unit=unit)


def preview_payload(job, snapshot, acknowledged):
    """Encode downsampled source and ID rasters at most once per revision."""
    cache = getattr(job, 'preview_cache', None)
    if cache is None:
        step = ceil(max(job.image.shape[:2]) / 1024)
        source = image_url(display_rgb(job.image[::step, ::step]))
        cache = job.preview_cache = dict(step=step, source=source, revision=None, encoded=None)
    revision = snapshot['raster_revision']
    if snapshot['raster'] and cache['revision'] != revision:
        array, _ = snapshot['raster']
        step = cache['step']
        ids = array[::step, ::step].astype(np.uint32)
        rgb = np.empty((*ids.shape, 3), np.uint8)
        for channel in range(3):
            rgb[..., channel] = (ids >> (channel * 8)) & 255
        cache.update(revision=revision, encoded=image_url(rgb))
    return dict(job=job.id, step=cache['step'], version=snapshot['version'],
                original=cache['source'] if acknowledged.get('job') != job.id else None,
                raster=cache['encoded'] if acknowledged.get('raster') != revision else None,
                raster_revision=revision, active=snapshot['active'],
                classes=snapshot['classes'], trace=_trace_preview(snapshot['trace']))


def visual_preview(job, snapshot):
    started = perf_counter()
    payload = preview_payload(job, snapshot, getattr(job, 'preview_ack', {}))
    value = live_canvas(**payload, key='analysis-preview-' + job.id, default=None)
    if isinstance(value, dict):
        job.preview_ack = value
    with job.progress.lock:
        job.progress.visual_seconds += perf_counter() - started


def render_monitor(job, *, visualization, refresh_ms, active):
    @st.fragment(run_every=refresh_ms / 1000 if active else None)
    def monitor():
        if active and job.progress.finished.is_set():
            st.rerun()
        snap = job.progress.snapshot(visual=visualization)
        status = snap['state']
        st.subheader('Analysis progress')
        if status == 'running':
            stage = STAGES.get(snap['stage'], 'Starting analysis')
            st.markdown(f'**{stage}** · Provisional results')
            if job.progress.cancelled.is_set():
                st.info('Cancel requested. The current operation will finish before the worker stops.')
            elif st.button('Cancel Analysis', key='cancel-analysis'):
                job.progress.request_cancel()
                st.info('Cancel requested. Waiting for the current operation to finish.')
            counts = snap['stage_counts']
            if counts and counts[1]:
                st.progress(counts[0] / counts[1], text=f'This stage · {counts[0]:,} / {counts[1]:,} candidates')
            else:
                st.html('<progress aria-label="Processing stage with unknown duration" style="width:100%"></progress>')
            if (snap['stage'] == 'classify' and counts and counts[0] >= 32
                    and counts[1] - counts[0] >= 10 and snap['stage_elapsed'] >= 1.0):
                remaining = (counts[1] - counts[0]) * snap['stage_elapsed'] / counts[0]
                st.caption(f'Classification estimate based on completed candidates · about {remaining:.0f} s remaining in this stage.')
            else:
                st.caption('Overall remaining time is unavailable. The stages have different workloads.')
        elif status == 'complete':
            st.success('Analysis complete. Results are ready for manual review.')
            st.progress(1., text='Analysis complete')
        elif status == 'canceled':
            st.info('Analysis canceled. This preview is incomplete. Any previously completed analysis is still available.')
        else:
            st.error(job.error or 'Analysis failed. This preview is incomplete.')

        totals = snap['counts'] or {}
        labels = (
            ('Candidates detected', snap['detected']),
            ('Geometry processed', snap['processed']),
            ('Automatically accepted', totals.get('accepted')),
            ('Excluded', totals.get('excluded')),
            ('Requires review', totals.get('review')),
            ('Elapsed', f"{snap['elapsed']:.1f} s"),
        )
        for col, (label, value) in zip(st.columns(6), labels):
            col.metric(label, '—' if value is None else f'{value:,}' if isinstance(value, int) else value)

        stages = []
        for key, name in STAGES.items():
            if key == snap['stage'] and status != 'complete':
                state = {'running': 'Processing', 'failed': 'Failed', 'canceled': 'Canceled'}[status]
            elif key in snap['durations']:
                state = 'Completed'
            else:
                state = 'Skipped or cached' if status == 'complete' else 'Pending'
            stages.append(f'{name} · {state}')
        # Compact wrap keeps the image visible without forcing a long checklist.
        st.caption(' • '.join(stages))
        if visualization and status != 'complete':
            visual_preview(job, snap)
            st.caption('Live images use a reduced-resolution display. Lengths shown in pixels are uncalibrated geometry previews.')
        details = st.expander('Analysis Performance')
        with details:
            timing = {STAGES[key]: f'{value:.3f} s' for key, value in snap['durations'].items()}
            timing.update({f'{key} (part of stages above)': f'{value:.3f} s'
                           for key, value in snap['parts'].items()})
            timing['Visualization preparation (UI thread, overlaps processing)'] = f"{snap['visual_seconds']:.3f} s"
            timing['Total processing'] = f"{snap['elapsed']:.3f} s"
            for label, value in timing.items():
                st.text(f'{label} · {value}')

    monitor()
