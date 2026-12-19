"""Image validation, EXIF orientation correction, OpenCV preprocessing, and preview generation."""

from __future__ import annotations

import base64
import hashlib
import io
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageOps

ALLOWED_MIME_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/bmp",
    "image/tiff",
}

MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMAGE_DIMENSION = 4096
TARGET_MAX_OCR_EDGE = 1800
MIN_UPSCALE_EDGE = 360


class UnsupportedImageError(ValueError):
    """Raised when an image fails MIME, signature, size, or dimension checks."""


@dataclass
class PreprocessedImage:
    """Validated, preprocessed OpenCV BGR image and metadata."""

    image_hash: str
    cv_image: np.ndarray
    preview_data_url: str
    mime_type: str
    width: int
    height: int


def detect_image_signature(raw_bytes: bytes) -> Optional[str]:
    """Identify image MIME type from magic-byte signature (never trust filename/header alone)."""
    if len(raw_bytes) < 12:
        return None
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp"
    if raw_bytes.startswith(b"BM"):
        return "image/bmp"
    if raw_bytes.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    return None


def validate_and_preprocess_image(
    raw_bytes: bytes,
    declared_mime: Optional[str] = None,
    max_bytes: int = MAX_IMAGE_BYTES,
    max_dimension: int = MAX_IMAGE_DIMENSION,
) -> PreprocessedImage:
    """Validate signature/dimensions, correct orientation, enhance contrast & denoise."""
    if not raw_bytes:
        raise UnsupportedImageError("Empty image payload.")
    if len(raw_bytes) > max_bytes:
        raise UnsupportedImageError(
            f"Image size ({len(raw_bytes)} bytes) exceeds limit ({max_bytes} bytes)."
        )

    detected_mime = detect_image_signature(raw_bytes)
    if detected_mime is None:
        raise UnsupportedImageError("Unsupported or unrecognized image file signature.")

    if declared_mime:
        base_declared = declared_mime.split(";", 1)[0].strip().lower()
        if base_declared and base_declared not in ALLOWED_MIME_TYPES:
            raise UnsupportedImageError(f"Unsupported declared MIME type: {base_declared}")

    image_hash = hashlib.sha256(raw_bytes).hexdigest()

    try:
        with Image.open(io.BytesIO(raw_bytes)) as pil_img:
            pil_img.verify()
        with Image.open(io.BytesIO(raw_bytes)) as pil_img:
            width, height = pil_img.size
            if width <= 0 or height <= 0:
                raise UnsupportedImageError("Invalid zero-dimension image.")
            if width > max_dimension or height > max_dimension:
                raise UnsupportedImageError(
                    f"Image dimensions ({width}x{height}) exceed max {max_dimension}px."
                )
            # Correct EXIF orientation (e.g. rotated mobile screenshots/photos)
            oriented = ImageOps.exif_transpose(pil_img)
            if oriented.mode != "RGB":
                oriented = oriented.convert("RGB")

            # Build lightweight thumbnail preview (max 320px wide)
            thumb = oriented.copy()
            thumb.thumbnail((320, 320))
            thumb_buf = io.BytesIO()
            thumb.save(thumb_buf, format="JPEG", quality=75)
            preview_b64 = base64.b64encode(thumb_buf.getvalue()).decode("ascii")
            preview_data_url = f"data:image/jpeg;base64,{preview_b64}"

            rgb_arr = np.array(oriented)
    except UnsupportedImageError:
        raise
    except Exception as exc:
        raise UnsupportedImageError(f"Corrupt or unreadable image data: {exc}") from exc

    bgr = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2BGR)
    h, w = bgr.shape[:2]
    max_edge = max(h, w)

    # Resize when too small (upscale) or too large (downscale) for OCR clarity
    if max_edge < MIN_UPSCALE_EDGE:
        scale = min(2.0, MIN_UPSCALE_EDGE / max(1, max_edge))
        bgr = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    elif max_edge > TARGET_MAX_OCR_EDGE:
        scale = TARGET_MAX_OCR_EDGE / max_edge
        bgr = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    # Improve contrast on luminance channel via CLAHE
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    l_enhanced = clahe.apply(l_ch)
    enhanced = cv2.cvtColor(cv2.merge((l_enhanced, a_ch, b_ch)), cv2.COLOR_LAB2BGR)

    # Gentle edge-preserving denoising
    denoised = cv2.bilateralFilter(enhanced, d=5, sigmaColor=40, sigmaSpace=40)

    out_h, out_w = denoised.shape[:2]
    return PreprocessedImage(
        image_hash=image_hash,
        cv_image=denoised,
        preview_data_url=preview_data_url,
        mime_type=detected_mime,
        width=out_w,
        height=out_h,
    )
