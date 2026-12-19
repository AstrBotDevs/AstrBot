"""Behavioral tests for bounded telemetry text and attributes."""

import pytest

from astrbot.core.utils.telemetry import bounded_attributes, bounded_text


@pytest.mark.parametrize(
    ("value", "limit"),
    [
        ("", 0),
        ("", 16),
        ("hello", 5),
        ("hello", 16),
        ("ascii 80", 80 * 1024),
        ("x" * 200, 1024),
        ("z" * 8192, 16384),
        ("中文", 6),
        ("中文", 100),
        ("é" * 10, 20),
        ("e\u0301", 3),
        ("a\U0001f600b", 6),
    ],
)
def test_short_text_is_returned_unchanged(value, limit):
    result = bounded_text(value, limit)
    assert result == value
    assert result is value


def test_non_ascii_text_over_limit_is_truncated_without_splitting_char():
    value = "中" * 100
    result = bounded_text(value, 100)
    assert result.endswith(" [truncated]")
    assert result == "中" * 28 + " [truncated]"
    assert len(result.encode("utf-8")) <= 100


def test_ascii_text_over_limit_is_truncated_at_byte_boundary():
    result = bounded_text("a" * 100, 50)
    assert result == "a" * 34 + " [truncated]"


@pytest.mark.parametrize(
    ("limit", "expected"),
    [
        (-5, " [truncated]"),
        (-1, " [truncated]"),
        (0, " [truncated]"),
        (1, " [truncated]"),
        (15, "abc"),
        (16, "abc"),
    ],
)
def test_non_positive_and_tiny_limits_preserve_marker_contract(limit, expected):
    assert bounded_text("abc", limit) == expected


@pytest.mark.parametrize("limit", [-1, 5, 7, 11, 16, 16384])
def test_lone_surrogate_raises_unicode_encode_error(limit):
    with pytest.raises(UnicodeEncodeError):
        bounded_text("bad \ud800 text", limit)


def test_surrogate_before_limit_raises_and_late_surrogate_is_cut_off():
    with pytest.raises(UnicodeEncodeError):
        bounded_text("\ud800" + "a" * 10, 10)
    assert bounded_text("a" * 100 + "\ud800", 10) == " [truncated]"
    assert bounded_text("\ud800", 0) == " [truncated]"


def test_bounded_attributes_preserves_short_ascii_and_non_ascii_values():
    assert bounded_attributes({"ascii": "ok", "中文": "值"}) == {
        "ascii": "ok",
        "中文": "值",
    }


def test_subclass_isascii_override_does_not_bypass_byte_budget():
    class LyingAscii(str):
        def isascii(self):
            return True

    value = LyingAscii("中" * 10)
    result = bounded_text(value, 16)
    assert result.endswith(" [truncated]")
    assert len(result.encode()) <= 16
