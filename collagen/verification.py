"""Original-pixel evidence for detected traces. Measurements and masks are read-only."""
import json
from dataclasses import asdict, dataclass
from functools import lru_cache
from numbers import Real

import numpy as np
import pandas as pd
from scipy.ndimage import map_coordinates
from scipy.spatial import cKDTree
from skimage.color import rgb2gray
from skimage.filters import sato

from .geometry import ordered_path, skeleton_graph

VERIFICATION_VERSION = 2

FIELDS = (
    'verification_status', 'verification_confidence', 'verification_contrast',
    'verification_evidence', 'verification_one_sided_evidence', 'verification_samples',
    'verification_polarity', 'verification_neighbor_id', 'verification_neighbor_distance_px',
    'verification_parallel_fraction', 'verification_shared_mask', 'verification_separation',
    'verification_ridge_support', 'verification_bracketed_fraction', 'verification_preset',
    'verification_cross_section_support', 'verification_cross_section_samples',
    'verification_measurement_supported', 'verification_reason',
)

PRESETS = {'Lenient': (-.015, -.15, -8.), 'Balanced': (0., 0., 0.), 'Strict': (.02, .15, 8.)}


@dataclass(frozen=True)
class VerificationSettings:
    enabled: bool = True
    polarity: str = 'auto'
    minimum_local_contrast: float = .04
    minimum_centerline_evidence: float = .60
    minimum_confidence: float = 70.
    exclusion_confidence: float = 40.
    exclude_halos: bool = True
    exclude_duplicates: bool = True
    neighbor_sensitivity: float = .5
    preset: str = 'Balanced'

    def __post_init__(self):
        if not isinstance(self.preset, str) or self.preset not in PRESETS:
            raise ValueError('Choose Lenient, Balanced, or Strict fiber verification.')
        if self.polarity not in ('auto', 'dark', 'bright'):
            raise ValueError('Choose dark, bright, or match detection polarity.')
        if not all(isinstance(value, bool) for value in (self.enabled, self.exclude_halos, self.exclude_duplicates)):
            raise ValueError('Verification switches must be true or false.')
        for name, maximum in (
            ('minimum_local_contrast', 1), ('minimum_centerline_evidence', 1),
            ('minimum_confidence', 100), ('exclusion_confidence', 100), ('neighbor_sensitivity', 1),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Real) or not 0 <= value <= maximum:
                raise ValueError(f'{name} must be between 0 and {maximum}.')
        if self.exclusion_confidence > self.minimum_confidence:
            raise ValueError('The exclusion score must be at or below the high-confidence score.')

    def parameters(self):
        return asdict(self)


def _luminance(image):
    pixels = np.asarray(image)
    return rgb2gray(pixels[..., :3]) if pixels.ndim == 3 else pixels.astype(float, copy=False)


def _relative(signal, reference):
    scale = np.maximum(np.maximum(np.abs(signal), np.abs(reference)), np.finfo(float).tiny)
    return np.clip((signal - reference) / scale, -1, 1)


def _median(values, keep):
    return np.ma.median(np.ma.array(values, mask=~keep), axis=1).filled(np.nan)


def _trace_stations(centerline, width, *, ordered=False):
    points = np.asarray(centerline)
    if len(points) < 3:
        return None
    path = points
    if not ordered:
        offset = points.min(axis=0)
        local = points - offset
        skeleton = np.zeros(local.max(axis=0) + 1, bool)
        skeleton[tuple(local.T)] = True
        graph = skeleton_graph(skeleton)
        ends = [point for point, edges in graph.items() if len(edges) == 1]
        if len(ends) != 2 or any(len(edges) > 2 for edges in graph.values()):
            return None
        path = np.asarray(ordered_path(graph, min(ends))) + offset
        if len(path) != len(graph):
            return None

    distance = np.r_[0., np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))]
    length = distance[-1]
    margin = min(width / 2, length / 6)
    stations = np.linspace(margin, length - margin, min(48, max(3, int(length / 2) + 1)))
    step = max(2., width / 2)

    def at(locus):
        return np.column_stack([np.interp(locus, distance, values) for values in path.T])

    tangent = at(stations + step) - at(stations - step)
    norm = np.linalg.norm(tangent, axis=1)
    usable = norm > 0
    if not usable.any():
        return None
    return at(stations[usable]), tangent[usable] / norm[usable, None]


def _flank(image, labels, source, outline, fiber_id, core, centers, normal, width, sign, *, wall=False):
    # Sample immediately outside the contiguous mask. Stop at another label
    # (or a re-entry into the same mask on a curved trace).
    offsets = np.arange(1., max(14, 2.5 * width + 9))
    coords = np.rint(centers[:, None] + normal[:, None] * offsets[None, :, None]).astype(int)
    y, x = coords[..., 0], coords[..., 1]
    inside = (y >= 0) & (x >= 0) & (y < labels.shape[0]) & (x < labels.shape[1])
    y = y.clip(0, labels.shape[0] - 1)
    x = x.clip(0, labels.shape[1] - 1)
    owner = np.where(inside, labels[y, x], -1)
    if outline is not None:
        (top, left, bottom, right), mask = outline
        in_box = (y >= top) & (y < bottom) & (x >= left) & (x < right)
        owns = in_box & mask[(y - top).clip(0, mask.shape[0] - 1), (x - left).clip(0, mask.shape[1] - 1)]
    else:
        owns = (owner == fiber_id) if source is labels else (source[y, x] == fiber_id)
    outside = np.maximum.accumulate(~(inside & owns), axis=1)
    blocked = np.maximum.accumulate(outside & (owner != 0), axis=1)
    step = np.cumsum(outside, axis=1)
    context = outside & ~blocked & (step <= max(4, width / 2 + 3))
    values = image[y, x]
    background = _median(values, context)
    near = _median(values, context & (step <= max(2, width / 3)))
    scale = np.maximum(np.maximum(np.abs(background), np.abs(core)), np.finfo(float).tiny)
    noise = 1.4826 * _median(np.abs(values - background[:, None]), context) / scale
    near_neighbors = outside & (owner > 0) & (owner != fiber_id) & (step <= max(7, width + 6))
    ids = set(owner[near_neighbors].tolist())
    result = (sign * _relative(core, background), sign * _relative(core, near), noise, ids)
    if not wall:
        return result
    # Use the first exterior samples to estimate the local background trend.
    # A broad trough can be darker than both flanks while its slopes continue
    # smoothly through the mask walls. Subtract the extrapolated drift and
    # look for a residual transition near each actual wall.
    near_context = context & (step <= 2)
    far_context = context & (step > 2)
    two_samples = context.sum(axis=1) == 2
    near_context[two_samples] = context[two_samples] & (step[two_samples] == 1)
    far_context[two_samples] = context[two_samples] & (step[two_samples] == 2)
    distance = np.broadcast_to(offsets, values.shape)
    near_value, far_value = _median(values, near_context), _median(values, far_context)
    near_dist, far_dist = _median(distance, near_context), _median(distance, far_context)
    slope = (far_value - near_value) / (far_dist - near_dist)
    wall_index = np.argmax(outside, axis=1)
    inner_index = np.maximum(0, wall_index - 1)
    inner_value = values[np.arange(len(core)), inner_index]
    inner_dist = offsets[inner_index]
    # When a one-pixel wall has no interior flank sample, use the centerline itself.
    inner_value = np.where(wall_index > 0, inner_value, core)
    inner_dist = np.where(wall_index > 0, inner_dist, 0.)
    residual_core = sign * _relative(core, near_value - slope * near_dist)
    residual_edge = sign * _relative(inner_value, near_value - slope * (near_dist - inner_dist))
    fitted_background = near_value[:, None] + slope[:, None] * (distance - near_dist[:, None])
    drift_noise = 1.4826 * _median(np.abs(_relative(values, fitted_background)), context)
    floor = np.maximum(.0015, 1.2 * drift_noise)
    available = np.isfinite(residual_core) & np.isfinite(residual_edge)
    sharp_edge = residual_edge >= np.maximum(floor, .2 * result[1])
    localized = available & (residual_edge >= floor) & ((residual_core >= floor) | sharp_edge)
    return *result, available, localized


@dataclass
class _Profile:
    centers: np.ndarray
    tangent: np.ndarray
    core: np.ndarray
    width: float
    contrast: float | None
    evidence: float
    one_sided: float
    strength: float
    reverse_fraction: float
    supported_flanks: np.ndarray
    missing_flank: float
    neighbors: set
    can_anchor: bool
    shape_quality: float
    unsupported_span: bool
    ridge_support: float | None
    unsupported_bridge: bool
    faint_bilateral: float
    bracketed_fraction: float
    cross_section_support: float | None
    cross_section_samples: int


def _ridge_sampler(image, sign):
    """Measure multiscale Sato alignment on demand in padded original-image tiles."""
    tile_size = 128
    banks = ((.7, 1., 1.5, 2.), (1., 2., 3., 5.), (2., 4., 6., 9.), (3., 6., 9., 14.))

    @lru_cache(maxsize=24)
    def tile(ty, tx, bank):
        scales = banks[bank]
        pad = int(np.ceil(5 * scales[-1]))
        y, x = max(0, ty-pad), max(0, tx-pad)
        roi = image[y:ty+tile_size+pad, x:tx+tile_size+pad]
        return y, x, sato(roi, sigmas=scales, black_ridges=sign < 0)

    def sample(centers, normal, width, raw_support):
        bank = int(np.searchsorted([5., 10., 20.], width))
        step = max(1.5, .55 * width)
        offsets = step * np.array([-1., -.5, 0., .5, 1.])
        coords = centers[:, None] + normal[:, None] * offsets[None, :, None]
        usable = np.all((coords >= 0) & (coords < np.asarray(image.shape)-1), axis=(1, 2))
        if width > 44 or not usable.any():
            return None
        values = np.zeros((len(centers), len(offsets)))
        keys = (centers // tile_size).astype(int) * tile_size
        for ty, tx in np.unique(keys[usable], axis=0):
            indexes = usable & np.all(keys == (ty, tx), axis=1)
            y, x, response = tile(int(ty), int(tx), bank)
            values[indexes] = map_coordinates(response, (coords[indexes] - (y, x)).transpose(2, 0, 1),
                                               order=1, mode='nearest')
        core = values[:, 2]
        aligned = (core > 0) & (core >= .85 * values.max(axis=1))
        return float(np.mean((aligned & raw_support)[usable]))

    return sample


def _profile(image, labels, source, outline, fiber_id, centerline, row, sign, *, ordered=False, ridge=None):
    width = row['mean_diameter_um'] / row['calibration_um_per_px']
    if not np.isfinite(width) or width <= 0:
        width = max(2., row['area_px'] / max(1, len(centerline)))
    trace = _trace_stations(centerline, width, ordered=ordered)
    if trace is None:
        return None
    centers, tangent = trace
    # Interpolate intensity only on the measured centerline. Background values
    # use raw pixel samples with explicit label-0 membership.
    core = map_coordinates(image, centers.T, order=1, mode='nearest')
    normal = tangent[:, ::-1] * np.array([-1, 1])
    left, left_near, noise_left, ids_left, left_wall, left_local = _flank(
        image, labels, source, outline, fiber_id, core, centers, normal, width, sign, wall=True)
    right, right_near, noise_right, ids_right, right_wall, right_local = _flank(
        image, labels, source, outline, fiber_id, core, centers, -normal, width, sign, wall=True)
    bilateral = np.minimum(left, right)
    strongest = np.fmax(left, right)
    noise = np.fmax(noise_left, noise_right)
    noise_floor = np.maximum(.003, 1.2 * noise)
    # A one-sided edge does not count as an independently supported section.
    near_evidence = np.minimum(left_near, right_near)
    sharp = near_evidence >= np.maximum(.0015, .12 * bilateral)
    supported = (bilateral >= noise_floor) & sharp
    faint = (bilateral >= np.maximum(.0015, 1.2 * noise)) & sharp
    one_sided = strongest >= noise_floor
    sides = np.column_stack([left, right]) >= noise_floor[:, None]
    missing = (np.isnan(left) | np.isnan(right)) & one_sided
    shape = row.get('directional_coherence')
    shape_quality = float(np.clip(shape, 0, 1)) if shape is not None and np.isfinite(shape) else .75
    can_anchor = (not row.get('boundary_excluded', False) and not row.get('excluded_region', False)
                  and row.get('baseline_review_status', row['review_status']) == 'accepted'
                  and 'superseded_by_manual_outline' not in row.get('qc_flags', ''))
    contrast = float(max(0., np.median(bilateral[np.isfinite(bilateral)]))) if np.isfinite(bilateral).any() else None
    strength = np.median(strongest[np.isfinite(strongest)]) if np.isfinite(strongest).any() else 0.
    # Require the local signal to fall below noise on both sides. An
    # occluded flank alone cannot establish a gap or unsupported extension.
    missing_signal = np.isfinite(bilateral) & ~one_sided & ~faint
    stations = np.linalg.norm(np.diff(centers, axis=0), axis=1)
    steps = max(2, int(np.ceil(width / max(.001, np.median(stations)))) + 1) if len(stations) else 2
    gap = supported.any() and '1' * steps in ''.join('1' if item else '0' for item in missing_signal)
    supported_indices = np.flatnonzero(supported)
    bridge = len(supported_indices) > 1 and '1' * steps in ''.join(
        '1' if item else '0' for item in missing_signal[supported_indices[0]:supported_indices[-1]])
    raw_support = faint | one_sided
    ridge_support = ridge(centers, normal, width, raw_support) if ridge and raw_support.any() else None
    bracketed = (_bracketed_fraction(image, centers, normal, core, width, sign, noise_floor)
                 if width >= 5. and raw_support.any() else 0.)
    observed_sections = int(np.count_nonzero(left_wall & right_wall))
    local = faint & left_local & right_local
    unsupported_sections = left_wall & right_wall & ~local
    local_gap = local.any() and '1' * steps in ''.join('1' if item else '0' for item in unsupported_sections)
    local_support = float(np.mean(local)) if observed_sections else None
    return _Profile(centers, tangent, core, width, contrast, float(np.mean(supported)),
                    float(np.mean(one_sided)), float(max(0., strength)), float(np.mean(strongest < -.003)),
                    sides, float(np.mean(missing)), ids_left | ids_right, can_anchor, shape_quality,
                    bool(gap or local_gap), ridge_support, bool(bridge), float(np.mean(faint)), bracketed,
                    local_support, observed_sections)


def _bracketed_fraction(image, centers, normal, core, width, sign, noise_floor):
    """Check for stronger raw peaks straddling a trace inside one broad detection."""
    distances = width * np.array([-.5, -.4, -.3, -.2, .2, .3, .4, .5])
    positions = centers[:, None] + normal[:, None] * distances[None, :, None]
    in_image = np.all((positions >= 0) & (positions < np.asarray(image.shape)-1), axis=(1, 2))
    values = map_coordinates(image, positions.transpose(2, 0, 1), order=1, mode='nearest')
    contrast = sign * _relative(values, core[:, None])
    strongest_on_both_sides = np.minimum(contrast[:, :4].max(axis=1), contrast[:, 4:].max(axis=1))
    return float(np.mean(in_image & (strongest_on_both_sides >= np.fmax(.025, noise_floor))))


def _assessment(profile, settings):
    contrast_delta, evidence_delta, score_delta = PRESETS[settings.preset]
    contrast_limit = np.clip(settings.minimum_local_contrast + contrast_delta, 0, 1)
    evidence_limit = np.clip(settings.minimum_centerline_evidence + evidence_delta, 0, 1)
    contrast_score = min(1., (profile.contrast or 0) / max(.025, contrast_limit))
    confidence = 100 * (.30 * contrast_score + .20 * profile.evidence
                        + .20 * (profile.cross_section_support or 0)
                        + .20 * profile.one_sided + .10 * profile.shape_quality
                        + .11 * profile.missing_flank)
    confidence = min(confidence, 100.)
    reasons = []
    if profile.contrast is not None and profile.contrast < contrast_limit:
        reasons.append('Insufficient local contrast')
    if profile.evidence < evidence_limit:
        reasons.append('Insufficient original image evidence')
    if profile.unsupported_span:
        reasons.append('Unsupported span along centerline')
    if profile.ridge_support is not None and profile.ridge_support < max(.15, .35 + evidence_delta):
        confidence = max(0., confidence - 8.)
        reasons.append('Centerline has weak alignment with an original-image ridge')
    if profile.bracketed_fraction >= .65:
        confidence = max(0., confidence - 12.)
        reasons.append('Stronger parallel signals on both sides of centerline')
    if profile.unsupported_bridge:
        return min(confidence, settings.exclusion_confidence), 'low', 'Unsupported connection between visible sections', False
    if profile.contrast is not None and profile.one_sided < .2 and profile.faint_bilateral < .2:
        return confidence, 'low', 'No independent fiber structure', False
    enough_sections = profile.cross_section_samples >= max(3, np.ceil(len(profile.centers) * .5))
    if not enough_sections or profile.ridge_support is None:
        if enough_sections and profile.faint_bilateral < .2 and profile.one_sided > .35:
            return confidence, 'low', 'Background intensity artifact or one-sided edge', False
        reason = ('Insufficient original-image comparisons at both mask edges' if not enough_sections
                  else 'Ridge alignment is unavailable along the measured centerline')
        return None, 'unavailable', reason, False
    localized = profile.cross_section_support
    required = max(.5, evidence_limit)
    if localized < required:
        reasons.append('Original signal does not form sustained edges at the mask boundary')
    measurable = (localized >= .5 and profile.ridge_support >= .35 and not profile.unsupported_span
                  and profile.bracketed_fraction < .65)
    if (not reasons and confidence >= min(100., settings.minimum_confidence + score_delta)
            and profile.evidence > 0 and measurable):
        return confidence, 'high', '', True
    # Weak but persistent ridges remain available for original-image review.
    reviewable = profile.evidence >= .25 or profile.one_sided >= .55
    corroborated = ((profile.ridge_support or 0) >= .35
                    and (profile.evidence >= .25 or profile.missing_flank >= .45))
    faint_ridge = profile.faint_bilateral >= .55 and (profile.ridge_support or 0) >= .55
    if faint_ridge or (reviewable and (confidence >= settings.exclusion_confidence or corroborated)):
        return confidence, 'intermediate', ';'.join(reasons or ['Below high-confidence threshold']), measurable
    if profile.one_sided > .35 and profile.evidence < .2:
        reasons.append('Background intensity artifact or one-sided edge')
    return confidence, 'low', ';'.join(reasons or ['No independent fiber structure']), False


def _pair_evidence(image, sign, profile, anchor, tree, sensitivity):
    distance, nearest = tree.query(profile.centers)
    delta = anchor.centers[nearest] - profile.centers
    parallel = np.abs(np.sum(profile.tangent * anchor.tangent[nearest], axis=1)) >= .82 - .14 * sensitivity
    across = np.abs(np.sum(profile.tangent * delta, axis=1)) <= .6 * distance + .75
    aligned = parallel & across & (distance <= (profile.width + anchor.width) / 2 + 3 + 7 * sensitivity)
    aligned_fraction = float(np.mean(aligned))
    if aligned_fraction < .72 - .32 * sensitivity:
        return None
    samples = profile.centers[aligned, None] + delta[aligned, None] * np.linspace(.12, .88, 9)[None, :, None]
    saddle = np.min(sign * map_coordinates(image, samples.transpose(2, 0, 1), order=1, mode='nearest'), axis=1)
    first, second = sign * profile.core[aligned], sign * anchor.core[nearest[aligned]]
    scale = np.maximum(np.maximum(np.abs(first), np.abs(second)), np.finfo(float).tiny)
    drop = (np.minimum(first, second) - saddle) / scale
    floor = .0015 if profile.faint_bilateral >= .55 and (profile.ridge_support or 0) >= .55 else .003
    separate = float(np.mean(drop > max(floor, min(profile.strength, anchor.strength) * .18)))
    difference = float(np.median((second - first) / scale))
    facing = np.sum(profile.tangent[aligned, ::-1] * np.array([-1, 1]) * delta[aligned], axis=1)
    other_facing = np.sum(anchor.tangent[nearest[aligned], ::-1] * np.array([-1, 1]) * -delta[aligned], axis=1)
    first_outer = profile.supported_flanks[aligned][np.arange(aligned.sum()), (facing > 0).astype(int)]
    second_outer = anchor.supported_flanks[nearest[aligned], (other_facing > 0).astype(int)]
    return aligned_fraction, separate, difference, float(np.median(distance[aligned])), float(np.mean(first_outer & second_outer))


def _between_fibers(profile, neighbors, profiles, trees, sign):
    """Recognize a background track bracketed by stronger, parallel raw signals."""
    if len(neighbors) < 2 or profile.faint_bilateral >= .25 or (profile.ridge_support or 0) >= .35:
        return False
    normal = profile.tangent[:, ::-1] * np.array([-1, 1])
    left = np.zeros(len(profile.core), bool)
    right = left.copy()
    for fid in neighbors:
        anchor = profiles[fid]
        distances, indices = trees[fid].query(profile.centers)
        offsets = anchor.centers[indices] - profile.centers
        across = np.sum(normal * offsets, axis=1)
        parallel = np.abs(np.sum(profile.tangent * anchor.tangent[indices], axis=1)) >= .85
        stronger = sign * _relative(anchor.core[indices], profile.core) >= .035
        nearby = (distances <= (profile.width + anchor.width) / 2 + 5) & (np.abs(across) >= .8 * distances)
        band = parallel & stronger & nearby
        left |= band & (across < 0)
        right |= band & (across > 0)
    return bool(np.mean(left & right) >= .65)


def _trace_inside_mask(points, source, outline, fiber_id):
    points = np.asarray(points)
    if (points.ndim != 2 or points.shape[1] != 2 or not np.issubdtype(points.dtype, np.integer)
            or np.any(points < 0) or np.any(points >= source.shape)):
        return False
    if outline is None:
        return bool(np.all(source[tuple(points.T)] == fiber_id))
    (top, left, _, _), mask = outline
    local = points - (top, left)
    return bool(np.all(local >= 0) and np.all(local < mask.shape) and np.all(mask[tuple(local.T)]))


def verify_candidates(original, labels, table, centerlines, settings, *, bright=False,
                      overlaps=None, base_labels=None, outlines=None, corrected_paths=None,
                      progress=None, track_stages=False, diameter_points=None):
    """Map candidate IDs to exportable evidence on original image coordinates.

    Existing labels are disjoint. Explicit overlapping outlines can also pass
    their mask relationships to the profile comparison.
    """
    polarity = ('bright' if bright else 'dark') if settings.polarity == 'auto' else settings.polarity
    defaults = dict.fromkeys(FIELDS)
    defaults.update(verification_status='unavailable',
                    verification_polarity=polarity, verification_samples=0, verification_cross_section_samples=0,
                    verification_measurement_supported=False,
                    verification_reason='Original-image verification has been disabled' if not settings.enabled else '',
                    verification_preset=settings.preset)
    if not settings.enabled or table.empty:
        return {int(fiber_id): defaults.copy() for fiber_id in table.fiber_id}
    if progress and track_stages:
        progress.begin('verify')
    diameter_points = diameter_points or {}
    sign = 1 if polarity == 'bright' else -1
    image = _luminance(original)
    ridge = _ridge_sampler(image, sign)
    profiles, results = {}, {}
    overlaps = overlaps or {}
    source = labels if base_labels is None else base_labels
    outlines = outlines or {}
    corrected_paths = corrected_paths or {}
    for index, row in enumerate(table.to_dict('records')):
        fiber_id = int(row['fiber_id'])
        if progress:
            if track_stages:
                points = centerlines.get(fiber_id)
                ends = json.loads(row['endpoints']) if points is not None else []
                progress.candidate(fiber_id, index, len(table), traced=(
                    points, tuple((y, x) for x, y in ends), diameter_points.get(fiber_id),
                    row['length_um'], row['mean_diameter_um'], 'µm'))
            else:
                progress.check()

        results[fiber_id] = result = defaults.copy()
        paths = corrected_paths.get(fiber_id)
        centerline = ((paths[0] if len(paths) == 1 and np.isfinite(row['length_um']) else None)
                      if paths is not None else centerlines.get(fiber_id))
        outline = outlines.get(fiber_id)
        if centerline is not None and not _trace_inside_mask(centerline, source, outline, fiber_id):
            result['verification_reason'] = 'Centerline coordinates do not match the original candidate mask'
            continue
        profile = (_profile(image, labels, source, outline, fiber_id, centerline, row, sign,
                            ordered=paths is not None, ridge=ridge)
                   if centerline is not None else None)
        if profile is None:
            result['verification_reason'] = 'No usable centerline for original-image verification'
            continue
        profiles[fiber_id] = profile
        confidence, status, reason, measurable = _assessment(profile, settings)
        result.update(verification_confidence=round(confidence, 1) if confidence is not None else None,
                      verification_status=status,
                      verification_reason=reason, verification_contrast=profile.contrast,
                      verification_evidence=profile.evidence, verification_one_sided_evidence=profile.one_sided,
                      verification_ridge_support=profile.ridge_support,
                      verification_bracketed_fraction=profile.bracketed_fraction,
                      verification_cross_section_support=profile.cross_section_support,
                      verification_cross_section_samples=profile.cross_section_samples,
                      verification_measurement_supported=measurable,
                      verification_samples=len(profile.centers))

    # Assess weaker tracks against stronger, supported tracks. Separate ridges
    # are kept even with a small gap. No mask is extended, merged or relabeled.
    if not (settings.exclude_halos or settings.exclude_duplicates):
        return results
    ranked = sorted(profiles, key=lambda fid: (-profiles[fid].strength, -profiles[fid].evidence,
                                                -len(centerlines[fid]), fid))
    if progress and track_stages:
        progress.begin('neighbors')
    anchors = {}
    for index, fiber_id in enumerate(ranked):
        if progress:
            if track_stages:
                progress.candidate(fiber_id, index, len(ranked))
            else:
                progress.check()
        profile, result = profiles[fiber_id], results[fiber_id]
        neighbors = profile.neighbors | set(overlaps.get(fiber_id, ()))
        if settings.exclude_halos and _between_fibers(profile, neighbors & anchors.keys(), profiles, anchors, sign):
            result.update(verification_status='low', verification_reason='No independent ridge between neighboring fibers',
                          verification_measurement_supported=False,
                          verification_confidence=min(result['verification_confidence'] or 0, settings.exclusion_confidence))
            continue
        for other_id in sorted(neighbors & anchors.keys(), key=lambda fid: (-profiles[fid].strength, fid)):
            other = profiles[other_id]
            comparison = _pair_evidence(image, sign, profile, other, anchors[other_id], settings.neighbor_sensitivity)
            if comparison is None:
                continue
            parallel, separation, difference, distance, bounded = comparison
            shared_mask = other_id in overlaps.get(fiber_id, ())
            result.update(verification_neighbor_id=other_id, verification_parallel_fraction=parallel,
                          verification_neighbor_distance_px=distance, verification_shared_mask=shared_mask,
                          verification_separation=separation)
            if separation > .18 + .22 * settings.neighbor_sensitivity:
                continue
            same_ridge = shared_mask or abs(difference) <= max(.008, .22 * other.strength)
            other_result = results[other_id]
            if same_ridge and settings.exclude_duplicates and (bounded >= .6 or shared_mask and other.evidence >= .5):
                if other_result['verification_status'] == 'low':
                    if other.unsupported_bridge:
                        continue
                    joint_confidence = 30 + 25 * bounded + 10 * other.shape_quality
                    if joint_confidence < settings.exclusion_confidence:
                        continue
                    other_result.update(
                        verification_status='intermediate', verification_confidence=round(joint_confidence, 1),
                        verification_reason='Shared intensity profile;Review the retained trace and mask',
                        verification_neighbor_id=fiber_id, verification_parallel_fraction=parallel,
                        verification_neighbor_distance_px=distance, verification_shared_mask=shared_mask,
                        verification_separation=separation)
                reason = 'Duplicate fiber detection'
            elif not same_ridge and settings.exclude_halos and other_result['verification_status'] != 'low':
                reason = ('Optical halo artifact' if profile.reverse_fraction > .3 or profile.strength < .012
                          else 'Secondary fiber edge')
            else:
                continue
            result.update(verification_status='low', verification_reason=f'{reason};No independent fiber structure',
                          verification_measurement_supported=False,
                          verification_confidence=min(result['verification_confidence'] or 0,
                                                      round(settings.exclusion_confidence * .65, 1)))
            break
        if (profile.can_anchor and profile.strength >= .02
                and (result['verification_status'] != 'low' or profile.one_sided >= .6
                     and result['verification_neighbor_id'] is None)):
            anchors[fiber_id] = cKDTree(profile.centers)
    return results


def with_evidence(table, evidence):
    values = pd.DataFrame([evidence[int(fid)] for fid in table.fiber_id], columns=FIELDS, index=table.index)
    return table.drop(columns=list(FIELDS), errors='ignore').join(values)


def current_evidence(analysis, settings):
    """Evidence versions are separate from the identity of persisted review masks."""
    return (analysis.parameters.get('verification_version') == VERIFICATION_VERSION
            and analysis.parameters.get('verification_settings') == settings.parameters()
            and set(FIELDS).issubset(analysis.table.columns))


def verification_gate(row, *, enabled=True):
    """Resolve automatic and manual eligibility from explicit, complete measurements."""
    status = row.get('verification_status')
    reason = row.get('verification_reason')
    reason = reason if isinstance(reason, str) and reason else 'Original-image verification measurements are unavailable'
    score = row.get('verification_confidence')
    if enabled and isinstance(status, str) and status == 'low' and isinstance(score, Real) and 0 <= score <= 100:
        return 'low', False, reason
    required = {'confidence': 100, 'contrast': 1, 'evidence': 1, 'ridge_support': 1, 'cross_section_support': 1}
    samples = row.get('verification_cross_section_samples')
    if (not enabled or not isinstance(status, str) or status not in ('high', 'intermediate')
            or not all(isinstance(row.get('verification_' + field), Real)
                       and 0 <= row['verification_' + field] <= limit for field, limit in required.items())
            or not isinstance(samples, Real) or not np.isfinite(samples) or samples < 3):
        return 'unavailable', False, reason
    supported = row.get('verification_measurement_supported') is True
    if status == 'high' and not supported:
        return 'unavailable', False, reason
    return status, supported, reason


def verification_counts(table):
    return {
        'verification_excluded_count': int(table.verification_excluded.sum()),
        'verification_pending_count': int(table.verification_pending.sum()),
    }
