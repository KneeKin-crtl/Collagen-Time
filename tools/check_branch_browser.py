"""Exercise branch correction in the browser with an unsupported synthetic arm."""
import numpy as np
import tifffile
from playwright.sync_api import expect
import check_feedback_browser as checks


def interactions(browser, url, root, output, network_latency_ms=0):
    image = np.full((130, 160), 18000, np.uint16)
    image[50:59, 20:136] = 4500
    image[18:50, 62:69] = 17998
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
    original = frame.locator('#original-image').evaluate('canvas => canvas.toDataURL()')
    button.click()
    canvas = frame.locator('#image')
    expect(frame.locator('#branch-evidence')).to_contain_text('Select a terminal arm')
    canvas.click(position={'x':65, 'y':30})
    expect(frame.locator('#branch-evidence')).to_contain_text('Selected arm · unsupported')
    frame.get_by_role('button', name='Cancel branch selection', exact=True).click()
    expect(frame.get_by_role('button', name='Confirm branch removal', exact=True)).to_be_disabled()
    canvas.click(position={'x':65, 'y':30})
    frame.get_by_role('button', name='Confirm branch removal', exact=True).click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '2')
    expect(frame.locator('#review-progress')).to_contain_text('Selected measurable fibers: 0')
    frame.get_by_role('button', name='Restore original detection', exact=True).click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '1')
    frame.get_by_role('button', name='Undo', exact=True).click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id', '2')
    frame.get_by_role('button', name='Exit correction mode', exact=True).click()
    canvas.click(position={'x':85, 'y':54})
    expect(frame.locator('#status')).to_contain_text('Fiber 2 manually accepted.')
    expect(frame.locator('#review-progress')).to_contain_text('Selected measurable fibers: 1')
    assert frame.locator('#original-image').evaluate('canvas => canvas.toDataURL()') == original
    print('Branch preview, cancel, removal, restore, undo and explicit acceptance passed.', flush=True)


if __name__ == '__main__':
    checks.interactions = interactions
    checks.main()
