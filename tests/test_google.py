"""Integration test for ``src.sources.google``.

Skipped by default — it needs Playwright + a live network. Useful for
manual sanity checks before a release. Run with::

    python -m playwright install chromium
    python -m pytest tests/test_google.py -q --no-skip
"""

from __future__ import annotations

import pytest

from src.sources.base import Platform


@pytest.mark.skip(reason="requires network + Playwright (run manually)")
@pytest.mark.asyncio
async def test_live_search_smoke() -> None:
    """End-to-end smoke: search a well-known advertiser and assert shape."""
    from src.sources.google import GoogleAdSource

    src = GoogleAdSource(headless=True, min_delay_seconds=1.0)
    try:
        ads = await src.search("Nike", countries=["US"], limit=3)
    finally:
        await src.close()

    assert isinstance(ads, list)
    for ad in ads:
        assert ad.platform is Platform.GOOGLE
        assert ad.advertiser
        assert ad.id
        assert ad.source_url
