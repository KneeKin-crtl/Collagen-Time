from contextlib import nullcontext
from dataclasses import dataclass, field
import json
from numbers import Integral, Real
import numpy as np
import pandas as pd
from .preprocessing import preprocess
from .segmentation import ThresholdSegmenter, segmentation_parameters
from .detection import detect
from .geometry import measure
from .morphology import DEFAULTS, FIELDS, exclusion_reasons, shape_features
from .quality import classify, counted_candidates
from .visualization import annotate
from .exclusions import (MINIMUM_FIBER_LENGTH_NM, automatic_exclusion_rows, below_minimum_length, boundary_metadata,
                         boundary_rows, overlap_pixels, validate_regions)
from .id_labels import fiber_id_layout, fiber_id_layer, composite_id_layer
from .verification import (VERIFICATION_VERSION, VerificationSettings, verification_counts,
                           verification_gate, verify_candidates, with_evidence)

DETECTION_FIELDS = ('candidate_threshold_px', 'candidate_morphology_added_px')
COLUMNS = ["image_id", "fiber_id", "calibration_um_per_px", "area_px", "length_um", "mean_diameter_um", "diameter_sd_um", "diameter_samples", "endpoints", "border_touch", "boundary_excluded", "boundary_distance_px", "boundary_sides", "crossing_merge", "review_status", "qc_flags", "diameter_method", "excluded_region", "exclusion_overlap_px", *FIELDS, *DETECTION_FIELDS]
DISTANCE_FIELDS = ['length', 'mean_diameter', 'diameter_sd']
PIXEL_COLUMNS = [c.replace('_um', '_px') for c in COLUMNS if c != 'calibration_um_per_px']


@dataclass
class Analysis:
    original: np.ndarray
    mask: np.ndarray
    labels: np.ndarray
    annotated: np.ndarray
    table: pd.DataFrame
    summary: dict
    parameters: dict = field(default_factory=dict)
    baseline_labels: np.ndarray | None = None
    manual_masks: list = field(default_factory=list)
    centerlines: dict = field(default_factory=dict)
    id_labels: list | None = None
    diameter_points: dict = field(default_factory=dict)
    branch_history: list = field(default_factory=list)
    corrected_paths: dict = field(default_factory=dict)


@dataclass
class PixelAnalysis:
    """Calibration-independent measurements, suitable for a bounded UI cache."""
    original: np.ndarray
    mask: np.ndarray
    labels: np.ndarray
    annotated: np.ndarray
    table: pd.DataFrame
    parameters: dict
    centerlines: dict = field(default_factory=dict)
    diameter_points: dict = field(default_factory=dict)


def analyze_pixels(image, image_id="image", segmenter=None, sigma=0.0, min_area=20,
                   exclusion_px=2.0, exclusion_regions=(), boundary_margin_px=0, *, exclude_boundary=True, progress=None):
    if not isinstance(exclude_boundary, bool):
        raise ValueError('Boundary exclusion must be true or false.')
    if min_area < 1:
        raise ValueError("Minimum area must be positive.")
    if not np.isfinite(exclusion_px) or exclusion_px < 0:
        raise ValueError('Endpoint exclusion must be finite and nonnegative.')
    if (isinstance(boundary_margin_px, bool) or not isinstance(boundary_margin_px, Integral)
            or boundary_margin_px < 0):
        raise ValueError('Boundary exclusion margin must be a nonnegative integer in pixels.')
    boundary_margin_px = int(boundary_margin_px)
    regions_to_exclude = validate_regions(exclusion_regions, image.shape)
    segmenter = segmenter or ThresholdSegmenter()
    if progress:
        progress.begin("preprocess")
    gray = preprocess(image, sigma)
    restored_boundary_pixels = 0
    # Remember complete boundary components from before opening/closing.
    # Opening can erase a narrow connection to the edge or split the candidate.
    if isinstance(segmenter, ThresholdSegmenter):
        if progress:
            progress.begin('background' if segmenter.background_sigma_px else 'threshold')
        raw = segmenter.threshold_mask(gray, **({'progress': progress} if progress else {}))
        if progress:
            progress.image_layer(raw, 'mask')
            if segmenter.opening_radius or segmenter.closing_radius:
                progress.begin('cleanup')
        mask = segmenter.apply_morphology(raw)
    else:
        raw = None
        if progress:
            progress.begin('threshold')
        mask = np.asarray(segmenter(gray))
    if raw is not None and exclude_boundary and (segmenter.opening_radius or segmenter.closing_radius):
        strip = boundary_margin_px + 1
        raw_labels, _ = detect(raw)
        edge_ids = np.unique(np.concatenate((raw_labels[:strip].ravel(), raw_labels[-strip:].ravel(),
                                             raw_labels[:, :strip].ravel(), raw_labels[:, -strip:].ravel())))
        protected = np.isin(raw_labels, edge_ids[edge_ids != 0])
        restored_boundary_pixels = int(np.count_nonzero(protected & ~mask))
        mask |= protected
    if mask.shape != gray.shape or mask.dtype != bool:
        raise ValueError("Segmenter must return a boolean mask at original resolution.")
    if progress:
        progress.begin('detect')
    labels, regions = detect(mask)
    if progress:
        progress.image_layer(labels, 'labels', len(regions))
        progress.begin('geometry')
    rows, objects, centerlines, diameter_points = [], [], {}, {}
    for index, region in enumerate(regions):
        if progress:
            progress.candidate(region.label, index, len(regions))
        component = region.image
        y0, x0, y1, x1 = region.bbox
        threshold_pixels = int(np.count_nonzero(component & raw[y0:y1, x0:x1])) if raw is not None else None
        boundary = boundary_metadata(region.bbox, mask.shape, boundary_margin_px, enabled=exclude_boundary)
        excluded = boundary['boundary_excluded']
        if excluded:
            # Keep the full component for the audit overlay and skip geometry.
            m = dict(length_um=np.nan, mean_diameter_um=np.nan, diameter_sd_um=np.nan,
                     diameter_samples=0, endpoints=[], junctions=[])
            flags = ['border_truncated' if boundary['border_touch'] else 'within_boundary_margin']
            status = 'review_required'
        else:
            m = measure(component, 1.0, exclusion_px, **({"progress": progress} if progress else {}))
            flags, status = classify(m, False, region.area, min_area)
            if boundary['border_touch']:
                flags.append('boundary_contact_included_by_policy')
        overlap = overlap_pixels(component, region.bbox, regions_to_exclude) if regions_to_exclude else 0
        if overlap:
            # Preserve the entire candidate; cutting it would fabricate endpoints.
            flags.append('excluded_region')
            status = 'review_required'
        rows.append(dict(image_id=image_id, fiber_id=region.label,
                         area_px=int(region.area), length_px=m['length_um'],
                         mean_diameter_px=m['mean_diameter_um'], diameter_sd_px=m['diameter_sd_um'],
                         diameter_samples=m['diameter_samples'],
                         endpoints=json.dumps([[int(x + x0), int(y + y0)] for y, x in m['endpoints']]),
                         crossing_merge=bool(m['junctions']), review_status=status,
                         qc_flags=';'.join(flags), diameter_method='' if excluded else '2x_distance_transform_approximation',
                         candidate_threshold_px=threshold_pixels,
                         candidate_morphology_added_px=int(region.area)-threshold_pixels if threshold_pixels is not None else None,
                         excluded_region=bool(overlap), exclusion_overlap_px=overlap, **boundary, **shape_features(component, m, region)))
        objects.append((region.label, component if excluded else m['skeleton'],
                        region.centroid, status == 'accepted', (y0, x0)))
        if excluded:
            if progress:
                progress.candidate(region.label, index+1, len(regions))
            continue
        # Retain existing geometry for display; never recover centerlines from
        # a rendered image, where text could obscure or resemble skeleton pixels.
        centerlines[int(region.label)] = np.argwhere(m['skeleton']).astype(np.int32) + np.asarray((y0,x0),np.int32)
        diameter_points[int(region.label)] = m["diameter_points"] + (y0, x0)
        if progress:
            progress.candidate(region.label, index+1, len(regions), traced=(
                centerlines[int(region.label)], tuple((y+y0, x+x0) for y, x in m['endpoints']),
                diameter_points[int(region.label)], m['length_um'], m['mean_diameter_um'], 'px'))
    parameters = {
        'segmentation': segmentation_parameters(segmenter),
        'boundary_margin_px': boundary_margin_px,
        'restored_boundary_pixels': restored_boundary_pixels,
        'exclude_boundary': exclude_boundary,
        'sigma_px': float(sigma), 'min_area_px': int(min_area), 'endpoint_exclusion_px': float(exclusion_px),
        'exclusion_regions_xyxy': [list(r) for r in regions_to_exclude],
        'exclusion_policy': 'intersecting candidates retained and flagged; excluded from accepted statistics',
    }
    return PixelAnalysis(image, mask, labels, annotate(image, objects, regions_to_exclude),
                         pd.DataFrame(rows, columns=PIXEL_COLUMNS), parameters, centerlines, diameter_points)


def calibrate_analysis(pixels, calibration, render=True, *, min_length_nm=MINIMUM_FIBER_LENGTH_NM, verification=None, progress=None):
    """Calibrate lengths and apply eligibility checks to retained geometry."""
    if calibration is None or not np.isfinite(calibration) or calibration <= 0:
        raise ValueError('Enter a verified, finite, positive calibration in µm/pixel.')
    if (isinstance(min_length_nm, bool) or not isinstance(min_length_nm, Real)
            or not np.isfinite(min_length_nm) or min_length_nm < 0):
        raise ValueError('Minimum fiber length must be finite and nonnegative in nm.')
    if progress:
        progress.begin("screen")
    table = pixels.table.copy()
    for name in DISTANCE_FIELDS:
        table[name + '_um'] = table.pop(name + '_px') * calibration
    table['calibration_um_per_px'] = float(calibration)
    table = table[COLUMNS]
    table['baseline_review_status'] = table.review_status
    table['length_excluded'] = below_minimum_length(table.length_um.to_numpy(dtype=float),
                                                    min_length_nm / 1000)
    reasons = []
    for row in table.to_dict('records'):
        if progress:
            progress.check()
        reasons.append(';'.join(exclusion_reasons(row, DEFAULTS)) if not row['boundary_excluded'] else '')
    table['morphology_reason'] = reasons
    table['morphology_excluded'] = table.morphology_reason.ne('')
    verification = verification if verification is not None else VerificationSettings()
    centerlines = getattr(pixels, 'centerlines', {})
    with progress.time_part('Original-image verification') if progress else nullcontext():
        evidence = verify_candidates(pixels.original, pixels.labels, table, centerlines, verification,
                                     bright=pixels.parameters['segmentation'].get('bright', False),
                                     progress=progress, track_stages=True,
                                     diameter_points=getattr(pixels, 'diameter_points', {}))
    if progress:
        progress.begin('baseline')
    table = with_evidence(table, evidence)
    gates = [verification_gate(row) for row in table.to_dict('records')]
    table['verification_gate_status'] = [gate[0] for gate in gates]
    table['verification_gate_reason'] = ['' if gate[0] == 'high' else gate[2] for gate in gates]
    table['verification_excluded'] = table.verification_gate_status.eq('low')
    excluded = automatic_exclusion_rows(table)
    table['verification_pending'] = (table.verification_gate_status.isin(('unavailable', 'intermediate'))
                                     & table.review_status.eq('accepted') & ~excluded)
    table.loc[excluded | table.verification_pending, 'review_status'] = 'review_required'
    accepted = table[counted_candidates(table)]
    summary = {'candidate_count': len(table), 'accepted_isolated_count': len(accepted),
               'review_required_count': len(table) - len(accepted),
               'length_excluded_count': int(table.length_excluded.sum()),
               'morphology_excluded_count': int(table.morphology_excluded.sum()),
               'boundary_excluded_count': int(boundary_rows(table).sum()),
               'excluded_region_count': int(table.excluded_region.sum()),
               **verification_counts(table),
               'accepted_mean_length_um': float(accepted.length_um.mean()),
               'accepted_mean_diameter_um': float(accepted.mean_diameter_um.mean())}
    parameters = {**pixels.parameters, 'calibration_um_per_px': float(calibration),
                  'verification_version': VERIFICATION_VERSION,
                  'minimum_fiber_length_nm': float(min_length_nm), 'verification_settings': verification.parameters()}
    id_labels = fiber_id_layout(pixels.labels, table) if render else None
    annotated = None
    if render:
        from .visualization import EXCLUDED_COLOR
        annotated = pixels.annotated.copy()
        annotated[np.isin(pixels.labels, table.loc[excluded, 'fiber_id'])] = EXCLUDED_COLOR
        for fiber_id in table.loc[table.verification_pending, 'fiber_id']:
            yx = centerlines.get(fiber_id)
            if yx is not None:
                annotated[yx[:, 0], yx[:, 1]] = EXCLUDED_COLOR
        annotated = composite_id_layer(annotated, fiber_id_layer(pixels.labels, id_labels))
    return Analysis(pixels.original, pixels.mask, pixels.labels, annotated, table, summary, parameters,
                    centerlines=centerlines, id_labels=id_labels,
                    diameter_points=getattr(pixels, 'diameter_points', {}))


def ensure_annotation(result):
    """Materialize detailed display pixels only when shown or exported."""
    if result.id_labels is None:
        result.id_labels = fiber_id_layout(result.labels, result.table)
    if result.annotated is None:
        from .visualization import centerline_annotation
        image = centerline_annotation(result.original, result.table, result.centerlines,
                                      result.parameters.get('exclusion_regions_xyxy', ()), result.labels)
        result.annotated = composite_id_layer(image, fiber_id_layer(result.labels, result.id_labels))
    return result.annotated


def analyze(image, calibration, image_id="image", segmenter=None, sigma=0.0, min_area=20,
            exclusion_px=2.0, exclusion_regions=(), boundary_margin_px=0, *, min_length_nm=MINIMUM_FIBER_LENGTH_NM,
            exclude_boundary=True, verification=None):
    if calibration is None or not np.isfinite(calibration) or calibration <= 0:
        raise ValueError('Enter a verified, finite, positive calibration in µm/pixel.')
    return calibrate_analysis(analyze_pixels(image, image_id, segmenter, sigma, min_area,
                                           exclusion_px, exclusion_regions, boundary_margin_px, exclude_boundary=exclude_boundary), calibration,
                              min_length_nm=min_length_nm, verification=verification)
