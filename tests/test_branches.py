from io import BytesIO
from dataclasses import replace
import json
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pytest
from scipy.ndimage import distance_transform_edt
from skimage.draw import disk
from skimage.morphology import skeletonize

from collagen.export import result_archive
from collagen.feedback import FeedbackStore
from collagen.geometry import path_graph, skeleton_graph
from collagen.pipeline import analyze, analyze_pixels, calibrate_analysis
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
    assert review.cleanup_preview(1, 1.) == []
    paths = review.correction_preview(1)['sections']
    with pytest.raises(ValueError, match='possible overlapping fiber'):
        review.correct_sections(1, [[0, 0, len(paths[0])]], 'training', 'manual-crossing')
    assert review.result.table.crossing_merge.item()
    assert len(review.store.history()) == 0


def test_mask_that_regrows_spurs_keeps_exact_saved_graph_on_recalculation(tmp_path, monkeypatch):
    line = np.zeros((120, 170), bool)
    line[43, 18:147] = True
    extension = np.zeros_like(line)
    extension[43:62, 40] = True
    body = distance_transform_edt(~line) <= 3
    mask = body | (distance_transform_edt(~extension) <= 5)
    original = np.where(body, 45, 180).astype(np.uint8)
    pixels = analyze_pixels(original, segmenter=lambda _: mask)
    baseline = calibrate_analysis(pixels, .02)
    review = ReviewSession(baseline, FeedbackStore(tmp_path), 'spurs.png', filters=SelectionFilters())
    sections = review.correction_preview(1)['sections']
    arm = next(i for i, points in enumerate(sections) if max(y for _, y in points) > 55)
    expected = path_graph(points for i, points in enumerate(sections) if i != arm)

    def unexpected_thinning(*args):
        pytest.fail('A saved correction must never be re-skeletonized.')

    monkeypatch.setattr('collagen.geometry.skeletonize', unexpected_thinning)
    fid = review.correct_sections(1, [[arm, 0, len(sections[arm])]], 'evaluation', 'remove-extension')
    review.refresh()
    result = review.result
    # Reproduce the old failure on the exact resulting mask. The former
    # re-skeletonization creates two new forks at the base of this broad cut.
    _, _, trimmed_mask = result.manual_masks[0]
    legacy_graph = skeleton_graph(skeletonize(trimmed_mask))
    assert sum(len(edges) > 2 for edges in legacy_graph.values()) == 2
    assert not (result.labels[55:] == fid).any()
    assert np.all(result.labels[body] == fid)
    preview = review.correction_preview(fid)
    assert path_graph(preview['sections']) == expected
    length = sum(sum(neighbors.values()) for neighbors in expected.values()) / 2 * .02
    assert result.table.length_um.item() == pytest.approx(length)
    assert result.table.verification_samples.item() > 0
    assert result.table.review_state.item() == 'needs_review'
    diameter = result.table.mean_diameter_um.item()

    for calibration in [.02, .034, .02]:
        reopened = ReviewSession(calibrate_analysis(pixels, calibration), FeedbackStore(tmp_path),
                                 'spurs.png', filters=SelectionFilters())
        assert reopened.correction_preview(fid) == preview
        assert reopened.result.table.length_um.item() == pytest.approx(length * calibration / .02)
        assert reopened.result.table.mean_diameter_um.item() == pytest.approx(diameter * calibration / .02)
        np.testing.assert_array_equal(reopened.result.labels, result.labels)
        np.testing.assert_array_equal(reopened.result.original, original)


def test_curved_spur_cleanup_preserves_mask_and_lock_is_reversible(tmp_path):
    seeds = np.zeros((138, 190), bool)
    xs = np.arange(20, 161)
    seeds[np.rint(59 + 14 * np.sin((xs - 20) / 37)).astype(int), xs] = True
    mask = distance_transform_edt(~seeds) <= 5
    mask[disk((63, 44), 3, shape=mask.shape)] = True
    original = np.where(mask, 45, 180).astype(np.uint8)
    baseline = analyze(original, .02, segmenter=lambda _: mask)
    review = ReviewSession(baseline, FeedbackStore(tmp_path), 'curved-spur.png', filters=SelectionFilters())
    assert review.cleanup_preview(1, .3) == []
    proposal = review.cleanup_preview(1)
    assert len(proposal) == 1
    branch, = proposal
    preview = review.correction_preview(1)
    assert len(preview['sections']) == 3 and not preview['valid_length']
    removal = [[branch, 0, len(preview['sections'][branch])]]
    with pytest.raises(ValueError, match='Preview small branches'):
        review.correct_sections(1, removal, 'evaluation', 'forged-proposal', cleaned=proposal, ratio=.3)
    assert len(review.store.history()) == 0
    fid = review.correct_sections(1, removal, 'evaluation', 'clean', cleaned=proposal, ratio=.6)
    review.refresh()
    corrected = review.correction_preview(fid)
    assert len(corrected['sections']) == 1
    np.testing.assert_array_equal(review.result.mask, mask)
    retained = path_graph(corrected['sections'])
    assert retained == path_graph(path for i, path in enumerate(preview['sections']) if i != branch)
    stations = tuple(review.result.diameter_points[fid].T)
    expected_width = np.mean(2 * distance_transform_edt(mask)[stations]) * .02
    assert review.result.table.mean_diameter_um.item() == pytest.approx(expected_width)
    review.correct(fid, 'accepted', 'evaluation')
    review.refresh()
    accepted = review.result.table.iloc[0]
    review.lock_centerline(fid, True, 'lock')
    review.refresh()
    assert review.correction_preview(fid) == {**corrected, 'centerline_locked': True}
    assert review.result.table.last_correction_id.item() == accepted.last_correction_id
    assert review.result.table.manual_classification.item() == 'accepted'
    assert review.result.summary['accepted_measurement_count'] == 1
    with pytest.raises(ValueError, match='Unlock the centerline'):
        review.correct_sections(fid, [[0, 1, 4]], 'evaluation', 'blocked')
    with pytest.raises(ValueError, match='Unlock the centerline'):
        review.restore_detection(fid, 'evaluation', 'blocked-reset')
    reopened = ReviewSession(baseline, FeedbackStore(tmp_path), 'curved-spur.png', filters=SelectionFilters())
    assert reopened.correction_preview(fid)['centerline_locked']
    reopened.set_filters(replace(reopened.filters, min_length_um=10.))
    assert reopened.result.table.centerline_locked.item() and reopened.result.table.length_excluded.item()
    assert reopened.result.summary['accepted_measurement_count'] == 0
    assert reopened.correction_preview(fid)['sections'] == corrected['sections']
    reopened.set_filters(SelectionFilters())
    assert review.store.undo(review.analysis_key, correction_root=1)
    reopened.refresh()
    assert reopened.correction_preview(fid) == corrected
    assert review.store.redo(review.analysis_key, correction_root=1)
    reopened.refresh()
    assert reopened.correction_preview(fid)['centerline_locked']

    with ZipFile(BytesIO(result_archive(reopened.result))) as archive:
        old, new = json.loads(archive.read('branch_corrections.json'))
        assert new['centerline_paths_xy'] == corrected['sections']
        assert new['centerline_locked'] and new['final_manual_classification'] == 'accepted'
        assert new['cleaned_sections_xy'] == new['centerline_only_removed_sections_xy'] == new['removed_sections_xy']
        assert old['centerline_xy'] != new['centerline_xy']
        with np.load(BytesIO(archive.read('branch_masks.npz'))) as masks:
            np.testing.assert_array_equal(masks[old['mask_key']], masks[new['mask_key']])
    reopened.lock_centerline(fid, False, 'unlock')
    reopened.refresh()
    assert reopened.correction_preview(fid) == corrected


def test_legacy_correction_reopens_from_recorded_pixels(tmp_path, monkeypatch):
    review = fixture(tmp_path)
    fid = remove_unsupported(review, 1)
    review.correct(fid, 'accepted', 'training')
    review.refresh()
    before = review.correction_preview(fid)
    with review.store.connect() as con:
        # A saved review from before this change carries centerline pixels and
        # measurements, and its schema has no lock column.
        con.execute('UPDATE objects SET measurement=json_remove(measurement, ?) WHERE fiber_id=?',
                    ('$._centerline_paths_xy', fid))
        con.execute('ALTER TABLE objects DROP COLUMN centerline_locked')

    def unexpected_thinning(*args):
        pytest.fail('Opening an older correction must use its saved measured pixels.')

    monkeypatch.setattr('collagen.geometry.skeletonize', unexpected_thinning)
    reopened = ReviewSession(review.baseline, FeedbackStore(tmp_path), 'branch.png', filters=SelectionFilters())
    assert reopened.correction_preview(fid) == before
    assert reopened.result.table.centerline_source.item() == 'legacy_correction'
    assert reopened.result.table.manual_classification.item() == 'accepted'
    reopened.lock_centerline(fid, True, 'lock-legacy')
    reopened.refresh()
    assert reopened.correction_preview(fid) == {**before, 'centerline_locked': True}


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


def test_closing_keeps_open_gap_and_reopens_an_older_review(tmp_path):
    mask = np.zeros((90, 100), bool)
    mask[18:60, 23:28] = True
    mask[18:60, 33:38] = True
    mask[55:60, 23:38] = True
    mask[69:77, 48:92] = True
    image = np.where(mask, 80, 180).astype(np.uint8)
    baseline = analyze(image, .02, segmenter=ThresholdSegmenter(bright=False, closing_radius=4))
    assert not baseline.mask[30:49, 28:33].any()
    assert baseline.table.candidate_morphology_added_px.sum() == 0
    legacy = analyze(image, .02, segmenter=ThresholdSegmenter(bright=False, closing_radius=4, preserve_open_gaps=False))
    assert legacy.mask[30:49, 28:33].all()
    assert legacy.table.candidate_morphology_added_px.sum() > 0
    store = FeedbackStore(tmp_path)
    older = ReviewSession(legacy, store, 'closing.tiff', filters=SelectionFilters())
    older.correct(1, 'rejected', 'training')
    older.refresh()
    path = np.asarray(older.correction_preview(2)['sections'][0])
    tail = np.flatnonzero(path[:, 0] > 80)
    fid = older.correct_sections(2, [[0, int(tail.min()), int(tail.max())+1]], 'training', 'old-trim')
    older.refresh()
    older.lock_centerline(fid, True, 'old-lock')
    older.refresh()
    reopened = ReviewSession(baseline, store, 'closing.tiff', filters=SelectionFilters())
    assert reopened.analysis_key == older.analysis_key
    assert reopened.result.parameters['retained_saved_segmentation']
    assert reopened.result.table.set_index('fiber_id').loc[1, 'manual_classification'] == 'rejected'
    assert reopened.correction_preview(fid) == older.correction_preview(fid)
    assert reopened.correction_preview(fid)['centerline_locked']
    np.testing.assert_array_equal(reopened.result.labels, older.result.labels)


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
