"""Unit tests for phone_parser (validation, E.164 normalization, masking, variants)."""

import pytest

from app.core.phone_parser import PhoneValidationError, mask_phone, parse_phone_number


def test_parse_vietnamese_national_format():
    parsed = parse_phone_number("0912345678", default_region="VN")
    assert parsed.info.is_valid is True
    assert parsed.e164 == "+84912345678"
    assert parsed.national == "0912345678"
    assert parsed.info.country_code == 84
    assert parsed.info.region_code == "VN"
    assert "0912.345.678" in parsed.variants
    assert "0912-345-678" in parsed.variants
    assert "+84912345678" in parsed.variants
    assert "84912345678" in parsed.variants


def test_parse_vietnamese_e164_and_separators():
    parsed = parse_phone_number("+84 912-345.678", default_region="VN")
    assert parsed.e164 == "+84912345678"
    assert parsed.national == "0912345678"


def test_parse_vietnamese_84_without_plus():
    parsed = parse_phone_number("84912345678", default_region="VN")
    assert parsed.e164 == "+84912345678"
    assert parsed.national == "0912345678"


def test_parse_landline_area_code():
    parsed = parse_phone_number("02101234567", default_region="VN")
    assert parsed.info.is_valid is True
    assert parsed.e164 == "+842101234567"
    assert parsed.info.area_code == "210"


def test_invalid_phone_raises_error():
    with pytest.raises(PhoneValidationError):
        parse_phone_number("123", default_region="VN")

    with pytest.raises(PhoneValidationError):
        parse_phone_number("", default_region="VN")

    with pytest.raises(PhoneValidationError):
        parse_phone_number("not-a-phone", default_region="VN")


def test_mask_phone_hides_middle_digits():
    masked = mask_phone("0912345678")
    assert masked.startswith("091")
    assert masked.endswith("678")
    assert "2345" not in masked
