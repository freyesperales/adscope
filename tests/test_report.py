"""Report renderers — pure functions, easy to test without fixtures."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from src.report import to_csv, to_html, to_json
from src.sources.base import AdFormat, AdRecord, Platform


def _record(**overrides) -> AdRecord:
    defaults = dict(
        id="abc",
        platform=Platform.META,
        advertiser="Acme",
        seen_at=datetime(2026, 5, 27, 12, 0, tzinfo=timezone.utc),
        headline="Best Widgets",
        body="Limited time only",
        ad_format=AdFormat.IMAGE,
        countries=["US", "DE"],
        first_seen=datetime(2026, 4, 1, tzinfo=timezone.utc),
        source_url="https://example.com/ad/abc",
    )
    defaults.update(overrides)
    return AdRecord(**defaults)


# --- JSON ---------------------------------------------------------------


def test_json_has_envelope_and_count():
    out = to_json([_record(), _record(id="def")])
    data = json.loads(out)
    assert data["count"] == 2
    assert len(data["ads"]) == 2
    assert "generated_at" in data


def test_json_enums_serialize_as_values():
    out = to_json([_record()])
    data = json.loads(out)
    assert data["ads"][0]["platform"] == "meta"
    assert data["ads"][0]["ad_format"] == "image"


def test_json_datetimes_become_iso_strings():
    out = to_json([_record()])
    data = json.loads(out)
    assert data["ads"][0]["seen_at"].startswith("2026-05-27T12:00")


def test_json_empty_iterable_is_valid():
    data = json.loads(to_json([]))
    assert data["count"] == 0
    assert data["ads"] == []


# --- CSV ----------------------------------------------------------------


def test_csv_has_header():
    out = to_csv([_record()])
    first_line = out.splitlines()[0]
    assert "platform" in first_line
    assert "advertiser" in first_line
    assert "creative_urls" in first_line


def test_csv_multivalue_fields_pipe_separated():
    out = to_csv([_record(countries=["US", "DE", "BR"])])
    assert "US|DE|BR" in out


def test_csv_handles_missing_optional_fields():
    minimal = AdRecord(
        id="x",
        platform=Platform.GOOGLE,
        advertiser="X Co",
        seen_at=datetime(2026, 5, 27, tzinfo=timezone.utc),
    )
    out = to_csv([minimal])
    # Should not raise; result has the row.
    assert "X Co" in out


# --- HTML ---------------------------------------------------------------


def test_html_contains_brand_in_title():
    out = to_html([_record()], brand="Acme")
    assert "<title>adscope · Acme</title>" in out
    assert "Acme" in out


def test_html_empty_results_shows_message():
    out = to_html([], brand="Nothing")
    assert "No ads found" in out


def test_html_escapes_user_content():
    bad = _record(headline="<script>alert(1)</script>")
    out = to_html([bad])
    # Original tags must not appear unescaped.
    assert "<script>alert" not in out
    assert "&lt;script&gt;" in out


def test_html_lists_each_platform_with_count():
    out = to_html(
        [
            _record(platform=Platform.META),
            _record(platform=Platform.META, id="b"),
            _record(platform=Platform.GOOGLE, id="c"),
        ]
    )
    assert "<b>meta</b>: 2" in out
    assert "<b>google</b>: 1" in out


def test_html_truncates_very_long_body():
    long_body = "x" * 500
    out = to_html([_record(body=long_body)])
    # We cap at 280 + ellipsis.
    assert "x" * 281 not in out
    assert "…" in out
