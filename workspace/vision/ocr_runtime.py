"""Resolve offline OCR in the packaged Windows runtime without editing PATH."""
from pathlib import Path
import sys


def bundled_tesseract():
    if sys.platform != "win32":
        return None
    folder = Path(sys.executable).resolve().parent / "ocr"
    exe = folder / "tesseract.exe"
    if exe.is_file() and (folder / "tessdata" / "eng.traineddata").is_file():
        return str(exe)
    return None
