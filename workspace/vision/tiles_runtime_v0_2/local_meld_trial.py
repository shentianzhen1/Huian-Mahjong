"""Read-only trial adapter for separated hand rows and dark exposed faces.

Split rows reuse original boxes and pixels without inferring missing faces. This is not the
strict/default detector and does not classify exposed tile identities.
"""
from functools import partial
from dataclasses import replace
from statistics import median


def _split_row(frame):
    """Reassign visible faces only during a one-slot discard gap, before sorting."""
    if frame.geometry_untrusted:
        return frame
    faces = sorted((c for c in frame.components if c.region_candidate != 'gold'),
                   key=lambda c: c.pixel_bbox[0])
    # Closed, pre-draw row only. Never bridge an exposed group or fill a hole.
    if len(faces) != 16 or {c.region_candidate for c in faces} != {
            'hand', 'draw_visual', 'unknown'}:
        return frame
    boxes = [c.pixel_bbox for c in faces]
    w = median(b[2] for b in boxes)
    h = median(b[3] for b in boxes)
    y = median(b[1] for b in boxes)
    if w <= 0 or h <= 0 or any(abs(b[2] - w) > .08 * w or abs(b[3] - h) > .08 * h
                               or abs(b[1] - y) > .06 * h for b in boxes):
        return frame
    gaps = [(b[0] - a[0] - a[2]) / w for a, b in zip(boxes, boxes[1:])]
    if not .45 <= gaps[-1] <= .80:
        return frame
    splits = [i for i, gap in enumerate(gaps[:-1], 1) if gap > .15]
    if len(splits) != 1 or not 3 <= splits[0] <= len(faces) - 4:
        return frame
    split = splits[0]
    if not .85 <= gaps[split - 1] <= 1.20 or min(gaps) < -.025:
        return frame
    if faces[split].region_candidate != 'draw_visual' or any(
            c.region_candidate != 'hand' for c in faces[:split]):
        return frame
    if any(c.region_candidate != 'unknown' for c in faces[split + 1:]):
        return frame
    components = tuple(
        replace(c, region_candidate='draw_visual' if c is faces[-1] else 'hand')
        if c.region_candidate in {'draw_visual', 'unknown'} else c
        for c in frame.components)
    return replace(frame, components=components, issues=(*frame.issues, 'trial_split_row'))



def detect_local_meld_trial(image, *, frame=None, session=None, edge_seams=True):
    import cv2
    import numpy as np
    from .dynamic_geometry import detect_dynamic_geometry, _bright_boxes, _normalized, GeometryComponent
    from .local_dark_meld_probe import propose_local_meld_components
    baseline = detect_dynamic_geometry(image, frame=frame, session=session, edge_seams=edge_seams)
    baseline = _split_row(baseline)
    if baseline.geometry_untrusted or not any(c.region_candidate == 'meld' for c in baseline.components):
        return baseline
    # _bright_boxes reads HSV value only. Adding20 with saturation changes its
    # >150 mask to the original image's >130 mask, without a global monkeypatch
    # or any change to the original pixels later used for classification.
    pixels = cv2.cvtColor(np.asarray(image.convert('RGB')), cv2.COLOR_RGB2BGR)
    proposal_pixels = np.minimum(pixels.astype(np.uint16) + 20, 255).astype(np.uint8)
    proposals = [dict(pixel_bbox=box, normalized_bbox=_normalized(box, *image.size),
                      region_candidate='unknown', frame=frame, session=session)
                 for box in _bright_boxes(proposal_pixels, edge_seams=edge_seams)]
    original = [c.to_dict() for c in baseline.components]
    recovered = propose_local_meld_components(original, proposals)
    if recovered is original:
        return baseline
    additions = tuple(GeometryComponent(tuple(c['pixel_bbox']), tuple(c['normalized_bbox']),
                      'meld', .76, frame, session, False) for c in recovered[len(original):])
    return replace(baseline, components=(*baseline.components, *additions))


def with_local_meld_trial(resources):
    return {**resources,
            'geometry_detector': partial(detect_local_meld_trial, edge_seams=True),
            'experimental_local_meld_geometry': True}
