from dataclasses import replace
from io import BytesIO
import json
from zipfile import ZipFile

import numpy as np
import pytest

from collagen.export import result_archive
from collagen.feedback import FeedbackStore
from collagen.geometry import measure
from collagen.mask_editing import build_draft, components
from collagen.pipeline import analyze
from collagen.review import ReviewSession
from collagen.selection import SelectionFilters


def make_review(tmp_path, mask, image=None, calibration=.02, filters=None):
    if image is None:
        image = np.where(mask, 35, 180).astype(np.uint8)
    result = analyze(image, calibration, segmenter=lambda _: mask)
    return ReviewSession(result, FeedbackStore(tmp_path), 'edit.png',
                         filters=filters or SelectionFilters())


def edit(tool, *points, radius=1):
    return dict(tool=tool, points=[list(point) for point in points], radius=radius)


def commit(review, ids, operations, token, restore=False):
    event = dict(action='segmentation_edit', ids=ids, operations=operations, restore=restore,
                 revision=review.revision, context=review.context, token=token)
    new_id = review.handle_event(event, 'training')
    review.refresh()
    return new_id


def test_split_unbranched_manual_approval_and_reopen(tmp_path):
    mask = np.zeros((90, 190), bool)
    mask[45:53, 20:166] = True
    image = np.where(mask, 40, 180).astype(np.uint8)
    image[45:53, 89:96] = 180
    review = make_review(tmp_path, mask, image)
    initial = review.result.labels.copy()
    assert not review.result.table.crossing_merge.item()
    review.correct(1, 'accepted', 'training')
    review.refresh()
    before = review.revision
    with pytest.raises(ValueError, match='did not separate'):
        review.segmentation_draft([1], [edit('cut', (92, 46), (92, 49))])
    assert review.revision == before
    assert commit(review, [1], [edit('cut', (92, 40), (92, 57))], 'split') == 2
    assert list(review.result.table.fiber_id) == [2, 3]
    assert review.result.table.manual_classification.isna().all()
    assert review.result.summary['accepted_measurement_count'] == 0
    assert np.all(review.result.labels[:, 92] == 0)
    for fid in (2, 3):
        rows = review.result.table.set_index('fiber_id')
        actual = measure(review.result.labels == fid, .02)
        assert rows.loc[fid, 'length_um'] == pytest.approx(actual['length_um'])
        assert rows.loc[fid, 'mean_diameter_um'] == pytest.approx(actual['mean_diameter_um'])
    edited = review.result.labels.copy()
    assert review.store.undo(review.analysis_key)
    review.refresh()
    np.testing.assert_array_equal(review.result.labels, initial)
    assert review.result.table.manual_classification.item() == 'accepted'
    assert review.store.redo(review.analysis_key)
    review.refresh()
    np.testing.assert_array_equal(review.result.labels, edited)
    reopened = make_review(tmp_path, mask, image, calibration=.04)
    np.testing.assert_array_equal(reopened.result.labels, edited)
    np.testing.assert_array_equal(reopened.result.original, image)
    assert reopened.result.table.length_um.tolist() == pytest.approx(
        2 * review.result.table.length_um.to_numpy())
    with ZipFile(BytesIO(result_archive(reopened.result))) as archive:
        audit = json.loads(archive.read('branch_corrections.json'))
        assert [entry['fiber_id'] for entry in audit] == [1, 2, 3]
        assert audit[1]['geometry']['_segmentation_sources'] == [1]
        assert not audit[0]['current']
    commit(reopened, [2], [], 'restore', restore=True)
    assert len(reopened.result.table) == 1
    np.testing.assert_array_equal(reopened.result.labels > 0, initial > 0)


def test_disconnected_merge_and_automatic_separation(tmp_path):
    mask = np.zeros((80, 150), bool)
    mask[28:35, 12:62] = True
    mask[28:35, 68:128] = True
    review = make_review(tmp_path, mask)
    first = commit(review, [1, 2], [], 'merge')
    assert np.isnan(review.result.table.length_um.item())
    assert not review.result.table.included_in_measurement_statistics.item()
    np.testing.assert_array_equal(review.result.labels > 0, mask)
    commit(review, [first], [edit('separate')], 'separate')
    assert len(review.result.table) == 2
    np.testing.assert_array_equal(review.result.labels > 0, mask)
    assert review.result.table.length_um.notna().all()


@pytest.mark.parametrize('multiple', [False, True])
def test_remove_branch_by_cut_leaves_retained_pixels(multiple):
    body = np.zeros((90, 150), bool)
    body[45:53, 14:130] = True
    mask = body.copy()
    mask[17:45, 66:73] = True
    if multiple:
        mask[53:77, 95:102] = True
    operations = [edit('cut', (62, 43), (77, 43)), edit('remove', (68, 30))]
    if multiple:
        operations += [edit('cut', (89, 54), (105, 54)), edit('remove', (98, 68))]
    edited, _, bbox = build_draft([(mask, (0, 0, *mask.shape))], operations, mask.shape)
    assert bbox[:2] == (0, 0)
    assert len(edited) == 1
    np.testing.assert_array_equal(edited[0], body)
    assert not measure(edited[0], .02)['junctions']


def test_short_split_and_brush_are_auditable(tmp_path):
    mask = np.zeros((110, 160), bool)
    mask[52:59, 22:140] = True
    filters = replace(SelectionFilters(), min_width_px=0)
    review = make_review(tmp_path, mask, calibration=.008, filters=filters)
    commit(review, [1], [edit('cut', (115, 46), (115, 64))], 'short')
    assert review.result.table.length_excluded.tolist() == [False, True]
    assert review.result.summary['accepted_measurement_count'] == 0
    commit(review, [2], [edit('add', (55, 52), (55, 51), radius=1)], 'brush')
    assert review.result.labels[51,55] == 4
    commit(review, [4], [edit('erase', (55, 50), radius=1)], 'erase')
    assert review.result.labels[51,55] == 0
    assert review.result.table.length_excluded.sum() == 1


def test_adjacent_curved_neighbor_and_stale_preview(tmp_path):
    mask = np.zeros((125, 145), bool)
    for x in range(15, 130):
        offset = round(10 * np.sin(x/34))
        mask[30+offset:37+offset, x] = True
        mask[54+offset:61+offset, x] = True
    review = make_review(tmp_path, mask)
    before = review.result.labels == 2
    with pytest.raises(ValueError, match='overlap a different fiber'):
        review.segmentation_draft([1], [edit('add', (62, 40), (62, 66), radius=3)])
    event = dict(action='segmentation_edit', ids=[1], operations=[edit('cut', (62, 33), (62, 50))],
                 revision=review.revision-1, context=review.context, token='stale')
    with pytest.raises(ValueError, match='review changed'):
        review.handle_event(event, 'training')
    commit(review, [1], event['operations'], 'cut')
    np.testing.assert_array_equal(review.result.labels == 2, before)
    assert all(len(components(review.result.labels == fid)) == 1 for fid in (3, 4))


def test_boundary_screen_and_changed_detection_preserve_edits(tmp_path):
    mask = np.zeros((90, 175), bool)
    mask[40:48, :150] = True
    review = make_review(tmp_path, mask)
    assert review.result.table.boundary_excluded.item()
    commit(review, [1], [edit('cut', (60, 34), (60, 55))], 'split-boundary')
    assert review.result.table.boundary_excluded.tolist() == [True, False]
    review.correct(3, 'accepted', 'training')
    review.refresh()
    assert review.result.table.loc[review.result.table.included_in_measurement_statistics, 'fiber_id'].tolist() == [3]
    next_settings = replace(review.source_baseline,
                            parameters={**review.source_baseline.parameters, 'min_area_px': 35})
    fresh = ReviewSession(next_settings, review.store, 'edit.png', filters=SelectionFilters())
    assert fresh.store.other_segmentation_analysis(fresh.image_key, fresh.analysis_key)
    reopened = make_review(tmp_path, mask)
    np.testing.assert_array_equal(reopened.result.labels, review.result.labels)
