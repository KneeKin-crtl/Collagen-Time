"""Calibrated selection policy over retained measurements; never edits geometry."""
from dataclasses import asdict, dataclass, field, replace
import json
from numbers import Real

import numpy as np
import pandas as pd

from .morphology import DEFAULTS, exclusion_reasons
from .exclusions import BOUNDARY_REASON, MINIMUM_FIBER_LENGTH_NM, below_minimum_length, boundary_rows
from .verification import (VERIFICATION_VERSION, VerificationSettings, current_evidence, verification_counts,
                           verification_gate, verify_candidates, with_evidence)


CATEGORIES = ('accepted', 'rejected', 'out_of_range', 'too_small', 'ambiguous', 'noise')


@dataclass(frozen=True)
class SelectionFilters:
    research_range_enabled: bool = False
    min_diameter_nm: float = 150.
    max_diameter_nm: float = 335.
    min_length_um: float = MINIMUM_FIBER_LENGTH_NM / 1000
    min_area_um2: float = 0.
    min_width_px: float = 3.
    max_diameter_cv_pct: float = 40.
    exclude_border: bool = True  # Kept for loading older selection settings.
    crossing_policy: str = 'review'
    min_aspect_ratio: float = DEFAULTS['min_aspect_ratio']
    max_circularity: float = DEFAULTS['max_circularity']
    min_length_to_width: float = DEFAULTS['min_length_to_width']
    exclude_dots: bool = DEFAULTS['exclude_dots']
    exclude_nonfibrous: bool = DEFAULTS['exclude_nonfibrous']
    verification: VerificationSettings = field(default_factory=VerificationSettings)

    def __post_init__(self):
        if isinstance(self.verification, dict):
            object.__setattr__(self, 'verification', VerificationSettings(**self.verification))
        if not isinstance(self.verification, VerificationSettings):
            raise ValueError('Use validated original image verification settings.')
        if not isinstance(self.research_range_enabled,bool) or not isinstance(self.exclude_border,bool):
            raise ValueError('Range and border options must be true or false.')
        for name in ('min_diameter_nm', 'max_diameter_nm', 'min_length_um', 'min_area_um2', 'min_width_px', 'max_diameter_cv_pct',
                     'min_aspect_ratio', 'max_circularity', 'min_length_to_width'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Real) or not np.isfinite(value) or value < 0:
                raise ValueError(f'{name} must be finite and nonnegative.')
        if self.min_aspect_ratio < 1 or self.max_circularity > 1:
            raise ValueError('Aspect ratio must be at least 1 and circularity must be between 0 and 1.')
        if not isinstance(self.exclude_dots, bool) or not isinstance(self.exclude_nonfibrous, bool):
            raise ValueError('Morphological exclusion options must be true or false.')
        if self.max_diameter_nm < self.min_diameter_nm:
            raise ValueError('Maximum diameter must be at least the minimum diameter.')
        if self.crossing_policy not in ('review', 'exclude'):
            raise ValueError('Crossing policy must be review or exclude.')

    def parameters(self):
        return asdict(self)


def _below(value, threshold):
    # Inclusive boundaries, tolerant only of floating-point conversion rounding.
    return value < threshold and not np.isclose(value, threshold, rtol=1e-12, atol=0.)


def apply_selection(table, filters, *, progress=None):
    """Keep every row and every raw measurement, adding auditable eligibility.

    Width reliability uses the *mean retained distance-transform diameter* in
    pixels, not component area or an optical resolution claim. A manual accept
    may override a research range/model suggestion, but cannot create geometry
    or bypass configured reliability/size/border/exclusion gates.
    """
    if not isinstance(filters, SelectionFilters):
        raise ValueError('Use validated SelectionFilters.')
    result = table.copy(deep=True)
    excluded = boundary_rows(result)
    result.loc[excluded, ['length_um', 'mean_diameter_um', 'diameter_sd_um']] = np.nan
    result['length_excluded'] = below_minimum_length(result.length_um.to_numpy(dtype=float), filters.min_length_um)
    settings = filters.parameters()
    payload = json.dumps(settings, sort_keys=True, allow_nan=False)
    extra = []
    for index, row in enumerate(result.to_dict('records')):
        if progress:
            progress.candidate(row['fiber_id'], index, len(result))
        calibration = row.get('calibration_um_per_px')
        if not isinstance(calibration, Real) or not np.isfinite(calibration) or calibration <= 0:
            raise ValueError('Selection requires a verified positive µm/pixel calibration.')
        boundary = row.get('boundary_excluded', row.get('border_touch', False))
        length, diameter = row['length_um'], row['mean_diameter_um']
        area = row['area_px'] * calibration**2
        width = diameter / calibration
        flags = list(filter(None, str(row.get('qc_flags', '')).split(';')))
        reasons, hard = [], []
        category = 'accepted'
        finite = np.isfinite([length, diameter]).all() and length > 0 and diameter > 0
        if row.get('excluded_region', False):
            hard.append('excluded_region')
        if 'superseded_by_manual_outline' in flags:
            hard.append('superseded_by_manual_outline')
        if row.get('crossing_merge', False) or not finite or 'non_simple_centerline' in flags:
            hard.append('ambiguous_or_unavailable_geometry')
        if boundary:
            hard.append(BOUNDARY_REASON)
        if hard:
            category, reasons = 'ambiguous', hard.copy()
            if (np.isfinite(length) and length > 0 and not np.isfinite(diameter)
                    and 'no_reliable_diameter' in flags and not row.get('crossing_merge',False)
                    and 'non_simple_centerline' not in flags and not row.get('border_touch',False)
                    and not row.get('excluded_region',False) and 'superseded_by_manual_outline' not in flags):
                category='too_small'
                reasons=['no_reliable_diameter_samples']
        else:
            if 'below_min_area' in flags:
                reasons.append('below_baseline_min_area_px')
            if _below(area, filters.min_area_um2):
                reasons.append('below_min_area_um2')
            if _below(width, filters.min_width_px):
                reasons.append('below_reliable_mean_width_px')
            if reasons:
                category = 'too_small'
                hard.extend(reasons)
            elif filters.research_range_enabled and (
                    _below(diameter * 1000, filters.min_diameter_nm)
                    or _below(filters.max_diameter_nm, diameter * 1000)):
                category, reasons = 'out_of_range', ['outside_research_diameter_range_nm']
            elif row.get('automatic_classification') == 'rejected':
                if row.get('decision_source') == 'model' or row.get('model_version', 'baseline') != 'baseline':
                    category, reasons = 'noise', ['classifier_non_fiber_suggestion_unvalidated']
                else:
                    category, reasons = 'ambiguous', ['baseline_review_required']
                    hard.extend(reasons)
        if row['length_excluded']:
            hard.append('below_min_length_um')
            category, reasons = 'too_small', [*reasons, 'below_min_length_um']
        morphology = exclusion_reasons(row, settings) if not boundary else []
        if morphology and not row['length_excluded']:
            category, reasons = 'noise', [*reasons, *morphology]
        verification_status, evidence_measurable, evidence_reason = verification_gate(
            row, enabled=filters.verification.enabled)
        verification_excluded = verification_status == 'low'
        verification_reviewable = verification_status in ('unavailable', 'intermediate') and (
            category == 'accepted' or (category == 'noise' and not morphology))
        if verification_excluded:
            evidence_reasons = evidence_reason.split(';')
            hard.extend(evidence_reasons)
            reasons.extend(evidence_reasons)
            if not row['length_excluded']:
                category = 'noise'
        elif verification_status != 'high':
            if not evidence_measurable:
                hard.append('original_image_verification_required')
            if verification_reviewable:
                category, reasons = 'ambiguous', evidence_reason.split(';')
        cv = (100 * row['diameter_sd_um'] / diameter
              if row.get('diameter_samples', 0) >= 8 and finite else np.nan)
        inconsistent = bool(filters.max_diameter_cv_pct and cv > filters.max_diameter_cv_pct)
        mask_edit = row.get('manual_segmentation_edit') is True
        pending_edit = mask_edit or row.get('manual_branch_correction') is True
        if (category == 'accepted' and inconsistent) or (pending_edit and not hard and category != 'ambiguous'):
            category = 'ambiguous'
        if inconsistent:
            reasons.append('Inconsistent apparent diameter')
        if pending_edit:
            reasons.append('Segmentation edit requires explicit review' if mask_edit else
                           'Branch correction requires explicit review')
        automatic_category, automatic_reasons = category, reasons.copy()
        manual = row.get('manual_classification')
        override = ''
        if manual == 'rejected':
            category, reasons = 'rejected', ['manual_rejection']
        elif manual == 'accepted' and not hard:
            category, reasons = 'accepted', []
            if pending_edit:
                override = 'manual_segmentation_edit' if mask_edit else 'manual_branch_correction'
            elif automatic_category != 'accepted':
                if verification_reviewable:
                    override = 'manual_override_original_verification'
                else:
                    override = 'manual_override_morphology' if morphology else 'manual_override_' + automatic_category
        if row['length_excluded'] or verification_excluded:
            category, reasons = automatic_category, automatic_reasons
        if boundary:
            category = automatic_category = 'rejected'
            reasons = automatic_reasons = [BOUNDARY_REASON]
        accepted = category == 'accepted'
        crossing_excluded = row.get('crossing_merge', False) and filters.crossing_policy == 'exclude'
        automatic_decision = ('accepted' if automatic_category == 'accepted' else
                              'requires_review' if automatic_category == 'ambiguous' and not crossing_excluded
                              else 'rejected')
        quality = list(dict.fromkeys(flags + automatic_reasons + ([override] if override else [])))
        requires_review = category == 'ambiguous' and not crossing_excluded
        if manual == 'accepted' and not accepted:
            requires_review = True
        extra.append(dict(selection_category=category, automatic_category=automatic_category,
                          automatic_decision=automatic_decision,
                          verification_gate_status=verification_status,
                          verification_gate_reason='' if verification_status == 'high' else evidence_reason,
                          morphology_reason=';'.join(morphology),
                          morphology_excluded=bool(morphology and not accepted),
                          morphology_override_available=bool(morphology and not hard),
                          verification_excluded=verification_excluded, verification_reviewable=verification_reviewable,
                          verification_pending=verification_reviewable and manual is None,
                          manual_accept_eligible=not hard,
                          automatic_exclusion_reason=';'.join(automatic_reasons),
                          exclusion_reason=';'.join(reasons), quality_flags=';'.join(dict.fromkeys(quality)),
                          selection_override=override, area_um2=float(area), mean_width_px=float(width),
                          mean_diameter_nm=float(diameter * 1000),
                          diameter_sd_nm=float(row['diameter_sd_um'] * 1000), diameter_cv_pct=cv,
                          filter_thresholds=payload, requires_manual_review=requires_review and not
                          (boundary or row['length_excluded'] or verification_excluded),
                          classification='accepted' if accepted else 'rejected',
                          review_status='accepted' if accepted else 'review_required',
                          included_in_measurement_statistics=accepted,
                          measurement_status='unavailable' if not finite else 'partial_or_flagged'
                          if hard or row.get('border_touch', False) else 'measurable'))
        if progress and row.get('visible_in_overlay', True):
            state = ('accepted' if accepted and manual is None else
                     'review' if extra[-1]['requires_manual_review'] else
                     'excluded' if not accepted and (boundary or verification_excluded or automatic_decision == 'rejected'
                                                     or manual == 'rejected') else 'waiting')
            progress.classification(row['fiber_id'], state)

    boolean = ('morphology_excluded', 'morphology_override_available', 'requires_manual_review',
               'included_in_measurement_statistics', 'verification_excluded', 'verification_reviewable',
               'verification_pending', 'manual_accept_eligible')
    for name in ('morphology_reason', 'selection_category', 'automatic_category', 'automatic_decision',
                 'verification_gate_status', 'verification_gate_reason', 'automatic_exclusion_reason', 'exclusion_reason',
                 'quality_flags', 'selection_override', 'area_um2', 'mean_width_px', 'mean_diameter_nm',
                 'diameter_sd_nm', 'diameter_cv_pct', 'filter_thresholds', 'classification',
                 'review_status', 'measurement_status', *boolean):
        result[name] = pd.Series([row[name] for row in extra], index=result.index,
                                 dtype=bool if name in boolean else None)
    return result


def select_baseline(baseline, filters, *, progress=None):
    """Apply the same selection gates when persistent review is unavailable."""
    table=baseline.table.copy()
    geometry_status = table.get('baseline_review_status', table.review_status)
    table['automatic_classification']=np.where(geometry_status.eq('accepted'),'accepted','rejected')
    table['manual_classification']=None
    table['decision_source']='baseline'
    table['model_version']='baseline'
    settings = filters.verification
    if not current_evidence(baseline, settings):
        evidence = verify_candidates(baseline.original, baseline.labels, table, baseline.centerlines, settings,
                                     bright=baseline.parameters['segmentation'].get('bright', False),
                                     corrected_paths=getattr(baseline, 'corrected_paths', {}))
        table = with_evidence(table, evidence)
    table=apply_selection(table,filters,progress=progress)
    selected=table[table.included_in_measurement_statistics]
    summary={**baseline.summary,'accepted_count':len(selected),'accepted_measurement_count':len(selected),
             'accepted_isolated_count':int((~selected.border_touch.astype(bool)).sum()),
             'accepted_pending_measurement_count':0,'review_required_count':len(table)-len(selected),
             'length_excluded_count':int(table.length_excluded.sum()),
             'morphology_excluded_count':int(table.morphology_excluded.sum()),
             **verification_counts(table),
             'manual_reviewed_count':0,'accepted_mean_length_um':float(selected.length_um.mean()),
             'accepted_mean_diameter_um':float(selected.mean_diameter_um.mean()),
             'selection_categories':{category:int(table.selection_category.eq(category).sum()) for category in CATEGORIES}}
    return replace(baseline,table=table,summary=summary,annotated=None,id_labels=None,
                   parameters={**baseline.parameters, 'minimum_fiber_length_nm':filters.min_length_um * 1000,
                               'verification_version':VERIFICATION_VERSION,
                               'verification_settings':settings.parameters(), 'selection_filters':filters.parameters()})
