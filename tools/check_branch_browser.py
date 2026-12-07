"""Exercise correction tools, synchronized canvases, and edited measurements."""
import csv

import numpy as np
import tifffile
from playwright.sync_api import expect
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
    checks.choose_streamlit_option(page, 'Threshold', 'hysteresis')
    low = page.get_by_role('spinbutton', name='Hysteresis low threshold', exact=True)
    low.fill('0')
    low.press('Tab')
    scale_bar = page.get_by_role('combobox', name='Scale-bar review', exact=True)
    if scale_bar.count():
        checks.choose_streamlit_option(page, 'Scale-bar review', 'No exclusion needed (reviewed)')
    page.get_by_role('button', name='Analyze image', exact=True).click()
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
    frame.locator('#zoom').fill('50')
    click(83, 56, original_canvas)
    expect(status).to_contain_text('Fiber snipped')
    frame.locator('#zoom').fill('400')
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
    with page.expect_download() as download:
        page.get_by_role('button', name='Download measurable accepted fibers CSV', exact=True).click()
    with open(download.value.path(), encoding='utf-8', newline='') as stream:
        saved = {int(row['fiber_id']): row for row in csv.DictReader(stream)}
    assert set(saved) == {2, 3}
    assert 1.8 < float(saved[3]['length_um']) < 2.1
    assert float(saved[3]['mean_diameter_um']) > 0
    assert original_canvas.evaluate('c => c.toDataURL()') == original
    print('Snips, section marking from both panes at multiple zoom levels, mask edits, history, and manual review passed.', flush=True)


if __name__ == '__main__':
    checks.interactions = interactions
    checks.main()
