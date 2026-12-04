from dataclasses import replace
from io import BytesIO
import zipfile

import cv2
import numpy as np
import pandas as pd

from collagen.export import result_archive
from collagen.feedback import FeedbackStore
from collagen.pipeline import analyze
from collagen.review import ReviewSession
from collagen.selection import SelectionFilters, select_baseline


def synthetic_shapes():
    image = np.zeros((220, 240), np.uint8)
    cv2.circle(image, (20, 25), 7, 255, -1)
    cv2.polylines(image, [np.array([[60,16], [60,25], [69,25]])], False, 255, 5)
    cv2.line(image, (100, 24), (120, 24), 255, 4)
    cv2.line(image, (145, 24), (215, 24), 255, 5)
    cv2.ellipse(image, (125, 130), (35, 35), 0, 45, 315, 255, 6)
    cv2.line(image, (45, 77), (49, 77), 255, 2)
    cv2.line(image, (0, 190), (45, 190), 255, 6)
    return image


def test_shape_screen_rejects_particles_and_retains_curved_fibers():
    image = synthetic_shapes()
    analysis = analyze(image, .028)
    before = select_baseline(analysis, SelectionFilters(exclude_dots=False, exclude_nonfibrous=False))
    after = select_baseline(analysis, SelectionFilters())
    ids = {name: analysis.labels[y, x] for name, x, y in (
        ('dot', 20, 25), ('blob', 60, 25), ('fragment', 110, 24), ('straight', 180, 24),
        ('curved', 90, 130), ('short', 47, 77), ('border', 0, 190))}
    rows = after.table.set_index('fiber_id')
    assert rows.loc[[ids['dot'], ids['blob']], 'morphology_excluded'].all()
    assert 'Dot-like morphology' in rows.loc[ids['dot'], 'morphology_reason']
    assert 'Insufficient centerline length-to-width ratio' in rows.loc[ids['blob'], 'morphology_reason']
    good = {ids[name] for name in ('fragment', 'straight', 'curved')}
    assert set(rows.index[rows.included_in_measurement_statistics]) == good
    assert rows.loc[ids['curved'], 'aspect_ratio'] < 2
    assert rows.loc[ids['short'], 'length_excluded']
    assert rows.loc[ids['border'], 'boundary_excluded']
    assert set(before.table.loc[before.table.included_in_measurement_statistics, 'fiber_id']) == good | {ids['blob']}
    assert after.summary['morphology_excluded_count'] == 2
    np.testing.assert_array_equal(before.labels, after.labels)
    np.testing.assert_array_equal(after.original, image)
    no_border_rule = analyze(image, .028, exclude_boundary=False)
    border = no_border_rule.table.set_index('fiber_id').loc[ids['border']]
    assert border.border_touch and not border.boundary_excluded
    assert border.length_um > 0 and border.review_status == 'accepted'


def test_manual_shape_override_is_audited_and_keeps_geometric_gates(tmp_path):
    image = synthetic_shapes()
    analysis = analyze(image, .028)
    filters = SelectionFilters()
    review = ReviewSession(analysis, FeedbackStore(tmp_path), 'fixture', filters=filters)
    blob, dot = int(analysis.labels[25, 60]), int(analysis.labels[25, 20])
    review.correct(blob, 'accepted', 'training')
    review.refresh()
    review.correct(dot, 'accepted', 'training')
    review.refresh()
    rows = review.result.table.set_index('fiber_id')
    assert rows.loc[blob, 'selection_override'] == 'manual_override_morphology'
    assert rows.loc[blob, 'included_in_measurement_statistics']
    assert rows.loc[dot, 'morphology_excluded'] and not rows.loc[dot, 'included_in_measurement_statistics']
    with zipfile.ZipFile(BytesIO(result_archive(review.result))) as archive:
        audit = pd.read_csv(BytesIO(archive.read('morphology_exclusions.csv'))).set_index('fiber_id')
        assert audit.loc[blob, 'selection_override'] == 'manual_override_morphology'
        assert audit.loc[dot, 'manual_classification'] == 'accepted'
    review.set_filters(replace(filters, exclude_dots=False, exclude_nonfibrous=False))
    assert review.result.summary['morphology_excluded_count'] == 0
