"""Exercise correction tools, synchronized canvases, and edited measurements."""
import csv
import math

import numpy as np
import tifffile
from playwright.sync_api import expect
from scipy.ndimage import distance_transform_edt
from skimage.draw import disk
import check_feedback_browser as checks


def interactions(browser, url, root, output, network_latency_ms=0):
    image = np.full((130, 160), 18000, np.uint16)
    image[50:59, 20:136] = 4500
    image[18:50, 62:69] = 17998
    image[59:99, 103:110] = 17998
    image[111:119, 20:60] = 4500
    source = root / 'branch.tiff'
    tifffile.imwrite(source, image)
    page = checks.new_analysis_page(browser, network_latency_ms)
    page.goto(url)
    page.locator('input[type=file]').first.set_input_files(str(source))
    page.get_by_text('Loaded image: branch.tiff · 160 × 130 pixels', exact=True).wait_for()
    calibration = page.get_by_role('spinbutton', name='Calibration (µm/pixel)', exact=True)
    calibration.fill('.02')
    calibration.press('Tab')
    checks.open_settings(page, 'Thresholding')
    checks.choose_streamlit_option(page, 'Threshold', 'hysteresis')
    low = page.get_by_role('spinbutton', name='Hysteresis low threshold', exact=True)
    low.fill('0')
    low.press('Tab')
    scale_bar = page.get_by_role('combobox', name='Scale-bar review', exact=True)
    if scale_bar.count():
        checks.choose_streamlit_option(page, 'Scale-bar review', 'No exclusion needed (reviewed)')
    page.get_by_role('button', name='Run Analysis', exact=True).click()
    frame = page.frame_locator('iframe[title*="fiber_editor"]')
    button = frame.get_by_role('button', name='Fiber Correction Mode', exact=True)
    expect(button).to_be_enabled(timeout=30000)
    canvas = frame.locator('#image')
    original_canvas = frame.locator('#original-image')
    original = original_canvas.evaluate('c => c.toDataURL()')
    status = frame.locator('#status')

    def tool(name):
        return frame.get_by_role('button', name=name, exact=True)

    def click(x, y, surface=canvas, mouse_button='left'):
        position = surface.evaluate('''(c,[x,y])=>{
            const v=c.parentElement,scale=c.getBoundingClientRect().width/c.width;
            v.scrollLeft=x*scale-v.clientWidth/2;v.scrollTop=y*scale-v.clientHeight/2;
            return {x:x*scale,y:y*scale};
        }''', [x, y])
        surface.click(position=position, button=mouse_button)

    def pixel(selector, x, y):
        return frame.locator(selector).evaluate(
            '(c,[x,y])=>Array.from(c.getContext("2d").getImageData(x,y,1,1).data)', [x, y])

    def mirrored(x, y, rgb):
        draws = [pixel(selector, x, y) for selector in ('#original-locator', '#outline-preview')]
        assert draws[0] == draws[1] and draws[0][3] > 0, draws
        assert all(abs(actual - expected) <= 2 for actual, expected in zip(draws[0], rgb)), draws

    neighbor = pixel('#image', 35, 114)
    button.click()
    expect(tool('Remove Section')).to_have_attribute('aria-pressed', 'true')
    expect(tool('Remove Section')).to_be_enabled()
    assert pixel('#image', 35, 114) != neighbor
    frame.get_by_role('checkbox', name='Show surrounding detections').check()
    assert pixel('#image', 35, 114) == neighbor
    frame.get_by_role('checkbox', name='Show surrounding detections').uncheck()
    click(10, 110)
    expect(status).to_contain_text('Click closer')
    click(65.5, 30.5)
    expect(status).to_have_text('Section marked for removal.')
    mirrored(65, 30, [255, 60, 66])
    click(106.5, 84.5, original_canvas)
    expect(status).to_have_text('Section marked for removal.')
    mirrored(106, 84, [255, 60, 66])
    tool('Keep Section').click()
    click(65.5, 30.5, original_canvas)
    mirrored(65, 30, [67, 246, 108])
    tool('Undo').click()
    expect(status).to_have_text('Draft edit undone.')
    mirrored(65, 30, [255, 60, 66])
    tool('Redo').click()
    mirrored(65, 30, [67, 246, 108])
    tool('Reset').click()
    mirrored(65, 30, [0, 234, 255])
    tool('Undo').click()
    mirrored(65, 30, [67, 246, 108])
    tool('Cancel').click()
    expect(status).to_contain_text('Unapplied changes discarded')
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '1')
    assert pixel('#image', 35, 114) == neighbor

    button.click()
    expect(tool('Remove Section')).to_be_enabled()
    click(65.5, 30.5)
    click(106.5, 84.5, original_canvas)
    tool('Snip Fiber').click()
    checks.editor_control(frame, '#zoom').fill('50')
    click(83, 56, original_canvas)
    expect(status).to_contain_text('Fiber snipped')
    checks.editor_control(frame, '#zoom').fill('400')
    click(120, 54.5)
    expect(status).to_contain_text('Fiber snipped')
    assert canvas.evaluate('c => c.parentElement.scrollTop') > 0
    expect(frame.locator('#original-viewport')).to_have_js_property('scrollTop',
                                                                   canvas.evaluate('c => c.parentElement.scrollTop'))
    # At high zoom the white marker lies on the edge between adjacent pixels.
    for selector in ('#original-locator', '#outline-preview'):
        rgba = pixel(selector, 119, 54)
        assert min(rgba[:3]) > 120 and max(rgba[:3]) - min(rgba[:3]) < 25, rgba
    tool('Keep Section').click()
    click(76.5, 54.5)
    mirrored(76, 54, [67, 246, 108])
    click(94.5, 54.5, original_canvas)
    mirrored(94, 54, [67, 246, 108])
    tool('Remove Section').click()
    click(128.5, 54.5, original_canvas)
    mirrored(128, 54, [255, 60, 66])
    for x, y in [(55, 54), (112, 54)]:
        mirrored(x, y, [0, 234, 255])

    tool('Apply Correction').click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '3')
    expect(frame.locator('#measurement')).to_contain_text('Length 1.')
    expect(frame.locator('#selected')).to_contain_text('needs review')
    assert canvas.evaluate('c => [assets.labels[30*c.width+65],assets.labels[84*c.width+106],'
                           'assets.labels[54*c.width+128],assets.labels[54*c.width+76]]') == [0, 0, 0, 3]
    tool('Undo').click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '1')
    expect(frame.locator('#measurement')).to_contain_text('Length unavailable')
    tool('Redo').click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '3')
    tool('Reset').click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '1')
    tool('Undo').click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '3')

    tool('Snip Fiber').click()
    click(68, 54.5)
    click(83, 54.5, original_canvas)
    tool('Remove Section').click()
    click(76.5, 54.5)
    tool('Apply Correction').click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '5')
    expect(frame.locator('#correction-geometry')).to_contain_text('one connected, unbranched centerline')
    expect(frame.locator('#measurement')).to_contain_text('Length unavailable')
    expect(tool('Remove Section')).to_be_enabled()
    tool('Undo').click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '3')
    tool('Cancel').click()
    expect(tool('Accept fiber 3 (A)')).to_be_enabled()
    click(85.5, 54.5, mouse_button='right')
    expect(status).to_contain_text('Fiber 3 manually rejected.')
    click(85.5, 54.5)
    expect(status).to_contain_text('Fiber 3 manually accepted.')
    expect(canvas).to_have_attribute('data-pending-count', '0')
    checks.open_stage(page, 'Results & Export')
    with page.expect_download() as download:
        page.get_by_role('button', name='Download measurable accepted fibers CSV', exact=True).click()
    with open(download.value.path(), encoding='utf-8', newline='') as stream:
        saved = {int(row['fiber_id']): row for row in csv.DictReader(stream)}
    checks.open_stage(page, 'Review & Correction')
    assert set(saved) == {2, 3}
    assert 1.8 < float(saved[3]['length_um']) < 2.1
    assert float(saved[3]['mean_diameter_um']) > 0
    assert original_canvas.evaluate('c => c.toDataURL()') == original
    print('Snips, section marking from both panes at multiple zoom levels, mask edits, history, and manual review passed.', flush=True)

    persistent_cleanup(browser, url, root, network_latency_ms)


def persistent_cleanup(browser, url, root, network_latency_ms):
    seeds = np.zeros((190, 190), bool)
    xs = np.arange(20, 161)
    seeds[np.rint(59 + 14 * np.sin((xs - 20) / 37)).astype(int), xs] = True
    body = distance_transform_edt(~seeds) <= 5
    body[disk((63, 44), 3, shape=body.shape)] = True
    image = np.where(body, 45, 180).astype(np.uint8)
    image[106:113, 22:88] = 45
    image[87:138, 51:58] = 45
    image[161:168, :29] = 45
    source = root / 'curved-spur.tiff'
    tifffile.imwrite(source, image)
    page = checks.new_analysis_page(browser, network_latency_ms)
    page.goto(url)
    frame = page.frame_locator('iframe[title*="fiber_editor"]')
    canvas = frame.locator('#image')
    original = frame.locator('#original-image')
    status = frame.locator('#status')
    measurement = frame.locator('#measurement')
    calibration = page.get_by_role('spinbutton', name='Calibration (µm/pixel)', exact=True)

    def tool(name):
        return frame.get_by_role('button', name=name, exact=True)

    def analyze_at(value, upload=False):
        if upload:
            checks.open_stage(page, 'Image Setup')
            page.locator('input[type=file]').first.set_input_files(str(source))
            page.get_by_text('Loaded image: curved-spur.tiff · 190 × 190 pixels', exact=True).wait_for()
            scale_bar = page.get_by_role('combobox', name='Scale-bar review', exact=True)
            if scale_bar.count():
                checks.choose_streamlit_option(page, 'Scale-bar review', 'No exclusion needed (reviewed)')
        calibration.fill(value)
        calibration.press('Tab')
        page.get_by_role('button', name='Run Analysis', exact=True).click()
        expect(canvas).to_have_attribute('data-editor-ready', 'true', timeout=30000)

    def pixel_id(x, y):
        return canvas.evaluate('(c,[x,y])=>assets.labels[y*c.width+x]', [x, y])

    def select_original(x, y, fid):
        original.click(position={'x': x+.5, 'y': y+.5})
        expect(canvas).to_have_attribute('data-inspected-fiber-id', str(fid))
        expect(canvas).to_have_attribute('data-pending-count', '0')

    def mask_pixels(fid):
        return canvas.evaluate('(_,id)=>Array.from(assets.labels.entries()).filter(([,v])=>v===id).map(([i])=>i)', fid)

    def paths(fid):
        return canvas.evaluate('(_,id)=>assets.correctedPaths[id]', fid)

    def red_proposal():
        return frame.locator('#outline-preview').evaluate('''c=>{
            const p=c.getContext('2d').getImageData(45,62,1,1).data;
            return p[0]>200 && p[1]<90 && p[2]<100;
        }''')

    def saved_rows():
        checks.open_stage(page, 'Results & Export')
        with page.expect_download() as download:
            page.get_by_role('button', name='Download measurable accepted fibers CSV', exact=True).click()
        checks.open_stage(page, 'Review & Correction')
        with open(download.value.path(), encoding='utf-8', newline='') as stream:
            return {int(row['fiber_id']): row for row in csv.DictReader(stream)}

    analyze_at('.02', upload=True)
    base_id, crossing_id, border_id = pixel_id(90, 72), pixel_id(54, 109), pixel_id(5, 164)
    assert len({base_id, crossing_id, border_id, 0}) == 4
    pixels = mask_pixels(base_id)
    crossing_pixels = mask_pixels(crossing_id)
    source_pixels = original.evaluate('c=>c.toDataURL()')
    select_original(90, 72, base_id)
    tool('Fiber Correction Mode').click()
    expect(tool('Clean Small Branches')).to_be_enabled()
    frame.get_by_text('Small branch settings', exact=True).click()
    sensitivity = frame.get_by_role('slider', name='Maximum branch length as a percentage of local fiber width')
    sensitivity.fill('30')
    tool('Clean Small Branches').click()
    expect(status).to_contain_text('No small branches proposed')
    sensitivity.fill('60')
    tool('Clean Small Branches').click()
    expect(status).to_contain_text('1 small branch marked')
    assert red_proposal()
    assert mask_pixels(base_id) == pixels and paths(base_id) is None
    tool('Undo').click()
    assert not red_proposal()
    tool('Redo').click()
    assert red_proposal()
    tool('Apply Correction').click()
    expect(status).to_contain_text('Correction saved')
    expect(tool('Lock Centerline')).to_be_enabled()
    fid = pixel_id(90, 72)
    assert fid != base_id and mask_pixels(fid) == pixels
    saved_path, = paths(fid)
    assert [45, 62] not in saved_path
    weighted_px = sum(math.dist(start, end) for start, end in zip(saved_path, saved_path[1:]))
    expect(measurement).to_contain_text('Length ' + format(weighted_px*.02, '.5g') + ' µm')
    tool('Lock Centerline').click()
    expect(tool('Unlock Centerline')).to_have_attribute('aria-pressed', 'true')
    expect(tool('Remove Section')).to_be_disabled()
    expect(tool('Apply Correction')).to_be_disabled()
    tool('Undo').click()
    expect(tool('Lock Centerline')).to_be_enabled()
    tool('Redo').click()
    expect(tool('Unlock Centerline')).to_be_enabled()
    tool('Cancel').click()
    expect(measurement).to_contain_text('Centerline locked')

    select_original(54, 109, crossing_id)
    tool('Fiber Correction Mode').click()
    tool('Clean Small Branches').click()
    expect(status).to_contain_text('No small branches proposed')
    original.click(position={'x': 54.5, 'y': 95.5})
    expect(status).to_contain_text('Section marked for removal')
    tool('Apply Correction').click()
    expect(status).to_contain_text('possible overlapping fiber')
    expect(measurement).to_contain_text('Length unavailable')
    tool('Cancel').click()
    assert mask_pixels(crossing_id) == crossing_pixels
    checks.editor_control(frame, '#showArtifacts').check()
    checks.close_editor_options(frame)
    canvas.click(position={'x': 5.5, 'y': 164.5})
    expect(status).to_contain_text('Excluded: Image Boundary Contact')
    assert pixel_id(5, 164) == border_id

    select_original(90, 72, fid)
    expect(measurement).to_contain_text('Centerline locked')
    canvas.click(position={'x': 90.5, 'y': 72.5})
    expect(status).to_contain_text(f'Fiber {fid} manually accepted.')
    expect(canvas).to_have_attribute('data-pending-count', '0')
    first = saved_rows()[fid]
    assert first['centerline_locked'] == 'True' and first['centerline_source'] == 'manual_correction'
    for value in ('.034', '.025', '.02'):
        analyze_at(value)
        select_original(90, 72, fid)
        expect(measurement).to_contain_text('Length ' + format(weighted_px*float(value), '.5g') + ' µm')
        expect(measurement).to_contain_text('Centerline locked')
        assert paths(fid) == [saved_path] and mask_pixels(fid) == pixels
    restored = saved_rows()[fid]
    assert (restored['length_um'], restored['mean_diameter_um']) == (first['length_um'], first['mean_diameter_um'])
    minimum = page.get_by_role('spinbutton', name='Minimum Fiber Length (nm)', exact=True)
    minimum.fill('9000')
    minimum.press('Enter')
    expect(frame.locator('#review-progress')).to_contain_text('Selected measurable fibers: 0')
    assert paths(fid) == [saved_path]
    minimum.fill('200')
    minimum.press('Enter')
    expect(frame.locator('#review-progress')).to_contain_text('Selected measurable fibers: 1')

    page.reload()
    analyze_at('.02', upload=True)
    select_original(90, 72, fid)
    expect(measurement).to_contain_text('Centerline locked')
    assert paths(fid) == [saved_path] and original.evaluate('c=>c.toDataURL()') == source_pixels
    # Diameter samples can cover the centerline at this pixel. Isolate the
    # centerline layer, then restore the usual review display.
    checks.editor_control(frame, '#showSamples').uncheck()
    for layer in ('#original-locator', '#outline-preview'):
        x, y = saved_path[len(saved_path)//2]
        rgba = frame.locator(layer).evaluate('(c,[x,y])=>Array.from(c.getContext("2d").getImageData(x,y,1,1).data)', [x, y])
        assert rgba[1] > 200 and rgba[2] > 200 and rgba[3] > 0, rgba
    checks.editor_control(frame, '#showSamples').check()
    checks.close_editor_options(frame)
    tool('Fiber Correction Mode').click()
    tool('Unlock Centerline').click()
    expect(tool('Lock Centerline')).to_be_enabled()
    expect(tool('Remove Section')).to_be_enabled()
    assert paths(fid) == [saved_path] and mask_pixels(fid) == pixels
    print('Curved cleanup, overlap and boundary protection, persistent locking, repeated calibration, and reopen passed.', flush=True)


if __name__ == '__main__':
    checks.interactions = interactions
    checks.main()
