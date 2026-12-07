"""Edit measured centerline links and inspect questionable terminal sections."""
from dataclasses import dataclass
from numbers import Real

import numpy as np
from scipy.ndimage import distance_transform_edt, map_coordinates
from scipy.spatial import cKDTree

from .verification import _flank, _luminance, _relative, _trace_stations

DEFAULT_CLEANUP_RATIO = .6


def centerline_sections(graph):
    """Partition the graph's existing edges at junctions."""
    starts = sorted(graph, key=lambda node: (len(graph[node]) == 2, node))
    visited = set()
    paths = []
    for start in starts:
        if not graph[start]:
            paths.append(np.asarray([start]))
        for neighbor in sorted(graph[start]):
            path = [start]
            following = neighbor
            while (path[-1], following) not in visited:
                last = path[-1]
                visited.update(((last, following), (following, last)))
                path.append(following)
                if len(graph[following]) != 2:
                    break
                following = next(node for node in graph[following] if node != last)
            if len(path) > 1:
                paths.append(np.asarray(path))
    return paths


def remove_sections(mask, sections, ranges, *, preserve_mask=()):
    """Drop selected links, and trim foreground only where the edit calls for it."""
    if not isinstance(ranges, list) or not ranges or len(ranges) > sum(map(len, sections)):
        raise ValueError('Mark one or more centerline sections to remove.')
    selected = [np.zeros(len(path), dtype=bool) for path in sections]
    removed_paths = []
    for interval in ranges:
        if (not isinstance(interval, list) or len(interval) != 3
                or any(type(index) is not int for index in interval)):
            raise ValueError('Select sections from the current centerline.')
        path, start, stop = interval
        if not 0 <= path < len(sections) or not 0 <= start < stop <= len(sections[path]):
            raise ValueError('Select sections from the current centerline.')
        selected[path][start:stop] = True
        removed_paths.append((path, sections[path][start:stop]))
    retained = np.zeros_like(mask)
    trim_seeds = np.zeros_like(mask)
    kept_paths = []
    for path, selection in zip(sections, selected):
        retained[tuple(path[~selection].T)] = True
        keep = np.flatnonzero(~selection)
        if keep.size:
            kept_paths.extend(path[run] for run in np.split(keep, np.flatnonzero(np.diff(keep) != 1) + 1))
    if not kept_paths:
        raise ValueError('Keep at least one section of the fiber, or reject the entire fiber in review.')
    protected = retained.copy()
    for index, path in removed_paths:
        seeds = protected if index in preserve_mask else trim_seeds
        seeds[tuple(path.T)] = True
    trim_seeds &= ~protected
    if trim_seeds.any():
        # Foreground ties belong to the retained body, including shared junctions.
        trim = distance_transform_edt(~trim_seeds) < distance_transform_edt(~protected)
        mask = mask & ~trim
    removed_centers = []
    for index, path in removed_paths:
        dropped = path[~retained[tuple(path.T)]]
        # An entire link between two retained junction pixels can be removed
        # without deleting either endpoint. Keep the link coordinates in that case.
        removed_centers.append((index, dropped if len(dropped) else path))
    return mask, kept_paths, removed_centers


@dataclass(frozen=True)
class BranchAssessment:
    junction: tuple
    evidence: str
    internal: bool
    cleanup_eligible: bool
    protected: bool
    length_to_width: float
    junction_pixels: np.ndarray | None


def cleanup_ratio(value):
    if isinstance(value, bool) or not isinstance(value, Real) or not .2 <= value <= 1.:
        raise ValueError('Small branch sensitivity must be between 20% and 100% of local fiber width.')
    return float(value)


def _branch_evidence(signal, labels, fiber_id, path, width, sign, settings):
    stations = _trace_stations(path, width, ordered=True)
    if stations is None:
        return 'ambiguous'
    centers, tangent = stations
    normal = tangent[:, ::-1] * np.array([-1, 1])
    core = map_coordinates(signal, centers.T, order=1, mode='nearest')
    left, _, left_noise, _ = _flank(signal, labels, labels, None, fiber_id, core, centers, normal, width, sign)
    right, _, right_noise, _ = _flank(signal, labels, labels, None, fiber_id, core, centers, -normal, width, sign)
    floor = np.maximum(.003, 1.2 * np.fmax(left_noise, right_noise))
    supported = np.minimum(left, right) >= np.maximum(floor, settings.minimum_local_contrast)
    if supported.any() and np.mean(supported) >= settings.minimum_centerline_evidence:
        return 'supported'
    if np.all(np.isfinite(left) & np.isfinite(right)) and np.all(np.maximum(left, right) < floor):
        return 'unsupported'
    return 'ambiguous'


def _direction(path, scale):
    delta = path[min(len(path) - 1, max(1, round(scale)))].astype(float) - path[0]
    length = np.linalg.norm(delta)
    return delta / length if length > 0 else np.zeros(2)


def assess_branches(image, labels, fiber_id, mask, offset, graph, sections, settings, bright):
    """Screen terminal sections against nearby boundaries, continuity, and raw pixels."""
    incident = {}
    for index, path in enumerate(sections):
        for point, oriented in ((tuple(path[0]), path), (tuple(path[-1]), path[::-1])):
            if len(graph[point]) > 2:
                incident.setdefault(point, []).append((index, oriented))
    if not incident:
        return {}
    distance = distance_transform_edt(np.pad(mask, 1))[1:-1, 1:-1]
    # _flank samples out to 2.5 times the width plus background padding.
    # Convert only the selected fiber's neighborhood from the original image.
    padding = int(np.ceil(max(14, 5 * distance.max() + 9))) + 1
    y0, x0 = np.maximum(0, np.asarray(offset) - padding)
    y1, x1 = np.asarray(offset) + mask.shape + padding
    signal = _luminance(image[y0:y1, x0:x1])
    labels = labels[y0:y1, x0:x1]
    offset = np.asarray(offset) - (y0, x0)
    sign = 1 if (bright if settings.polarity == 'auto' else settings.polarity == 'bright') else -1
    assessments = {}
    for junction, arms in incident.items():
        scale = max(3., float(distance[junction]))
        for index, arm in arms:
            if len(graph[tuple(arm[-1])]) != 1:
                continue
            neighbors = [path for other, path in arms if other != index]
            axis = _direction(arm, scale)
            along_body = any(axis @ _direction(path, scale) <= -.8 for path in neighbors)
            branch_width = 2 * float(np.median(distance[tuple(arm[1:].T)]))
            evidence = _branch_evidence(signal, labels, fiber_id, arm[1:] + offset, branch_width, sign, settings)
            continuing_body = (len(arms) == 3 and len(neighbors) == 2 and not along_body
                               and _direction(neighbors[0], scale) @ _direction(neighbors[1], scale) <= -.8)
            internal, cleanup_eligible, distinct, ratio = False, False, False, np.inf
            junction_pixels = None
            if continuing_body and all(len(path) >= 4 for path in neighbors):
                body = [path[:max(4, round(2 * scale))] for path in neighbors]
                width = 2 * min(np.median(distance[tuple(side[1:].T)]) for side in body)
                ratio = float(np.linalg.norm(np.diff(arm, axis=0), axis=1).sum() / width)
                internal, cleanup_eligible, distinct = _compare_to_body(
                    signal, labels, fiber_id, arm[1:], body, distance, offset, width, ratio, sign, settings)
                if evidence == 'unsupported' and not internal and not distinct:
                    junction_pixels = _supported_junction_pixels(
                        signal, labels, fiber_id, mask, body, offset, width, sign, settings)
            # Supported offshoots and arms at a crossing may be actual fibers.
            # Guard their junction as well as their own centerline.
            protected = distinct or (evidence == 'supported' and not internal and (len(arms) >= 4 or not along_body))
            assessments[index] = BranchAssessment(junction, evidence, internal, cleanup_eligible,
                                                   protected, ratio, junction_pixels)
    return assessments


def _compare_to_body(signal, labels, fiber_id, branch, body, distance, offset, width, ratio, sign, settings):
    if ratio > 1.:
        return False, False, False
    points = np.concatenate(body)
    separation, nearest = cKDTree(points).query(branch)
    interior = (np.max(separation) <= .6 * width
                and np.min(distance[tuple(branch.T)]) >= max(1.5, .15 * width))
    if not interior:
        return False, False, False
    start, end = points[nearest] + offset, branch + offset
    coordinates = start[:, None] + (end - start)[:, None] * np.linspace(0, 1, 9)[None, :, None]
    values = sign * map_coordinates(signal, coordinates.transpose(2, 0, 1), order=1, mode='nearest')
    tolerance = max(.015, .5 * settings.minimum_local_contrast)
    difference = _relative(values[:, -1], values[:, 0])
    distinct = (np.any(difference > tolerance)
                or np.any(_relative(np.minimum(values[:, 0], values[:, -1]), values.min(axis=1)) > tolerance))
    if distinct:
        return False, False, True
    if np.any(np.abs(difference) > tolerance):
        return True, False, False
    if any(np.max(np.linalg.norm(side - side[0], axis=1)) < .55 * width for side in body):
        return True, False, False
    # Require original-image support across the continuing fiber. A flat
    # intensity patch or missing background cannot justify automatic cleanup.
    path = np.concatenate((body[0][:0:-1], body[1])) + offset
    supported_body = _branch_evidence(signal, labels, fiber_id, path, width, sign, settings) == 'supported'
    return True, supported_body, False


def _supported_junction_pixels(signal, labels, fiber_id, mask, body, offset, width, sign, settings):
    """Preserve strongly supported body pixels near a cut through an unsupported offshoot."""
    path = np.concatenate((body[0][:0:-1], body[1]))
    image_path = path + offset
    if _branch_evidence(signal, labels, fiber_id, image_path, width, sign, settings) != 'supported':
        return None
    junction = body[0][0]
    radius = width / 2
    start = np.maximum(0, junction - int(np.ceil(radius)))
    stop = np.minimum(mask.shape, junction + int(np.ceil(radius)) + 1)
    points = np.argwhere(mask[start[0]:stop[0], start[1]:stop[1]]) + start
    near_path = cKDTree(path).query(points)[0] <= radius
    reference = np.median(signal[tuple(image_path.T)])
    contrast = sign * _relative(signal[tuple((points + offset).T)], reference)
    cutoff = max(.015, .5 * settings.minimum_local_contrast)
    return points[near_path & (contrast >= -cutoff)]
