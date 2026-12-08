"""Verify mask editing through the workstation and persistent review store."""
import csv

import numpy as np
import tifffile
from playwright.sync_api import expect

import check_feedback_browser as checks


def interactions(browser, url, root, output, network_latency_ms=0):
    image = np.full((125, 200), 180, np.uint8)
    image[52:60, 20:182] = 40
    image[52:60, 92:99] = 145
    source = root / 'joined.tiff'
    tifffile.imwrite(source, image)
    page = checks.new_analysis_page(browser, network_latency_ms)
    frame = page.frame_locator('iframe[title*="fiber_editor"]')
    analyzed = frame.locator('#image')
    original = frame.locator('#original-image')
    mode = frame.get_by_label('Interaction Mode', exact=True)

    def load():
        page.locator('input[type=file]').first.set_input_files(str(source))
        page.get_by_text('Loaded image: joined.tiff · 200 × 125 pixels', exact=True).wait_for()
        calibration = page.get_by_role('spinbutton', name='Calibration (µm/pixel)', exact=True)
        calibration.fill('.02')
        calibration.press('Tab')
        checks.open_settings(page, 'Thresholding')
        checks.choose_streamlit_option(page, 'Threshold', 'manual')
        page.get_by_role('group', name='Manual threshold (normalized intensity)').get_by_role('slider').press('End')
        scale = page.get_by_role('combobox', name='Scale-bar review', exact=True)
        if scale.count():
            checks.choose_streamlit_option(page, 'Scale-bar review', 'No exclusion needed (reviewed)')
        page.get_by_role('button', name='Run Analysis', exact=True).click()
        expect(analyzed).to_have_attribute('data-editor-ready', 'true', timeout=30000)

    def button(name):
        return frame.get_by_role('button', name=name, exact=True)

    def pixel_id(x, y):
        return analyzed.evaluate('(c,[x,y]) => assets.labels[y*c.width+x]', [x, y])

    def position(surface, x, y):
        rect = surface.bounding_box()
        scale = surface.evaluate('c => c.getBoundingClientRect().width / c.width')
        return rect['x'] + (x+.5)*scale, rect['y'] + (y+.5)*scale

    def scroll_to(x, y):
        analyzed.evaluate('''(c,[x,y])=>{
            const v=c.parentElement,s=c.getBoundingClientRect().width/c.width;
            v.scrollLeft=x*s-v.clientWidth/2;v.scrollTop=y*s-v.clientHeight/2;
        }''', [x, y])

    def cut(surface, start, end):
        start_xy, end_xy = position(surface, *start), position(surface, *end)
        page.mouse.move(*start_xy)
        page.mouse.down()
        page.mouse.move(*end_xy, steps=6)
        page.mouse.up()

    page.goto(url)
    load()
    assert pixel_id(40, 55) == pixel_id(150, 55) == 1
    source_pixels = original.evaluate('c => c.toDataURL()')
    expect(mode).to_have_value('review')
    mode.select_option('segmentation')
    page.mouse.click(*position(analyzed, 40, 55))
    expect(button('Split fiber')).to_be_enabled()
    cut(analyzed, (95, 54), (95, 56))
    expect(frame.locator('#status')).to_contain_text('did not separate')
    assert pixel_id(95, 55) == 1
    checks.editor_control(frame, '#zoom').fill('400')
    checks.close_editor_options(frame)
    scroll_to(95, 55)
    for axis in ('scrollLeft', 'scrollTop'):
        value = frame.locator('#viewport').evaluate(f'v => v.{axis}')
        expect(frame.locator('#original-viewport')).to_have_js_property(axis, value)
    cut(original, (95, 45), (95, 66))
    expect(button('Confirm split')).to_be_enabled(timeout=15000)
    assert analyzed.evaluate('() => state.maskPreview.pieces.length') == 2
    assert analyzed.evaluate('() => state.maskDraft.operations[0].points') == [[95, 45], [95, 66]]
    assert pixel_id(95, 55) == 1, 'Preview must leave the saved mask alone.'
    button('Remove segment').click()
    page.mouse.click(*position(analyzed, 140, 55))
    expect(button('Restore segment')).to_be_enabled()
    button('Restore segment').click()
    expect(button('Restore segment')).to_be_disabled()
    assert analyzed.evaluate('() => state.maskPreview.pieces.length') == 2
    mode.select_option('inspection')
    expect(frame.locator('#accept')).to_be_hidden()
    checks.open_stage(page, 'Results & Export')
    checks.open_stage(page, 'Review & Correction')
    mode.select_option('segmentation')
    expect(button('Confirm split')).to_be_enabled()
    button('Confirm split').click()
    expect(frame.locator('#status')).to_contain_text('Segmentation saved')
    expect(analyzed).to_have_attribute('data-editor-ready', 'true')
    assert (pixel_id(40, 55), pixel_id(95, 55), pixel_id(150, 55)) == (2, 0, 3)
    assert original.evaluate('c => c.toDataURL()') == source_pixels
    edited = [pixel_id(40, 55), pixel_id(150, 55)]

    button('Undo').click()
    expect(frame.locator('#status')).to_contain_text('undone')
    assert pixel_id(95, 55)==1
    button('Redo').click()
    expect(frame.locator('#status')).to_contain_text('redone')
    assert [pixel_id(40, 55), pixel_id(150, 55)] == edited

    page.reload()
    load()
    assert [pixel_id(40, 55), pixel_id(150, 55)] == edited
    assert pixel_id(95, 55) == 0
    assert original.evaluate('c => c.toDataURL()') == source_pixels
    checks.open_stage(page, 'Results & Export')
    with page.expect_download() as result:
        page.get_by_role('button', name='Download per-fiber review audit CSV', exact=True).click()
    with result.value.path().open() as file:
        rows = list(csv.DictReader(file))
    assert {int(row['fiber_id']) for row in rows} == set(edited)
    assert all(float(row['length_um']) > 0 and float(row['mean_diameter_um']) > 0 for row in rows)
    assert all(row['included_in_measurement_statistics'] == 'False' for row in rows)
    checks.open_stage(page, 'Review & Correction')
    mode.select_option('segmentation')
    button('Merge segments').click()
    page.mouse.click(*position(original, 45, 56))
    expect(button('Split fiber')).to_be_enabled()
    page.mouse.click(*position(analyzed, 142, 56))
    expect(button('Confirm merge')).to_be_enabled()
    expect(frame.locator('#mask-instruction')).to_contain_text('disconnected material')
    button('Confirm merge').click()
    expect(frame.locator('#status')).to_contain_text('Segmentation saved')
    assert pixel_id(40, 55) == pixel_id(150, 55) and pixel_id(95, 55) == 0
    page.mouse.click(*position(analyzed, 45, 56))
    expect(button('Separate disconnected components')).to_be_enabled()
    button('Separate disconnected components').click()
    expect(button('Confirm split')).to_be_enabled()
    button('Confirm split').click()
    expect(frame.locator('#status')).to_contain_text('Segmentation saved')
    assert pixel_id(40, 55) != pixel_id(150, 55)
    page.mouse.click(*position(analyzed, 45, 56))
    expect(button('Add to fiber boundary')).to_be_enabled()
    button('Add to fiber boundary').click()
    cut(original, (45, 53), (45, 50))
    expect(button('Save corrections')).to_be_enabled()
    button('Save corrections').click()
    expect(frame.locator('#status')).to_contain_text('Segmentation saved')
    assert pixel_id(45, 50) == pixel_id(45, 55) != 0
    assert original.evaluate('c => c.toDataURL()') == source_pixels
    print('Mask editing passed: two-pane cut at 400%, validation, preview, restore, save, undo/redo, reopen and audit.')


if __name__ == '__main__':
    checks.interactions = interactions
    checks.main()
