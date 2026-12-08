"""Offline Streamlit component; browser sends original-pixel coordinates only."""
import base64
import json
from io import BytesIO

import cv2
import numpy as np
import pandas as pd
from PIL import Image
import streamlit as st
import streamlit.components.v1 as components

from .resources import resource_root
from .exclusions import BOUNDARY_REASON, LENGTH_REASON
from .quality import approval_block_details, counted_candidates, review_states

editor_path = resource_root() / 'assets' / 'fiber_editor'
fiber_editor = components.declare_component('fiber_editor', path=str(editor_path))


@st.cache_data(show_spinner=False, max_entries=2)
def image_url(rgb):
    output = BytesIO()
    Image.fromarray(rgb).save(output, format='PNG', compress_level=1)
    return 'data:image/png;base64,' + base64.b64encode(output.getvalue()).decode('ascii')


@st.cache_data(show_spinner=False, max_entries=2)
def original_preview(image):
    """Encode decoded source pixels losslessly when PNG supports their dtype.

    Color-channel order changes only for OpenCV encoding. No normalization,
    annotations, resizing, or changes to the source array are applied to uint8
    or uint16 images. Other TIFF types require an explicitly labeled preview.
    """
    array = np.asarray(image)
    note = ''
    if array.dtype.kind == 'u' and array.dtype.itemsize in (1, 2):
        pixels = array.astype(np.uint8 if array.dtype.itemsize == 1 else np.uint16, copy=True)
    else:
        from .visualization import display_rgb
        pixels = display_rgb(array)
        note = ('Browser display conversion for this TIFF pixel type; original pixel '
                'values and resolution are preserved in analysis and downloads.')
    if pixels.ndim == 3:
        pixels = cv2.cvtColor(pixels, cv2.COLOR_RGBA2BGRA if pixels.shape[2] == 4 else cv2.COLOR_RGB2BGR)
    success, encoded = cv2.imencode('.png', pixels, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not success:
        raise ValueError('Could not encode the original image preview.')
    return 'data:image/png;base64,' + base64.b64encode(encoded).decode('ascii'), note


def editor_assets(result):
    """Immutable display/identity layers; encode once per geometry, not per click."""
    from .geometry import path_graph, skeleton_graph
    from .visualization import display_rgb
    labels = result.labels
    if int(labels.max(initial=0)) >= 2**24:
        raise ValueError('Interactive review supports fewer than 16,777,216 object IDs per image.')
    encoded = np.empty(labels.shape + (3,), np.uint8)
    for channel in range(3):
        encoded[...,channel] = (labels >> (channel * 8)) & 255
    # One pixel can belong to multiple measured masks. Keep the hit map
    # intact and restore only the pixels hidden by a later outline.
    hidden = {}
    baseline = getattr(result, 'baseline_labels', None)
    if baseline is not None and baseline is not labels:
        yy, xx = np.where((baseline != labels) & (baseline != 0))
        for y, x in zip(yy.tolist(), xx.tolist()):
            hidden.setdefault(int(baseline[y, x]), []).append([x, y])
    for fiber_id, (y0, x0, y1, x1), mask in getattr(result, 'manual_masks', ()):
        yx = np.argwhere(mask & (labels[y0:y1, x0:x1] != fiber_id))
        if yx.size:
            hidden[int(fiber_id)] = (yx + (y0, x0))[:, ::-1].tolist()
    original, note = original_preview(result.original)
    junction_counts = {}
    table = getattr(result, 'table', None)
    measured_paths = dict(zip(table.fiber_id, table.length_um)) if table is not None else {}
    corrected_paths = getattr(result, 'corrected_paths', {})
    for fiber_id, pixels in getattr(result, 'centerlines', {}).items():
        if not len(pixels):
            continue
        if fiber_id in corrected_paths:
            graph = path_graph(corrected_paths[fiber_id])
        elif np.isfinite(measured_paths.get(fiber_id, np.nan)):
            # An isolated measured path already passed the junction check.
            junction_counts[int(fiber_id)] = 0
            continue
        else:
            local = pixels - pixels.min(axis=0)
            skeleton = np.zeros(tuple(local.max(axis=0) + 1), dtype=bool)
            skeleton[tuple(local.T)] = True
            graph = skeleton_graph(skeleton)
        junction_counts[int(fiber_id)] = sum(len(links) > 2 for links in graph.values())
    return dict(original_image=original, original_note=note,
                base_image=image_url(display_rgb(result.original)), label_map=image_url(encoded),
                hidden_mask_pixels=hidden,
                junction_counts=junction_counts,
                centerlines={int(i): yx[:, ::-1].tolist()
                             for i, yx in getattr(result, 'centerlines', {}).items()},
                corrected_paths={int(i): [path[:, ::-1].tolist() for path in paths]
                                 for i, paths in getattr(result, 'corrected_paths', {}).items()},
                diameter_points={int(i): yx[:, ::-1].tolist()
                                 for i, yx in getattr(result, 'diameter_points', {}).items()})


def label_sprite(labels, item):
    """Small native-pixel ID layers, preserving the existing OpenCV glyphs."""
    from .id_labels import FONT
    x0,y0,x1,y1 = item['box_xyxy']
    ax,ay = item['anchor_xy']
    left,top = max(0,min(x0,ax)-2),max(0,min(y0,ay)-2)
    right,bottom = min(labels.shape[1],max(x1,ax+1)+2),min(labels.shape[0],max(y1,ay+1)+2)
    leaders = np.zeros((bottom-top,right-left,4), np.uint8)
    text = leaders.copy()
    shift = np.asarray((left,top))
    start,anchor = np.asarray(item['leader_start_xy'])-shift,np.asarray(item['anchor_xy'])-shift
    cv2.line(leaders,tuple(start),tuple(anchor),(0,0,0,255),1,cv2.LINE_AA)
    leaders[labels[top:bottom,left:right] != 0] = 0
    cv2.putText(text,item['text'],tuple(np.asarray(item['text_xy'])-shift),FONT,
                item['font_scale'],(0,0,0,255),item['font_thickness'],cv2.LINE_AA)
    def encode(pixels):
        output = BytesIO()
        Image.fromarray(pixels).save(output,format='PNG',compress_level=1)
        return 'data:image/png;base64,'+base64.b64encode(output.getvalue()).decode('ascii')
    from .feedback import fingerprint
    return dict(fiber_id=item['fiber_id'], sprite_key=fingerprint(item), x=left, y=top,
                leader_image=encode(leaders), text_image=encode(text))


def editor_objects(table):
    """Small changing decision records, separate from immutable image payloads."""
    objects=[]
    for row, state, included in zip(table.to_dict('records'), review_states(table), counted_candidates(table)):
        if not row.get('visible_in_overlay',True):
            continue
        boundary = bool(row.get('boundary_excluded', row.get('border_touch', False)))
        short = bool(row.get('length_excluded', False))
        verification_excluded = bool(row.get('verification_excluded', False))
        verification_reviewable = bool(row.get('verification_reviewable', False))
        verification_reason = (row.get('verification_gate_reason') or row.get('verification_reason', '')).replace(';', ' · ')
        exclusion = BOUNDARY_REASON if boundary else LENGTH_REASON if short else None
        if verification_excluded and not exclusion:
            exclusion = verification_reason
        morphology = row.get('morphology_reason', '')
        measurements = []
        if morphology or exclusion:
            for key, label in [('aspect_ratio', 'Aspect ratio'), ('circularity', 'Circularity'),
                               ('length_to_width', 'Length-to-width'), ('directional_coherence', 'Local coherence')]:
                value = row.get(key)
                measurements.append(f'{label} {value:.2f}' if pd.notna(value) else f'{label} unavailable')
            continuous = 'yes' if row.get('continuous_centerline') is True else 'no'
            measurements.append(f'Continuous centerline {continuous}')
        category=row.get('selection_category','accepted' if row['review_status']=='accepted' else 'ambiguous')
        automatic=row.get('automatic_category',category)
        manual=row.get('manual_classification')
        hard = not row.get('manual_accept_eligible',
                           automatic not in ('too_small', 'ambiguous') or verification_reviewable)
        # A superseded object has no editable visible mask. Remaining hard gates
        # cannot be waived by a color change; the explicit human label is saved.
        finite=np.isfinite([row.get('length_um',np.nan),row.get('mean_diameter_um',np.nan)]).all()
        # Thousands of unreviewed candidates do not need repeated diagnostic
        # prose in every save response. Supply it when a saved approval is gated.
        details={}
        if manual=='accepted' and hard:
            blocked=approval_block_details(row)
            details=dict(accept_block_message=blocked['message'],can_outline=blocked['can_outline'])
        saved_event=row.get('last_correction_id')
        try:
            saved_event=int(saved_event) if saved_event is not None and np.isfinite(saved_event) else 0
        except (TypeError,ValueError):
            saved_event=0
        verification = {name: float(row['verification_' + name]) if pd.notna(row.get('verification_' + name)) else None
                        for name in ('confidence', 'contrast', 'evidence', 'ridge_support', 'cross_section_support',
                                     'cross_section_samples', 'samples')}
        objects.append(dict(fiber_id=int(row['fiber_id']), accepted=bool(included),
                            approved=state in ('automatic_accepted', 'manual_accepted'),
                            review_state=state,
                            branch_editable=not row.get('boundary_excluded', False),
                            centerline_locked=bool(row.get('centerline_locked', False)),
                            length_excluded=short,
                            morphology_excluded=bool(row.get('morphology_excluded', False)),
                            morphology_reason=morphology,
                            shape_details=' · '.join(measurements),
                            locked_exclusion=exclusion,
                            verification_excluded=verification_excluded,
                            verification_reviewable=verification_reviewable,
                            verification_status=row.get('verification_gate_status', row.get('verification_status', 'unavailable')),
                            verification_reason=verification_reason,
                            verification=verification,
                            guided_eligible=not exclusion and
                            (automatic == 'accepted' or verification_reviewable or state == 'needs_review'),
                            measurable=bool(finite and not hard),
                            length_um=float(row['length_um']) if pd.notna(row.get('length_um')) and np.isfinite(row['length_um']) else None,
                            mean_diameter_um=float(row['mean_diameter_um']) if pd.notna(row.get('mean_diameter_um')) and np.isfinite(row['mean_diameter_um']) else None,
                            diameter_samples=int(row.get('diameter_samples', 0)),
                            endpoints=json.loads(row.get('endpoints', '[]')),
                            category=category, automatic_category=automatic,
                            automatic_decision=row.get('automatic_decision'),
                            classifier_suggestion=row.get('automatic_classification'),
                            source=row.get('object_source', 'detected'),
                            area_px=int(row.get('area_px', 0)),
                            threshold_px=int(row['candidate_threshold_px']) if pd.notna(row.get('candidate_threshold_px')) else None,
                            morphology_px=int(row['candidate_morphology_added_px']) if pd.notna(row.get('candidate_morphology_added_px')) else None,
                            manual=manual if isinstance(manual,str) else None,
                            saved_event=saved_event,
                            can_accept=bool(finite and not hard and not exclusion
                                            and (not morphology or row.get('morphology_override_available', finite))),
                            automatic_reason=row.get('automatic_exclusion_reason',row.get('qc_flags','')),
                            reason=row.get('exclusion_reason',row.get('qc_flags','')),
                            needs_review=state == 'needs_review',
                            **details))
    return objects
