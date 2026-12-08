import hashlib
from dataclasses import replace

import pandas as pd
import streamlit as st
from skimage.color import label2rgb
from collagen.preprocessing import normalize
from collagen.loading import load_image
from collagen.pipeline import ensure_annotation
from collagen.analysis_job import AnalysisJob, PixelCache
from collagen.analysis_ui import render_monitor
from collagen.feedback import fingerprint
from collagen.quality import counted_candidates
from collagen.segmentation import SEGMENTATION_VERSION
from collagen.exclusions import (MINIMUM_FIBER_LENGTH_NM, automatic_exclusion_rows,
                                 suggest_scale_bar_region, validate_regions)
from collagen.export import (boundary_exclusion_log, csv_bytes, length_exclusion_log,
                             morphology_log, result_archive, verification_log)
from collagen.morphology import DEFAULTS as MORPHOLOGY_DEFAULTS
from collagen.validation import comparison_report
from collagen.workbook import import_workbook, workbook_summary, image_manifest
from collagen.resources import asset_path
from collagen.visualization import count_overlay, display_rgb
from collagen.review_ui import reviewed_results
from collagen.selection import SelectionFilters
from collagen.ui import (laboratory_header, empty_workspace, measurement_table,
                         quantitative_summary, SETUP, DETECTION, REVIEW, RESULTS, STAGE_KEY)
from collagen.verification import PRESETS, VERIFICATION_VERSION, VerificationSettings


@st.cache_data(show_spinner=False, max_entries=2)
def load_preview(data, filename):
    image = load_image(data, filename)
    return image, suggest_scale_bar_region(image)


@st.cache_resource
def pixel_cache():
    return PixelCache()


st.set_page_config(page_title='Collagen Fiber Analyzer', page_icon=str(asset_path('collagen.png')), layout='wide')
if stage := st.session_state.pop('_open_stage', None):
    st.session_state[STAGE_KEY] = stage
laboratory_header()
setup, detection, review_stage, results_stage = st.tabs(
    [SETUP, DETECTION, REVIEW, RESULTS], key=STAGE_KEY, on_change='rerun'
)
with setup:
    st.subheader('Open a microscope image')
    with st.container(key='image-upload'):
        upload = st.file_uploader('Microscopy image (single plane)', type=['tif', 'tiff', 'png', 'jpg', 'jpeg'])
        image, proposal, data, image_key = None, None, None, None
        if upload is not None:
            data = upload.getvalue()
            image_key = hashlib.sha256(data).hexdigest() + ':' + upload.name
            try:
                image, proposal = load_preview(data, upload.name)
                with st.container(key='loaded-image-' + image_key.split(':',1)[0]):
                    st.caption(f'Loaded image: {upload.name} · {image.shape[1]} × {image.shape[0]} pixels')
            except ValueError as error:
                st.error(str(error))
    if image is None:
        empty_workspace()
    else:
        preview = st.expander('Preview original image', key='source-preview', on_change='rerun')
        if preview.open:
            with preview:
                st.image(display_rgb(image), caption='Original image')
    with st.expander('Quick start'):
        st.markdown(
            '1. Upload an original microscopy image and enter its verified calibration.\n'
            '2. Select **Run Analysis**. Open Advanced settings to tune detection.\n'
            '3. Left-click a detected fiber to accept it, right-click to reject it, or Shift-click to inspect it.\n'
            '4. Use **Correct** to fix a branch or **Outline** to trace a missed or merged fiber.\n'
            '5. Open **Results & Export** to see measurable fibers and download the data.'
        )
    with st.container(key='scientific-note'):
        st.caption('Distance-transform diameter is approximate. Scientific accuracy on real microscopy images has not been established.')
if st.session_state.get('request', {}).get('image_key') != image_key:
    st.session_state.pop('request', None)
    st.session_state.pop('archive', None)
    st.session_state.pop('fiber_details', None)
job = st.session_state.get('analysis_job')
if job is not None and job.request['image_key'] != image_key:
    job.progress.request_cancel()
if job is not None and job.progress.finished.is_set():
    st.session_state.pop('analysis_job')
    if job.request['image_key'] == image_key:
        st.session_state['last_analysis_job'] = job
        if job.progress.state == 'complete':
            output = job.output
            st.session_state['request'] = job.request
            st.session_state['_baseline'] = output.baseline
            st.session_state['_baseline_request'] = job.plan_key
            st.session_state['_active_review'] = output.review
            st.session_state.pop('archive', None)
            st.session_state.pop('feedback_backup', None)
            pixel_cache().put(job.pixel_key, output.pixels)
            if st.session_state[STAGE_KEY] == DETECTION:
                st.session_state['_open_stage'] = REVIEW
                st.rerun()
    job = None
last_job = st.session_state.get('last_analysis_job')
if last_job is not None and last_job.request['image_key'] != image_key:
    st.session_state.pop('last_analysis_job')
    last_job = None

defaults = VerificationSettings()
morphology_defaults = {**MORPHOLOGY_DEFAULTS, 'exclude_boundary': True,
                       'minimum_length_nm': MINIMUM_FIBER_LENGTH_NM,
                       'max_diameter_cv_pct': SelectionFilters().max_diameter_cv_pct}
verification_defaults = {'verification_' + key: value for key, value in defaults.parameters().items()
                         if key not in ('enabled', 'preset')}
verification_defaults.update(verification_preset='Balanced', verification_hide_excluded=False)
detector_defaults = dict(
    method='otsu', bright=False, threshold=.5, block=35, sigma=0., background_sigma=0.,
    hysteresis_low=.2, hysteresis_high=.5, opening=0, closing=0, min_area=20,
    exclusion=2., research_range=False, min_diameter_nm=150., max_diameter_nm=335.,
    min_area_um2=0., min_width_px=3., boundary_margin=0, crossing_policy='review',
)

with st.sidebar:
    st.subheader('Analysis settings')
    mode = st.segmented_control('Settings mode', ['Basic', 'Advanced'], default='Basic',
                                key='settings-mode', label_visibility='collapsed',
                                selection_mode='single', required=True)
    calibration = st.number_input('Calibration (µm/pixel)', min_value=0.000001, value=None,
                                  format='%.8f', key='calibration-' + str(image_key),
                                  help='Enter the verified scale for this original image, such as the value in ImageJ Set Scale.')
    minimum_length_nm = st.number_input('Minimum Fiber Length (nm)', min_value=0., value=MINIMUM_FIBER_LENGTH_NM,
                                        step=10., format='%.3f', key='minimum_length_nm',
                                        help='Fibers shorter than this calibrated length are excluded. Enter 0 to disable.')
    verification_preset = st.selectbox('Fiber Verification', list(PRESETS), index=1, key='verification_preset',
                                       help='Controls how much original-image evidence a fiber needs for automatic eligibility.')
    exclude_boundary = st.checkbox('Automatic image-border exclusion', True, key='exclude_boundary',
                                   help='Exclude masks that reach an image edge. Fibers at an edge may show partial lengths.')
    exclude_dots = st.checkbox('Automatic dot-like structure exclusion', True, key='exclude_dots')
    exclude_nonfibrous = st.checkbox('Automatic non-fibrous structure exclusion', True, key='exclude_nonfibrous')
    if proposal is not None:
        scale_review = st.selectbox('Scale-bar review', ['Review required', 'Exclude rectangle', 'No exclusion needed (reviewed)'],
                                    key='review-' + image_key,
                                    help='Confirm the proposed scale-bar region before running analysis. Fine-tune it in Advanced settings.')
        with st.expander('Scale-bar region preview'):
            x0, y0, x1, y1 = proposal
            st.image(normalize(image[y0:y1, x0:x1]), caption='Proposed exclusion region')
    else:
        scale_review = 'no_proposal'
    visualization = st.checkbox('Live Analysis Visualization', value=True, key='live-analysis-visualization',
                                help='Show a read-only preview of structures as the analysis produces them.')
    refresh_ms = st.select_slider('Visualization refresh (ms)', [250, 400, 500], value=400,
                                  key='live-analysis-interval', disabled=not visualization)
    submitted = st.button('Run Analysis', type='primary', width='stretch', key='run-analysis',
                          disabled=job is not None)
    st.button('Restore Defaults', key='restore-defaults', on_click=st.session_state.update,
              args=({**morphology_defaults, **verification_defaults, **detector_defaults},))
    settings_status = st.empty()
    st.html('<style>.st-key-advanced-settings { display: none !important; }</style>'
            if mode == 'Basic' else '<style></style>')
    with st.container(key='advanced-settings'):
        with st.expander('Fiber Morphology and Exclusion Criteria'):
            st.button('Reset morphology defaults', on_click=st.session_state.update, args=(morphology_defaults,))
            shape_settings = dict(
                min_aspect_ratio=st.number_input('Minimum aspect ratio', min_value=1., value=2., key='min_aspect_ratio',
                                                 help='Minimum ratio of major axis length to minor axis length.'),
                max_circularity=st.number_input('Maximum circularity', 0., 1., .75, .05, key='max_circularity',
                                                help='A perfect circle has circularity near 1.'),
                min_length_to_width=st.number_input('Minimum fiber length-to-width ratio', min_value=0.,
                                                    value=3., key='min_length_to_width',
                                                    help='Compares traced length with the approximate mean diameter.'),
                exclude_dots=exclude_dots, exclude_nonfibrous=exclude_nonfibrous)
            diameter_cv = st.number_input('Maximum diameter CV for automatic acceptance (%)', min_value=0.,
                                         value=morphology_defaults['max_diameter_cv_pct'], step=5., key='max_diameter_cv_pct',
                                         help='Limits variation in diameter using at least eight samples. Enter 0 to disable the check.')
        with st.expander('Original Image Verification', expanded=False):
            st.button('Reset verification defaults', on_click=st.session_state.update,
                      args=(verification_defaults,))
            has_analysis = image is not None and st.session_state.get('request', {}).get('image_key') == image_key
            reevaluate_verification = st.button('Reevaluate fiber verification', disabled=not has_analysis or job is not None)
            verification_values = dict(
                preset=verification_preset,
                polarity=st.selectbox('Expected contrast polarity', ['auto', 'dark', 'bright'],
                                      format_func={'auto': 'Match thresholding', 'dark': 'Dark fibers',
                                                   'bright': 'Bright fibers'}.get, key='verification_polarity'),
                minimum_local_contrast=st.slider('Minimum local contrast', 0., 1., defaults.minimum_local_contrast,
                                                 .005, key='verification_minimum_local_contrast'),
                minimum_centerline_evidence=st.slider('Minimum centerline evidence', 0., 1.,
                                                       defaults.minimum_centerline_evidence, .05,
                                                       key='verification_minimum_centerline_evidence'),
                minimum_confidence=st.slider('Minimum fiber confidence score', 0., 100., defaults.minimum_confidence,
                                             1., key='verification_minimum_confidence'),
                exclusion_confidence=st.slider('Exclude below confidence score', 0., 100., defaults.exclusion_confidence,
                                               1., key='verification_exclusion_confidence'),
                exclude_halos=st.checkbox('Enable optical halo exclusion', defaults.exclude_halos,
                                           key='verification_exclude_halos'),
                exclude_duplicates=st.checkbox('Enable duplicate fiber exclusion', defaults.exclude_duplicates,
                                                key='verification_exclude_duplicates'),
                neighbor_sensitivity=st.slider('Neighboring fiber verification sensitivity', 0., 1.,
                                               defaults.neighbor_sensitivity, .05, key='verification_neighbor_sensitivity'))
            hide_auto_exclusions = st.checkbox('Hide automatically excluded detections', key='verification_hide_excluded')
            st.caption('Original-image verification is required for automatic acceptance. Confidence is a 0–100 evidence score.')
        with st.expander('Thresholding'):
            method = st.selectbox('Threshold', ['otsu', 'manual', 'local', 'hysteresis'], key='method')
            bright = st.checkbox('Bright fibers on dark background', value=False, key='bright')
            threshold = st.slider('Manual threshold (normalized intensity)', 0.0, 1.0, 0.5, key='threshold')
            block = st.number_input('Local threshold block size (odd)', 3, 501, 35, 2, key='block')
            sigma = st.number_input('Gaussian sigma (pixels)', 0.0, 10.0, 0.0, key='sigma')
            background_sigma = st.number_input('Background illumination sigma (pixels; 0 disables)', 0.0, 200.0, 0.0, key='background_sigma')
            hysteresis_low = st.number_input('Hysteresis low threshold', 0.0, 1.0, 0.2, 0.05, key='hysteresis_low')
            hysteresis_high = st.number_input('Hysteresis high threshold', 0.0, 1.0, 0.5, 0.05, key='hysteresis_high')
            st.caption('Experimental recovery options: background subtraction can amplify texture; hysteresis retains weak pixels connected to strong seeds. Defaults preserve the original detector. Tune on development images and validate independently before claiming improvement.')
        with st.expander('Morphological Processing', expanded=False):
            opening = st.number_input('Opening radius (pixels)', 0, 10, 0, key='opening')
            closing = st.number_input('Closing radius (pixels)', 0, 10, 0, key='closing')
            min_area = st.number_input('Minimum accepted area (pixels)', 1, value=20, key='min_area')
            exclusion = st.number_input('Endpoint/junction exclusion (pixels)', 0.0, value=2.0, key='exclusion')
        with st.expander('Fiber selection and measurement eligibility', expanded=False):
            research_range = st.checkbox('Enable research-interest diameter range', value=False, key='research_range')
            min_diameter_nm = st.number_input('Minimum fiber diameter (nm)', min_value=0., value=150., key='min_diameter_nm')
            max_diameter_nm = st.number_input('Maximum fiber diameter (nm)', min_value=0., value=335., key='max_diameter_nm')
            min_area_um2 = st.number_input('Minimum component area (µm²)', min_value=0., value=0., format='%.6f', key='min_area_um2')
            min_width_px = st.number_input('Minimum reliable mean width (pixels)', min_value=0., value=3., key='min_width_px')
            boundary_margin = st.number_input('Boundary exclusion margin (pixels)', min_value=0, value=0, step=1, key='boundary_margin',
                help='0 excludes masks touching an image edge. A higher value also excludes masks within that distance of any edge.')
            crossing_policy = st.selectbox('Crossing / merged candidates', ['review','exclude'], key='crossing_policy',
                format_func=lambda value: 'Require manual review' if value == 'review' else 'Automatically exclude; retain for audit')
            st.caption('Filters retain every detection. Diameter range is optional and is not a definition of a valid fiber. Area uses µm², not diameter. Width screening uses mean distance-transform diameter / calibration; it does not prove optical resolution. Masks touching an edge or within the boundary margin are automatically excluded before measurement. Crossing/merged objects with missing geometry cannot contribute measurements.')
        with st.expander('Advanced Settings — Image Regions'):
            exclude_region = False
            rectangle = None
            if image is not None:
                height, width = image.shape[:2]
                bounds = proposal or (0, 0, 0, 0)
                st.caption('Exclusion coordinates use original pixels: left/top inclusive, right/bottom exclusive. Intersecting objects stay in QC outputs but cannot be accepted.')
                if proposal is not None:
                    exclude_region = scale_review == 'Exclude rectangle'
                else:
                    exclude_region = st.checkbox('Confirm exclusion rectangle', value=False, key='exclude-' + image_key)
                left = st.number_input('Exclusion left', 0, width, bounds[0], key='left-' + image_key)
                top = st.number_input('Exclusion top', 0, height, bounds[1], key='top-' + image_key)
                right = st.number_input('Exclusion right', 0, width, bounds[2], key='right-' + image_key)
                bottom = st.number_input('Exclusion bottom', 0, height, bounds[3], key='bottom-' + image_key)
                rectangle = (left, top, right, bottom)
with detection:
    st.subheader('Fiber detection')
    detection_status = st.container()

draft, settings_error = None, None
try:
    if image is None:
        raise ValueError('Choose a valid image before analyzing.')
    if calibration is None:
        raise ValueError('Enter the verified calibration in µm/pixel before analyzing.')
    if scale_review == 'Review required':
        raise ValueError('Review the proposed scale-bar region: exclude its rectangle or explicitly confirm no exclusion is needed.')
    regions = validate_regions([rectangle] if exclude_region else (), image.shape)
    settings = dict(segmentation=dict(method=method, bright=bright, threshold=threshold,
                    block_size=int(block), opening_radius=int(opening), closing_radius=int(closing)),
                    sigma=sigma, min_area=int(min_area), exclusion_px=exclusion,
                    exclusion_regions=regions, boundary_margin_px=int(boundary_margin))
    if background_sigma:
        settings['segmentation']['background_sigma_px']=background_sigma
    if method=='hysteresis':
        settings['segmentation'].update(low_threshold=hysteresis_low,high_threshold=hysteresis_high)
    filters = SelectionFilters(research_range_enabled=research_range, min_diameter_nm=min_diameter_nm,
                max_diameter_nm=max_diameter_nm, min_area_um2=min_area_um2,
                min_width_px=min_width_px, crossing_policy=crossing_policy)
    draft = dict(image_key=image_key, calibration=calibration, settings=settings,
                   scale_bar_review=scale_review, selection_filters=filters.parameters())
except ValueError as error:
    settings_error = str(error)

applied = st.session_state.get('request')
operating_error = None
requested = draft if submitted and draft is not None else applied
filters = None
if requested is not None and image is not None and requested['image_key'] == image_key:
    try:
        if minimum_length_nm is None:
            raise ValueError('Enter a nonnegative minimum fiber length in nm.')
        settings = {**requested['settings'], 'exclude_boundary': exclude_boundary}
        verification = VerificationSettings(**verification_values)
        selection = {**requested.get('selection_filters', {}), **shape_settings,
                     'min_length_um': minimum_length_nm / 1000, 'verification': verification,
                     'max_diameter_cv_pct': diameter_cv}
        filters = SelectionFilters(**selection)
        pixel_key = fingerprint(image_key, settings, SEGMENTATION_VERSION)
        plan_key = fingerprint(pixel_key, requested['calibration'], requested['scale_bar_review'],
                               verification.parameters(), VERIFICATION_VERSION)
        explicit = (submitted and draft is not None) or reevaluate_verification
        new_baseline = st.session_state.get('_baseline_request') != plan_key
        blocked = last_job is not None and last_job.plan_key == plan_key and last_job.progress.state != 'complete'
        if job is None and (reevaluate_verification or new_baseline and (explicit or not blocked)):
            job = AnalysisJob(image, upload.name, image_key.split(':', 1)[0], requested, plan_key, pixel_key,
                              settings, filters, cached_pixels=pixel_cache().get(pixel_key))
            st.session_state['analysis_job'] = job
            job.thread.start()
            if st.session_state[STAGE_KEY] != DETECTION:
                st.session_state['_open_stage'] = DETECTION
                st.rerun()
        elif job is None and submitted and draft is not None:
            if applied != draft:
                st.session_state.pop('archive', None)
            st.session_state['request'] = applied = draft
            if st.session_state[STAGE_KEY] != REVIEW:
                st.session_state['_open_stage'] = REVIEW
                st.rerun()
    except (ValueError, TypeError) as error:
        operating_error = str(error)
if operating_error or (submitted and settings_error):
    settings_status.error(operating_error or settings_error)
elif job is not None:
    settings_status.caption('Analysis is running with the settings captured at launch.')
elif applied and draft != applied:
    settings_status.warning('Pending calibration or detection changes. Run Analysis to apply.')
else:
    settings_status.caption('Length, shape and verification filters update the current analysis. Run Analysis applies calibration and advanced detection settings.')

display_job = job or last_job
with detection_status:
    if display_job is not None:
        render_monitor(display_job, visualization=visualization, refresh_ms=refresh_ms, active=job is not None)
    elif not applied:
        st.info('Open a microscope image, enter its calibration, then select Run Analysis in Analysis settings.')
    if applied:
        with st.expander('Applied detection settings'):
            st.json({**applied['settings'], 'calibration_um_per_px': applied['calibration'],
                     'selection_filters': applied['selection_filters']}, expanded=1)
        if draft != applied and job is None:
            st.info('Calibration or detection settings have pending edits. Select Run Analysis to apply them.')

request = applied
if job is not None:
    previous_review = st.session_state.get('_active_review')
    if previous_review is not None:
        # Retain review widget values while their controls are unmounted.
        review_keys = ('review-object-' + previous_review.analysis_key, 'review-summary-open', 'review-object-open')
        for key in review_keys:
            if key in st.session_state:
                st.session_state[key] = st.session_state[key]
    with review_stage:
        st.info('Analysis is running. Follow its progress in Fiber Detection. Review and edits resume after the run.')
    with results_stage:
        st.info('Measurement exports are available after analysis finishes.')
elif request is not None and image is not None and request['image_key'] == image_key and filters is not None:
    try:
        result = st.session_state['_baseline']
        if last_job is not None and last_job.progress.state != 'complete':
            # Continue displaying the completed analysis with its original
            # verification policy when a replacement run fails or is canceled.
            filters = replace(filters, verification=VerificationSettings(**result.parameters['verification_settings']))
        if filters.research_range_enabled and filters.min_diameter_nm / (request['calibration']*1000) < filters.min_width_px:
            st.warning('Part of the selected diameter range is below your configured reliable mean width in pixels. These dimensions may be unresolved; a range filter cannot establish measurement accuracy.')
        with review_stage:
            if last_job is not None and last_job.progress.state == 'complete':
                st.caption(f"Analysis completed in {last_job.progress.snapshot()['elapsed']:.1f} s.")
            result = reviewed_results(result, upload.name, hashlib.sha256(data).hexdigest(), filters=filters,
                                      hide_auto_exclusions=hide_auto_exclusions)
        with detection:
            details = st.expander('View Detailed Fiber Analysis', expanded=False,
                                  key='fiber_details', on_change='rerun')
            if details.open:
                with details:
                    cols = st.columns(2)
                    cols[0].image(display_rgb(image), caption='Original (unchanged resolution)')
                    cols[1].image(result.mask.astype('uint8') * 255, caption='Segmentation mask (excluded candidates retained)')
                    cols[0].image(label2rgb(result.labels, bg_label=0), caption='Labeled candidates')
                    cols[1].image(ensure_annotation(result), caption='Measured accepted fiber IDs and centerlines; rejected or unmeasurable objects have no ID label')
        with results_stage, st.container(key='measurement-results'):
            st.subheader('Measurements & results')
            per_fiber = result.table.loc[~automatic_exclusion_rows(result.table)]
            measurable = result.table.loc[counted_candidates(result.table)]
            quantitative_summary(measurable)
            with st.expander('Fiber measurements and review audit', expanded=True):
                st.caption('Use Included in measurements to identify the fibers used in the statistics.')
                measurement_table(per_fiber)
            with st.expander('Analysis settings and calibration'):
                st.json(result.parameters, expanded=1)
            with st.expander('Manual correction summary'):
                st.write({
                    'Manually reviewed': result.summary['manual_reviewed_count'],
                    'Manual outlines': len(result.manual_masks),
                    'Corrected centerlines': len(result.corrected_paths),
                    'Approved but ineligible': result.summary.get('manual_accepted_but_ineligible_count', 0),
                })
            st.download_button('Download measurable accepted fibers CSV',
                               csv_bytes(measurable),
                               'accepted_measurements.csv', 'text/csv')
            st.download_button('Download per-fiber review audit CSV', csv_bytes(per_fiber), 'fibers.csv', 'text/csv')
            boundary_log = boundary_exclusion_log(result)
            if not boundary_log.empty:
                with st.expander(f'Image boundary exclusions ({len(boundary_log)})'):
                    st.dataframe(boundary_log, hide_index=True)
                    st.download_button('Download boundary exclusion log', csv_bytes(boundary_log),
                                       'boundary_exclusions.csv', 'text/csv')
            length_log = length_exclusion_log(result)
            if not length_log.empty:
                with st.expander(f'Minimum length exclusions ({len(length_log)})'):
                    st.dataframe(length_log, hide_index=True)
                    st.download_button('Download minimum length exclusion log', csv_bytes(length_log),
                                       'length_exclusions.csv', 'text/csv')
            shape_log = morphology_log(result)
            if not shape_log.empty:
                with st.expander(f'Morphology exclusions and overrides ({len(shape_log)})'):
                    st.dataframe(shape_log, hide_index=True)
                    st.download_button('Download morphology quality log', csv_bytes(shape_log),
                                       'morphology_exclusions.csv', 'text/csv')
            verification_details = st.expander('Original image verification audit', key='verification-audit',
                                               on_change='rerun')
            if verification_details.open:
                with verification_details:
                    audit = verification_log(result)
                    st.dataframe(audit, hide_index=True)
                    st.download_button('Download original image verification log', csv_bytes(audit),
                                       'original_image_verification.csv', 'text/csv')
            if st.button('Prepare QC archive'):
                with st.spinner('Preparing QC archive…'):
                    st.session_state['archive'] = result_archive(result)
            if 'archive' in st.session_state:
                st.download_button('Download all QC outputs', st.session_state['archive'], 'analysis.zip', 'application/zip')
            with st.expander('Compare with ImageJ ground truth', expanded=False):
                manual = st.file_uploader('Optional ImageJ ground-truth CSV (match IDs explicitly)', type='csv')
                if manual:
                    report = comparison_report(result.table, pd.read_csv(manual))
                    st.subheader('ImageJ comparison')
                    st.json(report.counts)
                    st.caption('Errors use measurable accepted matched fibers with both measurements present, separately for length and diameter. Manual acceptance does not bypass incomplete-geometry exclusions. Bias = mean(automated − manual); MAE = mean absolute error, in µm. Empty statistics mean no usable pairs. Unmatched IDs describe coverage, not detection accuracy.')
                    st.dataframe(report.metrics, hide_index=True)
                    st.dataframe(report.rows, hide_index=True)
                    st.download_button('Download comparison', csv_bytes(report.rows), 'comparison.csv', 'text/csv')
                    st.download_button('Download error statistics', csv_bytes(report.metrics), 'comparison_statistics.csv', 'text/csv')
                    st.download_button('Download match counts', csv_bytes(pd.DataFrame([report.counts])), 'comparison_counts.csv', 'text/csv')
    except (ValueError, TypeError) as error:
        st.session_state.pop('archive', None)
        st.error(str(error))

if request is None and job is None:
    with review_stage:
        st.info('Run an analysis to start reviewing fibers.')
    with results_stage:
        st.info('Run an analysis to see measurements and export options.')

with results_stage, st.expander('Review ImageJ Excel workbook'):
    workbook = st.file_uploader('Bowlin measurement workbook', type='xlsx')
    if workbook:
        try:
            records = import_workbook(workbook.getvalue())
            st.caption('Numbered per-image measurements only; pooled copies excluded. Workbook units and length/diameter correspondence still need confirmation.')
            st.dataframe(workbook_summary(records), hide_index=True)
            st.dataframe(records, hide_index=True)
            st.download_button('Download normalized manual measurements', csv_bytes(records), 'manual_measurements.csv', 'text/csv')
            st.download_button('Download image mapping template', csv_bytes(image_manifest(records)), 'image_mapping.csv', 'text/csv')
            st.info('Fill the template with original filenames and calibration. Check manual ROI correspondence explicitly before comparing with automated IDs.')
        except ValueError as error:
            st.error(str(error))
