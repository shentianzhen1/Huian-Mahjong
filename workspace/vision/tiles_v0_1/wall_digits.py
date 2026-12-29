"""Small yellow wall counter in the Huian status line, independent of hand OCR."""
import cv2
import numpy as np

# Hand-authored 5 by 7 stroke patterns. Compare ink density, not raw pixels.
_PATTERNS = (
    "01110 10001 10001 10001 10001 10001 01110",
    "00011 01111 10011 00011 00011 00011 00011",
    "01110 10001 00001 00010 00100 01000 11111",
    "01110 10001 00010 00110 00001 10001 01110",
    "00010 00110 01010 01010 10010 11111 00010",
    "11111 10000 11110 10001 00001 10001 01110",
    "01110 10000 10100 11011 10001 10001 01110",
    "11111 00010 00110 00100 00100 01000 01000",
    "01110 10001 11011 01110 10001 10001 01110",
    "01110 10001 10001 11011 00101 10001 01110",
)
_BANK = np.array([[int(c) for c in s if c != " "] for s in _PATTERNS], dtype=np.float32)
_BANK /= np.linalg.norm(_BANK, axis=1, keepdims=True)


def _digit(tile):
    ink = cv2.resize(tile.astype(np.float32), (5, 7), interpolation=cv2.INTER_AREA).ravel()
    scores = _BANK @ ink / max(float(np.linalg.norm(ink)), 1e-6)
    second, first = scores.argsort()[-2:]
    if scores[first] < .82 or scores[first] - scores[second] < .025:
        return None
    return str(first)


def yellow_digits(crop):
    """None means no yellow signal. Empty string means present but ambiguous."""
    r, g, b = np.asarray(crop.convert("RGB"), dtype=np.int16).transpose(2, 0, 1)
    signal = (r > 145) & (g > 140) & (r - b > 65) & (g - b > 65)
    height, width = signal.shape
    if signal.sum() < height * width * .01:
        return None
    columns = signal.sum(axis=0) >= max(1, round(height * .02))
    spans = np.flatnonzero(np.diff(np.r_[False, columns, False])).reshape(-1, 2)
    spans = [(a, b) for a, b in spans if b - a >= width * .045]
    if len(spans) not in (2, 3):
        return ""
    if abs((spans[0][0] + spans[-1][1]) / width - 1) > .18:
        return ""
    digits = []
    for left, right in spans:
        patch = signal[:, left:right]
        rows = np.flatnonzero(patch.any(axis=1))
        y, end = rows[0], rows[-1] + 1
        if (y == 0 or end == height or not .32 <= (end-y)/height <= .62
                or not .22 <= (right-left)/(end-y) <= .84):
            return ""
        digit = _digit(patch[y:end])
        if digit is None:
            return ""
        digits.append(digit)
    return "".join(digits) if digits[0] != "0" else ""
