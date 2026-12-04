"""Deterministic shape evidence from unchanged masks and measured traces."""
import numpy as np
from skimage.measure import regionprops

FIELDS = ('aspect_ratio', 'circularity', 'length_to_width', 'directional_coherence', 'continuous_centerline')
DEFAULTS = dict(min_aspect_ratio=2., max_circularity=.75, min_length_to_width=3.,
                exclude_dots=True, exclude_nonfibrous=True)


def shape_features(mask, measurement, region=None):
    if region is None:
        region = regionprops(mask.astype(np.uint8))[0]
    perimeter = region.perimeter_crofton
    length, width = measurement['length_um'], measurement['mean_diameter_um']
    return dict(aspect_ratio=max(1., region.axis_major_length / max(1., region.axis_minor_length)),
                circularity=min(1., 4 * np.pi * region.area / perimeter**2) if perimeter else 1.,
                length_to_width=length / width if np.isfinite(length) and width > 0 else None,
                directional_coherence=measurement.get('directional_coherence'),
                continuous_centerline=bool(measurement.get('isolated', False)))


def exclusion_reasons(row, settings):
    aspect, circularity, ratio, coherence, continuous = (row.get(key) for key in FIELDS)
    if not np.isfinite(aspect if aspect is not None else np.nan):
        return []  # Records without retained features can still be inspected.
    compact = aspect < settings['min_aspect_ratio']
    round_mask = circularity > settings['max_circularity']
    has_ratio = ratio is not None and np.isfinite(ratio)
    long_trace = has_ratio and ratio >= settings['min_length_to_width']
    has_direction = coherence is not None and np.isfinite(coherence)
    coherent = has_direction and coherence >= .55
    if continuous and long_trace and coherent:
        return []  # Local direction can rotate along a genuinely curved fiber.
    if compact and round_mask:
        return ['Dot-like morphology', 'Excessive circularity'] if settings['exclude_dots'] else []
    if not settings['exclude_nonfibrous']:
        return []
    if not continuous:
        # A sparse branching mask may be a crossing of real fibers. Keep it
        # ambiguous unless the footprint also has compact shape evidence.
        return ['No identifiable fiber centerline', 'Insufficient elongation'] if compact and circularity >= .5 else []
    reasons = []
    if has_ratio and not long_trace:
        reasons.append('Insufficient centerline length-to-width ratio')
    if has_direction and not coherent:
        reasons.append('Low directional coherence')
    if compact and not long_trace:
        reasons.append('Insufficient elongation')
    return reasons
