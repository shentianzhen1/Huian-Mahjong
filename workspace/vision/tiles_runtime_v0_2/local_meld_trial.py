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



def _backed_stack(frame, image, *, short=False):
    """Count one 3+1 footprint only. Never assign identities to hidden faces."""
    if frame.geometry_untrusted and not short:
        return frame
    hands = [c for c in frame.components if c.region_candidate == 'hand']
    unknown = [c for c in frame.components if c.region_candidate == 'unknown']
    if len(unknown) != 1 or unknown[0].gold_skin:
        return frame
    if not short:
        melds = [c for c in frame.components if c.region_candidate == 'meld']
        if len(hands) == 10 and len(melds) == 3:
            from .local_dark_meld_probe import complete_gap_groups
            if (not complete_gap_groups([c.to_dict() for c in melds])
                    or max(c.pixel_bbox[0] + c.pixel_bbox[2] for c in melds)
                    > min(c.pixel_bbox[0] for c in hands)
                    or sum(c.region_candidate == 'draw_visual' for c in frame.components) > 1):
                return frame
        elif len(hands) != 13 or melds:
            return frame
    x, y, w, h = unknown[0].pixel_bbox
    first = min(c.pixel_bbox[0] for c in frame.components if c.region_candidate in ('hand', 'meld'))
    if not (w > 0 and h > 0 and .85*w < first-x-w < 2*w
            and .9*w <= median(c.pixel_bbox[2] for c in hands) <= 1.1*w
            and 1.1*h <= median(c.pixel_bbox[3] for c in hands) <= 1.4*h
            and .12*h <= median(c.pixel_bbox[1] for c in hands)-y <= .40*h):
        return frame
    import cv2
    import numpy as np
    from .dynamic_geometry import _normalized
    left, bottom = max(0, x-w), min(image.height, y+round(1.5*h))
    rgb = np.asarray(image.crop((left, y, min(first, x+2*w), bottom)).convert("RGB"))
    green = cv2.inRange(cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV), (30, 140, 60), (65, 255, 200))
    # Side backs flank a non-green raised face. The third back is visible
    # only as a thin strip below it. Reject disconnected or solid rectangles.
    for u, v, width, height, area in cv2.connectedComponentsWithStats(green)[2][1:]:
        u, v, width, height = map(int, (u, v, width, height))
        if not (2.55*w <= width <= 3.1*w and .9*h <= height <= 1.1*h
                and .15*h <= v <= .35*h and .54 <= area/(width*height) <= .76
                and abs(left+u+width/2-x-w/2) <= .18*w):
            continue
        group = green[v:v+height, u:u+width]
        third = width // 3
        if (min(group[:, :third].mean(), group[:, -third:].mean()) < 190
                or group[:height//2, third:-third].mean() > 40
                or group[-height//8:, third:-third].mean() < 110):
            continue
        top = replace(unknown[0], region_candidate='meld')
        parts = [top if c is unknown[0] else c for c in frame.components]
        for index in range(3):
            box = (left+u+index*third, y+v, third, height)
            parts.append(replace(top, pixel_bbox=box, normalized_bbox=_normalized(box, *image.size)))
        return replace(frame, components=tuple(sorted(parts, key=lambda c: c.pixel_bbox[0])),
                       issues=(*frame.issues, 'trial_backed_stack'))
    return frame


def _short_row(frame, *, pixels=None):
    """Require positive evidence for every group before accepting a short row."""
    from .local_dark_meld_probe import complete_gap_groups
    hands = sorted(c.pixel_bbox for c in frame.components if c.region_candidate == 'hand')
    expected = {7: 3, 4: 4}.get(len(hands))
    if (not expected or any(c.region_candidate == 'unknown' for c in frame.components)
            or sum(c.region_candidate == 'draw_visual' for c in frame.components) > 1
            or set(frame.issues) - {'component_count_outside_reviewed_range',
                'meld_candidates_detected', 'dark_meld_gap_recovered', 'gold_unreadable',
                'stacked_meld_overlap_recovered', 'trial_backed_stack'}):
        return frame
    w = median(b[2] for b in hands)
    h = median(b[3] for b in hands)
    if (min(w, h) <= 0 or any(abs(b[3]-h) > .10*h for b in hands)
            or any(not -.05*w <= b[0]-a[0]-a[2] <= .20*w for a, b in zip(hands, hands[1:]))):
        return frame
    raised = any(abs(b[1]-hands[0][1]) > .10*h for b in hands)
    if raised:
        # The UI can lift one tile while showing a separate draw. Keep every
        # original box and require the other faces to share the draw baseline.
        draws = [c.pixel_bbox for c in frame.components if c.region_candidate == 'draw_visual']
        if draws:
            x, y, dw, dh = draws[0]
            gap = x - hands[-1][0] - hands[-1][2]
            if not .25*w <= gap <= 1.25*w or abs(dw-w) > .10*w or abs(dh-h) > .10*h:
                return frame
        else:
            # Without a draw, require six peers and a fully visible, empty
            # draw area. Never infer an absent tile from a cropped frame.
            if pixels is None or len(hands) != 7:
                return frame
            y = median(b[1] for b in hands)
            end = hands[-1][0] + hands[-1][2]
            x0, x1 = round(end + .2*w), round(end + 2.25*w)
            y0, y1 = round(y - .2*h), round(y + h)
            if y0 < 0 or y1 > pixels.shape[0] or x0 < 0 or x1 > pixels.shape[1]:
                return frame
            area = pixels[y0:y1, x0:x1]
            if not area.size or area.max() >= 130 or area.std(axis=(0, 1)).max() > 10:
                return frame
        if (any(abs(b[2]-w) > .10*w for b in hands)
                or sum(abs(y-b[1]) <= .04*h for b in hands) != len(hands)-1
                or sum(.12*h <= y-b[1] <= .19*h for b in hands) != 1):
            return frame
    melds = [c.to_dict() for c in frame.components if c.region_candidate == 'meld']
    groups = complete_gap_groups(melds)
    if not groups or len(groups) != expected:
        return frame
    if any(x+width > hands[0][0] or not .60*h <= height <= .95*h
           for x, _, width, height in (m['pixel_bbox'] for m in melds)):
        return frame
    return replace(frame, geometry_untrusted=False, issues=tuple(
        i for i in frame.issues if i != 'component_count_outside_reviewed_range'
    ) + ('trial_short_row_complete_groups',) + (('trial_single_raised_face',) if raised else ()))


def _two_group_left(original, proposals):
    """Retry one missing left face only for a ten-tile row with two triplets."""
    from .local_dark_meld_probe import complete_gap_groups, propose_local_meld_components
    hands = [c['pixel_bbox'][0] for c in original if c['region_candidate'] == 'hand']
    seeds = [c for c in original if c['region_candidate'] == 'meld']
    if (len(hands) != 10 or len(seeds) != 5
            or sum(c['region_candidate'] == 'draw_visual' for c in original) > 1
            or any(c['region_candidate'] not in ('hand', 'meld', 'gold', 'draw_visual')
                   for c in original)):
        return original
    left = min(c['pixel_bbox'][0] for c in seeds)
    if any(c['pixel_bbox'][0] + c['pixel_bbox'][2] > min(hands) for c in seeds):
        return original
    result = propose_local_meld_components(original, proposals, include_left=True)
    if len(result) != len(original) + 1 or result[-1]['pixel_bbox'][0] >= left:
        return original
    groups = complete_gap_groups([*seeds, result[-1]])
    return result if groups and len(groups) == 2 else original


def _reversed_short_row(frame, pixels, bright_boxes):
    """Recover three left triplets when the longest cluster won the hand role."""
    faces = sorted((c for c in frame.components if c.region_candidate != 'gold'),
                   key=lambda c: c.pixel_bbox[0])
    if (frame.geometry_untrusted or 'dark_meld_gap_recovered' not in frame.issues
            or [c.region_candidate for c in faces] != ['hand']*9 + ['draw_visual'] + ['meld']*8):
        return frame
    left, hand, gap, draw = faces[:9], faces[9:16], faces[16], faces[17]
    # Only the inferred box in the draw gap may lack direct pixel evidence.
    if (gap.pixel_bbox in bright_boxes or any(c.pixel_bbox not in bright_boxes
            for c in [*left, *hand, draw]) or any(c.gold_skin for c in left)):
        return frame
    x, y, w, h = hand[0].pixel_bbox
    stop = hand[-1].pixel_bbox[0] + hand[-1].pixel_bbox[2]
    start = draw.pixel_bbox[0]
    gx, gy, gw, gh = gap.pixel_bbox
    if (min(w, h) <= 0 or not .45*w <= start-stop <= .80*w
            or abs(gx-stop) > .10*w or abs(gx+gw-start) > .10*w
            or abs(gy-y) > .06*h or abs(gh-h) > .06*h
            or not .45*w <= x-left[-1].pixel_bbox[0]-left[-1].pixel_bbox[2] <= 1.25*w
            or any(abs(b-y) > .05*h or abs(c-w) > .08*w or abs(d-h) > .06*h
                   for _, b, c, d in (f.pixel_bbox for f in [*hand, draw]))
            or any(not .70*h <= f.pixel_bbox[3] <= .88*h for f in left)):
        return frame
    # Require a uniform dark table strip, not a hidden tile or animation.
    strip = pixels[y+h//5:y+4*h//5, stop+int(.1*w):start-int(.1*w)]
    if not strip.size or strip.max() >= 130 or strip.std(axis=(0, 1)).max() > 10:
        return frame
    def role(c):
        if c.region_candidate == 'gold':
            return c
        return replace(c, region_candidate=('meld' if c in left else
                                             'draw_visual' if c is draw else 'hand'))
    candidate = replace(frame, components=tuple(role(c) for c in frame.components if c is not gap),
                        geometry_untrusted=True)
    checked = _short_row(candidate)
    if checked.geometry_untrusted:
        return frame
    return replace(checked, issues=(*checked.issues, 'trial_reversed_short_row'))


def _flare_faces(frame, pixels):
    """Inspect the lower faces when a bright animation bridges their upper edges."""
    import numpy as np
    from .dynamic_geometry import GeometryComponent, _lower_stats, _normalized

    meld = sorted(c.pixel_bbox for c in frame.components if c.region_candidate == 'meld')
    hand = sorted(c.pixel_bbox for c in frame.components if c.region_candidate == 'hand')
    if (frame.geometry_untrusted or len(meld) != 3 or not hand
            or any(c.region_candidate == 'unknown' for c in frame.components)):
        return frame
    w = median(b[2] for b in meld)
    h = median(b[3] for b in meld)
    bottom = median(b[1] + b[3] for b in meld)
    left = max(b[0] + b[2] for b in meld)
    right = hand[0][0]
    if not (3.2 * w <= right - left <= 4.5 * w and
            all(abs(y + height - bottom) <= .08 * h and abs(height - h) <= .15 * h
                for _, y, _, height in meld)):
        return frame
    top = bottom - h
    start = top + round(.15 * h)
    if top < h // 3 or bottom + 1 >= pixels.shape[0]:
        return frame
    # A bright intrusion above the adjacent row is necessary. Never split a
    # solid rectangle or derive a face count from the concealed hand length.
    region = pixels[top - h // 3:bottom + 2, left:right]
    bright = (region.max(axis=2) > 150).astype(np.uint8)
    if not any(y == 0 and 2.5 * w <= width <= 3.5 * w
               and abs(height - (bottom - top + h // 3)) <= .04 * h
               for _, y, width, height, _ in _lower_stats(bright, 0)):
        return frame
    band = bright[start - top + h // 3:]
    boxes = []
    for x, y, width, height, area in _lower_stats(band, start):
        if area < .12 * w * h:
            continue
        if not (y == start and abs(y + height - bottom) <= .04 * h
                and .75 * w <= width <= 1.25 * w and area >= .45 * width * height):
            return frame
        boxes.append((left + int(x), int(y), int(width), int(height)))
    boxes.sort()
    if len(boxes) != 3:
        return frame
    # A thin flare can reach left across the inter-meld gap. Retain only
    # a leading edge supported by at least half the visible face height.
    x, y, width, height = boxes[0]
    face = band[:height, x - left:x - left + width]
    supported = np.flatnonzero(face.sum(axis=0) * 2 >= height)
    if not supported.size:
        return frame
    trim = int(supported[0])
    boxes[0] = (x + trim, y, width - trim, height)
    if (width - trim < .75 * w or boxes[0][0] <= left or right - boxes[-1][0] - boxes[-1][2] < .35 * w
            or any(not .75 * w <= b[0] - a[0] <= 1.25 * w for a, b in zip(boxes, boxes[1:]))):
        return frame
    # Require the same grouping as the public adapter before publishing boxes.
    from .local_dark_meld_probe import complete_gap_groups
    groups = complete_gap_groups([{"pixel_bbox": box} for box in (*meld, *boxes)])
    if not groups or [len(group) for group in groups] != [3, 3]:
        return frame
    additions = tuple(GeometryComponent(b, _normalized(b, pixels.shape[1], pixels.shape[0]),
                                        'meld', .76, frame.frame, frame.session) for b in boxes)
    return replace(frame, components=(*frame.components, *additions),
                   issues=(*frame.issues, 'trial_meld_lower_faces'))


def detect_local_meld_trial(image, *, frame=None, session=None, edge_seams=True):
    import cv2
    import numpy as np
    from .dynamic_geometry import detect_dynamic_geometry, _bright_boxes, _normalized, GeometryComponent
    from .local_dark_meld_probe import propose_local_meld_components
    baseline = detect_dynamic_geometry(image, frame=frame, session=session, edge_seams=edge_seams)
    baseline = _split_row(baseline)
    short = (baseline.geometry_untrusted
             and 'component_count_outside_reviewed_range' in baseline.issues
             and sum(c.region_candidate == 'hand' for c in baseline.components) in (4, 7)
             and any(c.region_candidate == 'meld' for c in baseline.components))
    stacked = _backed_stack(baseline, image, short=short)
    if stacked is not baseline:
        if not short:
            return stacked
        checked = _short_row(stacked)
        if (not checked.geometry_untrusted
                or sum(c.region_candidate == 'hand' for c in stacked.components) != 4
                or sum(c.region_candidate == 'meld' for c in stacked.components) != 12):
            return checked
        # A confirmed stack can coexist with a dim edge on another group.
        baseline = stacked
    if (baseline.geometry_untrusted and not short) or not any(c.region_candidate == 'meld' for c in baseline.components):
        return baseline
    # _bright_boxes reads HSV value only. Adding20 with saturation changes its
    # >150 mask to the original image's >130 mask, without a global monkeypatch
    # or any change to the original pixels later used for classification.
    pixels = cv2.cvtColor(np.asarray(image.convert('RGB')), cv2.COLOR_RGB2BGR)
    if ('dark_meld_gap_recovered' in baseline.issues and not short
            and sum(c.region_candidate == 'hand' for c in baseline.components) == 9):
        corrected = _reversed_short_row(
            baseline, pixels, set(_bright_boxes(pixels, edge_seams=edge_seams)))
        if corrected is not baseline:
            return corrected
    proposal_pixels = np.minimum(pixels.astype(np.uint16) + 20, 255).astype(np.uint8)
    proposals = [dict(pixel_bbox=box, normalized_bbox=_normalized(box, *image.size),
                      region_candidate='unknown', frame=frame, session=session)
                 for box in _bright_boxes(proposal_pixels, edge_seams=edge_seams)]
    original = [c.to_dict() for c in baseline.components]
    recovered = propose_local_meld_components(original, proposals, include_left=short)
    if 'trial_backed_stack' in baseline.issues:
        # Only complete the rightmost visible pair. Do not extend the stack.
        if len(recovered) != len(original) + 1:
            return baseline
        last = max((c.pixel_bbox for c in baseline.components if c.region_candidate == 'meld'))
        x, _, width, _ = recovered[-1]['pixel_bbox']
        if not (-.1*last[2] <= x-last[0]-last[2] <= .2*last[2]
                and .85*last[2] <= width <= 1.15*last[2]):
            return baseline
    if recovered is original and not short:
        recovered = _two_group_left(original, proposals)
    if recovered is original:
        return _short_row(baseline, pixels=pixels) if short else _flare_faces(baseline, pixels)
    additions = tuple(GeometryComponent(tuple(c['pixel_bbox']), tuple(c['normalized_bbox']),
                      'meld', .76, frame, session, False) for c in recovered[len(original):])
    result = replace(baseline, components=(*baseline.components, *additions))
    return _short_row(result, pixels=pixels) if short else result


def with_local_meld_trial(resources):
    return {**resources,
            'geometry_detector': partial(detect_local_meld_trial, edge_seams=True),
            'experimental_local_meld_geometry': True}
