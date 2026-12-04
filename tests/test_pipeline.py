from io import BytesIO
import json
import zipfile
import cv2
import numpy as np
import pandas as pd
import pytest
import tifffile
from collagen.loading import load_image
from collagen.pipeline import analyze
from collagen.export import result_archive
from collagen.segmentation import ThresholdSegmenter
from collagen.validation import compare_ground_truth


def test_segmentation_and_qc_export():
    image = np.zeros((120, 160), np.uint16)
    image[15:22, 20:100] = 40000
    image[40:47, :70] = 40000
    image[65:70, 60:120] = 40000
    image[50:100, 85:90] = 40000
    image[110, 150] = 40000
    result = analyze(image, .5, 'synthetic')
    assert result.mask.shape == image.shape
    assert np.array_equal(result.mask, image > 0)
    assert result.summary['accepted_isolated_count'] == 1
    assert result.summary['candidate_count'] == 4
    assert result.summary['review_required_count'] == 3
    assert result.table.fiber_id.is_unique
    assert result.table.border_touch.sum() == 1
    assert result.table.crossing_merge.sum() == 1
    assert 'below_min_area' in ';'.join(result.table.qc_flags)
    with zipfile.ZipFile(BytesIO(result_archive(result))) as archive:
        assert len(archive.namelist()) == 15
        assert 'review_overlay.tiff' in archive.namelist()
        assert np.array_equal(tifffile.imread(BytesIO(archive.read('original.tiff'))), image)
        labels = tifffile.imread(BytesIO(archive.read('labels.tiff')))
        assert np.array_equal(labels, result.labels)
        assert len(pd.read_csv(BytesIO(archive.read('fibers.csv')))) == 2
        accepted = pd.read_csv(BytesIO(archive.read('accepted_measurements.csv')))
        assert accepted.fiber_id.tolist() == result.table.loc[result.table.review_status.eq('accepted'), 'fiber_id'].tolist()
        audit = pd.read_csv(BytesIO(archive.read('boundary_exclusions.csv')))
        assert audit.fiber_id.tolist() == result.table.loc[result.table.border_touch, 'fiber_id'].tolist()
        assert json.loads(archive.read('summary.json'))['candidate_count'] == 4


def test_empty_and_dark_segmentation():
    result = analyze(np.zeros((20, 30), np.uint8), 1)
    assert result.table.empty
    assert result.summary['candidate_count'] == 0
    image = np.ones((30, 60))
    image[10:15, 10:50] = 0
    result = analyze(image, 1, segmenter=ThresholdSegmenter(bright=False))
    assert result.summary['accepted_isolated_count'] == 1


@pytest.mark.parametrize('method,opening,closing', [
    ('manual', 0, 0), ('local', 0, 0), ('manual', 2, 0), ('manual', 0, 2),
])
def test_configured_threshold_and_morphology_preserve_isolated_fiber(method, opening, closing):
    image = np.zeros((80, 120), np.uint8)
    image[30:39, 15:100] = 200
    if opening:
        image[10, 10] = 200  # Opening must remove this detached speck.
    if closing:
        image[34, 50] = 0  # Closing must fill this interior hole.
    result = analyze(image, .5, segmenter=ThresholdSegmenter(
        method=method, opening_radius=opening, closing_radius=closing))
    assert result.summary['candidate_count'] == 1
    assert result.summary['accepted_isolated_count'] == 1
    assert result.mask[34, 50]
    assert not result.mask[10, 10]
    assert result.mask.shape == image.shape
    assert np.array_equal(result.original, image)


def test_custom_segmenter_and_loop_review():
    mask = np.zeros((80, 80), bool)
    from skimage.draw import disk
    rr, cc = disk((40, 40), 25, shape=mask.shape)
    mask[rr, cc] = True
    rr, cc = disk((40, 40), 20, shape=mask.shape)
    mask[rr, cc] = False
    result = analyze(np.zeros(mask.shape), 1, segmenter=lambda image: mask)
    assert result.summary['accepted_isolated_count'] == 0
    assert 'non_simple_centerline' in result.table.iloc[0].qc_flags


@pytest.mark.parametrize('extension', ['png', 'jpg', 'tif'])
def test_image_loading(extension):
    image = np.full((20, 30, 3), 120, np.uint8)
    if extension == 'tif':
        buffer = BytesIO()
        tifffile.imwrite(buffer, image)
        data = buffer.getvalue()
    else:
        ok, encoded = cv2.imencode('.' + extension, image)
        assert ok
        data = encoded.tobytes()
    assert load_image(data, 'sample.' + extension).shape == image.shape


def test_tiff_stack_rejected():
    buffer = BytesIO()
    tifffile.imwrite(buffer, np.zeros((3, 10, 10), np.uint16), photometric='minisblack')
    with pytest.raises(ValueError, match='single-plane'):
        load_image(buffer.getvalue(), 'stack.tif')


def test_ground_truth_matching_and_unmatched():
    auto = pd.DataFrame({'image_id': ['x', 'x'], 'fiber_id': [1, 2], 'length_um': [12., 8.], 'mean_diameter_um': [3., 2.], 'review_status': ['accepted', 'accepted']})
    manual = pd.DataFrame({'image_id': ['x', 'x'], 'fiber_id': [1, 3], 'length_um': [10., 9.], 'mean_diameter_um': [2., 2.]})
    joined = compare_ground_truth(auto, manual)
    assert joined.loc[joined.fiber_id == 1, 'length_um_error'].iloc[0] == 2
    assert set(joined['_merge'].astype(str)) == {'both', 'left_only', 'right_only'}
    with pytest.raises(ValueError, match='unique'):
        compare_ground_truth(auto, pd.concat([manual, manual]))


def test_local_component_measurement_preserves_global_geometry(monkeypatch):
    import collagen.pipeline as pipeline
    from collagen.geometry import measure
    image = np.zeros((240, 400), np.uint8)
    image[30:41, 80:200] = 200
    image[120:129, :100] = 200  # A true image-border object.
    shapes = []

    def capture(mask, *args):
        shapes.append(mask.shape)
        return measure(mask, *args)

    monkeypatch.setattr(pipeline, 'measure', capture)
    result = pipeline.analyze(image, .3)
    assert result.mask.shape == image.shape
    assert result.annotated.shape == image.shape + (3,)
    assert all(h < image.shape[0] and w < image.shape[1] for h, w in shapes)
    assert len(shapes) == 1
    for row in result.table.itertuples():
        if row.boundary_excluded:
            assert np.isnan(row.length_um) and np.isnan(row.mean_diameter_um)
            assert row.diameter_samples == 0 and json.loads(row.endpoints) == []
            continue
        reference = measure(result.labels == row.fiber_id, .3)
        assert row.length_um == pytest.approx(reference['length_um'])
        assert row.mean_diameter_um == pytest.approx(reference['mean_diameter_um'])
        assert row.diameter_sd_um == pytest.approx(reference['diameter_sd_um'])
        assert json.loads(row.endpoints) == [[int(x), int(y)] for y, x in reference['endpoints']]
    assert result.table.border_touch.tolist() == [False, True]
    assert result.table.review_status.tolist() == ['accepted', 'review_required']


def test_boundary_margin_checks_mask_extents_on_all_borders_and_corner(monkeypatch):
    import collagen.pipeline as pipeline
    from collagen.geometry import measure

    mask = np.zeros((160, 180), bool)
    mask[:8, 25:65] = True
    mask[-8:, 25:65] = True
    mask[30:70, :8] = True
    mask[30:70, -8:] = True
    mask[:8, -32:] = True
    mask[85:93, 45:100] = True
    mask[110:118, 2:55] = True
    assert not measure(mask[:8, 25:65], 1)['skeleton'][0].any()

    measured = []

    def capture(component, *args):
        measured.append(component.shape)
        return measure(component, *args)

    monkeypatch.setattr(pipeline, 'measure', capture)
    image = (~mask).astype(np.uint8) * 255
    baseline = analyze(image, .5, segmenter=lambda _: mask)
    assert baseline.summary['boundary_excluded_count'] == 5
    by_sides = baseline.table.loc[baseline.table.boundary_excluded, 'boundary_sides']
    assert set(by_sides) == {'top', 'bottom', 'left', 'right', 'top;right'}
    assert len(measured) == baseline.summary['accepted_isolated_count'] == 2
    excluded = baseline.table.loc[baseline.table.boundary_excluded]
    assert excluded[['length_um', 'mean_diameter_um', 'diameter_sd_um']].isna().all().all()
    assert np.all(baseline.annotated[np.isin(baseline.labels, excluded.fiber_id)] == [255, 0, 0])
    assert not (set(excluded.fiber_id) & baseline.centerlines.keys())

    measured.clear()
    wider = analyze(image, .5, segmenter=lambda _: mask, boundary_margin_px=2)
    assert wider.summary['boundary_excluded_count'] == 6
    assert len(measured) == wider.summary['accepted_isolated_count'] == 1
    near = wider.table.loc[wider.table.boundary_distance_px.eq(2)].iloc[0]
    assert near.boundary_excluded and not near.border_touch and near.boundary_sides == 'left'
    interior = wider.table.loc[~wider.table.boundary_excluded].iloc[0]
    assert wider.summary['accepted_mean_length_um'] == interior.length_um
    assert wider.summary['accepted_mean_diameter_um'] == interior.mean_diameter_um


def test_boundary_component_is_retained_when_opening_removes_contact():
    image = np.zeros((100, 140), np.uint8)
    image[15:26, 12:80] = 255
    image[20, :12] = 255
    image[50:61, 30:95] = 255
    segmenter = ThresholdSegmenter(opening_radius=2)
    assert not segmenter(image / 255.)[:, 0].any()
    result = analyze(image, 1, segmenter=segmenter)
    excluded_id = result.labels[20, 0]
    assert excluded_id > 0 and result.labels[20, 50] == excluded_id
    assert result.parameters['restored_boundary_pixels'] > 0
    assert result.summary['boundary_excluded_count'] == result.summary['accepted_isolated_count'] == 1
    assert result.table.loc[result.table.fiber_id.eq(excluded_id), 'length_um'].isna().all()


@pytest.mark.parametrize('margin', [-1, 0.5, True])
def test_boundary_margin_requires_nonnegative_integer_pixels(margin):
    with pytest.raises(ValueError, match='nonnegative integer'):
        analyze(np.zeros((20, 20), np.uint8), 1, boundary_margin_px=margin)


def test_minimum_length_uses_weighted_trace_instead_of_endpoint_distance():
    from collagen.geometry import measure
    import cv2

    image = np.zeros((120, 140), np.uint8)
    for start, end in [((25, 30), (50, 60)), ((50, 60), (85, 60)), ((85, 60), (110, 29))]:
        cv2.line(image, start, end, 200, 5)
    trace = measure(image > 0, 1)
    calibration = .2 / trace['length_um']
    ends = np.array(trace['endpoints'])
    assert np.linalg.norm(ends[1] - ends[0]) * calibration < .2
    result = analyze(image, calibration)
    assert result.table.length_um.iloc[0] == pytest.approx(.2)
    assert result.summary['accepted_isolated_count'] == 1
    assert analyze(image, calibration * .9).summary['length_excluded_count'] == 1
    assert analyze(image, calibration * .9, min_length_nm=0).summary['accepted_isolated_count'] == 1
