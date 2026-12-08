"""Korean business registration number (사업자등록번호) handling.

Normalisation + the official checksum. The checksum is what makes a lookup cheap
to reject: 10 digits that fail it are never a real business number, so the API
can answer a typo with 422 before spending a single source call.
"""

from __future__ import annotations

import re

_DIGITS = re.compile(r"^\d{10}$")
# Weights for the first nine digits; the tenth is the check digit.
_WEIGHTS = (1, 3, 7, 1, 3, 7, 1, 3, 5)


class BizNoError(ValueError):
    """Raised for a business number that cannot be a real one."""

    def __init__(self, message: str, *, code: str = "invalid_biz_no"):
        super().__init__(message)
        self.code = code


def strip_biz_no(raw: str) -> str:
    """Remove separators only (hyphen, space, dot, en-dash)."""
    if raw is None:
        raise BizNoError("사업자등록번호가 없습니다.")
    cleaned = str(raw).strip()
    for token in ("-", " ", ".", "‐", "–", "—", "/", "_"):
        cleaned = cleaned.replace(token, "")
    return cleaned


def checksum_digit(first_nine: str) -> int:
    """Return the expected check digit for the first nine digits."""
    if len(first_nine) != 9 or not first_nine.isdigit():
        raise BizNoError("체크섬 계산에는 숫자 9자리가 필요합니다.")
    total = sum(int(d) * w for d, w in zip(first_nine, _WEIGHTS))
    total += (int(first_nine[8]) * 5) // 10
    return (10 - total % 10) % 10


def is_valid_biz_no(raw: str) -> bool:
    try:
        normalize_biz_no(raw)
    except BizNoError:
        return False
    return True


def normalize_biz_no(raw: str) -> str:
    """Normalise ``000-00-00000`` to ``0000000000`` and validate it.

    Raises :class:`BizNoError` with a user-facing Korean reason.
    """
    digits = strip_biz_no(raw)
    if not digits:
        raise BizNoError("사업자등록번호가 비어 있습니다.")
    if not digits.isdigit():
        raise BizNoError(
            "사업자등록번호는 숫자 10자리여야 합니다.",
            code="invalid_biz_no_format",
        )
    if len(digits) != 10:
        raise BizNoError(
            f"사업자등록번호는 10자리여야 합니다 (입력 {len(digits)}자리).",
            code="invalid_biz_no_length",
        )
    if digits == "0" * 10 or digits[0] == "0":
        raise BizNoError(
            "0으로 시작하는 사업자등록번호는 발급되지 않습니다.",
            code="invalid_biz_no_prefix",
        )
    expected = checksum_digit(digits[:9])
    if int(digits[9]) != expected:
        raise BizNoError(
            "사업자등록번호 체크섬이 맞지 않습니다. 번호를 다시 확인해 주세요.",
            code="invalid_biz_no_checksum",
        )
    return digits


def format_biz_no(digits: str) -> str:
    """``0000000000`` -> ``000-00-00000`` (display only)."""
    value = strip_biz_no(digits)
    if not _DIGITS.match(value):
        return value
    return f"{value[:3]}-{value[3:5]}-{value[5:]}"


def corp_code_hint(value: str | None) -> str | None:
    """Validate an 8-digit OpenDART corp_code (고유번호) hint."""
    if not value:
        return None
    candidate = str(value).strip()
    if re.fullmatch(r"\d{8}", candidate):
        return candidate
    return None
