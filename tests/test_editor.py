import base64

import numpy as np
import pytest
from types import SimpleNamespace
import pandas as pd

from collagen.editor import original_preview, editor_assets, label_sprite, editor_objects
from collagen.loading import load_image
from collagen.id_labels import fiber_id_layout


def decode_preview(url):
    return load_image(base64.b64decode(url.split(',', 1)[1]), 'original.png')


@pytest.mark.parametrize('dtype', ['uint8', 'uint16', '>u2'])
@pytest.mark.parametrize('channels', [None, 3, 4])
def test_original_preview_preserves_source_pixels_channels_and_bit_depth(dtype, channels):
    shape = (13, 21) if channels is None else (13, 21, channels)
    image = np.arange(np.prod(shape)).reshape(shape).astype(dtype)
    if image.dtype.itemsize == 2:
        image *= 41
    before = image.copy()
    url, note = original_preview(image)
    restored = decode_preview(url)
    np.testing.assert_array_equal(restored, image)
    np.testing.assert_array_equal(image, before)
    assert restored.dtype.itemsize == image.dtype.itemsize
    assert note == ''
    # PNG's IHDR bit depth must preserve 16-bit originals, not normalize them.
    assert base64.b64decode(url.split(',', 1)[1])[24] == image.dtype.itemsize * 8


def test_float_tiff_preview_explicitly_reports_browser_conversion_without_mutation():
    image = np.array([[1.25, 2.5], [3.75, 5.0]], dtype=np.float32)
    before = image.copy()
    url, note = original_preview(image)
    assert 'Browser display conversion' in note
    assert decode_preview(url).shape[:2] == image.shape
    np.testing.assert_array_equal(image, before)


@pytest.mark.parametrize('saved_event', [None, np.nan, pd.NA])
def test_unreviewed_editor_records_have_a_json_safe_confirmation_marker(saved_event):
    table=pd.DataFrame([dict(fiber_id=1855,review_status='accepted',last_correction_id=saved_event,
                             length_um=50.,mean_diameter_um=3.)])
    assert editor_objects(table)[0]['saved_event']==0


def test_identity_layer_round_trips_ids_above_single_byte_without_touching_source():
    labels=np.zeros((20,30),np.int32)
    labels[2,3],labels[5,9],labels[10,12]=42,257,65537
    source=np.full(labels.shape,80,np.uint8)
    payload=editor_assets(SimpleNamespace(original=source,labels=labels))
    rgb=decode_preview(payload['label_map']).astype(np.uint32)
    restored=rgb[...,0]+(rgb[...,1]<<8)+(rgb[...,2]<<16)
    np.testing.assert_array_equal(restored,labels)
    np.testing.assert_array_equal(decode_preview(payload['base_image']),np.repeat(source[...,None],3,axis=2))
    assert np.all(source==80)
    labels[0,0]=2**24
    with pytest.raises(ValueError,match='object IDs'):
        editor_assets(SimpleNamespace(original=source,labels=labels))


def test_local_id_sprite_has_plain_black_glyphs_and_no_leader_ink_on_fiber():
    labels=np.zeros((140,220),np.int32);labels[40:49,40:150]=1
    table=pd.DataFrame(dict(image_id=['x'],fiber_id=[1],review_status=['accepted']))
    item=fiber_id_layout(labels,table)[0]
    sprite=label_sprite(labels,item)
    leader=decode_preview(sprite['leader_image'])
    text=decode_preview(sprite['text_image'])
    mask=labels[sprite['y']:sprite['y']+leader.shape[0],sprite['x']:sprite['x']+leader.shape[1]]
    assert not leader[mask!=0,3].any()
    assert text[...,3].any() and np.any(text[...,3]==0)
    assert not text[...,:3].any() and not leader[...,:3].any()


def test_review_geometry_retains_occluded_pixels_and_calibrated_measurements():
    from collagen.pipeline import analyze

    shape = (100, 140)
    mask = np.zeros(shape, bool)
    mask[15:22, 10:65] = True
    for y in range(30, 75):
        mask[y, y + 2:y + 9] = True
    source = np.where(mask, 200, 40).astype(np.uint8)
    result = analyze(source, 0.5, segmenter=lambda _: mask)
    result.baseline_labels = result.labels.copy()
    result.labels[17:24, 20:30] = 3
    result.manual_masks = [(3, (17, 20, 24, 30), np.ones((7, 10), bool))]
    payload = editor_assets(result)
    for fiber_id in (1, 2):
        row = editor_objects(result.table)[fiber_id - 1]
        restored = result.labels == fiber_id
        for x, y in payload['hidden_mask_pixels'].get(fiber_id, ()):
            restored[y, x] = True
        np.testing.assert_array_equal(restored, result.baseline_labels == fiber_id)
        centerline = set(map(tuple, payload['centerlines'][fiber_id]))
        samples = set(map(tuple, payload['diameter_points'][fiber_id]))
        assert set(map(tuple, row['endpoints'])) <= centerline
        assert samples <= centerline
        assert len(samples) == row['diameter_samples'] > 0
        assert all(restored[y, x] for x, y in centerline)
        assert row['length_um'] == result.table.iloc[fiber_id - 1].length_um
        assert row['mean_diameter_um'] == result.table.iloc[fiber_id - 1].mean_diameter_um
    np.testing.assert_array_equal(result.original, source)
