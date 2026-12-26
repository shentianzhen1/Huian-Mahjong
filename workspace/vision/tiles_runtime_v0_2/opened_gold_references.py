"""Verified-reference candidate matching for the explicit opened-Gold role."""


class OpenedGoldReferenceClassifier:
    def __init__(self, ordinary, references, ink_bank=()):
        self.ink_bank = tuple(ink_bank)
        self.ordinary = ordinary
        self.references = references
        self.opened_gold_reference_count = len(references)

    def __getattr__(self, name):
        return getattr(self.ordinary, name)

    def trial_highlight_score(self, crop, candidate, region):
        """Verify orange selection tint on an ordinary concealed face only."""
        import numpy as np
        from PIL import Image
        if candidate not in DOTS | WAN:
            return None
        rgb = np.asarray(crop.convert("RGB"))
        h, w = rgb.shape[:2]
        if h < 8 or w < 8:
            return None
        r, g, b = rgb[h//5:-h//5, w//5:-w//5].astype(np.int16).transpose(2, 0, 1)
        orange = (r >= 160) & (r - g >= 55) & (g - b >= 50) & (b <= 60)
        if orange.mean() < .30:
            return None
        # The tint suppresses blue and green. Keep the same crop and bank.
        red = Image.fromarray(rgb[:, :, 0]).convert("RGB")
        prediction = self.ordinary.classify(red, region=region)
        if prediction.tile_id == candidate and .82 <= prediction.confidence <= 1:
            return float(prediction.confidence)
        return None

    def _scores(self, image):
        import cv2
        from workspace.vision.tiles_v0_1.template_classifier import _feature
        query = _feature(image, region='gold_region')
        return [(tile, float(cv2.matchTemplate(query, ref, cv2.TM_CCOEFF_NORMED)[0, 0]))
                for tile, ref in self.references]

    def classify_opened_gold(self, image):
        from workspace.vision.tiles_v0_1.template_classifier import Classification
        original = self.ordinary.classify_gold_skin(image)
        if original.confidence >= .82:
            return original
        scores = self._scores(image)
        tile, score = max(scores, key=lambda item: item[1])
        # A lone same-skin nearest reference can confuse absent classes.
        # Prefer agreement with the original full-bank ranking.
        if tile == original.tile_id and .82 <= score <= 1.:
            return Classification(tile, score)
        # Resolve an old-template disagreement only when its competing class
        # has an actual opened-Gold reference and is rejected by that bank.
        # Multiple passing wan references require the separate rank check below.
        represented = {name for name, _ in scores}
        passing = {name for name, value in scores if .82 <= value <= 1.}
        if (original.tile_id in represented and passing == {tile}
                and all(value < .82 for name, value in scores if name == original.tile_id)):
            return Classification(tile, score)
        # Shared lower character can make several wan references pass.
        # Require the same winner on the numeral alone, with the badge excluded.
        if (original.tile_id in represented - passing and len(passing) > 1
                and (passing | {original.tile_id, tile}) <= WAN and .90 <= score <= 1.
                and self._rank_agrees(image, tile)):
            return Classification(tile, score)
        return original

    def _rank_agrees(self, image, tile):
        import cv2
        from workspace.vision.tiles_v0_1.template_classifier import _feature
        query = _feature(image, region='gold_region')[8:34, 4:34]
        scores = [(k, float(cv2.matchTemplate(query, ref[8:34, 4:34],
                   cv2.TM_CCOEFF_NORMED)[0, 0])) for k, ref in self.references if k in WAN]
        return (max(v for k, v in scores if k == tile) >= .88
                and all(v < .75 for k, v in scores if k != tile))

    def opened_gold_reference_supported(self, image, prediction):
        return prediction.confidence >= .82 and any(
            tile == prediction.tile_id and .82 <= score <= 1.
            for tile, score in self._scores(image))

    def trial_dot_ink(self, image, candidate):
        """Independent shape score for weak dot-suit candidates in trial mode."""
        return self._ink_scores(image, candidate, DOTS, (60,), .88)

    def trial_badged_draw(self, image, candidate):
        """Verify a dot draw under a warm-colored top-center UI badge."""
        import numpy as np
        if candidate not in DOTS:
            return None
        rgb = np.asarray(image.convert("RGB"))
        h, w = rgb.shape[:2]
        if min(h, w) < 16:
            return None
        r, g, b = rgb[:h//5, w//4:3*w//4].astype(np.int16).transpose(2, 0, 1)
        if ((r > 170) & (r-g > 20) & (g-b > 50)).mean() < .20:
            return None
        evidence = self.trial_dot_ink(image, candidate)
        if (evidence and evidence['second'] >= .88
                and evidence['score'] - evidence['rival'] >= .12):
            return evidence
        return None

    def trial_concealed_ink(self, image, candidate):
        """Playable faces use the ordinary tile scale, not the smaller indicator."""
        family = DOTS if candidate in DOTS else BAMBOO if candidate in BAMBOO else HONORS
        return self._ink_scores(image, candidate, family, (60,), .95)

    def trial_aligned_shape(self, image, candidate):
        """Check both ink overlap and centered contrast at the same alignment."""
        import cv2
        import numpy as np
        family = DOTS if candidate in DOTS else WAN
        if candidate not in family or any(v >= .82 for _, v in self._scores(image)):
            return None
        face = ink_face(image)
        if face is None:
            return None
        scaled = cv2.resize(face, (68, round(len(face) * 68 / 60)))
        canvas = cv2.copyMakeBorder(scaled, 25, 25, 3, 3, cv2.BORDER_CONSTANT)
        scores = []
        for tile, ref in self.ink_bank:
            if ref is None or len(ref) > len(canvas):
                continue
            patch = ref[4:-4, 2:-2]
            mask = np.ones_like(patch)
            mask[:len(patch) // 3, 36:] = 0
            matches = cv2.matchTemplate(canvas, patch, cv2.TM_CCORR_NORMED, mask=mask)
            _, value, _, (x, y) = cv2.minMaxLoc(matches)
            if np.isfinite(value) and 0 <= value <= 1:
                scores.append((value, tile, x, y, patch, mask))
        if not family.issubset({entry[1] for entry in scores}):
            return None
        scores.sort(key=lambda entry: entry[0], reverse=True)
        best, winner, x, y, patch, mask = scores[0]
        rival = next(v for v, k, *_ in scores if k != winner)
        if winner not in family or best < .97 or best - rival < .09:
            return None
        crop = canvas[y:y + len(patch), x:x + patch.shape[1]]
        a, b = crop[mask > 0], patch[mask > 0]
        if min(a.std(), b.std()) < .12:
            return None
        contrast = float(np.corrcoef(a, b)[0, 1])
        if not .94 <= contrast <= 1:
            return None
        other = next((v for v, k, *_ in scores[1:] if k == winner), 0.)
        return dict(tile=winner, score=best, contrast=contrast, rival=rival, second=other)

    def trial_scaled_ink(self, image, candidate):
        family = BAMBOO if candidate in BAMBOO else HONORS
        return self._ink_scores(image, candidate, family, (68,), .95)

    def trial_honor_recheck(self, image):
        """Rank all ink templates before accepting an honor over a weak dot."""
        return self._ink_scores(image, None, HONORS | DOTS, (68,), .98, rank_honor=True)

    def _ink_scores(self, image, candidate, family, widths, minimum, *, rank_honor=False):
        import cv2
        import numpy as np
        if (not rank_honor and candidate not in family) or not family.issubset({k for k, _ in self.ink_bank}):
            return None
        if any(value >= .82 for _, value in self._scores(image)):
            return None
        query = ink_face(image)
        if query is None:
            return None
        padded = [cv2.copyMakeBorder(cv2.resize(query, (w, round(len(query)*w/60))),
                  25, 25, 3, 3, cv2.BORDER_CONSTANT) for w in widths]
        scores = []
        for tile, ref in self.ink_bank:
            if ref is None or len(ref) > len(padded[0]):
                continue
            patch = ref[4:-4, 2:-2]
            mask = np.ones_like(patch)
            mask[:len(patch) // 3, 36:] = 0
            # One vote per original template regardless of scale count.
            score = max(float(np.max(cv2.matchTemplate(canvas, patch,
                        cv2.TM_CCORR_NORMED, mask=mask))) for canvas in padded)
            if np.isfinite(score) and 0 <= score <= 1:
                scores.append((tile, score))
        if not family.issubset({k for k, _ in scores}):
            return None
        if rank_honor:
            candidate = max(scores, key=lambda pair: pair[1])[0]
            if candidate not in HONORS:
                return None
        same = sorted((v for k, v in scores if k == candidate), reverse=True)
        rival = max(v for k, v in scores if k != candidate)
        if len(same) < 2 or same[0] < minimum or same[1] < .82 or same[0] - rival < .10:
            return None
        if rank_honor:
            if same[1] < .93 or same[0] - rival < .15:
                return None
            return dict(tile=candidate, score=same[0], second=same[1], rival=rival,
                        honor_recheck=True)
        return dict(tile=candidate, score=same[0], second=same[1], rival=rival)


WAN = frozenset(f'M{i}' for i in range(1, 10))
BAMBOO = frozenset(f'S{i}' for i in range(1, 10))
HONORS = frozenset(('E', 'SOUTH', 'W', 'N', 'R', 'G', 'B'))
DOTS = frozenset(f'P{i}' for i in range(1, 10))


def ink_face(image):
    import cv2
    import numpy as np
    from workspace.vision.tiles_v0_1.template_classifier import _normalize_gold_face
    face = np.asarray(_normalize_gold_face(image))
    height = round(len(face) * 60 / face.shape[1])
    if not 48 <= height <= 120:
        return None
    gray = cv2.resize(cv2.cvtColor(face, cv2.COLOR_RGB2GRAY), (60, height))
    ink = np.clip((145 - gray.astype('float32')) / 80, 0, 1)
    return cv2.GaussianBlur(ink, (5, 5), 1.2)
