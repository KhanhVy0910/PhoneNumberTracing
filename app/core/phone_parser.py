"""Phone number validation, normalization, masking, and variant generation using phonenumbers."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

import phonenumbers
from phonenumbers import PhoneNumberFormat, PhoneNumberType

from app.schemas.search import ParsedPhoneInfo

_CLEANUP_RE = re.compile(r"[^\d+]")


class PhoneValidationError(ValueError):
    """Raised when an input string cannot be parsed into a valid phone number."""


def mask_phone(number_str: str) -> str:
    """Return a privacy-safe masked representation of a phone number."""
    cleaned = (number_str or "").strip()
    if len(cleaned) <= 5:
        return "*" * len(cleaned)
    prefix_len = 4 if cleaned.startswith("+") else 3
    return f"{cleaned[:prefix_len]}{'*' * max(3, len(cleaned) - prefix_len - 3)}{cleaned[-3:]}"


def _build_variants(
    e164: str,
    national: str,
    intl_fmt: str,
    nat_fmt: str,
    country_code: int,
) -> list[str]:
    """Generate common public formatting variants for OSINT queries.

    Prioritizes formats most frequently written in Vietnamese social posts,
    profile bios, and comments (e.g., 0912345678, 0912.345.678, 0912 345 678).
    """
    variants: list[str] = []

    def _add(val: str) -> None:
        v = val.strip()
        if v and v not in variants:
            variants.append(v)

    _add(national)

    # Prioritize common VN 10-digit groupings used in posts, bios, and comments
    if national.startswith("0") and len(national) == 10:
        g433_dot = f"{national[:4]}.{national[4:7]}.{national[7:]}"
        g433_space = f"{national[:4]} {national[4:7]} {national[7:]}"
        g433_dash = f"{national[:4]}-{national[4:7]}-{national[7:]}"
        g334_dot = f"{national[:3]}.{national[3:6]}.{national[6:]}"
        g334_space = f"{national[:3]} {national[3:6]} {national[6:]}"
        _add(g433_dot)
        _add(g433_space)
        _add(e164)
        for item in (g433_dash, g334_dot, g334_space):
            _add(item)
    else:
        _add(e164)

    digits_only_e164 = e164.lstrip("+")
    _add(digits_only_e164)
    _add(intl_fmt)
    _add(nat_fmt)

    # Dotted and hyphenated variants from libphonenumber groupings
    if " " in nat_fmt:
        _add(nat_fmt.replace(" ", "."))
        _add(nat_fmt.replace(" ", "-"))
    if " " in intl_fmt:
        _add(intl_fmt.replace(" ", "-"))
        _add(intl_fmt.replace(" ", "."))

    # +84 09... variant sometimes seen in poorly formatted VN pages
    if country_code == 84 and national.startswith("0"):
        _add(f"+84 {national}")
        _add(f"+84{national}")

    return variants


@dataclass(frozen=True)
class ParsedPhone:
    """Rich parsed phone object kept in-memory for the active search only."""

    info: ParsedPhoneInfo
    raw_cleaned: str

    @property
    def e164(self) -> str:
        return self.info.e164

    @property
    def national(self) -> str:
        return self.info.national

    @property
    def variants(self) -> list[str]:
        return self.info.variants


def parse_phone_number(raw_input: str, default_region: str = "VN") -> ParsedPhone:
    """Validate and normalize a phone number using google/libphonenumber.

    Does NOT infer owner identity or current telecom carrier from prefixes.
    """
    raw = (raw_input or "").strip()
    if not raw:
        raise PhoneValidationError("Phone number cannot be empty.")

    cleaned = _CLEANUP_RE.sub("", raw)
    # Handle 84xxxxxxxxx without leading '+' when region is VN
    if (
        default_region.upper() == "VN"
        and not cleaned.startswith("+")
        and cleaned.startswith("84")
        and len(cleaned) >= 11
    ):
        cleaned = "+" + cleaned

    try:
        parsed = phonenumbers.parse(cleaned, default_region.upper())
    except phonenumbers.NumberParseException as exc:
        raise PhoneValidationError(f"Invalid phone number format: {exc}") from exc

    if not phonenumbers.is_possible_number(parsed) or not phonenumbers.is_valid_number(parsed):
        raise PhoneValidationError(
            "Phone number is not valid for the selected region or international format."
        )

    number_type = phonenumbers.number_type(parsed)
    if number_type == PhoneNumberType.UNKNOWN:
        raise PhoneValidationError("Unrecognized phone number type.")

    e164 = phonenumbers.format_number(parsed, PhoneNumberFormat.E164)
    national = phonenumbers.format_number(parsed, PhoneNumberFormat.NATIONAL)
    national_digits = re.sub(r"\D", "", national)
    if not national_digits.startswith("0") and parsed.country_code == 84:
        national_digits = "0" + str(parsed.national_number)
    elif not national_digits:
        national_digits = str(parsed.national_number)

    intl_fmt = phonenumbers.format_number(parsed, PhoneNumberFormat.INTERNATIONAL)
    nat_fmt = phonenumbers.format_number(parsed, PhoneNumberFormat.NATIONAL)
    region_code = phonenumbers.region_code_for_number(parsed) or default_region.upper()

    area_code_len = phonenumbers.length_of_geographical_area_code(parsed)
    nsn = phonenumbers.national_significant_number(parsed)
    area_code = nsn[:area_code_len] if area_code_len > 0 else None

    variants = _build_variants(
        e164=e164,
        national=national_digits,
        intl_fmt=intl_fmt,
        nat_fmt=nat_fmt,
        country_code=parsed.country_code,
    )
    phone_hash = hashlib.sha256(e164.encode("utf-8")).hexdigest()

    info = ParsedPhoneInfo(
        is_valid=True,
        input_masked=mask_phone(national_digits),
        e164=e164,
        national=national_digits,
        international_formatted=intl_fmt,
        national_formatted=nat_fmt,
        country_code=parsed.country_code,
        region_code=region_code,
        area_code=area_code,
        variants=variants,
        phone_hash=phone_hash,
    )
    return ParsedPhone(info=info, raw_cleaned=cleaned)


def parse_keyword_query(raw_input: str) -> ParsedPhone:
    """Wrap an arbitrary search keyword/string into ParsedPhone without phone-format validation."""
    cleaned = re.sub(r"[\r\n\t]+", " ", (raw_input or "")).strip()
    if len(cleaned) < 2:
        raise PhoneValidationError("Keyword must be at least 2 characters.")
    if len(cleaned) > 120:
        raise PhoneValidationError("Keyword must be 120 characters or fewer.")

    variants: list[str] = [cleaned]
    if cleaned.startswith("@") and len(cleaned) > 2:
        variants.append(cleaned[1:])

    display_label = cleaned if len(cleaned) <= 32 else cleaned[:29] + "..."
    kw_hash = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()

    info = ParsedPhoneInfo(
        is_valid=True,
        input_masked=display_label,
        e164=cleaned,
        national=cleaned,
        international_formatted=cleaned,
        national_formatted=cleaned,
        country_code=0,
        region_code="KW",
        area_code=None,
        variants=variants,
        phone_hash=kw_hash,
    )
    return ParsedPhone(info=info, raw_cleaned=cleaned)
