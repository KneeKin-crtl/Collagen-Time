"""Conservative centerline-guided edits to a retained candidate mask."""
import numpy as np
from scipy.ndimage import distance_transform_edt, map_coordinates
from skimage.measure import label
from skimage.morphology import skeletonize

from .geometry import skeleton_graph
from .verification import _flank, _luminance, _trace_stations


def centerline_sections(mask):
    """Partition skeleton edges at junctions, including loops and isolated pixels."""
    graph = skeleton_graph(skeletonize(mask))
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


def remove_sections(mask, sections, ranges):
    """Trim mask pixels assigned to removed sections, protecting shared nodes."""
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
        removed_paths.append(sections[path][start:stop])
    retained = np.zeros_like(mask)
    removed = np.zeros_like(mask)
    for path, selection in zip(sections, selected):
        retained[tuple(path[~selection].T)] = True
        removed[tuple(path[selection].T)] = True
    if not retained.any():
        raise ValueError('Keep at least one section of the fiber, or reject the entire fiber in review.')
    removed &= ~retained
    if not removed.any():
        raise ValueError('These points are shared by retained sections. Mark a longer section to remove.')
    # Keep ties and shared junction nodes. Expanding the retained region by a
    # fixed distance can leave a flared snip face that skeletonizes into forks.
    trim = distance_transform_edt(~removed) < distance_transform_edt(~retained)
    return mask & ~trim, [path[removed[tuple(path.T)]] for path in removed_paths]


def terminal_arms(graph):
    arms = []
    for end in sorted(p for p, edges in graph.items() if len(edges) == 1):
        path = [end]
        previous = None
        while True:
            node = path[-1]
            following = next((p for p in graph[node] if p != previous), None)
            if following is None or len(graph[following]) == 1:
                break
            if len(graph[following]) > 2:
                arms.append(np.asarray(path))
                break
            previous = node
            path.append(following)
    return arms


def inspect_branches(image, labels, fiber_id, mask, offset, settings, bright):
    skeleton = skeletonize(mask)
    graph = skeleton_graph(skeleton)
    arms = terminal_arms(graph)
    if not arms:
        return graph, []
    distance = distance_transform_edt(np.pad(mask, 1))[1:-1, 1:-1]
    signal = _luminance(image)
    sign = 1 if (bright if settings.polarity == 'auto' else settings.polarity == 'bright') else -1
    descriptions = []
    for path in arms:
        width = 2 * float(np.median(distance[tuple(path.T)]))
        stations = _trace_stations(path + offset, width)
        tag = 'ambiguous'
        if stations is not None and len(path) >= 5 and settings.enabled:
            centers, tangent = stations
            normal = tangent[:, ::-1] * np.array([-1, 1])
            core = map_coordinates(signal, centers.T, order=1, mode='nearest')
            left, _, left_noise, _ = _flank(signal, labels, labels, None, fiber_id, core, centers, normal, width, sign)
            right, _, right_noise, _ = _flank(signal, labels, labels, None, fiber_id, core, centers, -normal, width, sign)
            floor = np.maximum(.003, 1.2 * np.fmax(left_noise, right_noise))
            limit = np.maximum(floor, settings.minimum_local_contrast)
            supported = np.minimum(left, right) >= limit
            if supported.any() and np.mean(supported) >= settings.minimum_centerline_evidence:
                tag = 'supported'
            elif np.all(np.isfinite(left) & np.isfinite(right)) and np.all(np.maximum(left, right) < floor):
                tag = 'unsupported'
        descriptions.append((path, tag))
    return graph, descriptions


def remove_terminal_arm(mask, graph, path):
    retained = np.zeros_like(mask)
    retained[tuple(np.asarray(list(graph)).T)] = True
    branch = np.zeros_like(mask)
    branch[tuple(path.T)] = True
    retained &= ~branch
    # Protect foreground near the junction and any other centerline.
    removed = mask & (distance_transform_edt(~branch) + .5 < distance_transform_edt(~retained))
    corrected = mask & ~removed
    if not removed.any() or not np.all(corrected[retained]) or label(corrected, connectivity=2).max() != 1:
        raise ValueError('This branch cannot be separated safely from the remaining mask.')
    if len(terminal_arms(skeleton_graph(skeletonize(corrected)))) >= len(terminal_arms(graph)):
        raise ValueError('The proposed edit leaves the branch attached. Inspect the boundary using outline mode.')
    return corrected
