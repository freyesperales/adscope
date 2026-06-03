"""Tests for ``src.sources.google_parser``.

These only exercise pure parsing — no Playwright, no network. Run with::

    python -m pytest tests/test_google_parser.py -q
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.sources.base import AdFormat, Platform
from src.sources.google_parser import (
    build_ad_record,
    parse_countries,
    parse_date,
    parse_format,
)


# ----------------------------------------------------------- parse_date


def test_parse_date_short_month() -> None:
    assert parse_date("Sep 15, 2024") == datetime(2024, 9, 15, tzinfo=timezone.utc)


def test_parse_date_full_month_european_order() -> None:
    assert parse_date("15 September 2024") == datetime(
        2024, 9, 15, tzinfo=timezone.utc
    )


def test_parse_date_with_range_suffix() -> None:
    # We always return the LEAD date — callers asking for the trailing
    # half pass it separately.
    assert parse_date("Sep 15, 2024 — present") == datetime(
        2024, 9, 15, tzinfo=timezone.utc
    )


def test_parse_date_with_label_prefix() -> None:
    assert parse_date("First shown: Sep 15, 2024") == datetime(
        2024, 9, 15, tzinfo=timezone.utc
    )


def test_parse_date_malformed_returns_none() -> None:
    assert parse_date("nope nope nope") is None


def test_parse_date_empty_returns_none() -> None:
    assert parse_date("") is None


# ----------------------------------------------------------- parse_format


@pytest.mark.parametrize(
    "chip,expected",
    [
        ("Image", AdFormat.IMAGE),
        ("Video", AdFormat.VIDEO),
        ("Text", AdFormat.TEXT),
        ("Search", AdFormat.TEXT),
        ("Carousel", AdFormat.CAROUSEL),
        ("YouTube", AdFormat.VIDEO),
        ("Something Google Added In 2027", AdFormat.UNKNOWN),
        ("", AdFormat.UNKNOWN),
    ],
)
def test_parse_format(chip: str, expected: AdFormat) -> None:
    assert parse_format(chip) is expected


# --------------------------------------------------------- parse_countries


def test_parse_countries_single() -> None:
    assert parse_countries("France") == ["FR"]


def test_parse_countries_comma_separated() -> None:
    assert parse_countries("United States, Germany") == ["US", "DE"]


def test_parse_countries_passthrough_iso_codes() -> None:
    assert parse_countries("US, DE") == ["US", "DE"]


def test_parse_countries_unknown_dropped() -> None:
    # Unknown name -> silently dropped (warning logged).
    assert parse_countries("Atlantis, Germany") == ["DE"]


def test_parse_countries_empty() -> None:
    assert parse_countries("") == []


# --------------------------------------------------------- build_ad_record


def _typical_raw() -> dict:
    return {
        "id": "CR1234567890",
        "advertiser": "Acme Roofing Co.",
        "format_chip": "Image",
        "first_shown": "Sep 15, 2024",
        "last_shown": "Oct 1, 2024",
        "regions": "United States, Germany",
        "creative_urls": [
            "https://tpc.googlesyndication.com/asnp/img/x.png",
            "",  # the scraper sometimes yields empties — should be filtered
        ],
        "landing_url": "https://acme.example.com/roofs",
        "headline": "Get a roof in 7 days",
        "body": "Free quotes, certified installers.",
        "source_url": (
            "https://adstransparency.google.com/advertiser/AR01/creative/"
            "CR1234567890?region=US"
        ),
    }


def test_build_ad_record_typical() -> None:
    rec = build_ad_record(_typical_raw())
    assert rec.id == "CR1234567890"
    assert rec.platform is Platform.GOOGLE
    assert rec.advertiser == "Acme Roofing Co."
    assert rec.ad_format is AdFormat.IMAGE
    assert rec.first_seen == datetime(2024, 9, 15, tzinfo=timezone.utc)
    assert rec.last_seen == datetime(2024, 10, 1, tzinfo=timezone.utc)
    assert rec.countries == ["US", "DE"]
    assert rec.creative_urls == [
        "https://tpc.googlesyndication.com/asnp/img/x.png"
    ]
    assert rec.headline == "Get a roof in 7 days"
    assert rec.body == "Free quotes, certified installers."
    assert rec.landing_url == "https://acme.example.com/roofs"
    # last_shown is a concrete past date -> is_active False
    assert rec.is_active is False


def test_build_ad_record_missing_optional_fields_default_clean() -> None:
    rec = build_ad_record({"id": "CR1", "advertiser": "X"})
    assert rec.id == "CR1"
    assert rec.advertiser == "X"
    assert rec.platform is Platform.GOOGLE
    assert rec.first_seen is None
    assert rec.last_seen is None
    assert rec.is_active is None
    assert rec.headline is None
    assert rec.body is None
    assert rec.landing_url is None
    assert rec.creative_urls == []
    assert rec.countries == []
    assert rec.ad_format is AdFormat.UNKNOWN


def test_build_ad_record_invalid_date_does_not_crash() -> None:
    raw = _typical_raw()
    raw["first_shown"] = "wibble wobble"
    raw["last_shown"] = "also nonsense"
    rec = build_ad_record(raw)
    assert rec.first_seen is None
    assert rec.last_seen is None
    # is_active should be None (no signal in either direction)
    assert rec.is_active is None


def test_build_ad_record_marks_active_when_present() -> None:
    raw = _typical_raw()
    raw["last_shown"] = "Sep 15, 2024 — present"
    rec = build_ad_record(raw)
    # `parse_date` returns the LEAD date (Sep 15) — that's the most recent
    # confirmed-running date Google has stamped on the ad.
    assert rec.last_seen == datetime(2024, 9, 15, tzinfo=timezone.utc)
    # is_active is driven by the literal "present" token in the raw string.
    assert rec.is_active is True


def test_build_ad_record_is_active_when_present_only_no_date() -> None:
    # If Google only says "present" with no anchor date, last_seen stays
    # None but is_active is still True.
    rec = build_ad_record(
        {"id": "X", "advertiser": "Y", "last_shown": "present"}
    )
    assert rec.last_seen is None
    assert rec.is_active is True


def test_build_ad_record_platform_is_always_google() -> None:
    rec = build_ad_record({"id": "X", "advertiser": "Y"})
    assert rec.platform is Platform.GOOGLE


def test_build_ad_record_requires_id_and_advertiser() -> None:
    with pytest.raises(ValueError):
        build_ad_record({"advertiser": "Y"})
    with pytest.raises(ValueError):
        build_ad_record({"id": "X"})


def test_build_ad_record_creative_urls_scalar_promoted() -> None:
    # The scraper may sometimes hand us a single string by mistake.
    raw = {"id": "X", "advertiser": "Y", "creative_urls": "https://x/y.png"}
    rec = build_ad_record(raw)
    assert rec.creative_urls == ["https://x/y.png"]


def test_build_ad_record_seen_at_override() -> None:
    when = datetime(2025, 1, 1, tzinfo=timezone.utc)
    rec = build_ad_record({"id": "X", "advertiser": "Y"}, seen_at=when)
    assert rec.seen_at == when
