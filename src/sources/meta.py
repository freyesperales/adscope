"""Meta (Facebook + Instagram) Ad Library client for adscope.

Why two paths?
--------------
Meta exposes its public ad library two ways and they have very different
properties:

1. **Graph API** (`graph.facebook.com/v18.0/ads_archive`). Official,
   stable schema, paginated cleanly. Requires an access token. For
   non-political ads the API is gated to the EU under the DSA. For
   political/issue ads worldwide it works but requires an app-review'd
   user token. **Prefer this whenever a token is available.**

2. **Public web search** at ``facebook.com/ads/library/``. No auth,
   returns rendered HTML with a JSON blob inlined in a ``<script>`` tag.
   This is what most OSS scrapers fall back to. It is brittle (Meta
   reshuffles the markup roughly quarterly) and Meta's Terms of Service
   discourage automated access.

Legal framing — be honest with the user
---------------------------------------
- Meta's ToS prohibit "automated means" of accessing pages without
  written permission. Their public ad library exists *because* the EU
  Digital Services Act (DSA) mandates ad transparency, and the EU has
  carved out a research/transparency right that makes read-only access
  for OSINT purposes lawful in member states.
- Outside the EU the legal picture is murkier. Users running this
  module from elsewhere are taking on their own ToS risk.
- We therefore *recommend* the Graph API path. The scraping path is a
  fallback for users who can't get a token, and we throttle it
  aggressively (``min_delay_seconds``) to stay polite.

Rate limit guidance
-------------------
Don't poll the same brand more than once per hour from a production
deployment. Meta's anti-abuse systems will rate-limit, then block,
high-frequency unauthenticated requests from a single IP. The CLI
caller is responsible for caching results between runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

import httpx

from .base import AdFormat, AdRecord, Platform

logger = logging.getLogger(__name__)

GRAPH_API_BASE = "https://graph.facebook.com/v18.0/ads_archive"
WEB_LIBRARY_BASE = "https://www.facebook.com/ads/library/async/search_ads/"

# Wide field list — request everything the API exposes so we can map it
# into AdRecord without a second round-trip. Fields the user's token can't
# see are returned as null rather than erroring.
_GRAPH_FIELDS = ",".join(
    [
        "id",
        "page_name",
        "page_id",
        "ad_creation_time",
        "ad_delivery_start_time",
        "ad_delivery_stop_time",
        "ad_creative_bodies",
        "ad_creative_link_titles",
        "ad_creative_link_captions",
        "ad_creative_link_descriptions",
        "ad_snapshot_url",
        "impressions",
        "spend",
        "currency",
        "ad_reached_countries",
        "publisher_platforms",
        "languages",
    ]
)

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 "
    "adscope/0.1 (+https://github.com/freyesperales/adscope)"
)


class MetaAdSource:
    """Client for the Meta (Facebook + Instagram) Ad Library.

    Implements the ``AdSource`` Protocol from ``base.py``. Two backends:
    Graph API (preferred when ``access_token`` is set) and public web
    scraping (fallback, brittle, throttled).
    """

    name = "meta"

    def __init__(
        self,
        access_token: Optional[str] = None,
        *,
        prefer_api: bool = True,
        http_client: Optional[httpx.AsyncClient] = None,
        min_delay_seconds: float = 1.0,
    ) -> None:
        self._access_token = access_token
        self._prefer_api = prefer_api
        self._min_delay_seconds = min_delay_seconds

        # If the caller hands us a client, we don't own it and won't close
        # it. Otherwise we make our own and close it from .close().
        if http_client is None:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(30.0),
                follow_redirects=True,
                headers={"User-Agent": _USER_AGENT},
            )
            self._owns_client = True
        else:
            self._http = http_client
            self._owns_client = False

    # ------------------------------------------------------------------ public

    async def search(
        self,
        brand: str,
        *,
        countries: Optional[list[str]] = None,
        since_days: int = 90,
        limit: int = 100,
    ) -> list[AdRecord]:
        """Return up to ``limit`` ads for ``brand`` from Meta.

        Routes to the Graph API when we have a token and ``prefer_api``
        is true; otherwise scrapes the public web library. Returns ``[]``
        on no results — never raises for emptiness, only for real
        transport/auth failures (per the Protocol contract).
        """
        if self._access_token and self._prefer_api:
            logger.info("meta: searching '%s' via Graph API (limit=%d)", brand, limit)
            return await self._search_via_api(
                brand,
                countries=countries,
                since_days=since_days,
                limit=limit,
            )

        logger.info("meta: searching '%s' via web library (limit=%d)", brand, limit)
        return await self._search_via_web(
            brand,
            countries=countries,
            since_days=since_days,
            limit=limit,
        )

    async def close(self) -> None:
        """Close the underlying HTTP client iff we created it."""
        if self._owns_client:
            await self._http.aclose()

    # --------------------------------------------------------------- Graph API

    async def _search_via_api(
        self,
        brand: str,
        *,
        countries: Optional[list[str]],
        since_days: int,
        limit: int,
    ) -> list[AdRecord]:
        """Paginate through the ``ads_archive`` endpoint until ``limit``.

        Meta returns ``paging.next`` as a fully-formed URL with the
        cursor embedded. We follow that opaquely rather than rebuilding
        the query, which is more robust to API changes.
        """
        date_min = (datetime.now(timezone.utc) - timedelta(days=since_days)).date().isoformat()

        params: dict[str, Any] = {
            "access_token": self._access_token,
            "search_terms": brand,
            "ad_active_status": "ALL",
            "ad_delivery_date_min": date_min,
            "fields": _GRAPH_FIELDS,
            # Cap the per-page size so we don't overshoot ``limit`` wildly.
            "limit": min(limit, 100),
        }
        if countries:
            # Graph API expects a JSON-encoded list, e.g. ["US","GB"].
            params["ad_reached_countries"] = json.dumps([c.upper() for c in countries])

        records: list[AdRecord] = []
        next_url: Optional[str] = GRAPH_API_BASE
        next_params: Optional[dict[str, Any]] = params
        seen_at = datetime.now(timezone.utc)

        while next_url and len(records) < limit:
            payload = await self._get_with_backoff(next_url, params=next_params)
            data = payload.get("data") or []
            for raw in data:
                rec = _parse_graph_ad(raw, seen_at=seen_at)
                if rec is not None:
                    records.append(rec)
                if len(records) >= limit:
                    break

            paging = payload.get("paging") or {}
            next_url = paging.get("next")
            # The `next` URL already has the cursor + every param baked in,
            # so we mustn't re-send `params` or we'd double them up.
            next_params = None

            if next_url and len(records) < limit:
                await asyncio.sleep(self._min_delay_seconds)

        return records

    # ------------------------------------------------------------------- web

    async def _search_via_web(
        self,
        brand: str,
        *,
        countries: Optional[list[str]],
        since_days: int,
        limit: int,
    ) -> list[AdRecord]:
        """Scrape the public ad library and parse the embedded JSON.

        Meta's page renders a server-side ``<script>`` block containing
        the first page of ad results as JSON. For a v0.1 client we read
        just that first page — pagination on the web side uses an
        internal cursor API that is much more aggressively rate-limited.
        """
        # ``country`` is required by the web library, even if just "ALL".
        country = (countries[0].upper() if countries else "ALL")

        params = {
            "q": brand,
            "country": country,
            "active_status": "all",
            "ad_type": "all",
            "search_type": "keyword_unordered",
        }
        seen_at = datetime.now(timezone.utc)

        payload = await self._get_with_backoff(
            WEB_LIBRARY_BASE,
            params=params,
            as_json=False,
        )

        records = list(_parse_web_html(payload, seen_at=seen_at))
        return records[:limit]

    # -------------------------------------------------------------- transport

    async def _get_with_backoff(
        self,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        as_json: bool = True,
        max_retries: int = 3,
    ) -> Any:
        """GET with exponential backoff on 429.

        Returns the parsed JSON body by default, or the raw text when
        ``as_json=False`` (used by the web-scraping path).
        """
        delay = 2.0
        last_exc: Optional[Exception] = None

        for attempt in range(max_retries + 1):
            try:
                response = await self._http.get(url, params=params)
            except httpx.HTTPError as exc:
                last_exc = exc
                logger.warning("meta: transport error on attempt %d: %s", attempt, exc)
                if attempt == max_retries:
                    raise
                await asyncio.sleep(delay)
                delay *= 2
                continue

            if response.status_code == 429:
                logger.warning(
                    "meta: 429 on attempt %d, backing off %.0fs", attempt, delay
                )
                if attempt == max_retries:
                    response.raise_for_status()
                await asyncio.sleep(delay)
                delay *= 2
                continue

            response.raise_for_status()
            if as_json:
                # An empty body has historically caused JSON parse errors;
                # treat it as "no results" to match the Protocol contract.
                text = response.text.strip()
                if not text:
                    return {"data": [], "paging": {}}
                return response.json()
            return response.text

        # Loop exit without a return — should be unreachable, but stay safe.
        if last_exc is not None:
            raise last_exc
        return {"data": [], "paging": {}} if as_json else ""


# ============================================================ parsing helpers
#
# Pure functions. No HTTP, no I/O. Anything that mutates network state
# lives above; everything below should be unit-testable by passing in a
# dict or a string.


def _parse_graph_ad(raw: dict[str, Any], *, seen_at: datetime) -> Optional[AdRecord]:
    """Map a single Graph API ad object to an AdRecord.

    Returns ``None`` when we can't get a usable ID — those records are
    skipped with a warning rather than crashing the whole batch.
    """
    ad_id = raw.get("id")
    if not ad_id:
        logger.warning("meta: skipping ad with no id: %r", raw)
        return None

    advertiser = raw.get("page_name") or "(unknown advertiser)"

    # Prefer delivery_start_time over creation_time when both present —
    # creation is when the advertiser made the ad, delivery is when Meta
    # actually started showing it, which is what users care about.
    first_seen = _parse_iso(
        raw.get("ad_delivery_start_time") or raw.get("ad_creation_time")
    )
    last_seen = _parse_iso(raw.get("ad_delivery_stop_time"))

    headline = _first(raw.get("ad_creative_link_titles"))
    body = _first(raw.get("ad_creative_bodies"))
    cta = _first(raw.get("ad_creative_link_captions"))

    snapshot_url = raw.get("ad_snapshot_url")
    impressions = raw.get("impressions") or {}
    spend = raw.get("spend") or {}

    return AdRecord(
        id=str(ad_id),
        platform=Platform.META,
        advertiser=advertiser,
        seen_at=seen_at,
        first_seen=first_seen,
        last_seen=last_seen,
        is_active=last_seen is None if first_seen is not None else None,
        headline=headline,
        body=body,
        cta=cta,
        source_url=snapshot_url,
        ad_format=_guess_format(raw),
        impressions_low=_to_int(impressions.get("lower_bound")),
        impressions_high=_to_int(impressions.get("upper_bound")),
        spend_low=_to_float(spend.get("lower_bound")),
        spend_high=_to_float(spend.get("upper_bound")),
        currency=raw.get("currency"),
        countries=list(raw.get("ad_reached_countries") or []),
    )


def _parse_web_html(html: str, *, seen_at: datetime) -> Iterable[AdRecord]:
    """Extract ads from the public web library's HTML response.

    Meta inlines a JSON blob inside one of several possible script tags
    on the page. The shape has changed a few times; we look for either
    ``"results":[...]`` or ``"ads":[...]`` at the top of an object and
    walk the candidates. This isolation is intentional: when Meta
    reshuffles the markup, only this function should need patching.
    """
    blobs = _find_json_blobs(html)
    for blob in blobs:
        for candidate in _iter_ad_candidates(blob):
            rec = _ad_dict_to_record(candidate, seen_at=seen_at)
            if rec is not None:
                yield rec


# A loose regex for ``<script ...>...</script>``. We don't need a full
# HTML parser — Meta's payloads are too noisy for one to be reliable
# anyway, and a regex keeps the dependency footprint zero.
_SCRIPT_TAG = re.compile(
    r"<script[^>]*>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)


def _find_json_blobs(html: str) -> list[dict[str, Any]]:
    """Pull every ``<script>`` body that parses as a JSON object."""
    found: list[dict[str, Any]] = []
    for match in _SCRIPT_TAG.finditer(html):
        body = match.group(1).strip()
        if not body or body[0] not in "{[":
            continue
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            found.append(parsed)
        elif isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict):
                    found.append(item)
    return found


def _iter_ad_candidates(obj: Any) -> Iterable[dict[str, Any]]:
    """Walk a JSON tree yielding dicts that look like ad records.

    "Looks like" = has an ``id`` plus at least one of ``page_name`` /
    ``ad_snapshot_url`` / ``ad_creative_bodies``. Cheap heuristic, but
    enough to find ads in pages where the surrounding wrapper keys
    change between Meta deploys.
    """
    if isinstance(obj, dict):
        if "id" in obj and any(
            k in obj
            for k in (
                "page_name",
                "ad_snapshot_url",
                "ad_creative_bodies",
                "ad_creative_link_titles",
            )
        ):
            yield obj
        for value in obj.values():
            yield from _iter_ad_candidates(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_ad_candidates(item)


def _ad_dict_to_record(d: dict[str, Any], *, seen_at: datetime) -> Optional[AdRecord]:
    """Same mapping as ``_parse_graph_ad`` — the web JSON uses the same
    field names for the fields we care about, so we share the mapper.
    """
    return _parse_graph_ad(d, seen_at=seen_at)


def _guess_format(raw: dict[str, Any]) -> AdFormat:
    """Best-effort: Meta doesn't surface a clean ad_format field.

    Heuristics:
    - More than one link title → carousel.
    - Snapshot URL host or path suggests video → video.
    - Otherwise default to image (the common case).
    """
    titles = raw.get("ad_creative_link_titles") or []
    if isinstance(titles, list) and len(titles) > 1:
        return AdFormat.CAROUSEL

    snapshot = raw.get("ad_snapshot_url") or ""
    if snapshot:
        try:
            parsed = urlparse(snapshot)
            haystack = (parsed.path + "?" + (parsed.query or "")).lower()
        except ValueError:
            haystack = snapshot.lower()
        if any(marker in haystack for marker in ("video", "/v/", "vid=")):
            return AdFormat.VIDEO

    if raw.get("ad_creative_bodies") or raw.get("ad_snapshot_url"):
        return AdFormat.IMAGE
    return AdFormat.UNKNOWN


def _parse_iso(value: Any) -> Optional[datetime]:
    """Parse Meta's ISO-ish timestamps.

    Meta returns either ``2024-05-01`` or ``2024-05-01T12:34:56+0000``.
    ``datetime.fromisoformat`` handles both on 3.11+ except for the
    ``+0000`` (no colon) form, which we normalise.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        normalised = value.replace("+0000", "+00:00")
        return datetime.fromisoformat(normalised)
    except ValueError:
        logger.warning("meta: could not parse timestamp %r", value)
        return None


def _first(value: Any) -> Optional[str]:
    """First non-empty string from a list-like field, else None."""
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                return item
    elif isinstance(value, str) and value.strip():
        return value
    return None


def _to_int(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
