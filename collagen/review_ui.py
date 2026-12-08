"""Streamlit orchestration for persistent human review and experimental learning."""
import json
import sqlite3
import uuid

import numpy as np
import pandas as pd
import streamlit as st
from scipy.ndimage import label

from .editor import fiber_editor, editor_assets, editor_objects, image_url, label_sprite
from .export import csv_bytes
from .feedback import CENTERLINE_LOCK_ACTIONS, FeedbackStore, fingerprint, feedback_directory, image_identity
from .learning import retrain
from .mask_editing import CONNECTIVITY
from .review import ReviewSession
from .id_labels import fiber_id_layout
from .selection import select_baseline
from .quality import approval_block_details, reviewable_candidates
from .visualization import REVIEW_COLORS, REVIEW_OPACITY
from .reference_ui import reference_panel, reference_payload, save_reference_outline

WORKSPACE_COLORS = {**REVIEW_COLORS, 'automatic_rejected': (141, 152, 162),
                    'manual_rejected': (179, 80, 79), 'needs_review': (218, 170, 60)}


def request_review_selection(selected_key, request_key):
    """Mirror an explicit object-ID choice into the temporary canvas cursor."""
    st.session_state[request_key] = dict(token=uuid.uuid4().hex,
                                       fiber_id=st.session_state.get(selected_key))


def choose_review_object(widget_key, selected_key, request_key):
    selected = st.session_state.get(widget_key)
    if selected != st.session_state.get(selected_key):
        st.session_state[selected_key] = selected
        request_review_selection(selected_key, request_key)


def visible_review_objects(table, view_mode, guided=False):
    return [obj for obj in editor_objects(table)
            if not obj['locked_exclusion'] and (not guided or obj['guided_eligible'])
            and (view_mode == 'all'
                 or (view_mode == 'hide_auto' and obj['review_state'] != 'automatic_rejected')
                 or (view_mode == 'review' and obj['needs_review']))]


def next_review_object(table, selected=None, view_mode='all', *, hidden_states=(), hide_auto_exclusions=False):
    """Choose an unreviewed visible cursor target without changing decisions."""
    ids = sorted(obj['fiber_id'] for obj in visible_review_objects(table, view_mode, guided=True)
                 if obj['fiber_id'] != selected and obj['manual'] is None
                 and obj['review_state'] not in hidden_states
                 and not (hide_auto_exclusions and obj['morphology_excluded']))
    return next((fiber_id for fiber_id in ids if selected is not None and fiber_id > selected),
                ids[0] if ids else None)


def comparison_editor(result, review=None, image_name='', **kwargs):
    """Keep both views tied to the exact source used by this analysis."""
    assets = getattr(review,'editor_assets',None)
    if assets is None:
        assets = editor_assets(result)
        if review is not None:
            review.editor_assets = assets
    if result.id_labels is None:
        result.id_labels = fiber_id_layout(result.labels,result.table)
    sprites = getattr(review,'sprite_cache',{})
    for item in result.id_labels:
        if item['fiber_id'] not in sprites:
            sprites[item['fiber_id']] = label_sprite(result.labels,item)
    asset_key = (fingerprint(review.analysis_key, review._mask_signature) if review is not None else
                 fingerprint('baseline', image_identity(result.original), result.parameters))
    acknowledged = st.session_state.get('editor_assets_ack-' + asset_key, {})
    # Immutable layers are referenced after the browser acknowledges them. A
    # cache miss requests them again; no image files or datasets are exposed.
    payload = {} if acknowledged else assets
    known_sprites = set(acknowledged.get('sprites', ()))
    reviewable = reviewable_candidates(result.table)
    return fiber_editor(**payload, asset_key=asset_key, objects=editor_objects(result.table),
                        analysis_method=dict(segmentation=result.parameters.get('segmentation', {}),
                            smoothing_px=result.parameters.get('sigma_px', 0),
                            classifier=result.parameters.get('review', {}).get('active_model', 'baseline'),
                            verification_version=result.parameters.get('verification_version')),
                        review_colors=WORKSPACE_COLORS, review_opacity=REVIEW_OPACITY,
                        calibration=result.parameters['calibration_um_per_px'],
                        source_image=dict(name=image_name or getattr(review,'image_name',''),
                            sha256=result.parameters.get('source_sha256',''),
                            width=int(result.original.shape[1]),height=int(result.original.shape[0])),
                        review_progress=dict(total=int(reviewable.sum())),
                        id_sprites=[sprites[item['fiber_id']] for item in result.id_labels
                                    if sprites[item['fiber_id']]['sprite_key'] not in known_sprites],
                        fiber_id_labels=result.id_labels, **kwargs)


def segmentation_preview(review, event):
    if event.get('context') != review.context:
        raise ValueError('Select a fiber in the current image review.')
    parents, _, pieces, removed, changed = review.segmentation_draft(
        event.get('ids'), event.get('operations'), restore=event.get('restore') is True)

    def layer(piece):
        mask, (y, x, _, _) = piece
        rgba = np.full((*mask.shape, 4), 255, np.uint8)
        rgba[..., 3] = mask.astype(np.uint8) * 255
        return dict(x=x, y=y, image=image_url(rgba))

    return dict(token=event['token'], revision=review.revision, changed=bool(changed),
                ids=[obj['fiber_id'] for obj in parents], pieces=[layer(piece) for piece in pieces],
                disconnected=any(label(mask, CONNECTIVITY)[1] > 1 for mask, _ in pieces),
                removed=layer(removed) if removed is not None else None)


def correction_notice(row, label):
    message = f'Fiber {row.fiber_id} manually {label}.'
    if label == 'accepted':
        details = approval_block_details(row)
        if details['message']:
            message += ' Excluded from measurements. ' + details['message']
    return message


def reviewed_results(baseline, image_name, source_sha, filters=None, *, hide_auto_exclusions=False):
    try:
        cached = st.session_state.get('_active_review')
        store = (cached.store if cached is not None and cached.store.directory == feedback_directory()
                 else FeedbackStore())
        if (cached is None or cached.source_baseline is not baseline or cached.image_name != image_name
                or cached.store.path != store.path):
            review = ReviewSession(baseline, store, image_name, source_sha, filters=filters, render=False)
            st.session_state['_active_review'] = review
        else:
            review = cached
            review.set_filters(filters)
            if review.revision != store.revision:
                review.refresh()
    except (OSError, sqlite3.Error, ValueError) as error:
        st.error(f'Manual review storage is unavailable: {error}. Baseline analysis remains available. Set COLLAGEN_FEEDBACK_DIR to a writable folder to enable saved review.')
        if filters is not None:
            baseline = select_baseline(baseline,filters)
        comparison_editor(baseline, image_name=image_name, review_enabled=False, key='baseline-comparison', default=None,
                          hide_auto_exclusions=hide_auto_exclusions,
                          message='Baseline results; saved manual review is unavailable.')
        with st.expander('Analysis summary details'):
            st.json(baseline.summary)
        return baseline

    key = review.analysis_key
    notice_key, ack_key = 'review_notice-' + key, 'editor_ack-' + key
    policy_key = review.context.rsplit(':',1)[-1] if filters else ''
    policy_changed = st.session_state.get('review-policy-' + key) != policy_key
    st.session_state['review-policy-' + key] = policy_key
    if st.session_state.get('review_context') != review.context:
        st.session_state.pop('archive', None)
        st.session_state.pop('feedback_backup', None)
        st.session_state['review_context'] = review.context
    result = review.result
    selected_key, selection_key = 'review-object-' + key, 'review-selection-' + key
    pending_selection_key = 'review-next-selection-' + key
    if pending_selection_key in st.session_state:
        st.session_state[selected_key] = st.session_state.pop(pending_selection_key)
    guided = st.session_state.get('review-guided-' + key, True)
    view_mode = st.session_state.get('review-view-' + key, 'all')
    ids = ([obj['fiber_id'] for obj in visible_review_objects(result.table, view_mode)]
           if guided else [obj['fiber_id'] for obj in visible_review_objects(result.table, 'all', guided=False)])
    selected = st.session_state.get(selected_key)
    if selected_key not in st.session_state or (policy_changed and selected not in ids):
        st.session_state[selected_key] = next_review_object(result.table, view_mode=view_mode) if guided else None
        request_review_selection(selected_key, selection_key)
    workspace = st.container()
    role_locked = store.image_role(review.image_key)
    with st.expander('Dataset role and classifier'):
        role_columns=st.columns([1,2],vertical_alignment='center')
        with role_columns[0]:
            role = st.selectbox('Dataset role for this image', ['training', 'evaluation'],
                                index=1 if role_locked == 'evaluation' else 0, disabled=role_locked is not None,
                                format_func=lambda s: 'Training examples' if s == 'training' else 'Evaluation only — never used for fitting',
                                key='dataset-role-' + review.image_key)
        with role_columns[1]:
            st.caption('Choose before your first correction. The role is locked after saving a review. Reserve at least two independent images for evaluation and two for training; explicitly review both accepted and rejected objects in each group.')
        model_name = review.model['model_id'][:12] if review.model else 'baseline rules'
        st.caption(f'Object classifier: {model_name}. Original-image verification governs automatic measurement eligibility.')
        if result.parameters.get('retained_saved_segmentation'):
            st.caption('Using the saved candidate masks for this review. Current verification applies to those masks and your corrected paths.')
    edit_key = 'segmentation-preview-' + key
    if store.other_segmentation_analysis(review.image_key, key):
        workspace.warning('This image has saved mask edits under other detection settings. Those edits are preserved. '
                          'Restore the previous settings and run analysis to reopen them.')
    notice = st.session_state.get(notice_key, {})
    if notice.get('level') == 'warning':
        workspace.warning(notice['text'])
    client_key = 'review_client-' + key
    if client_key not in st.session_state:
        st.session_state[client_key] = uuid.uuid4().hex
    branch_key = 'review-branch-' + key
    branch_request = st.session_state.get(branch_key)
    branch_preview = branch_request[1] if branch_request and branch_request[0] == review.context else None
    with workspace:
        event = comparison_editor(result, review=review, context=review.context,
                             branch_preview=branch_preview,
                             segmentation_preview=st.session_state.get(edit_key), review_revision=review.revision,
                             client_key=st.session_state[client_key], policy_key=policy_key,
                             geometry_key=str(review._mask_signature),
                             hide_auto_exclusions=hide_auto_exclusions,
                             selection_request={**st.session_state.get(selection_key, {}),
                                                'fiber_id': st.session_state.get(selected_key)},
                             **reference_payload(review),
                             ack_token=st.session_state.get(ack_key),
                             ack_fiber_id=st.session_state.get('review-object-' + key),
                             event_ok=notice.get('level') == 'success', message=notice.get('text', ''),
                             key='fiber-editor-' + key, default=None)
    if event is not None and not isinstance(event, dict):
        st.warning('The editor returned an invalid event. Reload the image before editing.')
        event = None
    if event is not None and event.get('token') != st.session_state.get(ack_key):
        if isinstance(event, dict):
            st.session_state[ack_key] = event.get('token')
        try:
            action = event.get('action')
            asset_key = fingerprint(review.analysis_key, review._mask_signature)
            if event.get('action') != 'request_assets' and event.get('asset_key') == asset_key:
                known = event.get('known_sprites', [])
                valid = {sprite['sprite_key'] for sprite in review.sprite_cache.values()}
                st.session_state['editor_assets_ack-' + asset_key] = {
                    'sprites':[key for key in known if isinstance(key,str) and key in valid] if isinstance(known,list) else []}
            if event.get('action') == 'request_assets':
                if event.get('context') != review.context or not isinstance(event.get('token'),str):
                    raise ValueError('Refresh image layers on the current review.')
                st.session_state.pop('editor_assets_ack-' + asset_key, None)
                selected = None
            elif action == 'preview_segmentation':
                st.session_state[edit_key] = segmentation_preview(review, event)
                selected = None
            elif action in ('inspect_branch', 'preview_cleanup'):
                if event.get('context') != review.context or type(event.get('fiber_id')) is not int:
                    raise ValueError('Select a fiber in the current image review.')
                selected = event['fiber_id']
                preview = review.correction_preview(selected)
                if action == 'preview_cleanup':
                    preview['cleanup_sections'] = review.cleanup_preview(selected, event.get('cleanup_ratio'))
                st.session_state[branch_key] = (review.context, preview)
            elif event.get('action') == 'select':
                if event.get('context') != review.context:
                    raise ValueError('Select a fiber in the current image review.')
                selected = event.get('fiber_id')
                if selected is not None and (isinstance(selected, bool) or not isinstance(selected, int)
                        or selected not in {o['fiber_id'] for o in visible_review_objects(result.table, 'all')}):
                    raise ValueError('Select an active visible object.')
                st.session_state[selected_key] = selected
            elif event.get('action') == 'reference_outline':
                selected = save_reference_outline(review,event)
            else:
                selected = review.handle_event(event, role)
            if action == 'segmentation_edit' and selected:
                st.session_state.pop(edit_key, None)
                st.session_state.pop('archive', None)
                st.session_state[selected_key] = selected
            if action in ('branch_correction', 'restore_detection', *CENTERLINE_LOCK_ACTIONS) or (selected and
                    event.get('action') in ('undo', 'redo') and type(event.get('root_id')) is int):
                review.refresh()
                if event['action'] in ('undo', 'redo'):
                    root = event['root_id']
                    table = review.result.table
                    versions = table.loc[table['correction_root_id'].eq(root)] if 'correction_root_id' in table else table.iloc[:0]
                    selected = int(versions.fiber_id.iloc[0]) if not versions.empty else root
                st.session_state[selected_key] = selected
                st.session_state[branch_key] = (review.context, review.correction_preview(selected))
            elif selected and action in ('undo', 'redo') and event.get('guided') is True:
                # Restore the guided cursor in the same reply as the history
                # change, even if a verification run remounts the editor next.
                review.refresh()
                hidden = event.get('hidden_states', [])
                view = event.get('view_mode')
                st.session_state[selected_key] = next_review_object(
                    review.result.table, view_mode=view if view in ('all', 'hide_auto', 'review') else 'all',
                    hidden_states=hidden if isinstance(hidden, list) else (),
                    hide_auto_exclusions=hide_auto_exclusions)
                request_review_selection(selected_key, selection_key)
            if event.get('action') in ('toggle', 'accept', 'reject', 'outline'):
                target = event.get('next_fiber_id') if 'next_fiber_id' in event else int(selected)
                if target is not None and (isinstance(target, bool) or not isinstance(target, int)
                        or target not in set(result.table.fiber_id)):
                    target = int(selected)
                st.session_state[selected_key] = target
            if event.get('action') in ('select', 'accept', 'reject'):
                st.session_state['review-guided-' + key] = event.get('guided') is not False
                if event.get('view_mode') in ('all', 'hide_auto', 'review'):
                    st.session_state['review-view-' + key] = event['view_mode']
            message = ('Image layers restored.' if event.get('action') == 'request_assets' else
                       'Fiber selected for inspection.' if event.get('action') in ('select', 'inspect_branch') else
                       'Small branch preview ready.' if action == 'preview_cleanup' else
                       '' if action == 'preview_segmentation' else
                       'Segmentation saved. Review the new fibers before measurement.' if action == 'segmentation_edit' else
                       'Centerline locked.' if action == 'lock_centerline' else
                       'Centerline unlocked. Saved corrections are still protected.' if action == 'unlock_centerline' else
                       'Independent reference saved; predictions and measurements unchanged.' if event.get('action') == 'reference_outline' else
                       'Original detection restored.' if event.get('action') == 'restore_detection' else
                       f'Saved correction {"undone" if event["action"] == "undo" else "redone"}.'
                       if selected and event.get('action') in ('undo', 'redo') else
                       'Correction saved.' if selected else 'No matching correction to undo or redo.')
            if selected and event.get('action') in ('toggle', 'accept', 'reject'):
                row = result.table.loc[result.table.fiber_id.eq(selected)].iloc[0]
                action = event['action']
                label = 'rejected' if action == 'reject' or (action == 'toggle' and row.review_approved) else 'accepted'
                message = correction_notice(row, label)
            st.session_state[notice_key] = dict(level='success', text=message)
        except (ValueError, sqlite3.Error, OSError) as error:
            st.session_state[notice_key] = dict(level='warning', text=str(error))
        st.rerun()

    with st.expander('Analysis summary details', key='review-summary-open', on_change='rerun'):
        st.json(result.summary)
        st.caption(f"Automatically excluded below minimum fiber length: {result.summary['length_excluded_count']}")
        st.caption(f"Automatically excluded by morphology: {result.summary['morphology_excluded_count']}")
        st.caption(f"Automatically excluded for image boundary contact: {result.summary['boundary_excluded_count']}")
        st.caption(f"Original image verification · {result.summary['verification_excluded_count']} automatically excluded · "
                   f"{result.summary['verification_pending_count']} awaiting review")
        st.caption(f"Green: {result.summary['review_approved_count']} approved masks · Measured fibers: {result.summary['accepted_measurement_count']}. Green approval and measurement eligibility are separate. CSV review_approved records the highlight; included_in_measurement_statistics records numerical inclusion. Detections and raw measurements are retained.")
        st.caption('Black ID labels identify only measurable accepted fibers and match fiber_id in the CSV opened in Excel. Zoom for dense areas, or hide IDs to inspect boundaries. Click the colored fiber itself to change its review decision.')
        if result.summary.get('manual_accepted_but_ineligible_count',0):
            st.warning('Some green approved masks are excluded from measurements. Inspect their exclusion reasons, adjust the selection thresholds, or outline a separated fiber. Approval does not create missing length or diameter values; these objects stay out of measured counts and statistics.')
        if result.summary['accepted_pending_measurement_count']:
            st.warning('Some accepted objects cannot provide reliable complete measurements. Their original QC flags are retained. Outline a separated individual fiber if appropriate; accepting a merged or truncated object does not reconstruct its missing centerline.')

    with st.expander('Review by object ID and save confirmations', key='review-object-open', on_change='rerun'):
        st.caption('Left-click the analysis image to accept and right-click to reject. Shift-click or use Object ID to inspect before deciding. A/R classifies the selected fiber, N advances, Ctrl+Z undoes and Ctrl+Y redoes.')
        if st.session_state.get(selected_key) is not None and st.session_state.get(selected_key) not in ids:
            st.session_state[selected_key] = None
        selected = st.session_state.get(selected_key)
        # Keep the cursor independent of Streamlit widget rehydration. A fresh
        # selector after a background run starts at the current saved cursor.
        widget_key = f'{selected_key}-control-{selected}'
        selected = st.selectbox('Object ID', ids, index=ids.index(selected) if selected is not None else None,
                                key=widget_key, disabled=not ids, on_change=choose_review_object,
                                args=(widget_key, selected_key, selection_key))
        st.caption('Use these buttons to confirm an already correct decision as a reviewed training/evaluation example. A click toggle also saves a reviewed example. Each object is one detected mask; connected fibers may share a mask until individually outlined.')
        st.caption('A blue outline marks the selected mask. Guided review advances to the next unreviewed object after a toolbar or keyboard decision. A direct mouse decision keeps the clicked mask selected.')
        if selected is not None:
            selected_row = result.table.loc[result.table.fiber_id.eq(selected)].iloc[0]
            if selected_row.get('morphology_excluded'):
                st.caption('Mark accepted records a morphology override. Measurement eligibility still requires usable geometry and the other configured gates.')
            if selected_row.verification_reviewable and selected_row.verification_pending:
                st.caption('Compare the original pixels and the detected trace before marking this fiber accepted.')
        columns = st.columns(4)
        accept = columns[0].button('Mark accepted', disabled=selected is None)
        reject = columns[1].button('Mark rejected', disabled=selected is None)
        undo = columns[2].button('Undo last correction')
        redo = columns[3].button('Redo last correction')
        if accept or reject or undo or redo:
            try:
                if undo or redo:
                    changed = getattr(store,'undo' if undo else 'redo')(key, review.revision)
                    if changed and st.session_state.get('review-guided-' + key, True):
                        review.refresh()
                        target = next_review_object(review.result.table, view_mode=st.session_state.get('review-view-' + key, 'all'))
                        st.session_state[pending_selection_key] = target
                        st.session_state[selection_key] = dict(token=uuid.uuid4().hex, fiber_id=target)
                else:
                    changed = review.correct(int(selected), 'accepted' if accept else 'rejected', role)
                    target = (next_review_object(result.table, int(selected), st.session_state.get('review-view-' + key, 'all'))
                              if st.session_state.get('review-guided-' + key, True) else int(selected))
                    st.session_state[pending_selection_key] = target
                    st.session_state[selection_key] = dict(token=uuid.uuid4().hex, fiber_id=target)
                message='Review history updated.' if changed else 'Nothing to undo or redo.'
                if accept or reject:
                    row=result.table.loc[result.table.fiber_id.eq(selected)].iloc[0]
                    message = correction_notice(row, 'accepted' if accept else 'rejected')
                st.session_state[notice_key] = dict(level='success', text=message)
            except (ValueError, sqlite3.Error, OSError) as error:
                st.session_state[notice_key] = dict(level='warning', text=str(error))
            st.rerun()
        st.caption(f'Saved locally: {store.path}. Re-upload the same original with the same analysis settings to restore its corrections; calibration changes reuse them.')

    panel = st.expander('Feedback learning, model evaluation and backups', expanded=False,
                        key='feedback_learning', on_change='rerun')
    if panel.open:
        with panel:
            _, samples = store.training_snapshot()
            counts = {role: dict(images=len({s['image_key'] for s in samples if s['role'] == role}),
                                 accepted=sum(s['role'] == role and s['label'] == 'accepted' for s in samples),
                                 rejected=sum(s['role'] == role and s['label'] == 'rejected' for s in samples))
                      for role in ('training', 'evaluation')}
            st.json(counts)
            st.caption('Experimental object classification only: segmentation and geometry stay unchanged. Each role needs two images from at least two independent specimen/acquisition groups and at least five accepted and five rejected examples. Record verified group IDs under Scientific validation first. Final-test image labels are automatically excluded from these counts, fitting and repeated promotion decisions. A candidate must improve balanced accuracy by at least one percentage point without lower accepted precision against both comparators. Selected corrections are biased; passing this gate is not scientific validation or missed-fiber detection performance.')
            if st.button('Retrain Model Using Corrections'):
                try:
                    with st.spinner('Training and evaluating reviewed objects…'):
                        _, report = retrain(store)
                    st.session_state[notice_key] = dict(level='success' if report['promoted'] else 'info', text=report['reason'])
                except (ValueError, sqlite3.Error, OSError) as error:
                    st.session_state[notice_key] = dict(level='warning', text=str(error))
                st.rerun()
            models = store.models()
            if models:
                st.json(models[0]['report'])
                active=store.active_model()
                if active:
                    st.download_button('Download active classifier checkpoint',json.dumps(active,indent=2,allow_nan=False),
                                       'classifier-'+active['model_id']+'.json','application/json')
                approved = [m for m in models if m['approved']]
                if approved:
                    previous = st.selectbox('Preserved approved model', [m['model_id'] for m in approved],
                                            format_func=lambda s: s[:12])
                    if st.button('Restore selected approved model'):
                        store.activate(previous)
                        st.rerun()
            if review.model and st.button('Use baseline classifier'):
                store.activate()
                st.rerun()
            history = pd.DataFrame(store.history(key))
            if not history.empty:
                st.dataframe(history, hide_index=True)
                st.download_button('Download correction history CSV', csv_bytes(history), 'correction_history.csv', 'text/csv')
            st.caption('The database backup contains original images, masks, current labels, Undo history, model versions and training/evaluation membership. Keep it outside the application folder when updating the program.')
            if st.button('Prepare feedback backup'):
                st.session_state['feedback_backup'] = store.backup()
            if 'feedback_backup' in st.session_state:
                st.download_button('Download feedback database backup', st.session_state['feedback_backup'],
                                   'collagen-feedback.sqlite3', 'application/octet-stream')
    reference_panel(review)
    return result
