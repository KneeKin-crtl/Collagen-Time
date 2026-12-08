"""Manual/model decisions layered over immutable baseline segmentation and geometry."""
from contextlib import nullcontext
import json
import uuid

import cv2
import numpy as np
import pandas as pd
from scipy.ndimage import find_objects

from .exclusions import (BOUNDARY_REASON, LENGTH_REASON, MINIMUM_FIBER_LENGTH_NM,
                         automatic_exclusion_rows, below_minimum_length, boundary_metadata,
                         boundary_rows, overlap_pixels)
from .feedback import fingerprint, image_identity, pack_mask, unpack_mask
from .mask_editing import build_draft, cropped
from .geometry import measure, path_graph, skeleton_graph
from .branches import (DEFAULT_CLEANUP_RATIO, assess_branches, centerline_sections,
                       cleanup_ratio, remove_sections)
from .morphology import DEFAULTS, FIELDS, exclusion_reasons, shape_features
from .learning import object_features, predict
from .pipeline import Analysis, DETECTION_FIELDS, DISTANCE_FIELDS, analyze_pixels, calibrate_analysis
from .segmentation import ThresholdSegmenter
from .preprocessing import normalize
from .quality import classify, counted_candidates, review_states, reviewable_candidates
from .visualization import COUNTED_COLOR, EXCLUDED_COLOR
from .id_labels import fiber_id_layout, fiber_id_layer, composite_id_layer
from .selection import apply_selection
from .verification import (FIELDS as VERIFICATION_FIELDS, VERIFICATION_VERSION, VerificationSettings,
                           current_evidence, verification_counts, verification_gate, verify_candidates, with_evidence)

PIXEL_SETTINGS = ('segmentation', 'sigma_px', 'min_area_px', 'endpoint_exclusion_px',
                  'exclusion_regions_xyxy', 'exclusion_policy')


def review_parameters(baseline):
    settings = {k: baseline.parameters[k] for k in PIXEL_SETTINGS}
    margin = baseline.parameters.get('boundary_margin_px', 0)
    if margin:
        settings['boundary_margin_px'] = margin
    if not baseline.parameters.get('exclude_boundary', True):
        settings['exclude_boundary'] = False
    if baseline.parameters.get('restored_boundary_pixels'):
        settings['preserve_boundary_components'] = True
    return settings


def reopen_saved_closing(baseline, store, image_key, image_name):
    params = baseline.parameters
    segmentation = params['segmentation']
    if not segmentation.get('preserve_open_gaps'):
        return baseline
    previous = {name: value for name, value in segmentation.items() if name != 'preserve_open_gaps'}
    if not store.has_review_for_settings(image_key, {**review_parameters(baseline), 'segmentation': previous}):
        return baseline
    # Rebuild the pre-upgrade candidate masks for this saved analysis. Never
    # move a label or correction onto a different mask that reuses its ID.
    pixels = analyze_pixels(baseline.original, image_name, ThresholdSegmenter(**previous, preserve_open_gaps=False),
                            params['sigma_px'], params['min_area_px'], params['endpoint_exclusion_px'],
                            params['exclusion_regions_xyxy'], params.get('boundary_margin_px', 0),
                            exclude_boundary=params.get('exclude_boundary', True))
    replay = calibrate_analysis(pixels, params['calibration_um_per_px'], render=False,
                                min_length_nm=params.get('minimum_fiber_length_nm', MINIMUM_FIBER_LENGTH_NM),
                                verification=VerificationSettings(**params.get('verification_settings', {})))
    replay.parameters = {**params, **replay.parameters, 'retained_saved_segmentation': True}
    return replay


def masks_overlap(a, b):
    ay, ax, ah, aw = a['bbox']
    by, bx, bh, bw = b['bbox']
    y0, x0, y1, x1 = max(ay, by), max(ax, bx), min(ah, bh), min(aw, bw)
    if y0 >= y1 or x0 >= x1:
        return False
    am, bm = unpack_mask(a['mask'], a['bbox']), unpack_mask(b['mask'], b['bbox'])
    return bool(np.any(am[y0-ay:y1-ay, x0-ax:x1-ax] & bm[y0-by:y1-by, x0-bx:x1-bx]))


def polygon_mask(points, shape):
    points = np.asarray(points, float)
    height, width = shape[:2]
    if (points.ndim != 2 or points.shape[1] != 2 or not 3 <= len(points) <= 512
            or not np.isfinite(points).all()):
        raise ValueError('Draw a simple outline with 3–512 vertices.')
    if (np.any(points < 0) or np.any(points[:, 0] >= width) or np.any(points[:, 1] >= height)):
        raise ValueError('Outline vertices must be inside the original image.')
    points = np.rint(points).astype(np.int32)
    points[:, 0] = np.minimum(points[:, 0], width - 1)
    points[:, 1] = np.minimum(points[:, 1], height - 1)
    if len(np.unique(points, axis=0)) != len(points):
        raise ValueError('Outline vertices must be distinct; do not repeat the first vertex.')

    def intersects(a, b, c, d):
        def cross(p, q, r):
            return int(q[0]-p[0])*int(r[1]-p[1]) - int(q[1]-p[1])*int(r[0]-p[0])
        s1, s2, s3, s4 = cross(a,b,c), cross(a,b,d), cross(c,d,a), cross(c,d,b)
        return (s1*s2 <= 0 and s3*s4 <= 0
                and max(min(a[0],b[0]),min(c[0],d[0])) <= min(max(a[0],b[0]),max(c[0],d[0]))
                and max(min(a[1],b[1]),min(c[1],d[1])) <= min(max(a[1],b[1]),max(c[1],d[1])))

    n = len(points)
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            if intersects(points[i], points[(i+1)%n], points[j], points[(j+1)%n]):
                raise ValueError('The outline crosses itself. Clear it and trace one fiber boundary.')
    if abs(cv2.contourArea(points)) < 1:
        raise ValueError('The outline must enclose a nonzero area.')
    x0, y0 = points.min(axis=0)
    x1, y1 = points.max(axis=0) + 1
    mask = np.zeros((y1-y0, x1-x0), np.uint8)
    cv2.fillPoly(mask, [points - (x0, y0)], 1)
    return mask.astype(bool), (int(y0), int(x0), int(y1), int(x1))


class ReviewSession:
    def __init__(self, baseline, store, image_name, source_sha='', filters=None, render=True, *, progress=None):
        if progress:
            progress.check()
        self.source_baseline = baseline
        self.image_key = image_identity(baseline.original)
        baseline = reopen_saved_closing(baseline, store, self.image_key, image_name)
        self.baseline, self.store, self.image_name = baseline, store, image_name
        self.filters, self.render = filters, render
        self._mask_signature, self._label_cache = None, {}
        self._verification_key, self._verification_evidence = None, {}
        parameters = review_parameters(baseline)
        boundary_ids = baseline.table.loc[boundary_rows(baseline.table), 'fiber_id']
        self.boundary_mask = np.isin(baseline.labels, boundary_ids)
        self.detected_shape = baseline.table.set_index('fiber_id').reindex(columns=[*FIELDS, *DETECTION_FIELDS]).to_dict('index')
        slices = find_objects(baseline.labels)
        mask_signatures = {}
        for fiber_id in baseline.table.fiber_id:
            if progress:
                progress.check()
            ys, xs = slices[fiber_id - 1]
            bbox = (ys.start, xs.start, ys.stop, xs.stop)
            pixels = np.packbits((baseline.labels[ys, xs] == fiber_id).ravel()).tobytes()
            mask_signatures[int(fiber_id)] = fingerprint(bbox, pixels)
        self.analysis_key = fingerprint(self.image_key, parameters)
        if not store.has_analysis(self.analysis_key):
            self.register(parameters, source_sha, slices, progress=progress)
        if store.detected_mask_signatures(self.analysis_key) != mask_signatures:
            # Keep existing review keys for matching masks. A reprocessed mask
            # can have a recycled fiber ID even with the same detector settings.
            parameters['detected_mask_signature'] = fingerprint(mask_signatures)
            self.analysis_key = fingerprint(self.image_key, parameters)
            if not store.has_analysis(self.analysis_key):
                self.register(parameters, source_sha, slices, progress=progress)
        self.refresh(progress=progress)

    def register(self, parameters, source_sha, slices, *, progress=None):
        b = self.baseline
        gray = normalize(b.original)
        calibration = b.parameters['calibration_um_per_px']
        objects = []
        for row in b.table.to_dict('records'):
            if progress:
                progress.check()
            fiber_id = int(row['fiber_id'])
            ys, xs = slices[fiber_id - 1]
            bbox = (ys.start, xs.start, ys.stop, xs.stop)
            mask = b.labels[ys, xs] == fiber_id
            measurement = {k: v for k, v in row.items() if k != 'calibration_um_per_px'}
            measurement['review_status'] = measurement.pop('baseline_review_status', row['review_status'])
            for name in ('length_excluded', 'morphology_excluded', 'morphology_reason',
                         'verification_excluded', 'verification_pending', 'verification_gate_status',
                         'verification_gate_reason', *VERIFICATION_FIELDS):
                measurement.pop(name, None)
            for name in DISTANCE_FIELDS:
                measurement[name + '_px'] = measurement.pop(name + '_um') / calibration
            yy, xx = np.nonzero(mask)
            measurement.update(centroid_x=float(xx.mean() + xs.start), centroid_y=float(yy.mean() + ys.start))
            mask_key = fingerprint(self.image_key, bbox, pack_mask(mask))
            objects.append(dict(object_key=fingerprint(self.analysis_key, mask_key), mask_key=mask_key,
                                fiber_id=fiber_id, kind='detected', bbox=bbox, mask=mask,
                                features=object_features(mask, gray[ys, xs], measurement),
                                original_classification='accepted' if measurement['review_status'] == 'accepted' else 'rejected',
                                measurement=measurement))
        active = self.store.active_model()
        if active and objects:
            decisions = predict(active['payload'], [o['features'] for o in objects])
            for obj, accepted in zip(objects, decisions):
                obj.update(original_classification='accepted' if accepted else 'rejected',
                           original_model_id=active['model_id'])
        if progress:
            progress.check()
        self.store.register(self.analysis_key, self.image_key, self.image_name, source_sha,
                            b.original, parameters, objects)

    def refresh(self, *, progress=None):
        # If another session changes the store while loading, don't issue actions
        # against a mixed snapshot; a later click will also check this revision.
        for _ in range(3):
            before = self.store.revision
            stored = self.store.objects(self.analysis_key)
            active = [obj for obj in stored if obj['active']]
            revisions = {obj['measurement']['correction_root_id']: obj for obj in active
                         if 'correction_root_id' in obj['measurement']}
            self.replaced_roots = {root for root, obj in revisions.items() if not obj['measurement'].get('_restore_detection')}
            self.replaced_roots.update(obj['fiber_id'] for obj in stored if not obj['active'] and obj['kind'] == 'detected')
            self.stored_objects = stored
            self.objects = [obj for obj in active if obj['fiber_id'] not in self.replaced_roots
                            and ('correction_root_id' not in obj['measurement']
                                 or obj is revisions[obj['measurement']['correction_root_id']]
                                 and not obj['measurement'].get('_restore_detection'))]
            roots = {obj['measurement'].get('correction_root_id') for obj in stored}
            roots.update(fid for obj in stored for fid in obj['measurement'].get('_segmentation_sources', []))
            self.branch_history = [obj for obj in stored if 'correction_root_id' in obj['measurement']
                                   or '_segmentation_roots' in obj['measurement'] or obj['fiber_id'] in roots]
            self.model = self.store.active_model()
            if before == self.store.revision:
                self.revision = before
                self.result = self.build_result(progress=progress)
                return
        raise ValueError('The review is changing in another session. Refresh and try again.')

    @property
    def context(self):
        policy = (':' + fingerprint(VERIFICATION_VERSION, self.filters.parameters(), self.baseline.parameters['calibration_um_per_px'])[:16]
                  if self.filters is not None else '')
        return f'{self.analysis_key}:{self.revision}{policy}'

    @property
    def minimum_length_um(self):
        return (self.filters.min_length_um if self.filters is not None else
                self.baseline.parameters.get('minimum_fiber_length_nm', MINIMUM_FIBER_LENGTH_NM) / 1000)

    def set_filters(self, filters):
        if self.filters != filters:
            self.filters = filters
            self.result = self.build_result()

    def build_result(self, *, progress=None):
        b = self.baseline
        calibration = b.parameters['calibration_um_per_px']
        decisions = (predict(self.model['payload'], [o['features'] for o in self.objects])
                     if self.model and self.objects else None)
        rows = []
        margin = b.parameters.get('boundary_margin_px', 0)
        boundary_enabled = b.parameters.get('exclude_boundary', True)
        for index, obj in enumerate(self.objects):
            if progress:
                progress.check()
            row = dict(obj['measurement'])
            row.update(self.detected_shape.get(obj['fiber_id'], {}))
            row.update(boundary_metadata(obj['bbox'], b.original.shape, margin, enabled=boundary_enabled))
            boundary = row['boundary_excluded']
            if obj['kind'] == 'manual' and not boundary and '_segmentation_roots' not in row:
                y0, x0, y1, x1 = obj['bbox']
                boundary = bool(np.any(self.boundary_mask[y0:y1, x0:x1] & unpack_mask(obj['mask'], obj['bbox'])))
            if boundary:
                flags = list(filter(None, row.get('qc_flags', '').split(';')))
                flag = ('border_truncated' if row['border_touch'] else
                        'within_boundary_margin' if row['boundary_sides'] else 'overlaps_boundary_exclusion')
                if flag not in flags:
                    flags.append(flag)
                row.update(boundary_excluded=True, length_px=None, mean_diameter_px=None,
                           diameter_sd_px=None, diameter_samples=0, endpoints='[]', diameter_method='',
                           review_status='review_required', qc_flags=';'.join(flags))
            baseline_class = 'accepted' if row['review_status'] == 'accepted' else 'rejected'
            automatic = ('accepted' if decisions[index] else 'rejected') if decisions is not None else baseline_class
            manual = obj['manual_classification']
            source = 'manual' if manual else 'model' if self.model else 'baseline'
            if boundary:
                manual, automatic, source = None, 'rejected', 'boundary_exclusion'
            row.setdefault('manual_branch_correction', False)
            row['centerline_locked'] = bool(obj['centerline_locked'])
            row['centerline_source'] = ('manual_correction' if '_centerline_paths_xy' in row else
                                        'legacy_correction' if row['manual_branch_correction'] else
                                        'manual_outline' if obj['kind'] == 'manual' else 'automatic_detection')
            pending_correction = (row['manual_branch_correction'] or row.get('manual_segmentation_edit')) and manual is None
            decision = 'rejected' if pending_correction else manual or automatic
            row.update(image_id=self.image_name, fiber_id=obj['fiber_id'],
                       review_status='accepted' if decision == 'accepted' else 'review_required',
                       baseline_review_status=row['review_status'],
                       classification=decision, baseline_classification=baseline_class,
                       original_classification=obj['original_classification'],
                       original_model_version=obj['original_model_id'], automatic_classification=automatic,
                       manual_classification=manual,
                       decision_source=source,
                       model_version=self.model['model_id'] if self.model else 'baseline',
                       object_key=obj['object_key'], object_source=obj['kind'], analysis_key=self.analysis_key,
                       bbox_xyxy=json.dumps([obj['bbox'][1],obj['bbox'][0],obj['bbox'][3],obj['bbox'][2]]),
                       last_correction_id=obj['state_event'], used_for_training=bool(obj['used_for_training']),
                       used_for_evaluation=bool(obj['used_for_evaluation']))
            for name in DISTANCE_FIELDS:
                value = row.pop(name + '_px')
                row[name + '_um'] = float(value) * calibration if value is not None else np.nan
            row['calibration_um_per_px'] = calibration
            rows.append(row)
        by_id = {r['fiber_id']: r for r in rows}
        manuals = [o for o in self.objects if o['kind'] == 'manual']
        visible_manuals = [o for o in manuals if not by_id[o['fiber_id']]['boundary_excluded']
                           or '_segmentation_roots' in o['measurement']]
        overlaps = {}
        for obj in self.objects:
            if progress:
                progress.check()
            # An outline replaces only its own pixels in the review layer. The
            # intersected original is retained for audit and cannot double count.
            fid = obj['fiber_id']
            row = by_id[fid]
            if row['boundary_excluded']:
                continue
            newer = {other['fiber_id'] for other in visible_manuals
                     if other['fiber_id'] > fid and masks_overlap(obj, other)}
            if newer:
                overlaps.setdefault(fid, set()).update(newer)
                for other_id in newer:
                    overlaps.setdefault(other_id, set()).add(fid)
                row.update(classification='rejected', review_status='review_required', decision_source='manual_outline')
                row['qc_flags'] = ';'.join(filter(None, [row['qc_flags'], 'superseded_by_manual_outline']))
        signature = (tuple(sorted(self.replaced_roots)), tuple((o['fiber_id'], o['mask_key']) for o in visible_manuals))
        if signature != self._mask_signature:
            self._labels = b.labels.copy() if visible_manuals or self.replaced_roots else b.labels
            if self.replaced_roots:
                self._labels[np.isin(self._labels, list(self.replaced_roots))] = 0
            for obj in visible_manuals:
                y0,x0,y1,x1 = obj['bbox']
                self._labels[y0:y1,x0:x1][unpack_mask(obj['mask'], obj['bbox'])] = obj['fiber_id']
            self._mask_signature, self._label_cache = signature, {}
            self._visible = set(np.unique(self._labels)) - {0}
            self.editor_assets = None
            self.sprite_cache = {}
        labels = self._labels
        visible = self._visible
        manual_masks = [(o['fiber_id'], o['bbox'], unpack_mask(o['mask'], o['bbox'])) for o in manuals]
        centerlines = dict(b.centerlines)
        diameter_points = dict(b.diameter_points)
        corrected_paths = {}
        for obj in visible_manuals:
            measurement, fid = obj['measurement'], obj['fiber_id']
            centerlines[fid] = np.asarray(measurement['_centerline_xy'], np.int32).reshape(-1, 2)[:, ::-1]
            if '_centerline_paths_xy' in measurement:
                corrected_paths[fid] = [np.asarray(path, np.int32)[:, ::-1]
                                        for path in measurement['_centerline_paths_xy']]
            if '_diameter_points_xy' in measurement:
                diameter_points[fid] = np.asarray(measurement['_diameter_points_xy'], np.int32).reshape(-1, 2)[:, ::-1]
        for row in rows:
            row['visible_in_overlay'] = row['fiber_id'] in visible
            finite = all(np.isfinite(row[name]) and row[name] > 0 for name in ('length_um', 'mean_diameter_um'))
            row['measurement_status'] = ('unavailable' if not finite else 'partial_or_flagged'
                                         if row['boundary_excluded'] or row['crossing_merge'] or row['excluded_region'] else 'measurable')
            row['included_in_measurement_statistics'] = row['classification'] == 'accepted' and row['measurement_status'] == 'measurable'
            row.pop('_centerline_xy', None)
            row.pop('_diameter_points_xy', None)
            row.pop('_centerline_paths_xy', None)
        table = pd.DataFrame(rows) if rows else self.empty_table()
        settings = (self.filters.verification if self.filters is not None else
                    VerificationSettings(**b.parameters.get('verification_settings', {})))
        verification_key = (signature, tuple(obj['fiber_id'] for obj in manuals), settings, VERIFICATION_VERSION)
        if verification_key != self._verification_key:
            if not manuals and current_evidence(b, settings):
                self._verification_evidence = b.table.set_index('fiber_id')[list(VERIFICATION_FIELDS)].to_dict('index')
            else:
                with progress.time_part('Original-image verification') if progress else nullcontext():
                    self._verification_evidence = verify_candidates(
                        b.original, labels, table, centerlines, settings,
                        bright=b.parameters['segmentation'].get('bright', False), overlaps=overlaps,
                        base_labels=b.labels, outlines={fid: (bbox, mask) for fid, bbox, mask in manual_masks},
                        corrected_paths=corrected_paths, progress=progress)
            self._verification_key = verification_key
        table = with_evidence(table, self._verification_evidence)
        if progress:
            progress.image_layer(labels, 'labels', len(visible))
            progress.begin('classify')
        if self.filters is not None:
            table = apply_selection(table, self.filters, progress=progress)
        else:
            table['length_excluded'] = below_minimum_length(table.length_um.to_numpy(dtype=float),
                                                          self.minimum_length_um)
            table['morphology_reason'] = [';'.join(exclusion_reasons(row, DEFAULTS)) if not row['boundary_excluded'] else ''
                                          for row in table.to_dict('records')]
            override = table.manual_classification.eq('accepted') & table.included_in_measurement_statistics
            table['morphology_excluded'] = table.morphology_reason.ne('') & ~override
            gates = [verification_gate(row, enabled=settings.enabled) for row in table.to_dict('records')]
            status = pd.Series([gate[0] for gate in gates], index=table.index, dtype=str)
            evidence_measurable = pd.Series([gate[1] for gate in gates], index=table.index, dtype=bool)
            table['verification_gate_status'] = status
            table['verification_gate_reason'] = ['' if gate[0] == 'high' else gate[2] for gate in gates]
            table['verification_excluded'] = status.eq('low')
            excluded = automatic_exclusion_rows(table)
            table['verification_reviewable'] = (status.isin(('intermediate', 'unavailable'))
                & table.measurement_status.eq('measurable') & table.automatic_classification.eq('accepted') & ~excluded)
            table['verification_pending'] = table.verification_reviewable & table.manual_classification.isna()
            table['manual_accept_eligible'] = (table.measurement_status.eq('measurable') & evidence_measurable
                                               & ~table.length_excluded)
            ineligible = excluded | ~evidence_measurable | (status.ne('high') & table.manual_classification.isna())
            branch_edited = (table.get('manual_branch_correction', pd.Series(False, index=table.index)).eq(True)
                             | table.get('manual_segmentation_edit', pd.Series(False, index=table.index)).eq(True))
            table['automatic_decision'] = np.select(
                [excluded, table.measurement_status.ne('measurable') | status.ne('high')
                 | branch_edited],
                ['rejected', 'requires_review'], default=table.automatic_classification)
            table.loc[ineligible, 'review_status'] = 'review_required'
            table.loc[ineligible & (table.manual_classification.ne('accepted') | excluded), 'classification'] = 'rejected'
            table.loc[ineligible, 'included_in_measurement_statistics'] = False
        if progress:
            progress.begin('prepare')
        table['review_state'] = review_states(table)
        table['review_approved'] = table.review_state.isin(('automatic_accepted', 'manual_accepted'))
        table['effective_classification'] = np.select(
            [table.review_approved, table.review_state.eq('needs_review')], ['accepted', 'requires_review'], default='rejected')
        table['manual_reviewed'] = table.manual_classification.notna() & reviewable_candidates(table)
        accepted = table.classification.eq('accepted')
        measured = table[counted_candidates(table)]
        visible_table = table[table.visible_in_overlay]
        summary = dict(candidate_count=len(table), accepted_count=int(accepted.sum()),
                       accepted_isolated_count=len(measured), accepted_measurement_count=len(measured),
                       accepted_pending_measurement_count=int(accepted.sum())-len(measured),
                       review_required_count=int((~accepted).sum()),
                       morphology_excluded_count=int(table.morphology_excluded.sum()),
                       length_excluded_count=int(table.length_excluded.sum()),
                       boundary_excluded_count=int(boundary_rows(table).sum()),
                       excluded_region_count=int(table.excluded_region.sum()),
                       **verification_counts(table),
                       manual_reviewed_count=int(table.manual_reviewed.sum()),
                       manual_added_count=len(manuals),
                       review_approved_count=int(table.review_approved.sum()),
                       rejected_count=int(visible_table.effective_classification.eq('rejected').sum()),
                       remaining_review_count=int(visible_table.effective_classification.eq('requires_review').sum()),
                       accepted_mean_length_um=float(measured.length_um.mean()),
                       accepted_mean_diameter_um=float(measured.mean_diameter_um.mean()))
        if self.filters is not None:
            summary['accepted_isolated_count'] = int((~measured.border_touch.astype(bool)).sum())
            summary['manual_accepted_but_ineligible_count'] = int((table.manual_classification.eq('accepted')
                & ~table.included_in_measurement_statistics.astype(bool) & ~automatic_exclusion_rows(table)).sum())
            summary['selection_categories'] = {name: int(table.selection_category.eq(name).sum())
                                               for name in ('accepted','rejected','out_of_range','too_small','ambiguous','noise')}
        if self.render:
            id_labels = fiber_id_layout(labels, table)
            annotation = composite_id_layer(self.annotate(table, visible_manuals), fiber_id_layer(labels, id_labels))
        else:
            selected = set(measured.fiber_id)
            missing = selected - self._label_cache.keys()
            if missing:
                additions = fiber_id_layout(labels, table[table.fiber_id.isin(missing)],
                                            reserved=self._label_cache.values())
                self._label_cache.update((item['fiber_id'], item) for item in additions)
            id_labels = [self._label_cache[i] for i in sorted(selected)]
            annotation = None
        parameters = {**b.parameters, 'minimum_fiber_length_nm': self.minimum_length_um * 1000,
                      'verification_version':VERIFICATION_VERSION,
                      'verification_settings':settings.parameters(),
                      'review': dict(analysis_key=self.analysis_key, image_key=self.image_key,
                      revision=self.revision, active_model=self.model['model_id'] if self.model else 'baseline',
                      history_event_ids=[int(o['state_event']) for o in self.objects if o['state_event']],
                      measurement_policy='Accepted objects with complete simple centerlines and reliable width; border/crossing/excluded-region objects stay out of measurement aggregates.',
                      dataset_role=self.store.image_role(self.image_key))}
        parameters['review']['highlight_policy']='Green masks follow saved review approval; measurement counts and ID callouts use included_in_measurement_statistics.'
        if self.filters is not None:
            parameters['selection_filters'] = self.filters.parameters()
            parameters['review']['measurement_policy'] = ('Only selected measurable fibers; configurable mean-width, '
                'length, physical area, border, original-image evidence and research-range gates. '
                'Prior manual approvals are retained in history if eligibility changes.')
        edited_masks = any(o['measurement'].get('manual_segmentation_edit') for o in manuals)
        mask = labels > 0 if self.replaced_roots or edited_masks else b.mask
        return Analysis(b.original, mask, labels, annotation, table, summary, parameters,
                        baseline_labels=b.labels, manual_masks=manual_masks, id_labels=id_labels,
                        centerlines=centerlines, diameter_points=diameter_points, branch_history=self.branch_history,
                        corrected_paths=corrected_paths)

    def empty_table(self):
        table = self.baseline.table.copy()
        for name in ('classification','manual_classification','automatic_classification','decision_source','measurement_status'):
            table[name] = pd.Series(dtype=str)
        for name in ('visible_in_overlay','included_in_measurement_statistics'):
            table[name] = pd.Series(dtype=bool)
        return table

    def annotate(self, table, manuals):
        b = self.baseline
        # Reuse the already-computed baseline centerlines. Reclassifying an
        # object must not rerun skeletonization or measurement.
        gray = (normalize(b.original) * 255).astype(np.uint8)
        canvas = np.repeat(gray[...,None], 3, axis=2)
        colors = np.zeros((max([int(b.labels.max())] + table.fiber_id.tolist()) + 1, 3), np.uint8)
        for row in table.itertuples():
            colors[row.fiber_id] = COUNTED_COLOR if row.review_status == 'accepted' else EXCLUDED_COLOR
        if getattr(b,'centerlines',{}):
            for fiber_id, yx in b.centerlines.items():
                if len(yx) and fiber_id not in self.replaced_roots:
                    canvas[yx[:,0],yx[:,1]] = colors[fiber_id]
        else:
            # Compatibility for callers constructing an Analysis without the
            # optional retained centerline coordinates.
            skeleton = np.any(b.annotated != b.annotated[...,:1], axis=2) & (b.labels > 0)
            canvas[skeleton] = colors[b.labels[skeleton]]
        for obj in manuals:
            xy = np.asarray(obj['measurement']['_centerline_xy'], int)
            if xy.size:
                canvas[xy[:,1],xy[:,0]] = colors[obj['fiber_id']]
        canvas[np.isin(self._labels, table.loc[automatic_exclusion_rows(table), 'fiber_id'])] = EXCLUDED_COLOR
        for left,top,right,bottom in b.parameters['exclusion_regions_xyxy']:
            cv2.rectangle(canvas, (left,top), (right-1,bottom-1), EXCLUDED_COLOR, 2)
        return canvas

    def correct(self, fiber_id, label, role, token=None):
        selected = next((o for o in self.objects if o['fiber_id'] == fiber_id), None)
        if not selected:
            raise ValueError('Select an active object.')
        row = self.result.table.loc[self.result.table.fiber_id.eq(fiber_id)].iloc[0]
        if row.boundary_excluded:
            raise ValueError(BOUNDARY_REASON)
        if row.length_excluded:
            raise ValueError(LENGTH_REASON)
        if label == 'accepted':
            accepted = set(self.result.table.loc[self.result.table.classification.eq('accepted'), 'fiber_id'])
            excluded = set(self.result.table.loc[boundary_rows(self.result.table), 'fiber_id'])
            conflicts = [o['fiber_id'] for o in self.objects if o is not selected and o['fiber_id'] not in excluded
                         and (o['fiber_id'] in accepted or (o['kind'] == 'manual' and o['fiber_id'] > fiber_id))
                         and masks_overlap(selected, o)]
            if conflicts:
                raise ValueError(f'This overlaps objects {conflicts}. Reject an overlapping accepted object, or undo its newer outline, before accepting this object.')
        if row.verification_excluded:
            raise ValueError(f'Excluded by original image verification. {row.verification_reason.replace(";", ". ")}')
        selection_context = (dict(filters=self.filters.parameters(), calibration_um_per_px=self.baseline.parameters['calibration_um_per_px'],
                                  automatic_category=row.automatic_category, selection_category=row.selection_category,
                                  exclusion_reason=row.exclusion_reason) if self.filters is not None else None)
        return self.store.correct(self.analysis_key, fiber_id, label, role, row.automatic_classification,
                                  None if not self.model else self.model['model_id'], token, self.revision,
                                  selection_context=selection_context)

    def add_outline(self, points, role, token=None):
        mask, bbox = polygon_mask(points, self.baseline.original.shape)
        return self.save_mask_edit(mask, bbox, role, token)

    def save_mask_edit(self, mask, bbox, role, token, correction=None, *, centerline_paths=None):
        y0, x0, y1, x1 = bbox
        b = self.baseline
        boundary = boundary_metadata(bbox, b.original.shape, b.parameters.get('boundary_margin_px', 0),
                                     enabled=b.parameters.get('exclude_boundary', True))
        if (boundary['boundary_excluded']
                or np.any(mask & self.boundary_mask[y0:y1, x0:x1])):
            raise ValueError(BOUNDARY_REASON)
        selected = dict(bbox=bbox, mask=pack_mask(mask))
        accepted = set(self.result.table.loc[self.result.table.classification.eq('accepted'), 'fiber_id'])
        conflicts = [o['fiber_id'] for o in self.objects if o['fiber_id'] in accepted
                     and (correction is None or o['fiber_id'] != correction['correction_parent_id'])
                     and masks_overlap(selected, o)]
        if conflicts:
            raise ValueError(f'The outline overlaps accepted objects {conflicts}. Reject them explicitly first; other objects are never changed silently.')
        m = measure(mask, 1., b.parameters['endpoint_exclusion_px'], centerline_paths=centerline_paths)
        if correction is None and below_minimum_length(m['length_um'] * b.parameters['calibration_um_per_px'], self.minimum_length_um):
            raise ValueError(LENGTH_REASON)
        obj = self.measure_mask_edit(mask, bbox, m, correction)
        context = (dict(filters=self.filters.parameters(),calibration_um_per_px=b.parameters['calibration_um_per_px'])
                   if self.filters is not None else None)
        return self.store.add(self.analysis_key, obj, role, token, self.revision, selection_context=context,
                              action='branch_correction' if correction else 'outline')

    def measure_mask_edit(self, mask, bbox, m, correction, *, normalized=None):
        y0, x0, y1, x1 = bbox
        b = self.baseline
        flags, status = classify(m, False, int(mask.sum()), b.parameters['min_area_px'])
        overlap = overlap_pixels(mask, bbox, b.parameters['exclusion_regions_xyxy'])
        if overlap:
            flags.append('excluded_region')
            status = 'review_required'
        yy, xx = np.nonzero(mask)
        row = dict(image_id=self.image_name, area_px=int(mask.sum()), length_px=m['length_um'],
                   mean_diameter_px=m['mean_diameter_um'], diameter_sd_px=m['diameter_sd_um'],
                   diameter_samples=m['diameter_samples'],
                   endpoints=json.dumps([[int(x+x0),int(y+y0)] for y,x in m['endpoints']]),
                   border_touch=False, crossing_merge=bool(m['junctions']), review_status=status,
                   qc_flags=';'.join(flags), diameter_method='2x_distance_transform_approximation',
                   excluded_region=bool(overlap), exclusion_overlap_px=overlap,
                   centroid_x=float(xx.mean()+x0), centroid_y=float(yy.mean()+y0),
                   _centerline_xy=[[int(x+x0),int(y+y0)] for y,x in np.argwhere(m['skeleton'])],
                   _diameter_points_xy=(m['diameter_points'] + (y0, x0))[:, ::-1].tolist(),
                   **shape_features(mask, m))
        if correction:
            row.update(correction)
        mask_key = fingerprint(self.image_key, bbox, pack_mask(mask))
        return dict(object_key=fingerprint(self.analysis_key, 'manual', uuid.uuid4().hex),
                   mask_key=mask_key, kind='manual', bbox=bbox, mask=mask, measurement=row,
                   features=object_features(mask, (normalize(b.original) if normalized is None else normalized)[y0:y1,x0:x1], row),
                   original_classification='not_detected')
    def correction_target(self, fiber_id):
        obj = next((item for item in self.objects if item['fiber_id'] == fiber_id), None)
        rows = self.result.table
        row = rows.loc[rows.fiber_id.eq(fiber_id)]
        if obj is None or row.empty or not row.iloc[0].visible_in_overlay or row.iloc[0].boundary_excluded:
            raise ValueError('Select a visible fiber inside the image boundary.')
        y0, x0, y1, x1 = obj['bbox']
        mask = unpack_mask(obj['mask'], obj['bbox'])
        labels = self.result.labels
        if not np.array_equal(mask, labels[y0:y1, x0:x1] == fiber_id):
            raise ValueError('This mask overlaps a newer outline. Inspect it before editing.')
        return obj, mask, row.iloc[0]

    def editable_graph(self, obj, mask):
        fiber_id = obj['fiber_id']
        offset = obj['bbox'][:2]
        paths = self.result.corrected_paths.get(fiber_id)
        if paths is not None:
            return path_graph(path - offset for path in paths)
        # Baseline and older reviews already have measured skeleton pixels.
        # Recover their original links from those pixels, never from a new thinning.
        points = self.result.centerlines.get(fiber_id, np.empty((0, 2), dtype=int)) - offset
        raster = np.zeros_like(mask)
        raster[tuple(points.T)] = True
        return skeleton_graph(raster)

    def branch_data(self, fiber_id, *, editing=False):
        obj, mask, _ = self.correction_target(fiber_id)
        if editing and obj['centerline_locked']:
            raise ValueError('Unlock the centerline before editing it.')
        graph = self.editable_graph(obj, mask)
        sections = centerline_sections(graph)
        settings = (self.filters.verification if self.filters else
                    VerificationSettings(**self.baseline.parameters.get('verification_settings', {})))
        assessments = assess_branches(self.baseline.original, self.result.labels, fiber_id, mask, obj['bbox'][:2],
                                      graph, sections, settings, self.baseline.parameters['segmentation'].get('bright', False))
        return obj, mask, graph, sections, assessments

    def branch_preview(self, fiber_id):
        obj, _, graph, sections, assessments = self.branch_data(fiber_id)
        y0, x0, _, _ = obj['bbox']
        return dict(fiber_id=fiber_id, root_id=obj['measurement'].get('correction_root_id', fiber_id), has_correction='correction_root_id' in obj['measurement'],
                    endpoints=[[int(x+x0), int(y+y0)] for (y, x), links in graph.items() if len(links) == 1],
                    junctions=[[int(x+x0), int(y+y0)] for (y, x), links in graph.items() if len(links) > 2],
                    branches=[dict(points=(sections[index][:, ::-1] + (x0, y0)).tolist(), evidence=info.evidence)
                              for index, info in assessments.items()])

    def correction_preview(self, fiber_id):
        obj, mask, row = self.correction_target(fiber_id)
        y0, x0, _, _ = obj['bbox']
        return dict(fiber_id=fiber_id, root_id=obj['measurement'].get('correction_root_id', fiber_id),
                    has_correction='correction_root_id' in obj['measurement'],
                    centerline_locked=bool(obj['centerline_locked']),
                    sections=[(path[:, ::-1] + (x0, y0)).tolist()
                              for path in centerline_sections(self.editable_graph(obj, mask))],
                    valid_length=bool(np.isfinite(row.length_um)),
                    valid_diameter=bool(np.isfinite(row.mean_diameter_um)))

    def cleanup_preview(self, fiber_id, ratio=DEFAULT_CLEANUP_RATIO):
        ratio = cleanup_ratio(ratio)
        _, _, _, _, assessments = self.branch_data(fiber_id, editing=True)
        return [index for index, info in assessments.items() if info.cleanup_eligible and info.length_to_width <= ratio]

    def correct_branch(self, fiber_id, index, role, token):
        obj, mask, graph, sections, assessments = self.branch_data(fiber_id, editing=True)
        arms = list(assessments)
        if type(index) is not int or not 0 <= index < len(arms):
            raise ValueError('Select one terminal branch.')
        section = arms[index]
        if assessments[section].evidence != 'unsupported':
            raise ValueError('This arm has image evidence or uncertain boundaries. Use the outline tool for overlaps.')
        return self.edit_sections(obj, mask, graph, sections, assessments, [[section, 0, len(sections[section])]],
                                  role, token)

    def correct_sections(self, fiber_id, ranges, role, token, *, cleaned=None, ratio=None):
        obj, mask, graph, sections, assessments = self.branch_data(fiber_id, editing=True)
        return self.edit_sections(obj, mask, graph, sections, assessments, ranges, role, token,
                                  cleaned=cleaned, ratio=ratio)

    def edit_sections(self, obj, mask, graph, sections, assessments, ranges, role, token, *, cleaned=None, ratio=None):
        internal = {index for index, info in assessments.items() if info.internal}
        corrected, retained, removed = remove_sections(mask, sections, ranges, preserve_mask=internal)
        removed_indices = {index for index, _ in removed}
        edited_graph = path_graph(retained)
        if any(info.protected and (index in removed_indices
                                   or len(edited_graph.get(info.junction, {})) < len(graph[info.junction]))
               for index, info in assessments.items()):
            raise ValueError('Original pixels show a possible overlapping fiber. Keep the overlapping sections for review, or outline an individual fiber.')
        if corrected is not mask:
            for index in removed_indices:
                info = assessments.get(index)
                if info is None or info.junction_pixels is None:
                    continue
                # Restore only body pixels at an isolated cut. A second cut
                # at this junction may intentionally change the body itself.
                touches_junction = any(info.junction in (tuple(sections[i][0]), tuple(sections[i][-1]))
                                       for i in removed_indices - {index})
                if not touches_junction and len(edited_graph.get(info.junction, {})) == 2:
                    corrected[tuple(info.junction_pixels.T)] = True
        cleaned_indices = set()
        if cleaned is not None:
            ratio = cleanup_ratio(ratio)
            if not isinstance(cleaned, list) or any(
                    type(index) is not int or index not in internal or not assessments[index].cleanup_eligible
                    or assessments[index].length_to_width > ratio or [index, 0, len(sections[index])] not in ranges
                    for index in cleaned):
                raise ValueError('Preview small branches again before applying cleanup.')
            cleaned_indices.update(cleaned)
        return self.save_branch_revision(obj, mask, corrected, centerline_sections(edited_graph), removed,
                                         internal, cleaned_indices, ratio, role, token)

    def save_branch_revision(self, obj, mask, corrected, retained, removed, internal, cleaned, ratio, role, token):
        if corrected is not mask:
            removed_mask = dict(bbox=obj['bbox'], mask=pack_mask(mask & ~corrected))
            if any(other is not obj and masks_overlap(removed_mask, other) for other in self.objects):
                raise ValueError('The proposed cut shares pixels with another recorded mask.')
        y0, x0, _, _ = obj['bbox']
        y, x = np.nonzero(corrected)
        bbox = (int(y.min()+y0), int(x.min()+x0), int(y.max()+y0+1), int(x.max()+x0+1))
        fiber_id = obj['fiber_id']
        sections = [(index, (path[:, ::-1] + (x0, y0)).tolist()) for index, path in removed]
        correction = dict(manual_branch_correction=True, correction_root_id=obj['measurement'].get('correction_root_id', fiber_id),
                          correction_parent_id=fiber_id,
                          _centerline_paths_xy=[(path[:, ::-1] + (x0, y0)).tolist() for path in retained],
                          removed_sections_xy=[path for _, path in sections],
                          removed_branch_xy=[point for _, path in sections for point in path],
                          centerline_only_removed_sections_xy=[path for index, path in sections if index in internal],
                          cleaned_sections_xy=[path for index, path in sections if index in cleaned],
                          cleanup_max_branch_width_ratio=ratio if cleaned else None)
        local_paths = [path - (y.min(), x.min()) for path in retained]
        return self.save_mask_edit(corrected[y.min():y.max()+1, x.min():x.max()+1], bbox, role, token, correction,
                                   centerline_paths=local_paths)

    def lock_centerline(self, fiber_id, locked, token):
        obj, _, row = self.correction_target(fiber_id)
        if 'correction_root_id' not in obj['measurement']:
            raise ValueError('Apply a correction before locking its centerline.')
        if locked and not np.isfinite([row.length_um, row.mean_diameter_um]).all():
            raise ValueError('Resolve the fiber geometry before locking its centerline.')
        self.store.set_centerline_lock(self.analysis_key, fiber_id, locked, token, self.revision,
                                       row.automatic_classification)
        return fiber_id

    def restore_detection(self, fiber_id, role, token):
        obj = next((item for item in self.objects if item['fiber_id'] == fiber_id), None)
        correction = obj['measurement'] if obj else {}
        if 'correction_root_id' not in correction:
            raise ValueError('Select a corrected fiber to restore its original mask.')
        if obj['centerline_locked']:
            raise ValueError('Unlock the centerline before resetting the correction.')
        root = next(item for item in self.branch_history if item['fiber_id'] == correction['correction_root_id'])
        bbox = tuple(root['bbox'])
        marker = dict(root, kind='manual', object_key=fingerprint(self.analysis_key, 'restore', token),
                      mask=unpack_mask(root['mask'], bbox),
                      measurement={**root['measurement'], 'correction_root_id': root['fiber_id'],
                                   'correction_parent_id': fiber_id, '_restore_detection': True})
        self.store.add(self.analysis_key, marker, role, token, self.revision, action='restore_detection')
        return root['fiber_id']

    def segmentation_draft(self, ids, operations, *, restore=False):
        if not isinstance(ids, list) or not 1 <= len(ids) <= 16 or any(type(i) is not int for i in ids):
            raise ValueError('Select one or more fibers to edit.')
        if len(set(ids)) != len(ids):
            raise ValueError('Select each fiber once.')
        current = {o['fiber_id']: o for o in self.objects}
        stored = {o['fiber_id']: o for o in self.stored_objects}
        if not all(fid in current for fid in ids):
            raise ValueError('Select a fiber in the current segmentation.')

        def roots(obj):
            row = obj['measurement']
            if '_segmentation_roots' in row:
                return row['_segmentation_roots']
            legacy = row.get('correction_root_id')
            return roots(stored[legacy]) if legacy is not None and legacy != obj['fiber_id'] else [obj['fiber_id']]

        selected = [current[fid] for fid in ids]
        original_ids = {fid for obj in selected for fid in roots(obj)}
        if restore:
            while True:
                selected = [obj for obj in current.values() if original_ids.intersection(roots(obj))]
                family = {fid for obj in selected for fid in roots(obj)}
                if family == original_ids:
                    break
                original_ids = family
            if all(obj['fiber_id'] in original_ids for obj in selected):
                raise ValueError('This selection already uses its original segmentation.')
        if any(obj['centerline_locked'] for obj in selected):
            raise ValueError('Use Correct in Fiber Review to unlock the saved centerline before editing its mask.')
        labels = self.result.labels
        for obj in selected:
            y0, x0, y1, x1 = obj['bbox']
            mask = unpack_mask(obj['mask'], obj['bbox'])
            if not np.array_equal(mask, labels[y0:y1, x0:x1] == obj['fiber_id']):
                raise ValueError('This fiber overlaps a different outline. Resolve the overlap before editing.')
        ids = [obj['fiber_id'] for obj in selected]
        source_ids = sorted(original_ids) if restore else ids
        sources = [(unpack_mask(stored[fid]['mask'], stored[fid]['bbox']), stored[fid]['bbox'])
                   for fid in source_ids]
        if restore:
            # Restore separate original masks, including before a merge.
            pieces = sources
            removed = None
            changed = True
        else:
            parts, union, bbox = build_draft(sources, operations, labels.shape)
            edited = np.logical_or.reduce(parts)
            pieces = [cropped(part, bbox[:2]) for part in parts]
            removed = cropped(union & ~edited, bbox[:2]) if (union & ~edited).any() else None
            changed = len(ids) > 1 or len(parts) != 1 or not np.array_equal(edited, union)
        for mask, bbox in pieces:
            a, b, c, d = bbox
            if np.any(mask & ~np.isin(labels[a:c, b:d], [0, *ids])):
                raise ValueError('This edit would overlap a different fiber. Reduce the brush or select it for merging.')
        return selected, sorted(original_ids), pieces, removed, changed

    def commit_segmentation(self, event, role):
        if event.get('revision') != self.revision:
            raise ValueError('The review changed after the preview. Preview the edit again before saving.')
        restore = event.get('restore') is True
        parents, original_ids, pieces, _, changed = self.segmentation_draft(
            event.get('ids'), event.get('operations'), restore=restore)
        if not changed:
            raise ValueError('Make a change to the mask before saving.')
        ids = [o['fiber_id'] for o in parents]
        legacy_roots = {o['measurement'].get('correction_root_id') for o in parents} - {None}
        # Retire legacy revisions too, so removing the latest revision cannot
        # expose its older automatic mask or an obsolete branch correction.
        retire = parents + [o for o in self.stored_objects if o['active'] and o['fiber_id'] not in ids
                            and (o['fiber_id'] in legacy_roots
                                 or o['measurement'].get('correction_root_id') in legacy_roots)]
        details = dict(manual_segmentation_edit=True, _segmentation_sources=ids,
                       _segmentation_roots=original_ids, segmentation_operations=event['operations'],
                       segmentation_restoration=restore)
        normalized = normalize(self.baseline.original)
        children = [self.measure_mask_edit(mask, bbox, measure(
            mask, 1., self.baseline.parameters['endpoint_exclusion_px']), details, normalized=normalized)
                    for mask, bbox in pieces]
        return self.store.replace_masks(self.analysis_key, retire, children, role, event['token'], self.revision)

    def handle_event(self, event, role):
        if not isinstance(event, dict) or event.get('context') != self.context:
            raise ValueError('This click belongs to an older image or review. Click again on the current image.')
        if not isinstance(event.get('token'), str) or not event['token']:
            raise ValueError('The editor event needs a unique token.')
        if event.get('action') in ('undo', 'redo'):
            root = event.get('root_id')
            if 'root_id' in event and (type(root) is not int or root <= 0):
                raise ValueError('Select a fiber to change its correction history.')
            return getattr(self.store, event['action'])(self.analysis_key, self.revision, event['token'], correction_root=root)
        if event.get('action') in ('branch_correction', 'restore_detection', 'lock_centerline', 'unlock_centerline'):
            fiber_id = event.get('fiber_id')
            if type(fiber_id) is not int or fiber_id <= 0:
                raise ValueError('Select a valid fiber ID.')
            if event['action'] == 'restore_detection':
                return self.restore_detection(fiber_id, role, event['token'])
            if event['action'] in ('lock_centerline', 'unlock_centerline'):
                return self.lock_centerline(fiber_id, event['action'] == 'lock_centerline', event['token'])
            if 'sections' in event:
                return self.correct_sections(fiber_id, event['sections'], role, event['token'],
                                             cleaned=event.get('cleaned_sections'), ratio=event.get('cleanup_ratio'))
            return self.correct_branch(fiber_id, event.get('branch'), role, event['token'])
        if event.get('action') == 'segmentation_edit':
            return self.commit_segmentation(event, role)
        if event.get('action') == 'outline':
            return self.add_outline(event.get('points'), role, event['token'])
        if event.get('action') not in ('toggle', 'accept', 'reject'):
            raise ValueError('Unknown editor action.')
        x, y = event.get('x'), event.get('y')
        if 'fiber_id' in event and x is None and y is None:
            fiber_id = event['fiber_id']
            if isinstance(fiber_id, bool) or not isinstance(fiber_id, int) or fiber_id <= 0:
                raise ValueError('Select a valid fiber ID.')
            selected = self.result.table.loc[self.result.table.fiber_id.eq(fiber_id)]
            if selected.empty or not selected.iloc[0].visible_in_overlay:
                raise ValueError('Select an active visible object.')
        else:
            if (isinstance(x, bool) or isinstance(y, bool)
                or not isinstance(x, (int, float)) or not isinstance(y, (int, float))
                or not np.isfinite([x,y]).all() or x < 0 or y < 0
                or x >= self.result.labels.shape[1] or y >= self.result.labels.shape[0]):
                raise ValueError('Click coordinates must be inside the original image.')
            fiber_id = int(self.result.labels[int(y),int(x)])
            if 'fiber_id' in event and event['fiber_id'] != fiber_id:
                raise ValueError('The selected object does not match that pixel.')
        if fiber_id == 0:
            raise ValueError('No detected object at that pixel. Zoom in, or outline a missed fiber.')
        row = self.result.table.loc[self.result.table.fiber_id.eq(fiber_id)].iloc[0]
        label = ('accepted' if event['action'] == 'accept' else 'rejected' if event['action'] == 'reject'
                 else 'rejected' if row.review_approved else 'accepted')
        self.correct(fiber_id, label, role, event['token'])
        return fiber_id
