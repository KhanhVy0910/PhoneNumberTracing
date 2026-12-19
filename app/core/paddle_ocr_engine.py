"""Local PaddleOCR engine wrapper supporting Vietnamese and English text extraction."""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

logger = logging.getLogger("phonescope.ocr")


@dataclass(frozen=True)
class OcrExtractionOutput:
    """Raw text and average confidence (0-100) produced by PaddleOCR."""

    text: str
    confidence: float
    line_count: int


class PaddleOcrEngine:
    """Thread-safe lazy singleton wrapper around PaddleOCR (compatible with v2.x and v3.x)."""

    def __init__(self, lang: str = "vi") -> None:
        self._lang = lang
        self._ocr: Any = None
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._init_error: Optional[str] = None

    def _get_instance(self) -> Any:
        if self._ocr is not None:
            return self._ocr
        with self._lock:
            if self._ocr is not None:
                return self._ocr
            # Disable PaddleX connectivity check & oneDNN PIR incompatibilities on Windows CPU
            os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
            os.environ.setdefault("FLAGS_use_mkldnn", "0")
            from paddleocr import PaddleOCR

            try:
                # PaddleOCR v3.x signature
                self._ocr = PaddleOCR(
                    lang=self._lang,
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=True,
                    enable_mkldnn=False,
                )
            except TypeError:
                # Fallback to PaddleOCR v2.x signature
                self._ocr = PaddleOCR(
                    use_angle_cls=True,
                    lang=self._lang,
                    show_log=False,
                )
            return self._ocr

    def extract(self, cv_image: np.ndarray) -> OcrExtractionOutput:
        """Run OCR synchronously on a preprocessed OpenCV BGR image (serialized for thread safety)."""
        ocr = self._get_instance()
        lines: list[str] = []
        scores: list[float] = []

        with self._infer_lock:
            if hasattr(ocr, "predict"):
                results = ocr.predict(cv_image)
                for res in results or []:
                    # PaddleX / PaddleOCR v3 result object or dict
                    data = res if isinstance(res, dict) else getattr(res, "json", None) or {}
                    if isinstance(data, dict) and "res" in data and isinstance(data["res"], dict):
                        data = data["res"]
                    rec_texts = (
                        data.get("rec_texts")
                        if isinstance(data, dict)
                        else getattr(res, "rec_texts", None)
                    ) or []
                    rec_scores = (
                        data.get("rec_scores")
                        if isinstance(data, dict)
                        else getattr(res, "rec_scores", None)
                    ) or []
                    for idx, txt in enumerate(rec_texts):
                        t_clean = str(txt).strip()
                        if t_clean:
                            lines.append(t_clean)
                            if idx < len(rec_scores):
                                scores.append(float(rec_scores[idx]))
            else:
                raw = ocr.ocr(cv_image, cls=True)
                for page in raw or []:
                    if not page:
                        continue
                    for line in page:
                        if not line or len(line) < 2:
                            continue
                        txt_conf = line[1]
                        if isinstance(txt_conf, (list, tuple)) and len(txt_conf) >= 2:
                            t_clean = str(txt_conf[0]).strip()
                            if t_clean:
                                lines.append(t_clean)
                                scores.append(float(txt_conf[1]))

        mean_conf = round((sum(scores) / len(scores)) * 100.0, 2) if scores else 0.0
        return OcrExtractionOutput(
            text="\n".join(lines),
            confidence=min(100.0, max(0.0, mean_conf)),
            line_count=len(lines),
        )
