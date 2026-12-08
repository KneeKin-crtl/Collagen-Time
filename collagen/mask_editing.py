"""Deterministic, original-coordinate edits of retained instance masks."""
import cv2
import numpy as np
from scipy.ndimage import label

CONNECTIVITY = np.ones((3, 3), dtype=bool)


def components(mask):
    labels, count = label(mask, CONNECTIVITY)
    if count > 32:
        raise ValueError('This mask has too many fragments for one edit. Use a smaller cut.')
    return [labels == index for index in range(1, count + 1)]


def cropped(mask, origin):
    yy, xx = np.nonzero(mask)
    y0, x0, y1, x1 = yy.min(), xx.min(), yy.max() + 1, xx.max() + 1
    y, x = origin
    return mask[y0:y1, x0:x1].copy(), (int(y+y0), int(x+x0), int(y+y1), int(x+x1))


def build_draft(sources, operations, shape):
    """Replay a bounded draft for both preview and save. Never alter sources."""
    if not isinstance(operations, list) or len(operations) > 32:
        raise ValueError('Save this draft before adding more edits.')
    kinds = {'cut', 'separate', 'remove', 'add', 'erase'}
    height, width = shape[:2]
    boxes = [bbox for _, bbox in sources]
    strokes = []
    for entry in operations:
        if not isinstance(entry, dict) or not isinstance(entry.get('tool'), str) or entry['tool'] not in kinds:
            raise ValueError('Choose a valid editing tool.')
        tool, points, radius = entry['tool'], entry.get('points', []), entry.get('radius', 1)
        if not isinstance(points, list) or len(points) > 256 or not all(
                isinstance(p, list) and len(p) == 2 and all(type(v) is int for v in p)
                and 0 <= p[0] < width and 0 <= p[1] < height for p in points):
            raise ValueError('Draw inside the original microscope image.')
        if not (type(radius) is int and 1 <= radius <= 50):
            raise ValueError('Brush radius must be 1 to 50 pixels.')
        if (tool == 'cut' and len(points) != 2 or tool == 'remove' and len(points) != 1 or
                tool in ('add', 'erase') and not points):
            raise ValueError('Draw a cut across the fiber or select a segment.')
        if tool == 'add':
            xx, yy = np.array(points).T
            boxes.append((max(0, min(yy)-radius), max(0, min(xx)-radius),
                          min(height, max(yy)+radius+1), min(width, max(xx)+radius+1)))
        strokes.append((tool, points, radius))
    y0, x0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    y1, x1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    union = np.zeros((y1-y0, x1-x0), dtype=bool)
    for mask, (a, b, c, d) in sources:
        union[a-y0:c-y0, b-x0:d-x0] |= mask
    pieces = [union.copy()]
    cuts = np.zeros_like(union)
    for tool, points, radius in strokes:
        coordinates = [(x-x0, y-y0) for x, y in points]
        if tool == 'remove':
            x, y = coordinates[0]
            if 0 <= y < union.shape[0] and 0 <= x < union.shape[1]:
                index = next((i for i, piece in enumerate(pieces) if piece[y, x]), None)
            else:
                index = None
            if index is None or len(pieces) == 1:
                raise ValueError('Cut the fiber first, then click the separated segment you want to remove.')
            cuts |= pieces.pop(index)
            continue
        if tool == 'separate':
            separated = [part for piece in pieces for part in components(piece)]
            if len(separated) <= len(pieces):
                raise ValueError('This mask is already connected. Draw a cut across its full width.')
            pieces = separated
        elif tool == 'cut':
            stroke = np.zeros(union.shape, np.uint8)
            cv2.line(stroke, *coordinates, 1, thickness=2)
            before = sum(label(piece, CONNECTIVITY)[1] for piece in pieces)
            separated = [part for piece in pieces for part in components(piece & ~stroke.astype(bool))]
            if len(separated) <= before:
                raise ValueError('The cut did not separate the mask. Extend the line past both edges and try again.')
            pieces = separated
            cuts |= stroke.astype(bool)
        else:
            stroke = np.zeros(union.shape, np.uint8)
            cv2.circle(stroke, coordinates[0], radius, 1, thickness=-1)
            for start, end in zip(coordinates, coordinates[1:]):
                cv2.line(stroke, start, end, 1, thickness=2*radius+1)
            ink = stroke.astype(bool)
            if tool == 'erase':
                pieces = [piece & ~ink for piece in pieces]
                cuts |= ink
            else:
                touched = [i for i, piece in enumerate(pieces) if (piece & ink).any()]
                if len(touched) != 1:
                    raise ValueError('Start the brush on one segment. Use Merge segments to join selected masks.')
                pieces[touched[0]] |= ink & ~cuts
            pieces = [piece for piece in pieces if piece.any()]
            if not pieces:
                raise ValueError('The edit would erase the entire fiber. Leave part of the mask or cancel.')
        if len(pieces) > 32:
            raise ValueError('This draft makes too many segments. Use a shorter cut.')
    return pieces, union, (y0, x0, y1, x1)
