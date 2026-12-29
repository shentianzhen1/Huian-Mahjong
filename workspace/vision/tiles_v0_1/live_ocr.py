"""Share deterministic OCR text, never observations or votes, in one live session."""
from collections import OrderedDict
from concurrent.futures import Future
from hashlib import sha256
from threading import Lock


class LiveOCRCache:
    """One bounded cache per backend and whitelist; concurrent misses share work."""

    def __init__(self, backend):
        self.backend = backend
        self._lock = Lock()
        self._entries = OrderedDict()
        self._pending = {}
        self.hits = self.misses = 0

    def __call__(self, crop):
        # Prepared score crops may span several MB. Retain no frame pixels.
        data = crop if crop.flags.c_contiguous else crop.tobytes()
        key = (crop.shape, crop.dtype.str, sha256(data).digest())
        with self._lock:
            if key in self._entries:
                self.hits += 1
                self._entries.move_to_end(key)
                return self._entries[key]
            pending = self._pending.get(key)
            owner = pending is None
            if owner:
                self.misses += 1
                pending = self._pending[key] = Future()
            else:
                self.hits += 1
        if not owner:
            return pending.result()
        try:
            text = self.backend(crop)
            if text:
                with self._lock:
                    self._entries[key] = text
                    if len(self._entries) > 32:
                        self._entries.popitem(last=False)
            pending.set_result(text)
            return text
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self._lock:
                del self._pending[key]


def live_public_reader():
    from .public_state_reader import PublicStateReader
    from .public_state_scores import TesseractCLIBackend

    return PublicStateReader(
        score_backend=LiveOCRCache(TesseractCLIBackend()),
        status_backend=LiveOCRCache(TesseractCLIBackend(whitelist="0123456789/")),
        stop_on_score_majority=True,
        parallel_frames=True,
    )
