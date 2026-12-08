import math
from contextlib import nullcontext
import numpy as np
from scipy.ndimage import distance_transform_edt
from skimage.morphology import skeletonize


def skeleton_graph(skeleton):
    points = set(map(tuple, np.argwhere(skeleton)))
    graph = {p: {} for p in points}
    for y, x in points:
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                q = (y + dy, x + dx)
                if (dy == dx == 0) or q not in points:
                    continue
                # Avoid diagonal shortcuts across a connected orthogonal corner.
                if dy and dx and ((y, x + dx) in points or (y + dy, x) in points):
                    continue
                graph[(y, x)][q] = math.hypot(dy, dx)
    return graph


def path_graph(paths):
    """Use only recorded links between successive pixel centers."""
    graph = {}
    for path in paths:
        points = np.asarray(path)
        if points.ndim != 2 or points.shape[1] != 2 or not np.issubdtype(points.dtype, np.integer):
            raise ValueError('Centerline paths must contain pairs of integer pixel coordinates.')
        previous = None
        for point in map(tuple, points.tolist()):
            links = graph.setdefault(point, {})
            if previous is not None:
                dy, dx = abs(point[0] - previous[0]), abs(point[1] - previous[1])
                if max(dy, dx) != 1:
                    raise ValueError('Centerline links must join adjacent pixels.')
                links[previous] = graph[previous][point] = math.hypot(dy, dx)
            previous = point
    return graph


def ordered_path(graph, first):
    """Walk a simple open centerline graph from an endpoint."""
    path = [first]
    previous = None
    while True:
        following = next((point for point in graph[path[-1]] if point != previous), None)
        if following is None:
            break
        previous = path[-1]
        path.append(following)
    return path


def directional_coherence(graph, first):
    """Mean agreement between nearby trace chords, independent of global bend."""
    points = np.asarray(ordered_path(graph, first))
    if len(points) < 9:
        return 1.
    chords = points[4:] - points[:-4]
    chords = chords / np.linalg.norm(chords, axis=1)[:, None]
    return float(np.mean(np.sum(chords[4:] * chords[:-4], axis=1)))


def measure(mask, calibration, exclusion_px=2.0, *, centerline_paths=None, progress=None):
    if not np.isfinite(calibration) or calibration <= 0:
        raise ValueError("Calibration must be finite and positive.")
    if not np.isfinite(exclusion_px) or exclusion_px < 0:
        raise ValueError("Exclusion distance must be finite and nonnegative.")
    with progress.time_part('Skeletonization and centerline') if progress else nullcontext():
        if centerline_paths is None:
            skeleton = skeletonize(mask)
            graph = skeleton_graph(skeleton)
        else:
            graph = path_graph(centerline_paths)
            skeleton = np.zeros_like(mask, dtype=bool)
            pixels = np.asarray(list(graph), dtype=int).reshape(-1, 2)
            if (np.any(pixels < 0) or np.any(pixels >= mask.shape)
                    or not np.all(mask[tuple(pixels.T)])):
                raise ValueError('Centerline points must lie inside the retained fiber mask.')
            skeleton[tuple(pixels.T)] = True
    with progress.time_part('Length and diameter measurement') if progress else nullcontext():
        endpoints = sorted(p for p, edges in graph.items() if len(edges) == 1)
        junctions = [p for p, edges in graph.items() if len(edges) > 2]
        # Require a single connected open path before reporting a fiber length.
        seen = set()
        if graph:
            todo = [next(iter(graph))]
            while todo:
                p = todo.pop()
                if p not in seen:
                    seen.add(p)
                    todo.extend(graph[p])
        isolated = len(endpoints) == 2 and not junctions and len(seen) == len(graph)
        length = sum(sum(edges.values()) for edges in graph.values()) / 2 * calibration if isolated else np.nan
        diameters = np.array([])
        diameter_points = np.empty((0, 2), dtype=np.int32)
        if isolated:
            # Ambiguous objects have no reported width. Avoid scanning their full
            # bounding box once per junction when that work cannot yield a result.
            distance = distance_transform_edt(np.pad(mask, 1))[1:-1, 1:-1]
            reliable = skeleton.copy()
            yy, xx = np.ogrid[:mask.shape[0], :mask.shape[1]]
            for y, x in endpoints:
                radius = max(exclusion_px, distance[y, x])
                reliable &= (yy - y)**2 + (xx - x)**2 > radius**2
            diameters = 2 * distance[reliable] * calibration
            diameter_points = np.argwhere(reliable).astype(np.int32)
        return {"skeleton": skeleton, "endpoints": endpoints, "junctions": junctions,
                "isolated": isolated, "length_um": length,
                "directional_coherence": directional_coherence(graph, endpoints[0]) if isolated else None,
                "mean_diameter_um": float(diameters.mean()) if diameters.size else np.nan,
                "diameter_sd_um": float(diameters.std(ddof=0)) if diameters.size else np.nan,
                "diameter_samples": int(diameters.size), "diameter_points": diameter_points}
