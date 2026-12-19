"""Structured logging with automatic phone-number masking."""

from __future__ import annotations

import logging
import re

_PHONE_LOG_PATTERN = re.compile(r"(?<!\w)(\+?\d[\d\s.\-]{6,16}\d)(?!\w)")


def mask_phone_in_text(text: str) -> str:
    """Mask phone-number-like digit sequences in free text for safe logging."""
    def _repl(match: re.Match[str]) -> str:
        raw = match.group(1)
        digits = re.sub(r"\D", "", raw)
        if len(digits) < 8 or len(digits) > 15:
            return raw
        prefix = raw[:3] if raw.startswith("+") else raw[:2]
        suffix = digits[-2:]
        return f"{prefix}{'*' * max(4, len(digits) - 4)}{suffix}"

    return _PHONE_LOG_PATTERN.sub(_repl, text)


class PhoneMaskingFilter(logging.Filter):
    """Logging filter that redacts phone numbers from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_phone_in_text(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    mask_phone_in_text(arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: mask_phone_in_text(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configure root logger with phone-masking filter."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.addFilter(PhoneMaskingFilter())

    root_logger = logging.getLogger("phonescope")
    root_logger.setLevel(numeric_level)
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.propagate = False
    return root_logger
