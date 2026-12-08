"""End-to-end checks of source or frozen UI, using only generated synthetic data.

Install the optional .[browser] extra. Use --executable for a packaged analyzer.
Chromium is discovered locally on Linux; Windows uses installed Google Chrome.
"""
import argparse
from contextlib import closing, suppress
import csv
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
import zlib
import zipfile

from playwright.sync_api import sync_playwright, expect
from PIL import Image


def editor_diagnostics(page):
    """Report state instead of hiding all iframe/initialization errors as a save timeout."""
    result={'frames':[]}
    with suppress(Exception):
        result['app']=page.locator('[data-testid="stApp"]').evaluate(
            '(e)=>({script:e.getAttribute("data-test-script-state"),connection:e.getAttribute("data-test-connection-state")})')
    with suppress(Exception):
        result['alerts']=page.get_by_test_id('stAlert').all_text_contents()
    for frame in page.frames:
        if 'fiber_editor' not in frame.url:
            continue
        with suppress(Exception):
            result['frames'].append(frame.evaluate('''()=>{
                const c=document.getElementById('image'),o=document.getElementById('original-image');
                return {canvas:c?[c.width,c.height]:null,original:o?[o.width,o.height]:null,
                    pending:c?.dataset.pendingCount,context:c?.dataset.reviewContext,
                    ready:c?.dataset.editorReady,source:c?.dataset.sourceImage,
                    active:c?.dataset.activeFiberId,guided:c?.dataset.guidedReview,
                    selected:document.getElementById('selected')?.textContent,
                    status:document.getElementById('status')?.textContent,
                    progress:document.getElementById('review-progress')?.textContent,
                    disabled:document.getElementById('toggle')?.disabled};
            }'''))
    return result


def new_analysis_page(browser, network_latency_ms=0):
    page=browser.new_page(viewport={'width':1500,'height':1100})
    if network_latency_ms:
        session=page.context.new_cdp_session(page)
        session.send('Network.enable')
        session.send('Network.emulateNetworkConditions',dict(offline=False,latency=network_latency_ms,
                     downloadThroughput=-1,uploadThroughput=-1))
    return page


def open_stage(page, name):
    tab = page.get_by_role('tab', name=name, exact=True)
    if tab.get_attribute('aria-selected') != 'true':
        tab.click()
    expect(tab).to_have_attribute('aria-selected', 'true')


def open_settings(page, section=None):
    button = page.locator('.st-key-settings-mode').get_by_text('Advanced', exact=True)
    group = page.locator('.st-key-advanced-settings')
    if not group.is_visible():
        button.click()
    expect(group).to_be_visible()
    if section:
        open_expander(group, section)


def open_expander(scope, caption):
    summary = scope.locator('summary').filter(has_text=caption)
    if summary.locator('..').get_attribute('open') is None:
        summary.click()


def editor_control(frame, selector):
    control = frame.locator(selector)
    menu = frame.locator('.dropdown').filter(has=control)
    if menu.count() == 1 and menu.get_attribute('open') is None:
        menu.locator('summary').click()
    return control


def close_editor_options(frame):
    opened = frame.locator('.dropdown[open] > summary')
    if opened.count():
        opened.click()


def enable_legacy_layers(frame):
    editor_control(frame, '#showArtifacts').check()
    editor_control(frame, '#showIds').check()
    if frame.locator('#display-options').get_attribute('open') is not None:
        frame.locator('#display-options summary').click()


def choose_streamlit_option(page, label, option):
    """Finish expander animation and scrolling before opening the menu."""
    control = page.get_by_role('combobox', name=label, exact=True)
    expect(control).to_be_visible()
    control.scroll_into_view_if_needed()
    control.evaluate('''async element => {
        const expander = element.closest('details');
        if (expander) {
            const animations = expander.getAnimations({subtree:true})
                .filter(animation => animation.effect.getComputedTiming().iterations !== Infinity);
            await Promise.all(animations.map(animation => animation.finished.catch(() => {})));
        }
        await new Promise(resolve => {
            let previous = '', stable = 0;
            const measure = () => {
                const {x, y, width, height} = element.getBoundingClientRect();
                const position = [x, y, width, height].join(',');
                stable = position === previous ? stable + 1 : 0;
                previous = position;
                if (stable >= 4) resolve();
                else requestAnimationFrame(measure);
            };
            requestAnimationFrame(measure);
        });
    }''')
    control.locator('..').get_by_role('button', name='Open', exact=True).click()
    expect(control).to_have_attribute('aria-expanded', 'true')
    page.get_by_role('option', name=option, exact=True).click()
    expect(control).to_have_attribute('aria-expanded', 'false')
    expect(control).to_have_value(option)


def synthetic_png(path, variant=False, high_ids=False, crossing=False):
    # Mid-gray microscopy-like background makes plain black ID glyphs visible.
    # Larger than either result column: exercise fit-to-width and source mapping.
    rows = [bytearray([80]*1280) for _ in range(800)]
    if crossing:
        for y in range(200,211):
            rows[y][300:601]=bytes([200])*301
        for x in (330,370,410,450,490,530):
            for y in range(150,251):
                rows[y][x:x+5]=bytes([200])*5
    if high_ids:
        # Real connected-component numbering above one byte, including the
        # reported ID 1855. Tiny isolated components stay excluded and retained.
        for y in range(10,28,3):
            for x in range(10,937,3):
                rows[y][x]=200
        for x in range(10,541,3):
            rows[80][x]=200
    bars=((60,71,30,140),(100,111,30,140)) if high_ids else ((30,41,30,140),(70,81,30,140),(110,121,0,140))
    for y0,y1,x0,x1 in bars:
        for y in range(y0,y1):
            rows[y][x0:x1] = bytes([200]) * (x1-x0)
    if not (crossing or high_ids):
        # The manual outline fixture has a visible raw trace below Otsu's cutoff.
        for y in range(120,136):
            rows[y][220:281] = bytes([91])*61
    if variant:
        rows[-1][-1]=80-int(variant)  # Different identity without adding a bright object.
    def chunk(kind, data):
        return struct.pack('!I',len(data)) + kind + data + struct.pack('!I',zlib.crc32(kind+data))
    raw = b''.join(b'\x00' + row for row in rows)
    path.write_bytes(b'\x89PNG\r\n\x1a\n'
                     + chunk(b'IHDR',struct.pack('!IIBBBBB',1280,800,8,0,0,0,0))
                     + chunk(b'IDAT',zlib.compress(raw)) + chunk(b'IEND',b''))


def interactions(browser, url, root, output, network_latency_ms=0):
    page = new_analysis_page(browser,network_latency_ms)
    errors = []
    expected_source=None
    page.on('pageerror',lambda error: errors.append(str(error)))
    def editor():
        return page.frame_locator('iframe[title*="fiber_editor"]')
    def wait_idle():
        app=page.locator('[data-testid="stApp"]')
        expect(app).to_have_attribute('data-test-connection-state','CONNECTED',timeout=30000)
        expect(app).to_have_attribute('data-test-script-state','notRunning',timeout=30000)
    def upload_image(path):
        nonlocal expected_source
        # An upload replacement briefly clears the previous image. A blank
        # calibration during that phase belongs to the temporary no-image form.
        open_stage(page, 'Image Setup')
        wait_idle()
        expected_source=hashlib.sha256(path.read_bytes()).hexdigest()
        page.locator('input[type=file]').first.set_input_files(str(path))
        loaded=page.locator('.st-key-loaded-image-'+expected_source)
        loaded.get_by_text(f'Loaded image: {path.name} · 1280 × 800 pixels',exact=True).wait_for(timeout=30000)
        wait_idle()
    def free_review():
        # Free-form inspection remains supported alongside the new default
        # guided queue; the earlier interaction regressions exercise that mode.
        if editor_control(editor(), '#guided').is_checked():
            editor_control(editor(), '#guided').uncheck()
            wait_saved()
    def open_analysis(guided=False):
        page.goto(url)
        page.get_by_role('heading',name='Collagen Fiber Analyzer',exact=True).wait_for()
        page.get_by_role('tab',name='Image Setup',exact=True).wait_for()
        upload_image(root/'synthetic.png')
        # Wait for the image-specific form, rather than typing into the initial
        # empty-upload calibration widget while upload processing is in flight.
        open_settings(page, 'Thresholding')
        calibration = page.get_by_role('spinbutton',name='Calibration (µm/pixel)',exact=True)
        calibration.fill('0.5')
        calibration.press('Tab')
        page.get_by_text('Bright fibers on dark background',exact=True).click()
        page.get_by_role('button',name='Run Analysis',exact=True).click()
        editor().locator('#image').wait_for(state='visible',timeout=30000)
        editor().locator('#original-image').wait_for(state='visible',timeout=30000)
        wait_saved()
        enable_legacy_layers(editor())
        if not guided:free_review()
        editor_control(editor(), '#clickMode').select_option('toggle')
    def wait_saved():
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            with suppress(Exception):
                state=editor().locator('#image').evaluate('''c=>{
                    const o=document.getElementById('original-image');
                    return {size:[c.width,c.height],original:[o.width,o.height],
                        source:JSON.parse(c.dataset.sourceImage||'{}'),pending:c.dataset.pendingCount,
                        ready:c.dataset.editorReady,disabled:document.getElementById('toggle').disabled};
                }''',timeout=500)
                if (state['pending']=='0' and state['ready']=='true' and not state['disabled']
                        and state['source'].get('sha256')==expected_source
                        and state['size']==state['original']==[1280,800]):
                    return
            time.sleep(.1)
        diagnostic=editor_diagnostics(page)
        (output/'wait-failure.json').write_text(json.dumps(diagnostic,indent=2),encoding='utf-8')
        raise AssertionError('Editor did not become ready: '+json.dumps(diagnostic))
    def color(x,y):
        return editor().locator('#image').evaluate(
            '(c,p)=>Array.from(c.getContext("2d").getImageData(p[0],p[1],1,1).data)',[x,y])[:3]
    def original_pixels():
        return editor().locator('#original-image').evaluate('(c)=>c.toDataURL()')
    def assert_comparison(stacked=False):
        editor().get_by_role('heading',name='Original Microscope Image',exact=True).wait_for(state='visible')
        editor().get_by_role('heading',name='Fiber Detection Overlay',exact=True).wait_for(state='visible')
        original = editor().locator('#original-image')
        analyzed = editor().locator('#image')
        # Wait for iframe resizing (including Streamlit's sidebar animation),
        # sampling both rectangles atomically rather than across resize events.
        deadline=time.monotonic()+10
        while True:
            layout=editor().locator('.results-grid').evaluate('''async g=>{
                await new Promise(requestAnimationFrame);
                const rect=id=>document.getElementById(id).getBoundingClientRect().toJSON();
                return {left:rect('original-viewport'),right:rect('viewport'),
                        original:rect('original-image'),analysis:rect('image')};
            }''')
            left,right=layout['left'],layout['right']
            equal=all(abs(layout['original'][axis]-layout['analysis'][axis])<1 for axis in ('width','height'))
            positioned=(left['y']+left['height']<right['y'] and abs(left['x']-right['x'])<1 if stacked
                        else left['x']+left['width']<right['x'] and abs(left['y']-right['y'])<1)
            if equal and positioned:
                break
            if time.monotonic()>deadline:
                raise AssertionError(layout)
            time.sleep(.1)
        assert original.evaluate('(c)=>[c.width,c.height]') == analyzed.evaluate('(c)=>[c.width,c.height]') == [1280,800]
        assert original.evaluate('(c)=>Array.from(c.getContext("2d").getImageData(50,35,1,1).data)') == [200,200,200,255]
        assert original.evaluate('(c)=>Array.from(c.getContext("2d").getImageData(500,500,1,1).data)') == [80,80,80,255]
    def id_labels():
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            with suppress(Exception):
                value=editor().locator('#image').get_attribute('data-id-labels')
                if value is not None:return json.loads(value)
            time.sleep(.05)
        raise AssertionError('ID metadata did not finish loading.')
    def assert_ids(expected):
        actual=id_labels()
        assert [item['fiber_id'] for item in actual]==expected, actual
        assert all(item['text']==str(item['fiber_id']) for item in actual)
        assert color(500,500)==[80,80,80], 'Cached display pixels were lost across a review rerun.'
    def wait_color(x,y,green):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            with suppress(Exception):
                value = color(x,y)
                if (value[1] > value[0] if green else value[0] > value[1]):
                    wait_saved()
                    return
            time.sleep(.1)
        raise AssertionError(('Color did not update',x,y,green,color(x,y)))
    def click(x,y,button='left',inspect=False):
        close_editor_options(editor())
        canvas = editor().locator('#image')
        canvas.scroll_into_view_if_needed()
        canvas.evaluate('''(c,p)=>{
            const v=c.parentElement,s=c.getBoundingClientRect().width/c.width;
            v.scrollLeft=Math.max(0,p[0]*s-v.clientWidth/2);
            v.scrollTop=Math.max(0,p[1]*s-v.clientHeight/2);
        }''',[x,y])
        box = canvas.bounding_box()
        width,height = canvas.evaluate('(c)=>[c.width,c.height]')
        if inspect:
            page.keyboard.down('Shift')
        try:
            page.mouse.click(box['x']+x*box['width']/width,box['y']+y*box['height']/height,button=button)
        finally:
            if inspect:
                page.keyboard.up('Shift')
    def states():
        with closing(sqlite3.connect(root/'data'/'feedback.sqlite3')) as con:
            return con.execute('SELECT fiber_id,manual_classification,active FROM objects ORDER BY fiber_id').fetchall()
    def export_rows(name, accepted=False):
        open_stage(page, 'Results & Export')
        with page.expect_download() as downloaded:
            label = 'Download measurable accepted fibers CSV' if accepted else 'Download per-fiber review audit CSV'
            page.get_by_role('button',name=label,exact=True).click()
        downloaded.value.save_as(output/name)
        open_stage(page, 'Review & Correction')
        wait_saved()
        with (output/name).open(encoding='utf-8',newline='') as file:
            return list(csv.DictReader(file))
    def displayed_patch(x,y):
        close_editor_options(editor())
        # Inspect Chromium's composited output, including the transient preview
        # canvas, rather than trusting internal state or a hidden canvas buffer.
        editor().locator('#viewport').scroll_into_view_if_needed()
        c=editor().locator('#image')
        c.evaluate('''(c,p)=>{
            const v=c.parentElement,s=c.getBoundingClientRect().width/c.width;
            v.scrollLeft=Math.max(0,p[0]*s-v.clientWidth/2);
            v.scrollTop=Math.max(0,p[1]*s-v.clientHeight/2);
        }''',[x,y])
        box=c.bounding_box()
        sx,sy=box['x']+x*box['width']/1280,box['y']+y*box['height']/800
        screenshot=page.screenshot(clip=dict(x=int(sx)-2,y=int(sy)-2,width=5,height=5))
        return Image.open(BytesIO(screenshot)).convert('RGB')

    def displayed_pixel(x,y):
        return displayed_patch(x,y).getpixel((2,2))

    def assert_visible_blue_edge(x,y):
        colors=displayed_patch(x,y).getcolors()
        assert any(b>max(r,g)+30 and g>r+50 for _,(r,g,b) in colors), ('Blue edge missing from rendered view',colors)

    open_analysis(guided=True)
    def active(expected):
        expect(editor().locator('#image')).to_have_attribute('data-active-fiber-id','' if expected is None else str(expected))
        expect(editor().locator('#outline-preview')).to_have_attribute('data-active-fiber-id','' if expected is None else str(expected))
        alignment=editor().locator('#outline-preview').evaluate('''p=>{
            const a=p.getBoundingClientRect(),b=document.getElementById('image').getBoundingClientRect();
            return Math.max(...['x','y','width','height'].map(k=>Math.abs(a[k]-b[k])));
        }''')
        assert alignment<1, ('Active mask is misaligned with the source canvas',alignment)
        if expected is not None:
            expect(editor().locator('#accept')).to_have_attribute('aria-label', f'Accept fiber {expected} (A)')
            expect(editor().locator('#reject')).to_have_attribute('aria-label', f'Reject fiber {expected} (R)')
    def preview_pixel(x,y):
        return editor().locator('#outline-preview').evaluate(
            '(c,p)=>Array.from(c.getContext("2d").getImageData(p[0],p[1],1,1).data)',[x,y])
    active(1)
    artifact_gray = [153,162,170]
    minimum = page.get_by_role('spinbutton', name='Minimum Fiber Length (nm)', exact=True)
    expect(minimum).to_have_value('200.000')
    minimum.fill('1000000');minimum.press('Tab')
    open_expander(page, 'Analysis summary details')
    expect(page.get_by_text('Automatically excluded below minimum fiber length: 2',exact=True)).to_be_visible()
    active(None)
    assert color(50,35)==artifact_gray and color(50,115)==artifact_gray
    expect(editor().locator('#accept')).to_be_disabled()
    editor_control(editor(), '#showShort').uncheck()
    assert color(50,35)==[200,200,200] and color(50,115)==artifact_gray
    editor_control(editor(), '#showShort').check()
    assert color(50,35)==artifact_gray
    minimum.fill('0');minimum.press('Tab')
    expect(page.get_by_text('Automatically excluded below minimum fiber length: 0',exact=True)).to_be_visible()
    active(1)
    minimum.fill('200');minimum.press('Tab')
    wait_idle();active(1)
    assert preview_pixel(50,29)[2]>200 and preview_pixel(50,29)[3]>230
    assert preview_pixel(50,32)[3]==0, 'Selection must leave the fiber interior clear.'
    assert preview_pixel(50,75)[3]==0 and preview_pixel(500,500)[3]==0
    assert_visible_blue_edge(50,29.5)
    expect(editor().locator('#measurement')).to_contain_text('Fiber 1 · Length')
    sample=editor().locator('#outline-preview').evaluate('()=>assets.diameterPoints[1][Math.floor(assets.diameterPoints[1].length/2)]')
    assert all(abs(a-b)<=2 for a,b in zip(preview_pixel(*sample),[255,202,54,255])), sample
    assert editor().locator('#outline-preview').evaluate('e=>getComputedStyle(e).pointerEvents')=='none'
    source_before=original_pixels()
    analysis_before=editor().locator('#image').evaluate('c=>c.toDataURL()')
    before_states=states()
    assert color(50,115)==artifact_gray
    click(50,115);active(1)
    expect(editor().locator('#status')).to_contain_text('Excluded: Image Boundary Contact')
    assert states()==before_states
    guide_before=export_rows('guided-before.csv')
    assert {int(row['fiber_id']) for row in guide_before} == {1,2}
    first=next(row for row in guide_before if row['fiber_id']=='1')
    measurement=editor().locator('#measurement').text_content()
    assert f"Length {float(first['length_um']):.5g} µm" in measurement
    assert f"diameter {float(first['mean_diameter_um']):.5g} µm" in measurement
    open_stage(page, 'Results & Export')
    page.get_by_role('button',name='Prepare QC archive',exact=True).click()
    with page.expect_download() as downloaded:
        page.get_by_role('button',name='Download all QC outputs',exact=True).click()
    downloaded.value.save_as(output/'guided-active-qc.zip')
    open_stage(page, 'Review & Correction')
    wait_saved();active(1)
    with zipfile.ZipFile(output/'guided-active-qc.zip') as archive:
        log=list(csv.DictReader(archive.read('boundary_exclusions.csv').decode().splitlines()))
        assert [(r['fiber_id'],r['reason']) for r in log]==[('3','Excluded: Image Boundary Contact')]
        assert [row['fiber_id'] for row in csv.DictReader(archive.read('accepted_measurements.csv').decode().splitlines())] == ['1','2']
        for name in ('review_overlay.tiff','count_overlay.tiff'):
            pixel=Image.open(BytesIO(archive.read(name))).getpixel((50,35))
            assert pixel[1]>pixel[0] and pixel[1]>pixel[2], (name,'Blue review cursor leaked into export',pixel)
    editor_control(editor(), '#zoom').fill('400')
    active(1)
    assert preview_pixel(50,29)[3]>230
    for viewport_id in ('#viewport','#original-viewport'):
        editor().locator(viewport_id).evaluate('v=>{v.scrollLeft=120;v.scrollTop=30;}')
    page.set_viewport_size(dict(width=1280,height=900))
    active(1)
    assert original_pixels()==source_before
    assert editor().locator('#image').evaluate('c=>c.toDataURL()')==analysis_before
    assert states()==before_states, 'Highlighting, resize or zoom saved a correction.'
    # Repaint and a Streamlit rerender must leave the same exact target active.
    editor_control(editor(), '#showIds').uncheck();editor_control(editor(), '#showIds').check()
    click(50,75,inspect=True);wait_saved();active(2)
    expect(editor().locator('#measurement')).to_contain_text('Fiber 2 · Length')
    assert preview_pixel(50,35)[3]==0 and preview_pixel(50,69)[3]>230
    assert states()==before_states
    wait_idle()
    page.get_by_text('Review by object ID and save confirmations',exact=True).click()
    choose_streamlit_option(page,'Object ID','1')
    wait_saved();active(1)
    # Actual toolbar actions must save the highlighted ID and advance, even
    # though the displayed cursor changes before its acknowledgement returns.
    editor().locator('#accept').click();active(2);wait_saved()
    assert (1,'accepted',1) in states() and (2,None,1) in states()
    assert preview_pixel(50,35)[3]==0 and color(50,35)[1]>color(50,35)[0]
    editor().locator('#reject').click();active(None);wait_saved()
    assert (2,'rejected',1) in states()
    assert (3,None,1) in states()
    assert not editor().locator('#outline-preview').evaluate(
        'c=>c.getContext("2d").getImageData(0,0,c.width,c.height).data.some((v,i)=>i%4===3 && v!==0)')
    expect(editor().locator('#accept')).to_be_disabled()
    expect(editor().locator('#reject')).to_be_disabled()
    expect(editor().locator('#selected')).to_contain_text('No unreviewed fibers remain')
    editor().locator('#next').click();wait_saved();active(None)
    assert original_pixels()==source_before
    guide_after=export_rows('guided-complete.csv')
    fields=('fiber_id','length_um','mean_diameter_um','diameter_sd_um','calibration_um_per_px')
    assert [[r[k] for k in fields] for r in guide_before]==[[r[k] for k in fields] for r in guide_after]
    assert [int(r['fiber_id']) for r in guide_after if r['included_in_measurement_statistics']=='True']==[1]
    for expected in (2,1):
        editor().locator('#undo').click();wait_saved();active(expected)
    assert states()==before_states
    editor().locator('#image').evaluate('''c=>{
        c.focus();for(const key of ['a','r','a'])
            c.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
    }''')
    active(None);wait_saved()
    assert states()==[(1,'accepted',1),(2,'rejected',1),(3,None,1)], 'Rapid guided decisions changed the wrong IDs.'
    for expected in (2,1):
        editor().locator('#undo').click();wait_saved();active(expected)
    assert states()==before_states
    # Both simple fibers become reviewable without changing their geometry.
    editor_control(editor(), '#clickMode').select_option('accept_reject')
    open_settings(page, 'Original Image Verification')
    open_expander(page, 'Analysis summary details')
    contrast=page.get_by_role('group',name='Minimum local contrast',exact=True).get_by_role('slider')
    contrast.press('End')
    expect(page.get_by_text('Original image verification · 0 automatically excluded · 2 awaiting review',exact=True)).to_be_visible()
    wait_saved();active(1)
    assert color(50,35)==color(50,75)==[214,176,88]
    editor().locator('#image').evaluate('''c=>{
        c.addEventListener('contextmenu',e=>{c.dataset.contextSuppressed=String(e.defaultPrevented);},{once:true});
    }''')
    click(50,75,button='right')
    assert color(50,75)==[183,104,103] and color(50,35)==[214,176,88]
    wait_saved();active(2)
    expect(editor().locator('#image')).to_have_attribute('data-context-suppressed','true')
    expect(editor().locator('#status')).to_contain_text('Fiber 2 manually rejected.')
    click(50,35)
    assert color(50,35)==[40,133,78]
    wait_saved();active(1)
    expect(editor().locator('#status')).to_contain_text('Fiber 1 manually accepted.')
    expect(editor().locator('#review-progress')).to_contain_text('Reviewed 2 / 2')
    expect(editor().locator('#review-progress')).to_contain_text('Selected measurable fibers: 1')
    accepted_rows=export_rows('direct-accepted.csv',accepted=True)
    assert [r['fiber_id'] for r in accepted_rows]==['1']
    length=float(accepted_rows[0]['length_um'])
    expect(editor().locator('#measurement-summary')).to_contain_text(f'Mean length {length:.5g} µm')
    with closing(sqlite3.connect(root/'data'/'feedback.sqlite3')) as con:
        saved_events=con.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    click(50,35);wait_saved()
    with closing(sqlite3.connect(root/'data'/'feedback.sqlite3')) as con:
        assert con.execute('SELECT COUNT(*) FROM events').fetchone()[0]==saved_events
    assert states()==[(1,'accepted',1),(2,'rejected',1),(3,None,1)]
    click(50,75);wait_saved();assert color(50,75)==[40,133,78]
    click(50,75,button='right');wait_saved();assert color(50,75)==[183,104,103]
    # A verification refresh can unmount the iframe before a second event
    # saves the cursor. Restore it together with the history change.
    page.evaluate('''() => {
        window.undoActions=[];
        window.recordUndoAction=({data})=>{
            if(data?.type==='streamlit:setComponentValue' && ['undo','select'].includes(data.value?.action))
                window.undoActions.push(data.value.action);
        };
        window.addEventListener('message', window.recordUndoAction, true);
    }''')
    for expected in (None,None,1,1):
        editor().locator('#undo').click();wait_saved();active(expected)
    assert page.evaluate('''() => {
        window.removeEventListener('message', window.recordUndoAction, true);
        return window.undoActions;
    }''') == ['undo'] * 4
    assert states()==before_states
    object_id=page.get_by_role('combobox',name='Object ID',exact=True)
    expect(object_id).to_have_value('1')
    page.get_by_role('button',name='Reset verification defaults',exact=True).click()
    expect(page.get_by_text('Original image verification · 0 automatically excluded · 0 awaiting review',exact=True)).to_be_visible()
    wait_saved();active(1)
    expect(object_id).to_have_value('1')
    editor_control(editor(), '#clickMode').select_option('toggle')
    print('Direct review colors, accepted export, distribution and repeat-safe history passed',flush=True)
    # A deliberately rejected save must restore its target, not silently skip it.
    editor().locator('#image').evaluate("()=>{args.context='deliberately-stale-guided-test';}")
    editor().locator('#reject').click();wait_saved();active(1)
    assert states()==before_states
    # Switching away from review clears the transient blue layer; returning
    # chooses the first unreviewed object without changing source measurements.
    editor().locator('#outline').click();active(None)
    editor().locator('#return-review').click();wait_saved();active(1)
    page.set_viewport_size(dict(width=1500,height=1100))
    editor_control(editor(), '#zoom').fill('100')
    editor().locator('.results-grid').screenshot(path=str(output/'active-review.png'))
    free_review();active(None)
    page.get_by_text('Review by object ID and save confirmations',exact=True).click()
    print('Guided mask highlight, toolbar/ID synchronization, auto-advance, completion, zoom/redraw, mode cleanup and failed-save target restore passed',flush=True)
    wait_color(50,35,True)
    wait_color(50,75,True)
    assert_ids([1,2])  # Excluded border object 3 never gets an ID.
    assert_comparison()
    original_before = original_pixels()
    editor().locator('.results-grid').screenshot(path=str(output/'comparison-wide.png'))
    # Original-side clicks must not create corrections or change the overlay.
    before_states=states()
    editor().locator('#original-image').click(position={'x':20,'y':20})
    assert states()==before_states
    page.set_viewport_size({'width':600,'height':1000})
    # The component's media query responds to available frontend width.
    editor().locator('.results-grid').evaluate('(g)=>getComputedStyle(g).gridTemplateColumns')
    editor().locator('#image').scroll_into_view_if_needed()
    assert_comparison(stacked=True)
    editor().locator('.results-grid').screenshot(path=str(output/'comparison-narrow.png'))
    page.set_viewport_size({'width':1500,'height':1100})
    editor().locator('#image').scroll_into_view_if_needed()
    assert_comparison()
    print('Original and analysis visible at matching scale; responsive stacking passed',flush=True)
    before_states=states()
    with_ids=editor().locator('#image').evaluate('(c)=>c.toDataURL()')
    editor_control(editor(), '#showIds').uncheck()
    without_ids=editor().locator('#image').evaluate('(c)=>c.toDataURL()')
    assert with_ids!=without_ids
    assert states()==before_states
    editor_control(editor(), '#showIds').check()
    assert editor().locator('#image').evaluate('(c)=>c.toDataURL()')==with_ids
    click(50,35)
    wait_color(50,35,False)
    assert original_pixels()==original_before, 'Review changed the original image.'
    assert_ids([2])
    assert color(50,75)[1] > color(50,75)[0], 'A neighboring object changed.'
    print('Exact click changed one object only',flush=True)
    editor_control(editor(), '#zoom').fill('400')
    assert_comparison()
    for source,target in (('#viewport','#original-viewport'),('#original-viewport','#viewport')):
        editor().locator(source).evaluate('(v)=>{v.scrollLeft=100;v.scrollTop=80;}')
        page.wait_for_function('''()=>{
            const f=document.querySelector('iframe[title*="fiber_editor"]');
            const d=f.contentDocument,a=d.getElementById('viewport'),b=d.getElementById('original-viewport');
            return a.scrollLeft===b.scrollLeft && a.scrollTop===b.scrollTop;
        }''')
    click(50,35)
    wait_color(50,35,True)
    assert_ids([1,2])
    click(50,35)
    wait_color(50,35,False)
    assert original_pixels()==original_before
    print('Zoomed click mapping passed',flush=True)
    editor_control(editor(), '#zoom').fill('100')
    editor().get_by_role('button',name='Outline missed / merged fiber',exact=True).click()
    for point in ((220,120),(280,120),(280,135),(220,135)):
        click(*point)
    editor().get_by_role('button',name='Save outline',exact=True).click()
    wait_color(240,125,True)
    assert_ids([2,4])
    assert (4,'accepted',1) in states()
    print('Manual outline saved and measured',flush=True)
    open_stage(page, 'Results & Export')
    with page.expect_download() as downloaded:
        page.get_by_role('button',name='Download per-fiber review audit CSV',exact=True).click()
    open_stage(page, 'Review & Correction')
    wait_saved()
    downloaded.value.save_as(output/'fibers.csv')
    with (output/'fibers.csv').open(encoding='utf-8',newline='') as csv_file:
        rows = list(csv.DictReader(csv_file))
    assert len(rows)==3 and rows[0]['classification']=='rejected'
    assert rows[-1]['object_source']=='manual' and float(rows[-1]['length_um'])>0
    assert rows[-1]['included_in_measurement_statistics']=='True'
    before_labels=id_labels()
    expected_ids=[int(row['fiber_id']) for row in rows if row['included_in_measurement_statistics']=='True']
    assert [item['fiber_id'] for item in before_labels]==expected_ids
    open_stage(page, 'Results & Export')
    page.get_by_role('button',name='Prepare QC archive',exact=True).click()
    with page.expect_download() as downloaded:
        page.get_by_role('button',name='Download all QC outputs',exact=True).click()
    downloaded.value.save_as(output/'analysis.zip')
    with zipfile.ZipFile(output/'analysis.zip') as archive:
        assert json.loads(archive.read('fiber_id_labels.json'))==before_labels
    page.screenshot(path=str(output/'review.png'),full_page=True)
    page.close()
    page = new_analysis_page(browser,network_latency_ms)
    page.on('pageerror',lambda error: errors.append(str(error)))
    open_analysis()
    wait_color(50,35,False)
    wait_color(240,125,True)
    assert id_labels()==before_labels
    assert_comparison()
    assert original_pixels()==original_before
    editor().get_by_role('button',name='Undo',exact=True).click()
    deadline = time.monotonic() + 20
    while time.monotonic()<deadline and (4,'accepted',1) in states():
        time.sleep(.1)
    assert (4,None,0) in states()
    # Wait for the same update to reach the displayed image, not just SQLite.
    wait_saved()
    assert_ids([2])
    print('Corrections and Undo survived reopening',flush=True)
    # Redo must restore the same manual ID/mask/measurements, including after
    # reopening; shortcuts only act when the image has keyboard focus.
    wait_saved()
    editor().locator('#image').focus()
    page.keyboard.press('Control+y')
    wait_color(240,125,True)
    assert_ids([2,4])
    editor().locator('#image').focus()
    page.keyboard.press('Control+z')
    wait_saved()
    assert_ids([2])
    editor_control(editor(), '#clickMode').select_option('accept_reject')
    click(50,75,button='right')
    wait_color(50,75,False)
    assert_ids([])
    click(50,75)
    wait_color(50,75,True)
    assert_ids([2])
    # Several input events in one browser task exercise the queue while one
    # correction is in flight. Each event must be persisted exactly once.
    with closing(sqlite3.connect(root/'data'/'feedback.sqlite3')) as con:
        before_events=con.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    editor().locator('#image').evaluate('''c=>{
      c.focus();for(const key of ['r','a','r','a','r','a'])c.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
    }''')
    wait_saved()
    with closing(sqlite3.connect(root/'data'/'feedback.sqlite3')) as con:
        assert con.execute('SELECT COUNT(*) FROM events').fetchone()[0]==before_events+6
    wait_color(50,75,True)
    assert_ids([2])
    assert (1,'rejected',1) in states() and (2,'accepted',1) in states()
    assert int(editor().locator('#image').get_attribute('data-reviewed-count'))>=2
    # A stale event must roll back its local preview and must not enter history.
    editor().locator('#image').evaluate('''c=>{
      args.context='deliberately-stale-test';c.focus();
      c.dispatchEvent(new KeyboardEvent('keydown',{key:'r',bubbles:true}));
    }''')
    wait_saved()
    wait_color(50,75,True)
    page.get_by_text('This click belongs to an older image or review. Click again on the current image.',exact=True).wait_for()
    with closing(sqlite3.connect(root/'data'/'feedback.sqlite3')) as con:
        assert con.execute('SELECT COUNT(*) FROM events').fetchone()[0]==before_events+6
    assert_ids([2])
    # Hiding is display-only; automatically excluded border object 3 is retained.
    before_states=states()
    editor_control(editor(), '#viewMode').select_option('hide_auto')
    wait_saved()
    assert color(50,115)==[200,200,200]
    assert color(50,35)[0]>color(50,35)[1]  # Manual rejection remains visible.
    editor_control(editor(), '#viewMode').select_option('review')
    wait_saved()
    assert color(50,75)==[200,200,200]
    assert color(50,115)==[200,200,200]
    editor().get_by_role('button',name='Next unreviewed (N)',exact=True).click()
    wait_saved()
    assert 'Fiber 3:' not in editor().locator('#selected').inner_text()
    assert states()==before_states
    editor_control(editor(), '#viewMode').select_option('all')
    wait_saved()
    assert original_pixels()==original_before
    print('Left/right click, shortcuts, redo, rapid queued saves, rollback and display filters passed',flush=True)
    # A new image starts with no human overrides. Research exclusion is soft;
    # calibrated pixel reliability is a measurement gate, not a color toggle.
    synthetic_png(root/'range.png',variant=True)
    upload_image(root/'range.png')
    calibration=page.get_by_role('spinbutton',name='Calibration (µm/pixel)',exact=True)
    expect(calibration).to_have_value('',timeout=30000)
    calibration.fill('.5');calibration.press('Tab')
    open_settings(page, 'Fiber selection and measurement eligibility')
    page.get_by_text('Enable research-interest diameter range',exact=True).click()
    expect(page.get_by_role('checkbox',name='Enable research-interest diameter range',exact=True)).to_be_checked()
    assert float(calibration.input_value())==.5
    page.get_by_role('button',name='Run Analysis',exact=True).click()
    wait_saved()
    enable_legacy_layers(editor())
    assert color(50,35)==artifact_gray
    assert_ids([])
    # A research range suggestion stays available for an explicit free-form override.
    active(None)
    free_review()
    click(50,35)
    wait_color(50,35,True)
    assert_ids([1])
    # Newly accepted IDs must have real glyph pixels, not only metadata.
    with_ids=editor().locator('#image').evaluate('(c)=>c.toDataURL()')
    editor_control(editor(), '#showIds').uncheck()
    assert editor().locator('#image').evaluate('(c)=>c.toDataURL()')!=with_ids
    editor_control(editor(), '#showIds').check()
    open_stage(page, 'Results & Export')
    with page.expect_download() as downloaded:
        page.get_by_role('button',name='Download per-fiber review audit CSV',exact=True).click()
    open_stage(page, 'Review & Correction')
    wait_saved()
    downloaded.value.save_as(output/'range-fibers.csv')
    with (output/'range-fibers.csv').open(encoding='utf-8',newline='') as csv_file:
        range_rows=list(csv.DictReader(csv_file))
    assert len(range_rows)==2 and range_rows[0]['automatic_category']=='out_of_range'
    assert range_rows[0]['selection_category']=='accepted' and range_rows[1]['selection_category']=='out_of_range'
    assert range_rows[0]['manual_classification']=='accepted'
    assert float(range_rows[0]['mean_diameter_nm'])==float(range_rows[0]['mean_diameter_um'])*1000
    width=page.get_by_role('spinbutton',name='Minimum reliable mean width (pixels)',exact=True)
    width.fill('100');width.press('Tab')
    expect(page.get_by_text('Pending calibration or detection changes. Run Analysis to apply.',exact=True)).to_be_visible()
    page.get_by_role('button',name='Run Analysis',exact=True).click()
    open_expander(page, 'Analysis summary details')
    page.get_by_text('Some green approved masks are excluded from measurements.',exact=False).wait_for()
    wait_saved()
    wait_color(50,35,True)
    assert_ids([])
    assert original_pixels()==original_before or editor().locator('#original-image').evaluate(
        '(c)=>Array.from(c.getContext("2d").getImageData(500,500,1,1).data)')==[80,80,80,255]
    page.screenshot(path=str(output/'selection-review.png'),full_page=True)
    print('Research range, manual override, pixel reliability gate and calibrated CSV fields passed',flush=True)
    # Identical filenames/dimensions must still wait for the *new* decoded file,
    # and must not inherit a different image's human labels or calibration.
    renamed=root/'replacement'/'range.png'
    renamed.parent.mkdir()
    synthetic_png(renamed,variant=2)
    upload_image(renamed)
    expect(calibration).to_have_value('')
    calibration.fill('.5');calibration.press('Tab')
    page.get_by_role('button',name='Run Analysis',exact=True).click()
    wait_saved()
    assert editor().locator('#image').get_attribute('data-reviewed-count')=='0'
    assert_ids([])
    print('Same-name image replacement verified by source hash',flush=True)
    page.get_by_text('Feedback learning, model evaluation and backups',exact=True).click()
    page.get_by_role('button',name='Retrain Model Using Corrections',exact=True).click()
    page.get_by_text('Each dataset role needs at least five explicitly reviewed accepted and five rejected examples.',
                     exact=True).wait_for(timeout=20000)
    # Exercise the actual toolbar, with thousands of retained candidates and a
    # high ID. A saved confirmation must repair a missed provisional draw.
    synthetic_png(root/'high-ids.png',high_ids=True)
    upload_image(root/'high-ids.png')
    expect(calibration).to_have_value('')
    calibration.fill('.5');calibration.press('Tab')
    research_range=page.get_by_role('checkbox',name='Enable research-interest diameter range',exact=True)
    if research_range.is_checked():
        # Streamlit's styled label overlays its native checkbox input.
        page.get_by_text('Enable research-interest diameter range',exact=True).click()
    expect(research_range).not_to_be_checked()
    width.fill('3');width.press('Tab')
    page.get_by_role('button',name='Run Analysis',exact=True).click()
    wait_saved()
    enable_legacy_layers(editor())
    assert_ids([1855,2033])
    free_review()
    editor_control(editor(), '#zoom').fill('400')
    click(50,65)
    wait_color(50,65,True)
    expect(editor().locator('#accept')).to_have_attribute('aria-label', 'Accept fiber 1855 (A)')
    expect(editor().locator('#reject')).to_have_attribute('aria-label', 'Reject fiber 1855 (R)')
    high_original=original_pixels()
    assert color(10,10)==artifact_gray
    high_before=export_rows('toolbar-before.csv')
    assert [int(row['fiber_id']) for row in high_before]==[1855,2033]
    for action,green in (('reject',False),('accept',True)):
        editor().locator('#image').evaluate('''()=>{
            const original=paintObjects;let skip=true;
            paintObjects=function(ids){if(skip){skip=false;return;}original(ids);};
        }''')
        editor().locator('#'+action).click()
        wait_saved()
        # Confirmation must repaint even when the preview's decision metadata
        # already equals the server's decision. The old implementation fails.
        value=color(50,65)
        assert (value[1]>value[0] if green else value[0]>value[1]), (action,value)
        value=displayed_pixel(50,65)
        assert (value[1]>value[0] if green else value[0]>value[1]), ('visible '+action,value)
        expect(editor().locator('#selected')).to_contain_text('Fiber 1855: manually '+('accepted' if green else 'rejected'))
        assert_ids([1855,2033] if green else [2033])
        assert color(50,105)[1]>color(50,105)[0], 'The toolbar changed a neighboring fiber.'
        saved_rows=export_rows('toolbar-'+action+'.csv')
        expected_ids=[int(r['fiber_id']) for r in saved_rows if r['included_in_measurement_statistics']=='True']
        assert [item['fiber_id'] for item in id_labels()]==expected_ids
        assert saved_rows[0]['manual_classification']==('accepted' if green else 'rejected')
        geometry=('fiber_id','length_um','mean_diameter_um','diameter_sd_um','calibration_um_per_px')
        assert [[r[k] for k in geometry] for r in saved_rows]==[[r[k] for k in geometry] for r in high_before]
        assert original_pixels()==high_original
    # A background click must clear a stale toolbar target without saving a
    # correction or choosing a nearby object.
    before_states=states()
    click(500,500)
    expect(editor().locator('#accept')).to_be_disabled()
    expect(editor().locator('#reject')).to_be_disabled()
    assert states()==before_states
    print('High-ID toolbar accept/reject, confirmed repaint, visible pixels, stable measurements and exact target passed',flush=True)
    # A real human label cannot fill missing measurements. Reproduce a mask
    # with 14 endpoints, show why it is excluded, and use the existing outline
    # method to resolve one fiber without changing the original geometry.
    synthetic_png(root/'crossing.png',crossing=True)
    upload_image(root/'crossing.png')
    expect(calibration).to_have_value('')
    calibration.fill('.5');calibration.press('Tab')
    page.get_by_role('button',name='Run Analysis',exact=True).click()
    wait_saved()
    enable_legacy_layers(editor())
    assert_ids([1,2])
    active(1)
    for expected in (2,4,1):
        editor().locator('#next').click();wait_saved();active(expected)
    yellow=color(310,205)
    assert min(yellow[:2])>yellow[2]+60
    editor_control(editor(), '#diagnostics').check()
    click(310,205)
    # Optimistic approval must be green before waiting for persistence, even
    # though this object cannot enter the numerical measurement count.
    assert color(310,205)[1]>color(310,205)[0]
    wait_saved()
    assert color(310,205)[1]>color(310,205)[0]
    expect(editor().locator('#selected')).to_contain_text('manually accepted · excluded from measurements')
    expect(editor().locator('#diagnostic-evidence')).to_contain_text('Endpoints: 14')
    expect(editor().locator('#measurement')).to_contain_text('Length unavailable')
    expect(editor().locator('#review-progress')).to_contain_text('Selected measurable fibers: 2')
    expect(editor().locator('#resolve')).to_be_visible()
    blocked_row=next(row for row in export_rows('blocked-approval.csv') if row['fiber_id']=='4')
    assert blocked_row['manual_classification']=='accepted'
    assert blocked_row['included_in_measurement_statistics']=='False'
    assert blocked_row['review_approved']=='True'
    assert blocked_row['length_um']==blocked_row['mean_diameter_um']==''
    trace=json.loads(editor().locator('#click-log').text_content())
    exact=[e for e in trace if e['stage']=='click' and e['fiber_id']==4][-1]
    assert abs(exact['image_xy'][0]-310)<1 and abs(exact['image_xy'][1]-205)<1
    assert any(e['stage']=='decision' and e['approved_after'] and not e['included_in_measurements'] for e in trace)
    assert any(e['stage']=='redraw' and 4 in e['fiber_ids'] for e in trace)
    assert color(350,170)==[80,80,80], 'Approval colored the bounding box instead of the segmented mask.'
    editor_control(editor(), '#zoom').fill('400')
    before_states=states()
    click(50,115)
    expect(editor().locator('#status')).to_contain_text('Excluded: Image Boundary Contact')
    assert states()==before_states and color(50,115)==artifact_gray
    assert color(310,205)[1]>color(310,205)[0]
    assert_ids([1,2])
    approved=editor().locator('#image').get_attribute('data-approved-fiber-ids')
    before_states=states()
    click(500,500)
    assert editor().locator('#image').get_attribute('data-approved-fiber-ids')==approved
    assert states()==before_states
    for show_ids in (False,True):
        editor_control(editor(), '#showIds').set_checked(show_ids)
        assert color(310,205)[1]>color(310,205)[0], 'A normal redraw erased approval.'
    editor_control(editor(), '#viewMode').select_option('hide_auto')
    wait_saved()
    assert color(310,205)[1]>color(310,205)[0]
    editor_control(editor(), '#viewMode').select_option('all')
    wait_saved()
    editor().get_by_role('button',name='Outline missed / merged fiber',exact=True).click()
    expect(editor().locator('#mode-label')).to_contain_text('Outline mode')
    click(700,300)
    assert states()==before_states, 'Outline mode must not approve a background click.'
    editor().locator('#clear').click()
    editor().locator('#return-review').click()
    wait_saved()
    editor_control(editor(), '#zoom').fill('100')
    editor_control(editor(), '#clickMode').select_option('toggle')
    expect(editor().locator('#mode-label')).to_contain_text('Left-click toggles approval')
    click(310,205);wait_color(310,205,False)
    click(310,205);wait_color(310,205,True)
    editor_control(editor(), '#clickMode').select_option('accept_reject')
    click(310,205,button='right');wait_color(310,205,False)
    click(310,205);wait_color(310,205,True)
    (output/'approval-click-trace.json').write_text(editor().locator('#click-log').text_content(),encoding='utf-8')
    # A new browser page must restore approval from SQLite, not from the old
    # iframe, its bitmap, or its shared in-memory queue.
    page.close()
    page=new_analysis_page(browser,network_latency_ms)
    page.on('pageerror',lambda error:errors.append(str(error)))
    page.goto(url);page.get_by_role('tab',name='Image Setup',exact=True).wait_for()
    upload_image(root/'crossing.png')
    calibration=page.get_by_role('spinbutton',name='Calibration (µm/pixel)',exact=True)
    expect(calibration).to_have_value('')
    calibration.fill('.5');calibration.press('Tab')
    open_settings(page, 'Thresholding')
    page.get_by_text('Bright fibers on dark background',exact=True).click()
    page.get_by_role('button',name='Run Analysis',exact=True).click()
    wait_saved()
    enable_legacy_layers(editor())
    free_review()
    wait_color(310,205,True)
    assert color(50,115)==artifact_gray
    assert_ids([1,2])
    click(310,205);wait_saved()
    editor().get_by_role('button',name='Outline selected fiber',exact=True).click()
    for point in ((300,200),(600,200),(600,210),(300,210)):
        click(*point)
    editor().get_by_role('button',name='Save outline',exact=True).click()
    wait_color(310,205,True)
    assert_ids([1,2,5])
    expect(editor().locator('#toggle')).to_have_attribute('aria-pressed','true')
    expect(editor().locator('#selected')).to_contain_text('Fiber 5: manually accepted')
    expect(editor().locator('#resolve')).to_be_hidden()
    for _ in range(3):
        click(310,205,button='right')
        expect(editor().locator('#overlap-id')).to_be_visible()
        expect(editor().locator('#overlap-id').locator('option')).to_have_text(['Choose a fiber','Fiber 5','Fiber 4'])
        editor().locator('#overlap-id').select_option('5');wait_saved()
        editor().locator('#reject').click();wait_color(310,205,False)
        assert_ids([1,2])
        click(310,205)
        editor().locator('#overlap-id').select_option('5');wait_saved()
        editor().locator('#accept').click();wait_color(310,205,True)
        assert_ids([1,2,5])
        assert color(50,35)[1]>color(50,35)[0] and color(50,75)[1]>color(50,75)[0]
    resolved_rows={int(row['fiber_id']):row for row in export_rows('resolved-approval.csv')}
    assert resolved_rows[4]['included_in_measurement_statistics']=='False'
    assert resolved_rows[4]['length_um']==resolved_rows[4]['mean_diameter_um']==''
    assert resolved_rows[5]['included_in_measurement_statistics']=='True'
    assert resolved_rows[5]['object_source']=='manual'
    assert float(resolved_rows[5]['length_um'])>0 and float(resolved_rows[5]['mean_diameter_um'])>0
    assert color(330,160)==artifact_gray, 'Outline must not approve the entire connected crossing.'
    # The repaired outline remains the only measurable object at the shared pixel.
    editor_control(editor(), '#guided').check();wait_saved();active(1)
    click(332,160,inspect=True);wait_saved();active(4)
    assert editor().locator('#image').evaluate('()=>assets.labels[202*assets.width+310]')==5
    click(310,202)
    overlap=editor().locator('#overlap-id')
    expect(overlap).to_be_visible()
    wait_saved();active(None)
    expect(overlap).to_have_value('')
    expect(overlap.locator('option')).to_have_text(['Choose a fiber','Fiber 5','Fiber 4'])
    overlap.select_option('5');wait_saved();active(5)
    expect(editor().locator('#measurement')).to_contain_text('Fiber 5 · Length')
    assert preview_pixel(330,160)[3]==0
    editor_control(editor(), '#zoom').fill('400');active(5)
    centered=editor().locator('#image').evaluate('''c=>{
        const v=c.parentElement,b=assets.reviewBounds.get(5);
        const scale=c.getBoundingClientRect().width/c.width;
        return Math.abs((v.scrollLeft+v.clientWidth/2)/scale-(b[0]+b[2])/2)<2 &&
               Math.abs((v.scrollTop+v.clientHeight/2)/scale-(b[1]+b[3])/2)<2;
    }''')
    assert centered, 'Zoom did not keep the active outline centered.'
    assert_visible_blue_edge(310,199.5)
    editor().locator('#reject').click();wait_saved()
    assert (5,'rejected',1) in states() and (4,'accepted',1) in states()
    print('Crossing and overlapping outline retain exact masks, values and decision IDs',flush=True)
    assert not errors, errors
    report = dict(exact_object_click=True,zoom_mapping=True,manual_outline=True,csv_updated=True,
                  restored_after_reopen=True,persistent_undo=True,insufficient_data_notice=True,
                  measured_id_labels=True,label_visibility_updates=True,label_toggle_is_display_only=True,
                  label_manifest_matches_csv=True,
                  original_and_analysis_side_by_side=True,matching_scale_and_aspect_ratio=True,
                  responsive_stacking=True,original_unchanged_by_review=True,synchronized_zoom_and_scroll=True,
                  left_accept_right_reject=True,keyboard_shortcuts=True,persistent_redo=True,
                  rapid_queue_exactly_once=True,failed_save_rollback=True,display_filters_only=True,review_progress=True,
                  research_range_filter=True,manual_range_override=True,reliability_gate=True,calibrated_csv_fields=True,
                  live_minimum_length=True,short_exclusion_overlay_toggle=True,
                  uploaded_source_verified=True,same_name_replacement=True,network_latency_ms=network_latency_ms,
                  toolbar_accept_reject=True,confirmed_repaint_repairs_missed_preview=True,
                  composited_color_verified=True,high_id_mapping=True,toolbar_measurements_unchanged=True,
                  background_clears_toolbar_target=True,
                  blocked_approval_explained=True,selected_outline_repair=True,
                  repaired_fiber_left_right_cycles=True,missing_geometry_never_fabricated=True,
                  unmeasurable_approval_highlight=True,exact_mask_highlight=True,
                  approval_survives_redraw_zoom_reopen=True,multiple_approvals_persist=True,
                  click_diagnostics=True,interaction_mode_visible=True,
                  active_mask_highlight=True,guided_auto_advance=True,review_completion_clears_highlight=True,
                  active_target_id_sync=True,active_highlight_is_temporary=True,
                  failed_save_restores_active_target=True,
                  rapid_guided_decisions_keep_exact_ids=True,active_mask_not_bounding_box=True,
                  active_highlight_absent_from_exports=True,
                  browser_errors=errors)
    (output/'report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print('Browser interaction checks passed',flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--executable',type=Path)
    parser.add_argument('--python',default=sys.executable)
    parser.add_argument('--browser-executable')
    parser.add_argument('--network-latency-ms',type=float,default=0,
                        help='Add HTTP latency to exercise upload transitions; does not delay WebSocket saves.')
    parser.add_argument('--output-dir',type=Path,default=Path('feedback-browser-results'))
    args = parser.parse_args()
    if not 0 <= args.network_latency_ms <= 10000:
        parser.error('--network-latency-ms must be between 0 and 10000.')
    output = args.output_dir.resolve()
    output.mkdir(parents=True,exist_ok=True)
    project = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='collagen-browser-') as folder:
        root = Path(folder)
        synthetic_png(root/'synthetic.png')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            port = sock.getsockname()[1]
        url = f'http://127.0.0.1:{port}/'
        environment = os.environ.copy()
        environment['COLLAGEN_FEEDBACK_DIR'] = str(root/'data')
        command = ([str(args.executable.resolve()),'--serve',str(port),'--log-file',str(output/'runtime.log')]
                   if args.executable else [args.python,'-m','streamlit','run',str(project/'app.py'),
                    '--server.headless','true','--server.address','127.0.0.1','--server.port',str(port),
                    '--browser.gatherUsageStats','false','--server.fileWatcherType','none'])
        with (output/'server.log').open('w',encoding='utf-8') as log:
            process = subprocess.Popen(command,env=environment,cwd=project,stdout=log,stderr=log)
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                deadline = time.monotonic()+60
                while True:
                    if process.poll() is not None:
                        raise RuntimeError('Server exited before readiness. Inspect server.log.')
                    try:
                        with opener.open(url+'_stcore/health',timeout=1) as response:
                            if response.read().strip()==b'ok':
                                break
                    except OSError:
                        pass
                    if time.monotonic()>deadline:
                        raise TimeoutError('Server readiness timed out.')
                    time.sleep(.2)
                with sync_playwright() as playwright:
                    chromium = args.browser_executable or shutil.which('chromium') or shutil.which('chromium-browser')
                    options = dict(headless=True)
                    if chromium:
                        options['executable_path'] = chromium
                    else:
                        options['channel'] = 'chrome'
                    if sys.platform.startswith('linux'):
                        options['args'] = ['--no-sandbox']
                    browser = playwright.chromium.launch(**options)
                    try:
                        interactions(browser,url,root,output,network_latency_ms=args.network_latency_ms)
                    except Exception:
                        with suppress(Exception):
                            (output/'failure-traceback.txt').write_text(traceback.format_exc(),encoding='utf-8')
                        with suppress(Exception):
                            failed_page = browser.contexts[0].pages[-1]
                            failed_page.screenshot(path=str(output/'failure.png'),full_page=True)
                            (output/'failure-page.txt').write_text(failed_page.locator('body').inner_text(),encoding='utf-8')
                            (output/'failure-editor.json').write_text(json.dumps(editor_diagnostics(failed_page),indent=2),encoding='utf-8')
                        raise
                    finally:
                        browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


if __name__=='__main__':
    try:
        main()
    except Exception:
        if os.environ.get('GITHUB_ACTIONS')=='true':
            # Public annotations remain readable when GitHub restricts raw logs.
            detail=traceback.format_exc()[-5000:].replace('%','%25').replace('\r','%0D').replace('\n','%0A')
            print('::error title=Packaged browser failure::'+detail,flush=True)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a',encoding='utf-8') as summary:
                summary.write('### Packaged browser check failed\n\n```text\n' + traceback.format_exc()[-12000:] + '\n```\n')
        raise
