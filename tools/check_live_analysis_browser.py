"""Exercise the source or packaged workstation on a dense synthetic image."""
import csv
import io

import numpy as np
import tifffile
from playwright.sync_api import expect

import check_feedback_browser as checks


def microscope_grid(count, width=2560, height=2300):
    image = np.full((height, width), 180, np.uint8)
    for i in range(count):
        y = 20 + (i // 36) * 50
        x = 15 + (i % 36) * 70
        image[y:y+8, x:x+50] = 35
    return image


def interactions(browser, url, root, output, network_latency_ms=0):
    file = root / 'live-grid.tiff'
    tifffile.imwrite(file, microscope_grid(1440))
    page = checks.new_analysis_page(browser, network_latency_ms)
    page.goto(url)
    page.locator('input[type=file]').first.set_input_files(str(file))
    page.get_by_text('Loaded image:', exact=False).wait_for()
    calibration = page.get_by_role('spinbutton', name='Calibration (µm/pixel)', exact=True)
    calibration.fill('.02')
    calibration.press('Tab')
    scale = page.get_by_role('combobox', name='Scale-bar review', exact=True)
    if scale.count():
        checks.choose_streamlit_option(page, 'Scale-bar review', 'No exclusion needed (reviewed)')
    run = page.get_by_role('button', name='Run Analysis', exact=True)
    cancel = page.get_by_role('button', name='Cancel Analysis', exact=True)
    monitor = page.frame_locator('iframe[title*="live_analysis"]')
    editor = page.frame_locator('iframe[title*="fiber_editor"]')
    enabled = page.get_by_text('Live Analysis Visualization', exact=True)

    def wait_for_review():
        expect(editor.locator('#image')).to_have_attribute('data-editor-ready', 'true', timeout=120000)

    def accepted():
        checks.open_stage(page, 'Results & Export')
        button = page.get_by_role('button', name='Download measurable accepted fibers CSV', exact=True)
        with page.expect_download() as download:
            button.click()
        return download.value.path().read_bytes()

    run.click()
    expect(cancel).to_be_visible(timeout=30000)
    preview = monitor.locator('#image')
    expect(preview).to_be_visible()
    expect(preview).to_have_js_property('width', 854, timeout=15000)
    expect(editor.locator('#image')).to_have_count(0)
    monitor.get_by_label('Zoom', exact=True).fill('400')
    monitor.get_by_label('Overlay opacity', exact=True).fill('22')
    monitor.get_by_label('Image view', exact=True).select_option('original')
    monitor.get_by_label('Image view', exact=True).select_option('overlay')
    monitor.get_by_label('Endpoints', exact=True).uncheck()
    enabled.click()
    expect(page.locator('iframe[title*="live_analysis"]')).to_have_count(0)
    expect(cancel).to_be_visible()
    enabled.click()
    expect(preview).to_have_js_property('width', 854)
    assert monitor.get_by_label('Zoom', exact=True).input_value() == '400'
    wait_for_review()
    first = accepted()
    first_count = len(list(csv.DictReader(io.StringIO(first.decode()))))
    assert first_count == 1440, first_count

    checks.open_settings(page, 'Thresholding')
    sigma = page.get_by_role('spinbutton', name='Gaussian sigma (pixels)', exact=True)
    sigma.fill('.5')
    sigma.press('Tab')
    run.click()
    expect(cancel).to_be_visible()
    cancel.click()
    expect(page.get_by_text('Analysis canceled.', exact=False)).to_be_visible(timeout=120000)
    assert accepted() == first, 'Cancel must preserve the previously completed dataset.'

    enabled.click()
    run.click()
    expect(cancel).to_be_visible()
    expect(page.locator('iframe[title*="live_analysis"]')).to_have_count(0)
    wait_for_review()
    off = accepted()

    enabled.click()
    checks.open_settings(page, 'Original Image Verification')
    page.get_by_role('button', name='Reevaluate fiber verification', exact=True).click()
    expect(cancel).to_be_visible()
    wait_for_review()
    assert accepted() == off, 'Visual settings must not change the numerical export.'
    print(f'Live analysis browser passed responsive controls, safe cancellation and CSV parity ({first_count} fibers).')


if __name__ == '__main__':
    checks.interactions = interactions
    checks.main()
