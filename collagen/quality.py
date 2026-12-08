import json
import numpy as np
import pandas as pd
from .exclusions import automatic_exclusion_rows, locked_exclusion_rows


def approval_block_details(row):
    """Explain an existing approval gate; never change selection or geometry."""
    if row.get('manual_accept_eligible', row.get('automatic_category') not in ('too_small', 'ambiguous')):
        return dict(message='', can_outline=False)
    reasons=set(filter(None,str(row.get('automatic_exclusion_reason','')).split(';')))
    flags=set(filter(None,str(row.get('qc_flags','')).split(';')))
    parts=[]
    geometry_problem='ambiguous_or_unavailable_geometry' in reasons or 'no_reliable_diameter_samples' in reasons
    if row.get('crossing_merge',False):
        parts.append('The detected mask has crossing or branching geometry.')
    elif 'non_simple_centerline' in flags:
        parts.append('The detected mask is not one open centerline.')
    if geometry_problem:
        try:
            endpoints=json.loads(row.get('endpoints'))
        except (TypeError,ValueError):
            endpoints=None
        if isinstance(endpoints,list) and len(endpoints)!=2:
            parts.append(f'{len(endpoints)} endpoints were detected; one isolated fiber needs two.')
        missing=[name for name,key in [('Length','length_um'),('Diameter','mean_diameter_um')]
                 if not np.isfinite(row.get(key,np.nan)) or row.get(key,0)<=0]
        if missing:
            parts.append(' / '.join(missing)+' unavailable.')
        if row.get('diameter_samples')==0 or 'no_reliable_diameter' in flags:
            parts.append('No reliable diameter samples are available.')
    if 'excluded_region' in reasons:
        parts.append('The mask intersects an explicitly excluded image region.')
    if 'border_truncated' in reasons:
        parts.append('The mask touches the image border and border exclusion is enabled.')
    if row.get('verification_gate_status') in ('unavailable', 'intermediate') and row.get('verification_gate_reason'):
        parts.append(str(row['verification_gate_reason']).replace(';', '. ') + '.')
    if 'superseded_by_manual_outline' in reasons:
        parts.append('A newer manual outline owns this region.')
    if not parts:
        readable = ', '.join(reason.replace('_', ' ') for reason in sorted(reasons))
        parts.append('Measurement screening blocks inclusion. ' + (readable or 'Review required') + '.')
    can_outline=geometry_problem and not reasons.intersection(
        {'excluded_region','border_truncated','superseded_by_manual_outline'})
    if can_outline:
        parts.append('Use Outline selected fiber to trace one separated fiber boundary; the original detection stays in the audit history.')
    else:
        parts.append('Review the exclusion settings or the detected boundary before including measurements.')
    return dict(message=' '.join(parts),can_outline=bool(can_outline))


def counted_candidates(table):
    """The counting decision shared by summary statistics and visualization."""
    included = table.get('included_in_measurement_statistics', table.review_status.eq('accepted'))
    return included.fillna(False).astype(bool) & ~automatic_exclusion_rows(table)


def reviewable_candidates(table):
    available = ~locked_exclusion_rows(table)
    if 'visible_in_overlay' in table:
        available &= table.visible_in_overlay.fillna(False).astype(bool)
    return available


def review_states(table):
    """Resolve the display decision from saved labels and current mask ownership."""
    available = reviewable_candidates(table)
    owns_mask = available.copy()
    if 'qc_flags' in table:
        owns_mask &= ~table.qc_flags.fillna('').str.contains(r'(?:^|;)superseded_by_manual_outline(?:;|$)')
    manual = table.get('manual_classification', pd.Series(None, index=table.index, dtype=object))
    included = counted_candidates(table)
    requires_review = table.get('requires_manual_review', table.review_status.ne('accepted'))
    state = pd.Series('automatic_rejected', index=table.index, dtype=str)
    state.loc[owns_mask & manual.isna() & included] = 'automatic_accepted'
    state.loc[owns_mask & manual.isna() & ~included & requires_review & ~automatic_exclusion_rows(table)] = 'needs_review'
    state.loc[available & manual.eq('rejected')] = 'manual_rejected'
    state.loc[owns_mask & manual.eq('accepted')] = 'manual_accepted'
    return state


def review_approved_candidates(table):
    """Saved review approval for mask color."""
    return review_states(table).isin(('automatic_accepted', 'manual_accepted'))


def classify(measurement, border, area, min_area):
    flags = []
    if area < min_area:
        flags.append("below_min_area")
    if border:
        flags.append("border_truncated")
    if measurement["junctions"]:
        flags.append("crossing_or_merge")
    elif not measurement["isolated"]:
        flags.append("non_simple_centerline")
    if measurement["diameter_samples"] == 0:
        flags.append("no_reliable_diameter")
    return flags, "review_required" if flags else "accepted"
