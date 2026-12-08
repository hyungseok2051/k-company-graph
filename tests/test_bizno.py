"""Business number normalisation + the official checksum."""

from __future__ import annotations

import pytest

from app.bizno import (
    BizNoError,
    checksum_digit,
    corp_code_hint,
    format_biz_no,
    is_valid_biz_no,
    normalize_biz_no,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("220-81-62517", "2208162517"),
        ("220 81 62517", "2208162517"),
        ("220.81.62517", "2208162517"),
        (" 2208162517 ", "2208162517"),
        (1248100998, "1248100998"),
    ],
)
def test_normalizes_every_display_form(raw, expected):
    assert normalize_biz_no(raw) == expected


def test_format_roundtrip():
    digits = normalize_biz_no("124-81-00998")
    assert format_biz_no(digits) == "124-81-00998"


@pytest.mark.parametrize("digits", ["2208162517", "1248100998", "1234567891"])
def test_accepts_real_checksums(digits):
    assert normalize_biz_no(digits) == digits
    assert is_valid_biz_no(digits)


def test_rejects_wrong_check_digit():
    with pytest.raises(BizNoError) as excinfo:
        normalize_biz_no("123-45-67890")
    assert excinfo.value.code == "invalid_biz_no_checksum"


def test_rejects_leading_zero():
    with pytest.raises(BizNoError) as excinfo:
        normalize_biz_no("012-34-56789")
    assert excinfo.value.code == "invalid_biz_no_prefix"


@pytest.mark.parametrize("raw", ["12345", "123456789012", "220-81-6251"])
def test_rejects_wrong_length(raw):
    with pytest.raises(BizNoError) as excinfo:
        normalize_biz_no(raw)
    assert excinfo.value.code == "invalid_biz_no_length"


def test_rejects_non_digits():
    with pytest.raises(BizNoError) as excinfo:
        normalize_biz_no("220-81-6251a")
    assert excinfo.value.code == "invalid_biz_no_format"


def test_rejects_empty():
    with pytest.raises(BizNoError):
        normalize_biz_no("   ")


def test_rejects_all_zero():
    with pytest.raises(BizNoError):
        normalize_biz_no("0000000000")


def test_checksum_helper_matches_known_numbers():
    assert checksum_digit("220816251") == 7
    assert checksum_digit("124810099") == 8


def test_is_valid_returns_false_instead_of_raising():
    assert is_valid_biz_no("123-45-67890") is False
    assert is_valid_biz_no("garbage") is False


def test_corp_code_hint():
    assert corp_code_hint("00126380") == "00126380"
    assert corp_code_hint("123") is None
    assert corp_code_hint(None) is None
