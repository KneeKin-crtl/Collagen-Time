from io import BytesIO
import json
import zipfile
import numpy as np
import tifffile
from skimage.morphology import skeletonize
from .visualization import count_overlay, review_overlay
from .id_labels import fiber_id_layout, fiber_id_layer, composite_id_layer
from .pipeline import ensure_annotation
from .morphology import FIELDS
from .quality import counted_candidates
from .feedback import dumps, unpack_mask
from .verification import FIELDS as VERIFICATION_FIELDS
from .exclusions import (BOUNDARY_REASON, LENGTH_REASON, MINIMUM_FIBER_LENGTH_NM,
                         automatic_exclusion_rows, boundary_rows)


def csv_bytes(table):
    return table.to_csv(index=False).encode("utf-8")


def boundary_exclusion_log(result):
    fields = ['image_id', 'fiber_id', 'area_px', 'border_touch', 'boundary_distance_px', 'boundary_sides']
    return result.table.loc[boundary_rows(result.table)].reindex(columns=fields).assign(
        boundary_margin_px=result.parameters.get('boundary_margin_px', 0), reason=BOUNDARY_REASON)


def length_exclusion_log(result):
    table = result.table
    minimum = result.parameters.get('minimum_fiber_length_nm', MINIMUM_FIBER_LENGTH_NM)
    excluded = table.loc[table.length_excluded] if 'length_excluded' in table else table.iloc[:0]
    rows = excluded[['image_id', 'fiber_id', 'length_um']].copy()
    rows['length_nm'] = rows.pop('length_um') * 1000
    return rows.assign(minimum_length_nm=minimum, reason=LENGTH_REASON)


def morphology_log(result):
    table = result.table
    flagged = table.loc[table.morphology_reason.ne('')] if 'morphology_reason' in table else table.iloc[:0]
    return flagged.reindex(columns=['image_id', 'fiber_id', *FIELDS, 'morphology_reason',
                                    'morphology_excluded', 'manual_classification', 'selection_override'])


def verification_log(result):
    return result.table.reindex(columns=['image_id', 'fiber_id', 'object_source', *VERIFICATION_FIELDS,
                                         'verification_gate_status', 'verification_gate_reason', 'automatic_classification',
                                         'automatic_decision', 'automatic_exclusion_reason', 'included_in_measurement_statistics',
                                         'candidate_threshold_px', 'candidate_morphology_added_px',
                                         'verification_excluded', 'verification_pending',
                                         'manual_classification', 'selection_override', 'review_status'])


def write_branch_audit(archive, result):
    rows = result.table.set_index('fiber_id')
    masks, revisions = {}, []
    for obj in result.branch_history:
        fid, bbox = obj['fiber_id'], obj['bbox']
        mask_name = f'mask_{fid}'
        masks[mask_name] = unpack_mask(obj['mask'], bbox)
        measurement = obj['measurement']
        centerline = measurement.get('_centerline_xy')
        if centerline is None:
            points = result.centerlines.get(fid)
            if points is None:
                points = np.argwhere(skeletonize(masks[mask_name])) + bbox[:2]
            centerline = points[:, ::-1].tolist()
        revisions.append(dict(
            fiber_id=fid, bbox_yxyx=bbox, mask_key=mask_name, centerline_xy=centerline,
            centerline_paths_xy=measurement.get('_centerline_paths_xy'),
            centerline_locked=bool(obj['centerline_locked']),
            original_fiber_id=measurement.get('correction_root_id', fid),
            parent_fiber_id=measurement.get('correction_parent_id'),
            removed_branch_xy=measurement.get('removed_branch_xy'),
            removed_sections_xy=measurement.get('removed_sections_xy'),
            centerline_only_removed_sections_xy=measurement.get('centerline_only_removed_sections_xy'),
            cleaned_sections_xy=measurement.get('cleaned_sections_xy'),
            cleanup_max_branch_width_ratio=measurement.get('cleanup_max_branch_width_ratio'),
            restoration=measurement.get('_restore_detection', False) or measurement.get('segmentation_restoration', False),
            segmentation_source_ids=measurement.get('_segmentation_sources'),
            segmentation_original_ids=measurement.get('_segmentation_roots'),
            segmentation_operations=measurement.get('segmentation_operations'),
            active_in_history=bool(obj['active']), current=fid in rows.index,
            final_manual_classification=obj['manual_classification'],
            current_effective_classification=rows.loc[fid, 'effective_classification'] if fid in rows.index else None,
            geometry=measurement,
        ))
    archive.writestr('branch_corrections.json', dumps(revisions))
    buffer = BytesIO()
    np.savez_compressed(buffer, **masks)
    archive.writestr('branch_masks.npz', buffer.getvalue())


def result_archive(result):
    output = BytesIO()
    ensure_annotation(result)
    id_labels = result.id_labels if result.id_labels is not None else fiber_id_layout(result.labels, result.table)
    labeled_overlay = composite_id_layer(count_overlay(result.original,result.labels,result.table),
                                         fiber_id_layer(result.labels,id_labels))
    reviewed_overlay = composite_id_layer(review_overlay(result.original,result.labels,result.table),
                                          fiber_id_layer(result.labels,id_labels))
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, array in {"original": result.original, "segmentation": result.mask.astype(np.uint8),
                            "labels": result.labels.astype(np.uint32), "annotated": result.annotated,
                            "count_overlay": labeled_overlay,"review_overlay": reviewed_overlay}.items():
            buffer = BytesIO()
            tifffile.imwrite(buffer, array)
            archive.writestr(name + ".tiff", buffer.getvalue())
        archive.writestr("fibers.csv", csv_bytes(result.table.loc[~automatic_exclusion_rows(result.table)]))
        archive.writestr("accepted_measurements.csv", csv_bytes(result.table.loc[counted_candidates(result.table)]))
        archive.writestr("boundary_exclusions.csv", csv_bytes(boundary_exclusion_log(result)))
        archive.writestr("length_exclusions.csv", csv_bytes(length_exclusion_log(result)))
        archive.writestr("morphology_exclusions.csv", csv_bytes(morphology_log(result)))
        archive.writestr("original_image_verification.csv", csv_bytes(verification_log(result)))
        archive.writestr('fiber_id_labels.json',json.dumps(id_labels,indent=2,allow_nan=False))
        summary = {k: (None if isinstance(v, float) and not np.isfinite(v) else v) for k, v in result.summary.items()}
        archive.writestr("summary.json", json.dumps(summary, indent=2, allow_nan=False))
        archive.writestr("analysis_parameters.json", json.dumps(result.parameters, indent=2, allow_nan=False))
        if result.baseline_labels is not None:
            buffer = BytesIO()
            tifffile.imwrite(buffer, result.baseline_labels.astype(np.uint32))
            archive.writestr('baseline_labels.tiff', buffer.getvalue())
            if result.manual_masks:
                buffer = BytesIO()
                masks = {f'mask_{fiber_id}': mask for fiber_id, bbox, mask in result.manual_masks}
                masks.update({f'bbox_yxyx_{fiber_id}': np.asarray(bbox) for fiber_id,bbox,mask in result.manual_masks})
                np.savez_compressed(buffer, **masks)
                archive.writestr('manual_masks.npz', buffer.getvalue())
        if result.branch_history:
            write_branch_audit(archive, result)
    return output.getvalue()
