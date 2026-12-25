"""Verified-reference candidate matching for the explicit opened-Gold role."""


class OpenedGoldReferenceClassifier:
    def __init__(self, ordinary, references, ink_bank=()):
        self.ink_bank = tuple(ink_bank)
        self.ordinary = ordinary
        self.references = references
        self.opened_gold_reference_count = len(references)

    def __getattr__(self, name):
        return getattr(self.ordinary, name)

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
        # Missing-class nearest matches and multiple passing classes abstain.
        represented = {name for name, _ in scores}
        passing = {name for name, value in scores if .82 <= value <= 1.}
        if (original.tile_id in represented and passing == {tile}
                and all(value < .82 for name, value in scores if name == original.tile_id)):
            return Classification(tile, score)
        return original

    def opened_gold_reference_supported(self, image, prediction):
        return prediction.confidence >= .82 and any(
            tile == prediction.tile_id and .82 <= score <= 1.
            for tile, score in self._scores(image))

    def trial_dot_ink(self, image, candidate):
        """Independent shape score for weak dot-suit candidates in trial mode."""
        import cv2
        import numpy as np
        if candidate not in DOTS or not DOTS.issubset({k for k, _ in self.ink_bank}):
            return None
        if any(value >= .82 for _, value in self._scores(image)):
            return None
        query = ink_face(image)
        if query is None:
            return None
        padded = cv2.copyMakeBorder(query, 25, 25, 3, 3, cv2.BORDER_CONSTANT)
        scores = []
        for tile, ref in self.ink_bank:
            if ref is None or len(ref) > len(padded):
                continue
            patch = ref[4:-4, 2:-2]
            mask = np.ones_like(patch)
            mask[:len(patch) // 3, 36:] = 0
            values = cv2.matchTemplate(padded, patch, cv2.TM_CCORR_NORMED, mask=mask)
            score = float(np.max(values))
            if np.isfinite(score) and 0 <= score <= 1:
                scores.append((tile, score))
        if not DOTS.issubset({k for k, _ in scores}):
            return None
        same = sorted((v for k, v in scores if k == candidate), reverse=True)
        rival = max(v for k, v in scores if k != candidate)
        if len(same) < 2 or same[0] < .88 or same[1] < .82 or same[0] - rival < .10:
            return None
        return dict(tile=candidate, score=same[0], second=same[1], rival=rival)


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
