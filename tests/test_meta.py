"""Tests for ``src.sources.meta``.

We mock httpx at the transport level with respx so the tests exercise
the real parser + retry logic. Anything that doesn't touch the network
(format guessing, ISO parsing) is tested by importing the helpers
directly.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest
import respx

from src.sources.base import AdFormat, Platform
from src.sources.meta import (
    GRAPH_API_BASE,
    WEB_LIBRARY_BASE,
    MetaAdSource,
)


# ----------------------------------------------------------------- fixtures


def _ad(idx: int, **overrides) -> dict:
    """Build a minimal Graph API ad dict, overridable per test."""
    base = {
        "id": f"100{idx}",
        "page_name": f"Brand {idx}",
        "ad_delivery_start_time": "2024-05-01T12:00:00+0000",
        "ad_delivery_stop_time": "2024-05-30T12:00:00+0000",
        "ad_creative_bodies": [f"Body copy {idx}"],
        "ad_creative_link_titles": [f"Headline {idx}"],
        "ad_creative_link_captions": ["Shop now"],
        "ad_snapshot_url": f"https://www.facebook.com/ads/archive/render_ad/?id=100{idx}",
        "impressions": {"lower_bound": "1000", "upper_bound": "5000"},
        "spend": {"lower_bound": "100", "upper_bound": "499"},
        "currency": "USD",
        "ad_reached_countries": ["US"],
    }
    base.update(overrides)
    return base


@pytest.fixture
async def source_with_token():
    src = MetaAdSource(access_token="test-token", min_delay_seconds=0)
    yield src
    await src.close()


@pytest.fixture
async def source_no_token():
    src = MetaAdSource(min_delay_seconds=0)
    yield src
    await src.close()


# --------------------------------------------------------------- construction


@pytest.mark.asyncio
async def test_construct_without_token_defaults_to_scraping():
    src = MetaAdSource(min_delay_seconds=0)
    try:
        # No public attribute exposes the mode, so we assert via behaviour:
        # the API path requires a token, so a token-less source can only
        # route to the web path. Smoke-test the wiring.
        assert src.name == "meta"
        assert src._access_token is None
        assert src._prefer_api is True  # default
    finally:
        await src.close()


@pytest.mark.asyncio
async def test_construct_with_token_uses_api_when_prefer_api_true():
    src = MetaAdSource(access_token="t", prefer_api=True, min_delay_seconds=0)
    try:
        assert src._access_token == "t"
        assert src._prefer_api is True
    finally:
        await src.close()


# ----------------------------------------------------------------- API: parse


@pytest.mark.asyncio
async def test_api_single_page_maps_fields(source_with_token):
    payload = {
        "data": [_ad(1), _ad(2)],
        "paging": {},
    }

    with respx.mock(assert_all_called=False) as mock:
        mock.get(GRAPH_API_BASE).respond(200, json=payload)
        results = await source_with_token.search("nike", limit=10)

    assert len(results) == 2
    first = results[0]
    assert first.id == "1001"
    assert first.platform is Platform.META
    assert first.advertiser == "Brand 1"
    assert first.headline == "Headline 1"
    assert first.body == "Body copy 1"
    assert first.cta == "Shop now"
    assert first.source_url.startswith("https://www.facebook.com/ads/archive/")
    assert first.impressions_low == 1000
    assert first.impressions_high == 5000
    assert first.spend_low == 100.0
    assert first.spend_high == 499.0
    assert first.currency == "USD"
    assert first.countries == ["US"]
    assert first.first_seen == datetime(2024, 5, 1, 12, 0, tzinfo=timezone.utc)
    assert first.last_seen == datetime(2024, 5, 30, 12, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------- API: paginate


@pytest.mark.asyncio
async def test_api_pagination_follows_next_url(source_with_token):
    page1 = {
        "data": [_ad(1), _ad(2)],
        "paging": {"next": GRAPH_API_BASE + "?cursor=abc"},
    }
    page2 = {
        "data": [_ad(3)],
        "paging": {},
    }

    with respx.mock(assert_all_called=False) as mock:
        # First call: no cursor. Second call: with cursor.
        route = mock.get(GRAPH_API_BASE)
        route.side_effect = [
            httpx.Response(200, json=page1),
            httpx.Response(200, json=page2),
        ]
        results = await source_with_token.search("nike", limit=10)

    assert len(results) == 3
    assert [r.id for r in results] == ["1001", "1002", "1003"]


# ------------------------------------------------------------------- API: 429


@pytest.mark.asyncio
async def test_api_429_retries_then_succeeds(source_with_token):
    payload = {"data": [_ad(7)], "paging": {}}

    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(GRAPH_API_BASE)
        route.side_effect = [
            httpx.Response(429, json={"error": "rate limited"}),
            httpx.Response(200, json=payload),
        ]
        results = await source_with_token.search("nike", limit=10)

    assert len(results) == 1
    assert results[0].id == "1007"


# ------------------------------------------------------- API: malformed dates


@pytest.mark.asyncio
async def test_api_malformed_timestamp_does_not_crash(source_with_token, caplog):
    bad = _ad(9, ad_delivery_start_time="not-a-date")
    payload = {"data": [bad], "paging": {}}

    with respx.mock(assert_all_called=False) as mock:
        mock.get(GRAPH_API_BASE).respond(200, json=payload)
        with caplog.at_level("WARNING", logger="src.sources.meta"):
            results = await source_with_token.search("nike", limit=10)

    # Record survives — only the timestamp is dropped.
    assert len(results) == 1
    assert results[0].first_seen is None
    # And we logged it so a maintainer can investigate.
    assert any("could not parse timestamp" in r.message for r in caplog.records)


# ------------------------------------------------------- API: countries param


@pytest.mark.asyncio
async def test_api_countries_filter_is_sent(source_with_token):
    captured = {}

    def _handler(request):
        captured["params"] = dict(request.url.params)
        return httpx.Response(200, json={"data": [], "paging": {}})

    with respx.mock(assert_all_called=False) as mock:
        mock.get(GRAPH_API_BASE).mock(side_effect=_handler)
        await source_with_token.search("nike", countries=["us", "gb"], limit=10)

    raw = captured["params"].get("ad_reached_countries")
    assert raw is not None
    # Should be a JSON list with uppercase country codes.
    assert json.loads(raw) == ["US", "GB"]


# ------------------------------------------------------------- Web: HTML path


_SYNTHETIC_WEB_HTML = """
<!doctype html>
<html><head><title>Ad Library</title></head>
<body>
<script type="application/json">
{
  "results": [
    {
      "id": "5001",
      "page_name": "Acme Co",
      "ad_delivery_start_time": "2024-06-10T08:00:00+0000",
      "ad_creative_bodies": ["Web body"],
      "ad_creative_link_titles": ["Web headline"],
      "ad_snapshot_url": "https://www.facebook.com/ads/archive/render_ad/?id=5001",
      "ad_reached_countries": ["US"]
    },
    {
      "id": "5002",
      "page_name": "Acme Co",
      "ad_creative_bodies": ["Second body"],
      "ad_snapshot_url": "https://www.facebook.com/ads/archive/render_ad/?id=5002&video=1",
      "ad_reached_countries": ["US"]
    }
  ]
}
</script>
</body></html>
"""


@pytest.mark.asyncio
async def test_web_path_parses_embedded_json(source_no_token):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(WEB_LIBRARY_BASE).respond(
            200,
            text=_SYNTHETIC_WEB_HTML,
            headers={"content-type": "text/html"},
        )
        results = await source_no_token.search("acme", limit=10)

    ids = sorted(r.id for r in results)
    assert ids == ["5001", "5002"]
    by_id = {r.id: r for r in results}
    assert by_id["5001"].advertiser == "Acme Co"
    assert by_id["5001"].headline == "Web headline"
    # The video=1 marker in the snapshot URL should flip the format heuristic.
    assert by_id["5002"].ad_format is AdFormat.VIDEO
