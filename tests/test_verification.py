from dataclasses import replace
from io import BytesIO
import zipfile

import numpy as np
import pandas as pd
import pytest
from scipy.special import expit
from scipy.ndimage import gaussian_filter
from scipy.spatial import cKDTree
from skimage.draw import disk

from collagen.editor import editor_objects
from collagen.export import result_archive
from collagen.feedback import FeedbackStore
from collagen.pipeline import analyze
from collagen.review import ReviewSession
from collagen.segmentation import ThresholdSegmenter
from collagen.selection import SelectionFilters, select_baseline
from collagen.verification import VerificationSettings, verify_candidates
from collagen.visualization import REVIEW_COLORS, review_overlay


def curved_pair(kind):
    y, x = np.indices((140, 190))
    offset = y - (55 + np.rint(4 * np.sin(x / 20)).astype(int))
    along = (x >= 18) & (x < 163)
    first = (abs(offset) <= 4) & along
    second = (offset >= 7) & (offset <= 11) & (x >= 48) & (x < 120)
    image = np.where(first, 60., 180.)
    if kind == 'halo':
        image[(offset > 4) & (offset <= 11) & along] = 196.
    elif kind == 'edge':
        # A monotonic shoulder of the same dark ridge, with no intervening valley.
        for distance, value in enumerate((68, 74, 78, 83, 90, 125, 146, 159, 173), start=5):
            image[(offset == distance) & along] = value
    elif kind == 'duplicate':
        image[(offset >= 5) & (offset <= 11) & along] = 60.
    elif kind == 'real':
        image[second] = 110.
    return image, first, second


@pytest.mark.parametrize('kind,reason', [
    ('halo', 'Optical halo artifact'), ('edge', 'Secondary fiber edge'),
    ('duplicate', 'Duplicate fiber detection'), ('real', ''),
])
@pytest.mark.parametrize('transpose', [False, True])
def test_curved_neighbors_need_separate_original_intensity_profiles(kind, reason, transpose):
    image, first, second = curved_pair(kind)
    if transpose:
        image, first, second = image.T, first.T, second.T
    result = analyze(image, .02, segmenter=lambda _: first | second)
    primary_id, secondary_id = [int(np.unique(result.labels[mask]).item()) for mask in (first, second)]
    primary, secondary = result.table.set_index('fiber_id').loc[[primary_id, secondary_id]].to_dict('records')
    assert np.array_equal(result.original, image)
    assert np.array_equal(result.labels == primary_id, first)
    assert np.array_equal(result.labels == secondary_id, second)
    assert result.summary['verification_excluded_count'] == bool(reason)
    assert secondary['baseline_review_status'] == 'accepted'
    assert not secondary['morphology_excluded']
    assert secondary['verification_neighbor_id'] == primary_id
    assert secondary['verification_parallel_fraction'] >= .75
    if kind == 'duplicate':
        assert primary['verification_pending']
        assert result.summary['accepted_isolated_count'] == 0
    else:
        assert primary['verification_status'] == 'high'
        assert primary['review_status'] == 'accepted'
    if reason:
        assert secondary['verification_excluded'] and reason in secondary['verification_reason']
        assert secondary['verification_separation'] == 0
        assert np.all(review_overlay(image, result.labels, result.table, opacity=1)[second]
                      == REVIEW_COLORS['automatic_rejected'])
    else:
        assert secondary['verification_separation'] >= .95
        assert secondary['verification_status'] == 'high'
        assert result.summary['accepted_isolated_count'] == 2


@pytest.mark.parametrize('kind,switch', [('edge', 'exclude_halos'), ('duplicate', 'exclude_duplicates')])
def test_pair_exclusion_switches_remove_their_specific_reason(kind, switch):
    image, first, second = curved_pair(kind)
    result = analyze(image, .02, segmenter=lambda _: first | second,
                     verification=replace(VerificationSettings(), **{switch: False}))
    assert not result.table.verification_reason.str.contains('Secondary fiber edge|Duplicate fiber detection').any()


def test_processed_background_false_positive_eliminated_after_thresholding():
    y, x = np.indices((140, 190), dtype=float)
    background_edge = expit((x - 27) / 3) * expit((155 - x) / 3)
    image = 150 + 20 * expit((y - 82) / 1.4) * expit((114 - y) / 12) * background_edge
    image[27:34, 25:156] = 90
    threshold = ThresholdSegmenter(bright=False, method='manual', threshold=.7, background_sigma_px=8)
    without_correction = analyze(image, .02, segmenter=replace(threshold, background_sigma_px=0))
    assert without_correction.summary['candidate_count'] == 1
    result = analyze(image, .02, segmenter=threshold)
    assert result.summary['candidate_count'] == 2
    assert result.summary['accepted_isolated_count'] == 1
    assert result.summary['verification_excluded_count'] == 1
    artifact = result.table.loc[result.table.verification_excluded].iloc[0]
    assert result.labels[77, 90] == artifact.fiber_id
    assert 'Background intensity artifact' in artifact.verification_reason
    assert artifact.baseline_review_status == 'accepted'
    assert not artifact.morphology_excluded


def test_live_settings_manual_review_and_exports_use_the_same_exact_candidate(tmp_path):
    image = np.full((120, 165), 180, np.uint8)
    mask = np.zeros_like(image, dtype=bool)
    for y, value in ((20, 60), (50, 176), (90, 180)):
        mask[y:y + 7, 15:131] = True
        image[y:y + 7, 15:131] = value
    baseline = analyze(image, .02, segmenter=lambda _: mask)
    review = ReviewSession(baseline, FeedbackStore(tmp_path), 'evidence.png', filters=SelectionFilters())
    assert review.result.summary['accepted_measurement_count'] == 1
    strong, faint, unsupported = review.result.table.itertuples(index=False)
    assert strong.verification_status == 'high'
    assert faint.verification_pending and faint.verification_evidence == 1
    assert unsupported.verification_excluded and unsupported.verification_evidence == 0
    assert [o['fiber_id'] for o in editor_objects(review.result.table) if o['guided_eligible']] == [1, 2]
    with pytest.raises(ValueError, match='Excluded by original image verification'):
        review.handle_event(dict(action='accept', fiber_id=3, context=review.context, token='unsupported', guided=True),
                            'evaluation')

    review.handle_event(dict(action='accept', x=30, y=53, fiber_id=2, context=review.context,
                             token='faint', guided=True), 'evaluation')
    review.refresh()
    assert review.result.summary['accepted_measurement_count'] == 2
    assert review.result.table.set_index('fiber_id').loc[2, 'selection_override'] == 'manual_override_original_verification'
    with zipfile.ZipFile(BytesIO(result_archive(review.result))) as archive:
        fibers = pd.read_csv(BytesIO(archive.read('fibers.csv')))
        quality_log = pd.read_csv(BytesIO(archive.read('original_image_verification.csv'))).set_index('fiber_id')
        assert fibers.fiber_id.tolist() == [1, 2]
        assert quality_log.loc[3, 'verification_excluded']
        assert quality_log.loc[2, 'manual_classification'] == 'accepted'

    original_context, review_key = review.context, review.analysis_key
    review.set_filters(SelectionFilters(verification=VerificationSettings(enabled=False)))
    assert review.analysis_key == review_key and review.context != original_context
    assert review.result.summary['accepted_measurement_count'] == 0
    assert review.result.table.verification_confidence.isna().all()
    assert review.result.table.verification_gate_status.eq('unavailable').all()
    review.correct(3, 'accepted', 'evaluation')
    review.refresh()
    review.set_filters(SelectionFilters())
    assert review.result.summary['accepted_measurement_count'] == 2
    assert review.result.table.set_index('fiber_id').loc[3, 'manual_classification'] == 'accepted'
    assert review.result.labels is baseline.labels and review.result.original is baseline.original
    pd.testing.assert_frame_equal(review.result.table[['length_um', 'mean_diameter_um', 'endpoints']],
                                  baseline.table[['length_um', 'mean_diameter_um', 'endpoints']])

    relaxed = SelectionFilters(verification=VerificationSettings(minimum_local_contrast=.02))
    assert select_baseline(baseline, relaxed).summary['accepted_measurement_count'] == 2
    assert SelectionFilters(**relaxed.parameters()) == relaxed


def test_expected_polarity_controls_evidence_without_changing_detection():
    image = np.full((80, 150), 150, np.uint8)
    image[20:27, 20:121] = 220
    result = analyze(image, .02)
    wrong = select_baseline(result, SelectionFilters(verification=VerificationSettings(polarity='dark')))
    assert result.summary['accepted_isolated_count'] == 1
    assert wrong.summary['verification_excluded_count'] == 1
    assert wrong.labels is result.labels


def test_original_evidence_cannot_waive_boundary_or_length_filters():
    image = np.full((80, 150), 180, np.uint8)
    image[20:27, :121] = 60
    image[50:55, 20:34] = 60
    result = analyze(image, .01, segmenter=ThresholdSegmenter(bright=False))
    assert result.summary['boundary_excluded_count'] == result.summary['length_excluded_count'] == 1
    assert result.summary['accepted_isolated_count'] == 0
    assert not result.table.loc[result.table.boundary_excluded, 'verification_samples'].any()
    assert result.table.loc[result.table.length_excluded, 'verification_status'].item() == 'high'


@pytest.mark.parametrize('bright', [False, True])
def test_ridge_alignment_screens_shifted_background_band_and_preserves_annotated_curves(monkeypatch, bright):
    y, x = np.indices((165, 165))
    inside = (x >= 16) & (x <= 145)
    midpoint = 56 + np.rint(10 * np.sin(x / 24)).astype(int)
    straight = (abs(y - 20) <= 3) & inside
    curved = (abs(y - midpoint) <= 4) & inside
    illumination = gaussian_filter(np.where((abs(y - 113) <= 1) & inside, 60., 180.), 4.)
    image = np.where(straight | curved, 60., illumination)
    if bright:
        image = 255. - image
    phantom = (abs(y - 119) <= 9) & inside
    candidates = lambda _: straight | curved | phantom
    settings = VerificationSettings(polarity='bright' if bright else 'dark')
    with monkeypatch.context() as patch:
        patch.setattr('collagen.verification._ridge_sampler', lambda *_: lambda *_: None)
        without_ridges = analyze(image, .02, segmenter=candidates, verification=settings)
    updated = analyze(image, .02, segmenter=candidates, verification=settings)
    np.testing.assert_array_equal(updated.labels, without_ridges.labels)
    true_ids = set(updated.labels[straight | curved])
    previous_ids = set(without_ridges.table.loc[without_ridges.table.review_status.eq('accepted'), 'fiber_id'])
    accepted_ids = set(updated.table.loc[updated.table.review_status.eq('accepted'), 'fiber_id'])
    assert not previous_ids
    assert without_ridges.table.loc[without_ridges.table.fiber_id.isin(true_ids), 'verification_gate_status'].eq('unavailable').all()
    assert accepted_ids == true_ids  # Zero false positives and zero misses in the automatic measurement set.
    artifact = updated.table.loc[~updated.table.fiber_id.isin(true_ids)].iloc[0]
    assert artifact.verification_pending and artifact.verification_ridge_support < .35
    xs = np.arange(16, 146)
    for annotation, width in ((np.column_stack((np.full(len(xs), 20), xs)), 7),
                              (np.column_stack((midpoint[0, xs], xs)), 9)):
        fid = int(updated.labels[tuple(annotation[0])])
        points = updated.centerlines[fid]
        distance = cKDTree(annotation).query(points)[0]
        assert distance.mean() < 1.0
        row = updated.table.set_index('fiber_id').loc[fid]
        reference_length = np.linalg.norm(np.diff(annotation, axis=0), axis=1).sum() * .02
        assert abs(row.length_um - reference_length) < .17
        assert abs(row.mean_diameter_um - width * .02) < .045


def test_visible_fragments_dont_justify_measuring_an_unsupported_bridge():
    image = np.full((86, 168), 180, np.uint8)
    image[33:40, 15:57] = 80
    image[33:40, 91:147] = 80
    mask = np.zeros_like(image, bool)
    mask[33:40, 15:147] = True
    result = analyze(image, .02, segmenter=lambda _: mask)
    assert result.table.verification_excluded.item()
    assert 'Unsupported connection' in result.table.verification_reason.item()
    assert result.summary['accepted_isolated_count'] == 0


def test_background_track_between_two_parallel_fibers_has_no_independent_ridge():
    image = np.full((100, 170), 180, np.uint8)
    image[40:47, 20:145] = 60
    image[53:60, 20:145] = 75
    mask = image != 180
    mask[48:52, 20:145] = True
    result = analyze(image, .02, segmenter=lambda _: mask)
    row = result.table.set_index('fiber_id').loc[result.labels[49, 75]]
    assert row.verification_excluded
    assert row.verification_reason == 'No independent ridge between neighboring fibers'
    assert not result.table.set_index('fiber_id').loc[[result.labels[y, 75] for y in (43, 56)],
                                                     'verification_excluded'].any()


def test_combined_mask_with_two_stronger_raw_ridges_stays_in_review():
    image = np.full((100, 170), 180, np.uint8)
    image[37:54, 20:145] = 140
    image[37:44, 20:145] = 60
    image[47:54, 20:145] = 60
    result = analyze(image, .02, segmenter=lambda _: image != 180)
    row = result.table.iloc[0]
    assert row.verification_bracketed_fraction >= .65
    assert row.verification_pending
    assert 'Stronger parallel signals' in row.verification_reason
    assert result.summary['accepted_isolated_count'] == 0


def test_thin_curve_with_variable_width_retains_image_evidence():
    expected = np.zeros((110, 190), bool)
    for x in np.linspace(21, 164, 580):
        y = 54 + 10 * np.sin(x / 17)
        points = disk((y, x), 2. + .7 * np.sin(x / 16), shape=expected.shape)
        expected[points] = True
    image = gaussian_filter(np.where(expected, 165., 180.), .6)
    result = analyze(image, .02, segmenter=lambda _: expected)
    np.testing.assert_array_equal(result.labels > 0, expected)
    assert result.table.verification_ridge_support.item() >= .5
    assert not result.table.verification_excluded.item()
    assert result.table.diameter_sd_um.item() > 0


def test_broad_illumination_band_with_good_ridge_stays_out_of_measurements(tmp_path):
    y, x = np.indices((170, 220))
    along = expit((x - 25) / 3) * expit((185 - x) / 3)
    image = 180 - 75 * np.exp(-.5 * ((y - 109 - 3 * np.sin(x / 26)) / 6) ** 2) * along
    image[29:36, 25:186] = 60
    segmenter = ThresholdSegmenter(method='manual', bright=False, threshold=.5)
    baseline = analyze(image, .02, segmenter=segmenter)
    assert baseline.summary['candidate_count'] == 2
    assert baseline.summary['accepted_isolated_count'] == 1
    phantom_id = int(baseline.labels[108, 100])
    row = baseline.table.set_index('fiber_id').loc[phantom_id]
    assert row.baseline_review_status == 'accepted' and row.candidate_threshold_px == row.area_px
    assert row.verification_ridge_support >= .95 and row.verification_evidence >= .9
    assert row.verification_cross_section_support < .2
    assert row.verification_pending and 'mask boundary' in row.verification_reason

    # An older cached verifier saw the same elongated mask and Sato response
    # and stamped it high. Reopen with that cache and an old saved approval.
    outdated = baseline.table.copy()
    outdated.loc[outdated.fiber_id.eq(phantom_id),
                 ['verification_status', 'verification_measurement_supported']] = ['high', True]
    legacy = replace(baseline, table=outdated, parameters={**baseline.parameters, 'verification_version': 1})
    store = FeedbackStore(tmp_path)
    review = ReviewSession(legacy, store, 'illumination.tiff', filters=SelectionFilters())
    review.correct(phantom_id, 'accepted', 'evaluation')
    reopened = ReviewSession(legacy, store, 'illumination.tiff', filters=SelectionFilters())
    assert reopened.analysis_key == review.analysis_key
    row = reopened.result.table.set_index('fiber_id').loc[phantom_id]
    assert row.manual_classification == 'accepted' and row.review_approved
    assert row.automatic_classification == 'accepted' and row.automatic_decision == 'requires_review'
    assert not row.included_in_measurement_statistics
    np.testing.assert_array_equal(reopened.result.labels, baseline.labels)
    with zipfile.ZipFile(BytesIO(result_archive(reopened.result))) as archive:
        measured = pd.read_csv(BytesIO(archive.read('accepted_measurements.csv')))
        assert phantom_id not in measured.fiber_id.tolist()


def test_mislabeled_or_unavailable_centerline_has_no_score():
    image = np.zeros((100, 160), np.uint8)
    image[20:27, 20:140] = 180
    result = analyze(image, .02)
    trace = result.centerlines[1] + [10, 0]
    for traces, reason in [({1: trace}, 'coordinates do not match'), ({}, 'No usable centerline')]:
        evidence = verify_candidates(image, result.labels, result.table, traces, VerificationSettings(), bright=True)[1]
        assert evidence['verification_status'] == 'unavailable'
        assert evidence['verification_confidence'] is None
        assert reason in evidence['verification_reason']


def test_presets_change_review_bar_and_preserve_faint_evidence_and_saved_decisions(tmp_path):
    image = np.full((100, 158), 180., float)
    image[24:31, 15:141] = 174.
    image[64:71, 15:141] = 179.55
    mask = image < 180.
    baseline = analyze(image, .02, segmenter=lambda _: mask)
    review = ReviewSession(baseline, FeedbackStore(tmp_path), 'faint.tiff', filters=SelectionFilters())
    assert review.result.table.verification_status.tolist() == ['intermediate', 'intermediate']
    review.correct(1, 'rejected', 'evaluation')
    review.refresh()
    for preset, expected in [('Lenient', 'high'), ('Balanced', 'intermediate'), ('Strict', 'intermediate')]:
        review.set_filters(SelectionFilters(verification=VerificationSettings(preset=preset)))
        assert review.result.table.verification_status.tolist() == [expected, 'intermediate']
        assert review.result.table.verification_preset.tolist() == [preset, preset]
        assert review.result.table.manual_classification.iloc[0] == 'rejected'
        assert review.result.labels is baseline.labels
        np.testing.assert_array_equal(review.result.centerlines[2], baseline.centerlines[2])
