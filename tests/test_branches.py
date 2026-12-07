from io import BytesIO
import json
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pytest

from collagen.export import result_archive
from collagen.feedback import FeedbackStore
from collagen.pipeline import analyze
from collagen.review import ReviewSession
from collagen.segmentation import ThresholdSegmenter
from collagen.selection import SelectionFilters, select_baseline


def fixture(tmp_path, extra=False, overlap=False):
    image = np.full((130, 160), 180, np.uint8)
    image[50:59, 20:136] = 45
    if overlap:
        image[18:105, 62:69] = 45
    mask = image < 100
    mask[18:50, 62:69] = True
    if extra:
        mask[59:104, 103:110] = True
    baseline = analyze(image, .02, segmenter=lambda _: mask)
    return ReviewSession(baseline, FeedbackStore(tmp_path), 'branch.png', filters=SelectionFilters())


def remove_unsupported(review, fid):
    arms = review.branch_preview(fid)['branches']
    index = next(i for i, arm in enumerate(arms) if arm['evidence'] == 'unsupported')
    changed = review.correct_branch(fid, index, 'training', f'edit-{fid}')
    review.refresh()
    return changed


def test_branch_revisions_require_approval_and_restore_original(tmp_path):
    review = fixture(tmp_path, extra=True)
    original = review.result.original.copy()
    initial = review.result.labels.copy()
    assert review.result.summary['accepted_measurement_count'] == 0
    first = remove_unsupported(review, 1)
    assert review.result.table.crossing_merge.item()
    assert np.isnan(review.result.table.length_um.item())
    review.correct(first, 'accepted', 'training')
    review.refresh()
    assert review.result.summary['accepted_measurement_count'] == 0
    second = remove_unsupported(review, first)
    assert not review.result.table.crossing_merge.item()
    assert review.result.table.manual_classification.isna().all()
    assert review.result.table.review_state.item() == 'needs_review'
    assert review.result.table.length_um.item() > 0
    np.testing.assert_array_equal(review.result.mask, review.result.labels > 0)
    assert np.all((review.result.labels > 0) <= (initial > 0))
    assert np.array_equal(original, review.result.original)
    review.correct(second, 'accepted', 'training')
    review.refresh()
    with ZipFile(BytesIO(result_archive(review.result))) as archive:
        assert pd.read_csv(BytesIO(archive.read('accepted_measurements.csv'))).fiber_id.tolist() == [second]
        audit = json.loads(archive.read('branch_corrections.json'))
        assert [row['fiber_id'] for row in audit] == [1, first, second]
        assert audit[0]['geometry']['length_px'] is None
        assert audit[2]['removed_branch_xy']
    review.restore_detection(second, 'training', 'restore')
    review.refresh()
    np.testing.assert_array_equal(review.result.labels, initial)
    assert review.result.summary['accepted_measurement_count'] == 0
    review.store.undo(review.analysis_key)
    review.refresh()
    assert review.result.table.fiber_id.tolist() == [second]
    assert review.result.summary['accepted_measurement_count'] == 1
    review.store.redo(review.analysis_key)
    review.refresh()
    np.testing.assert_array_equal(review.result.labels, initial)


def test_supported_crossing_is_protected(tmp_path):
    review = fixture(tmp_path, overlap=True)
    arms = review.branch_preview(1)['branches']
    assert len(arms) == 4 and all(arm['evidence'] == 'supported' for arm in arms)
    with pytest.raises(ValueError, match='image evidence'):
        review.correct_branch(1, 0, 'training', 'crossing')
    assert len(review.store.history()) == 0


def test_manual_sections_trim_the_mask_and_remeasure_only_the_retained_path(tmp_path):
    review = fixture(tmp_path, extra=True)
    original = review.result.labels.copy()
    paths = [np.asarray(path) for path in review.correction_preview(1)['sections']]
    ranges = []
    for index, path in enumerate(paths):
        if np.any(path[:, 1] < 25) or np.any(path[:, 1] > 90):
            ranges.append([index, 0, len(path)])
        elif np.any(path[:, 0] > 120):
            tail = np.flatnonzero(path[:, 0] >= 120)
            ranges.append([index, int(tail.min()), int(tail.max()) + 1])
    with pytest.raises(ValueError, match='current centerline'):
        review.correct_sections(1, [[0, -1, 40]], 'training', 'invalid')
    with pytest.raises(ValueError, match='Keep at least one section'):
        review.correct_sections(1, [[i, 0, len(path)] for i, path in enumerate(paths)], 'training', 'all')
    fid = review.correct_sections(1, ranges, 'training', 'trim')
    review.refresh()
    row = review.result.table.iloc[0]
    assert row.fiber_id == fid and row.review_state == 'needs_review'
    assert not row.crossing_merge and 1.8 < row.length_um < 2.1
    assert row.mean_diameter_um > 0 and not row.included_in_measurement_statistics
    labels = review.result.labels
    assert np.all((labels == fid) <= (original == 1))
    assert not labels[:30].any() and not labels[85:].any() and not labels[:, 125:].any()
    assert np.all(labels[54, 25:118] == fid)  # Includes both retained junction regions.
    with ZipFile(BytesIO(result_archive(review.result))) as archive:
        audit = json.loads(archive.read('branch_corrections.json'))
        assert len(audit[-1]['removed_sections_xy']) == 3
        assert audit[-1]['parent_fiber_id'] == audit[-1]['original_fiber_id'] == 1
        assert audit[0]['geometry']['length_px'] is None
        assert [65, 30] in audit[0]['centerline_xy'] and [65, 30] not in audit[-1]['centerline_xy']
    assert not review.store.undo(review.analysis_key, correction_root=99)
    assert review.store.undo(review.analysis_key, correction_root=1)
    review.refresh()
    np.testing.assert_array_equal(review.result.labels, original)
    assert review.store.redo(review.analysis_key, correction_root=1)
    review.refresh()
    np.testing.assert_array_equal(review.result.labels, labels)
    review.correct(fid, 'accepted', 'training')
    assert not review.store.undo(review.analysis_key, correction_root=1)  # Review labels use review history.


def test_disconnected_correction_has_no_length_and_can_be_edited_again(tmp_path):
    review = fixture(tmp_path)
    path_index, path = next((i, np.asarray(path)) for i, path in enumerate(review.correction_preview(1)['sections'])
                            if max(x for x, _ in path) > 120)
    cut = np.flatnonzero((88 <= path[:, 0]) & (path[:, 0] <= 105))
    fid = review.correct_sections(1, [[path_index, int(cut.min()), int(cut.max()) + 1]], 'training', 'gap')
    review.refresh()
    assert not review.correction_preview(fid)['valid_length']
    assert review.result.table.review_state.item() == 'needs_review'
    assert np.isnan(review.result.table.length_um.item())
    assert review.result.summary['accepted_measurement_count'] == 0
    remove = [[i, 0, len(path)] for i, path in enumerate(review.correction_preview(fid)['sections'])
              if min(x for x, _ in path) > 105 or min(y for _, y in path) < 30]
    corrected = review.correct_sections(fid, remove, 'training', 'finish')
    review.refresh()
    assert review.correction_preview(corrected)['valid_length']
    assert review.result.summary['accepted_measurement_count'] == 0


def test_closing_recovers_single_component_hole_without_connecting_neighbors():
    mask = np.zeros((40, 80), bool)
    mask[12:21, 10:35] = True
    mask[12:21, 37:63] = True
    mask[16, 20] = False
    result = ThresholdSegmenter(closing_radius=3).apply_morphology(mask)
    assert not result[:, 35:37].any()
    mask[:, 37:63] = False
    assert ThresholdSegmenter(closing_radius=3).apply_morphology(mask)[16, 20]


def test_width_cv_requires_review_with_sufficient_samples():
    image = np.full((100, 160), 180, np.uint8)
    image[30:39, 15:141] = 45
    baseline = analyze(image, .02, segmenter=ThresholdSegmenter(bright=False))
    baseline.table['diameter_sd_um'] = baseline.table.mean_diameter_um * .55
    result = select_baseline(baseline, SelectionFilters())
    assert result.table.diameter_cv_pct.item() == pytest.approx(55)
    assert result.table.requires_manual_review.item()
    assert not result.table.included_in_measurement_statistics.item()
    assert select_baseline(baseline, SelectionFilters(max_diameter_cv_pct=0)).table.included_in_measurement_statistics.item()


def test_unsupported_extension_requires_review():
    image = np.full((90, 170), 180, np.uint8)
    image[30:39, 20:125] = 45
    mask = image < 100
    mask[30:39, 125:150] = True
    result = analyze(image, .02, segmenter=lambda _: mask)
    assert result.table.verification_status.item() == 'intermediate'
    assert 'Unsupported span' in result.table.verification_reason.item()
    assert result.summary['accepted_isolated_count'] == 0
