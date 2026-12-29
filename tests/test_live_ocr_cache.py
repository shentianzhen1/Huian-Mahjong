import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

from workspace.vision.tiles_v0_1.live_ocr import LiveOCRCache


class Crop(bytearray):
    shape = (1, 2)
    class flags:
        c_contiguous = True
    class dtype:
        str = "|u1"


class LiveOCRCacheTests(unittest.TestCase):
    def test_exact_content_shape_and_session(self):
        backend = Mock(side_effect=["1", "2", "3", "4"])
        reader = LiveOCRCache(backend)
        self.assertEqual(reader(Crop(b"ab")), "1")
        self.assertEqual(reader(Crop(b"ab")), "1")
        self.assertEqual(reader(Crop(b"ac")), "2")
        other = Crop(b"ab")
        other.shape = (2, 1)
        self.assertEqual(reader(other), "3")
        self.assertEqual(LiveOCRCache(backend)(Crop(b"ab")), "4")

    def test_errors_and_empty_text_are_not_reused(self):
        reader = LiveOCRCache(Mock(side_effect=[TimeoutError, "", "1/8"]))
        with self.assertRaises(TimeoutError):
            reader(Crop(b"aa"))
        self.assertEqual(reader(Crop(b"aa")), "")
        self.assertEqual(reader(Crop(b"aa")), "1/8")
        self.assertEqual(reader.misses, 3)

    def test_same_key_shares_work_and_different_keys_run_concurrently(self):
        gate = Barrier(2, timeout=5)
        def classify(crop):
            gate.wait()
            return crop.decode()
        reader = LiveOCRCache(classify)
        with ThreadPoolExecutor(max_workers=3) as pool:
            values = list(pool.map(reader, (Crop(b"aa"), Crop(b"aa"), Crop(b"ab"))))
        self.assertEqual(values, ["aa", "aa", "ab"])
        self.assertEqual((reader.misses, reader.hits), (2, 1))

    def test_evicts_old_crops(self):
        reader = LiveOCRCache(lambda c: "2")
        for i in range(33):
            reader(Crop([i, 0]))
        reader(Crop([0, 0]))
        self.assertEqual(reader.misses, 34)


class OCRDiagnosticsTests(unittest.TestCase):
    def test_engine_priority_and_missing_windows(self):
        from unittest.mock import patch
        from workspace.hint_alpha.video_test import ocr_source, summarize_video_test

        with patch("workspace.vision.ocr_runtime.bundled_tesseract") as bundled, patch("shutil.which") as system:
            bundled.return_value = "bundled.exe"
            self.assertEqual(ocr_source(), "内置")
            system.assert_not_called()
            bundled.return_value = None
            system.return_value = "system.exe"
            self.assertEqual(ocr_source(), "系统")
            system.return_value = None
            self.assertEqual(ocr_source(), "未找到")
        rows = [{"error": "OCRExecutableMissing: missing"}, {"error": "Timeout: slow"}]
        result = summarize_video_test([], rows, {"width": 2796, "height": 1290})
        self.assertEqual(result["public_state"]["missing_ocr_windows"], 1)
