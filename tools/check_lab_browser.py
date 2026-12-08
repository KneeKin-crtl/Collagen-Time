"""Check the lab presentation in source or packaged Windows UI with synthetic data.

Uses the same isolated server/database harness as check_feedback_browser.py.
"""
import base64
import csv
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as BrowserTimeout, expect

import check_feedback_browser as checks


def interactions(browser,url,root,output,network_latency_ms=0):
    page=checks.new_analysis_page(browser,network_latency_ms)
    page.set_viewport_size(dict(width=1920,height=1080))
    errors=[]
    external=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    page.on('request',lambda request:external.append(request.url)
            if urlparse(request.url).scheme in ('http','https') and urlparse(request.url).hostname not in ('127.0.0.1','localhost') else None)
    page.goto(url)
    heading=page.get_by_role('heading',name='Collagen Fiber Analyzer',exact=True)
    heading.wait_for()
    app=page.locator('[data-testid="stApp"]')
    def idle():
        expect(app).to_have_attribute('data-test-connection-state','CONNECTED',timeout=30000)
        expect(app).to_have_attribute('data-test-script-state','notRunning',timeout=30000)
    idle()
    page.get_by_role('heading',name='Open a microscope image',exact=True).wait_for()
    logo=page.get_by_role('img',name='Collagen Fiber Analyzer custom logo',exact=True)
    expect(logo).to_be_visible()
    logo.evaluate('async img=>{if(!img.complete)await img.decode();}')
    expected_logo=Path(__file__).resolve().parents[1]/'assets'/'collagen.png'
    assert base64.b64decode(logo.get_attribute('src').split(',',1)[1])==expected_logo.read_bytes()
    def brand():
        a,b=logo.bounding_box(),heading.bounding_box()
        assert 36<=a['height']<=44 and abs(a['width']-a['height'])<1
        assert a['x']+a['width']<b['x'] and abs((a['y']+a['height']/2)-(b['y']+b['height']/2))<20,(a,b)
        assert a['y']>=0
        caption=page.locator('.lab-header p').bounding_box()
        assert b['y']+b['height']<=caption['y'], 'Header title overlaps its subtitle.'
    brand()
    assert app.evaluate('e=>getComputedStyle(e).backgroundColor')=='rgb(247, 248, 246)'
    page.screenshot(path=str(output/'empty-workspace.png'),full_page=True)
    # Every existing setting remains available; opening sections must not submit.
    expect(page.locator('.st-key-advanced-settings')).to_be_hidden()
    checks.open_settings(page, 'Thresholding')
    checks.open_expander(page, 'Morphological Processing')
    page.get_by_text('Fiber selection and measurement eligibility',exact=True).click()
    expected_controls={
        'spinbutton':['Calibration (µm/pixel)','Local threshold block size (odd)','Gaussian sigma (pixels)',
            'Opening radius (pixels)','Closing radius (pixels)','Minimum accepted area (pixels)',
            'Endpoint/junction exclusion (pixels)','Minimum fiber diameter (nm)','Maximum fiber diameter (nm)',
            'Minimum Fiber Length (nm)','Minimum component area (µm²)','Minimum reliable mean width (pixels)',
            'Boundary exclusion margin (pixels)'],
        'combobox':['Threshold','Crossing / merged candidates'],
        'checkbox':['Bright fibers on dark background','Enable research-interest diameter range'],
    }
    for role,labels in expected_controls.items():
        for label in labels:
            expect(page.get_by_role(role,name=label,exact=True)).to_be_visible()
    expect(page.get_by_role('group',name='Manual threshold (normalized intensity)',exact=True).get_by_role('slider')).to_be_visible()
    sidebar=page.locator('[data-testid="stSidebarContent"]')
    main=page.locator('[data-testid="stMain"]')
    previous_scroll=main.evaluate('e=>e.scrollTop')
    sidebar.evaluate('e=>{e.scrollTop=300;}')
    assert sidebar.evaluate('e=>e.scrollTop')>0
    assert main.evaluate('e=>e.scrollTop')==previous_scroll
    sidebar.evaluate('e=>{e.scrollTop=0;}')
    assert not page.locator('iframe[title*="fiber_editor"]').count()
    # Source hashing, image-specific calibration and original-pixel form values
    # are retained even with a long filename in the new upload panel.
    long_image=root/(('microscopy-sample-'*7)+'.png')
    checks.synthetic_png(long_image)
    sha=hashlib.sha256(long_image.read_bytes()).hexdigest()
    page.locator('input[type=file]').first.set_input_files(str(long_image))
    page.locator('.st-key-loaded-image-'+sha).wait_for()
    idle()
    checks.open_settings(page, 'Advanced Settings — Image Regions')
    for label in ('Exclusion left','Exclusion top','Exclusion right','Exclusion bottom'):
        expect(page.get_by_role('spinbutton',name=label,exact=True)).to_be_visible()
    calibration=page.get_by_role('spinbutton',name='Calibration (µm/pixel)',exact=True)
    calibration.fill('.5');calibration.press('Tab')
    page.get_by_text('Bright fibers on dark background',exact=True).click()
    page.get_by_role('button',name='Run Analysis',exact=True).click()
    frame=page.frame_locator('iframe[title*="fiber_editor"]')
    canvas=frame.locator('#image')
    def saved():
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            try:
                value=canvas.evaluate('c=>({pending:c.dataset.pendingCount,ready:c.dataset.editorReady,source:JSON.parse(c.dataset.sourceImage||"{}")})',timeout=500)
                if value['pending']=='0' and value['ready']=='true' and value['source'].get('sha256')==sha:
                    return
            except Exception:
                pass
            time.sleep(.1)
        raise AssertionError('Lab workspace did not finish loading: '+json.dumps(checks.editor_diagnostics(page)))
    canvas.wait_for(state='visible',timeout=30000);saved()
    def cards(values):
        for key,value in values.items():
            if key == 'manual_reviewed_count':
                expect(frame.locator('#manual-progress')).to_have_js_property('value',value)
            else:
                expect(frame.locator(f'[data-summary-field="{key}"] dd')).to_have_text(str(value))
    cards(dict(candidate_count=3,manual_reviewed_count=0,accepted_measurement_count=2))
    for name in ('Review controls','Classification controls','History controls','Display controls'):
        expect(frame.get_by_role('group',name=name,exact=True)).to_be_visible()
    assert frame.locator('body').evaluate('e=>getComputedStyle(e).backgroundColor')=='rgb(247, 248, 246)'
    source_pixels=frame.locator('#original-image').evaluate('c=>c.toDataURL()')
    expect(canvas).to_have_attribute('data-ids-visible', 'false')
    assert frame.locator('#showArtifacts').is_checked() is False
    review_context=canvas.get_attribute('data-review-context')
    view=frame.get_by_role('combobox', name='Image view', exact=True)
    assert frame.locator('.scale-bar').first.inner_text().endswith(('µm', 'nm'))
    view.select_option('overlay')
    expect(frame.locator('#original-panel')).to_be_hidden()
    opacity=checks.editor_control(frame, '#opacity')
    opacity.fill('0')
    assert canvas.evaluate('c=>c.toDataURL()')==source_pixels
    opacity.fill('80')
    view.select_option('original')
    expect(canvas).to_be_hidden()
    assert frame.locator('#original-image').evaluate('c=>c.toDataURL()')==source_pixels
    view.select_option('compare')
    frame.locator('#fullscreen').click()
    expect(frame.locator('#fullscreen')).to_have_attribute('aria-pressed', 'true')
    frame.locator('#fullscreen').click()
    expect(frame.locator('#fullscreen')).to_have_attribute('aria-pressed', 'false')
    frame.locator('#outline').click()
    expect(frame.locator('#accept')).to_be_hidden()
    canvas.click(position={'x': 25, 'y': 25})
    draft=canvas.evaluate('()=>state.points.slice()')
    assert len(draft)==1
    for stage in ('Image Setup','Fiber Detection','Results & Export','Review & Correction'):
        checks.open_stage(page, stage)
        idle()
    expect(frame.locator('#mode-label')).to_contain_text('Outline mode')
    assert canvas.evaluate('()=>state.points.slice()')==draft
    frame.locator('#clear').click()
    frame.locator('#return-review').click()
    sigma=page.get_by_role('spinbutton',name='Gaussian sigma (pixels)',exact=True)
    sigma.fill('0.75')
    sigma.press('Tab')
    pending=page.get_by_text('Pending calibration or detection changes. Run Analysis to apply.',exact=True)
    expect(pending).to_be_visible()
    page.locator('.st-key-settings-mode').get_by_text('Basic',exact=True).click()
    expect(page.locator('.st-key-advanced-settings')).to_be_hidden()
    checks.open_settings(page, 'Thresholding')
    assert float(sigma.input_value())==0.75
    sigma.fill('0')
    sigma.press('Tab')
    expect(pending).to_be_hidden()
    expect(page.get_by_role('checkbox',name='Bright fibers on dark background',exact=True)).to_be_checked()
    expect(canvas).to_have_attribute('data-review-context',review_context)
    assert frame.locator('#original-image').evaluate('c=>c.toDataURL()')==source_pixels
    preset=page.get_by_role('combobox',name='Fiber Verification',exact=True)
    expect(preset).to_have_value('Balanced')
    for mode in ('Lenient','Strict'):
        checks.choose_streamlit_option(page, 'Fiber Verification', mode)
        cards(dict(candidate_count=3,accepted_measurement_count=2))
    page.get_by_text('Original Image Verification',exact=True).click()
    reevaluate=page.get_by_role('button',name='Reevaluate fiber verification',exact=True)
    expect(reevaluate).to_be_enabled()
    checks.choose_streamlit_option(page, 'Expected contrast polarity', 'Dark fibers')
    cards(dict(candidate_count=3,manual_reviewed_count=0,accepted_measurement_count=0))
    saved()
    checks.open_expander(page, 'Analysis summary details')
    expect(page.get_by_text('Original image verification · 2 automatically excluded · 0 awaiting review',exact=True)).to_be_visible()
    checks.enable_legacy_layers(frame)
    original=frame.locator('#original-image')
    scale=original.evaluate('c=>c.getBoundingClientRect().width/c.width')
    original.click(position=dict(x=50*scale,y=75*scale))
    expect(canvas).to_have_attribute('data-inspected-fiber-id','2')
    expect(frame.locator('#original-locator')).to_have_attribute('data-fiber-id','2')
    expect(frame.locator('#selected')).to_contain_text('Fiber 2: automatically excluded')
    checks.editor_control(frame, '#diagnostics').check()
    expect(frame.locator('#verification')).to_contain_text('Local contrast 0.0%')
    frame.get_by_role('spinbutton',name='Inspect object ID').fill('2')
    frame.get_by_role('button',name='Inspect',exact=True).click()
    diagnostic=frame.locator('#diagnostic-evidence')
    expect(diagnostic).to_contain_text('Object 2')
    expect(diagnostic).to_contain_text('Automatic decision: rejected')
    expect(diagnostic).to_contain_text('Included in measurements: no')
    expect(diagnostic).to_contain_text('Ridge alignment: unavailable')
    evidence=diagnostic.text_content()
    checks.editor_control(frame, '#zoom').fill('250')
    expect(diagnostic).to_have_text(evidence)
    expect(canvas).to_have_attribute('data-inspected-fiber-id','2')
    checks.editor_control(frame, '#zoom').fill('100')
    reevaluate.click()
    cards(dict(candidate_count=3,manual_reviewed_count=0,accepted_measurement_count=0))
    expect(diagnostic).to_have_text(evidence)
    checks.editor_control(frame, '#diagnostics').uncheck()
    expect(frame.locator('#accept')).to_be_disabled()
    assert canvas.evaluate('c=>Array.from(c.getContext("2d").getImageData(50,75,1,1).data)') == [153,162,170,255]
    checks.editor_control(frame, '#showOverlay').uncheck()
    assert canvas.evaluate('c=>c.toDataURL()')==source_pixels
    expect(canvas).to_have_attribute('data-inspected-fiber-id','2')
    checks.editor_control(frame, '#showOverlay').check()
    page.get_by_text('Hide automatically excluded detections',exact=True).click()
    expect(canvas).to_have_attribute('data-inspected-fiber-id','')
    checks.open_expander(page, 'Analysis summary details')
    expect(page.get_by_text('Original image verification · 2 automatically excluded · 0 awaiting review',exact=True)).to_be_visible()
    page.get_by_role('button',name='Reset verification defaults',exact=True).click()
    expect(preset).to_have_value('Balanced')
    cards(dict(candidate_count=3,manual_reviewed_count=0,accepted_measurement_count=2))
    saved()
    expect(canvas).to_have_attribute('data-active-fiber-id','1')
    assert original.evaluate('c=>c.toDataURL()')==source_pixels
    layouts=[]
    for width,height in ((1920,1080),(1440,1000),(1280,900),(600,1000)):
        page.set_viewport_size(dict(width=width,height=height))
        if width==600:
            # Streamlit automatically collapses the sidebar at this breakpoint.
            # Wait for that animation before deciding if a manual close is needed.
            collapse=page.locator('[data-testid="stSidebarCollapseButton"] button')
            if collapse.is_visible():
                try:
                    collapse.click(timeout=1800)
                except BrowserTimeout:
                    expect(collapse).to_be_hidden()
        frame.locator('.results-grid').scroll_into_view_if_needed()
        deadline=time.monotonic()+10
        while True:
            layout=frame.locator('.results-grid').evaluate('''async g=>{
                await new Promise(requestAnimationFrame);
                const box=id=>document.getElementById(id).getBoundingClientRect().toJSON();
                return {left:box('original-viewport'),right:box('viewport'),
                        original:box('original-image'),analysis:box('image'),
                        overflow:document.documentElement.scrollWidth>innerWidth+1};
            }''')
            same=all(abs(layout['original'][k]-layout['analysis'][k])<1 for k in ('width','height'))
            a,b=layout['left'],layout['right']
            positioned=(a['y']+a['height']<b['y'] if width==600 else a['x']+a['width']<b['x'] and abs(a['y']-b['y'])<1)
            if same and positioned and not layout['overflow']:
                break
            if time.monotonic()>deadline:raise AssertionError((width,layout))
            time.sleep(.1)
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        for toolbar in ('#review-tools', '.interaction-modes'):
            assert frame.locator(toolbar).evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        assert frame.locator('.display-tools').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        page.screenshot(path=str(output/f'research-lab-{width}.png'),full_page=True)
        layouts.append(dict(width=width,stacked=width==600,matching_scale=True,no_horizontal_overflow=True))
    # The new live cards must reflect confirmed existing decisions, not a
    # different visual-only count. Exercise an actual right click after resizing.
    frame.locator('#viewport').scroll_into_view_if_needed()
    canvas.evaluate('''c=>{const v=c.parentElement;v.scrollLeft=0;v.scrollTop=0;}''')
    scale=canvas.evaluate('c=>c.getBoundingClientRect().width/c.width')
    canvas.click(position=dict(x=50*scale,y=35*scale),button='right')
    saved()
    cards(dict(candidate_count=3,manual_reviewed_count=1,accepted_measurement_count=1))
    checks.open_expander(page, 'Dataset role and classifier')
    expect(page.get_by_role('combobox',name='Dataset role for this image',exact=True)).to_be_disabled()
    assert frame.locator('#original-image').evaluate('c=>c.toDataURL()')==source_pixels
    checks.open_stage(page, 'Results & Export')
    with page.expect_download() as downloaded:
        page.get_by_role('button',name='Download measurable accepted fibers CSV',exact=True).click()
    downloaded.value.save_as(output/'ui-measurements.csv')
    with (output/'ui-measurements.csv').open(encoding='utf-8',newline='') as file:
        rows=list(csv.DictReader(file))
    assert [int(r['fiber_id']) for r in rows]==[2]
    assert all(r['included_in_measurement_statistics']=='True' for r in rows)
    assert all(float(r['calibration_um_per_px'])==.5 for r in rows)
    assert not errors,errors
    assert not external,external
    (output/'ui-report.json').write_text(json.dumps(dict(custom_logo_unchanged=True,all_settings_available=True,
        existing_counts_match_decisions=True,role_lock_preserved=True,original_pixels_unchanged=True,
        exports_match_inclusion=True,independent_sidebar_scroll=True,live_original_image_verification=True,
        synchronized_exclusion_inspection=True,overlay_toggle_preserves_original=True,layouts=layouts,
        external_requests=external,browser_errors=errors),indent=2),encoding='utf-8')
    print('Research Lab UI passed: original image verification, synchronized inspection, saved counts, exports and four responsive layouts',flush=True)


if __name__=='__main__':
    checks.interactions=interactions
    checks.main()
