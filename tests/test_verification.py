from dataclasses import replace
from io import BytesIO
import zipfile

import numpy as np
import pandas as pd
import pytest
from scipy.special import expit

from collagen.editor import editor_objects
from collagen.export import result_archive
from collagen.feedback import FeedbackStore
from collagen.pipeline import analyze
from collagen.review import ReviewSession
from collagen.segmentation import ThresholdSegmenter
from collagen.selection import SelectionFilters, select_baseline
from collagen.verification import VerificationSettings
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
    assert review.result.summary['accepted_measurement_count'] == 3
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
