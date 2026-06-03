"""Pure parsing helpers for Google Ad Transparency Center data.

This module deliberately knows nothing about Playwright, httpx, or the
network. It accepts plain strings / dicts (whatever the scraper pulled
out of the DOM) and returns normalized values + `AdRecord` instances.

Why split this out: the DOM scraping in `google.py` is brittle and slow
to test (needs a browser). The parsing logic is small, deterministic,
and the place most bugs hide ("why is this date None?"). Unit tests
target this file.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional

from .base import AdFormat, AdRecord, Platform

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Country mapping
# ---------------------------------------------------------------------------
#
# Small built-in table of the countries Google Ad Transparency Center has
# historically shown ads for. We intentionally avoid pulling in `pycountry`
# to keep adscope's dependency footprint small. If a name isn't here, we
# log a warning and drop it (callers can verify with `parse_countries`).

_COUNTRY_NAME_TO_ISO: dict[str, str] = {
    # Europe (DSA-mandated coverage is most complete here)
    "austria": "AT",
    "belgium": "BE",
    "bulgaria": "BG",
    "croatia": "HR",
    "cyprus": "CY",
    "czech republic": "CZ",
    "czechia": "CZ",
    "denmark": "DK",
    "estonia": "EE",
    "finland": "FI",
    "france": "FR",
    "germany": "DE",
    "greece": "GR",
    "hungary": "HU",
    "ireland": "IE",
    "italy": "IT",
    "latvia": "LV",
    "lithuania": "LT",
    "luxembourg": "LU",
    "malta": "MT",
    "netherlands": "NL",
    "poland": "PL",
    "portugal": "PT",
    "romania": "RO",
    "slovakia": "SK",
    "slovenia": "SI",
    "spain": "ES",
    "sweden": "SE",
    # Wider Europe
    "iceland": "IS",
    "liechtenstein": "LI",
    "norway": "NO",
    "switzerland": "CH",
    "united kingdom": "GB",
    "uk": "GB",
    # Americas
    "argentina": "AR",
    "brazil": "BR",
    "canada": "CA",
    "chile": "CL",
    "colombia": "CO",
    "mexico": "MX",
    "peru": "PE",
    "united states": "US",
    "usa": "US",
    "us": "US",
    "uruguay": "UY",
    "venezuela": "VE",
    # APAC
    "australia": "AU",
    "china": "CN",
    "hong kong": "HK",
    "india": "IN",
    "indonesia": "ID",
    "japan": "JP",
    "malaysia": "MY",
    "new zealand": "NZ",
    "philippines": "PH",
    "singapore": "SG",
    "south korea": "KR",
    "korea": "KR",
    "taiwan": "TW",
    "thailand": "TH",
    "vietnam": "VN",
    # MEA
    "egypt": "EG",
    "israel": "IL",
    "saudi arabia": "SA",
    "south africa": "ZA",
    "turkey": "TR",
    "united arab emirates": "AE",
    "uae": "AE",
}


# ---------------------------------------------------------------------------
# Date parsing
# ---------------------------------------------------------------------------

# Google renders dates a few ways depending on locale and ad type:
#   "Sep 15, 2024"
#   "September 15, 2024"
#   "15 Sep 2024"
#   "Sep 15, 2024 — present"  (em dash, en dash, or hyphen variants)
#   "First shown: Sep 15, 2024"
_DATE_FORMATS = (
    "%b %d, %Y",
    "%B %d, %Y",
    "%d %b %Y",
    "%d %B %Y",
    "%Y-%m-%d",
)

_DATE_PREFIX_RE = re.compile(
    r"^(first shown|last shown|shown from|shown until|first seen|last seen)\s*[:\-]?\s*",
    re.IGNORECASE,
)
# Range separator — strip everything from the dash onward so we keep only the
# leading date. Callers asking for last-seen should pass the trailing half
# separately; we don't try to split here because the caller knows which side
# they want.
_RANGE_SPLIT_RE = re.compile(r"\s*[—–-]\s*")


def parse_date(raw: str) -> Optional[datetime]:
    """Parse a Google-formatted date string.

    Returns timezone-aware UTC datetime, or None for malformed input.
    Tolerates surrounding labels ("First shown: ...") and range suffixes
    ("Sep 15, 2024 — present") by stripping them before matching.
    """
    if not raw:
        return None

    cleaned = raw.strip()
    cleaned = _DATE_PREFIX_RE.sub("", cleaned).strip()

    # If a range separator is present, take just the first half. Returning
    # the last-half date is the caller's job (they pass a different string).
    if _RANGE_SPLIT_RE.search(cleaned):
        cleaned = _RANGE_SPLIT_RE.split(cleaned, maxsplit=1)[0].strip()

    # "present" / "ongoing" on its own is not a date
    if cleaned.lower() in {"present", "ongoing", "now", ""}:
        return None

    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    log.warning("parse_date: could not parse %r", raw)
    return None


# ---------------------------------------------------------------------------
# Format parsing
# ---------------------------------------------------------------------------

_FORMAT_CHIP_MAP: dict[str, AdFormat] = {
    "image": AdFormat.IMAGE,
    "images": AdFormat.IMAGE,
    "display": AdFormat.IMAGE,
    "video": AdFormat.VIDEO,
    "videos": AdFormat.VIDEO,
    "youtube": AdFormat.VIDEO,
    "text": AdFormat.TEXT,
    "search": AdFormat.TEXT,
    "shopping": AdFormat.IMAGE,
    "carousel": AdFormat.CAROUSEL,
}


def parse_format(chip_text: str) -> AdFormat:
    """Map a Google "format" chip label to our `AdFormat` enum.

    Unknown chips fall back to `AdFormat.UNKNOWN` (logged at debug — not
    a warning, because Google may add new formats and we don't want
    log spam).
    """
    if not chip_text:
        return AdFormat.UNKNOWN
    key = chip_text.strip().lower()
    fmt = _FORMAT_CHIP_MAP.get(key)
    if fmt is None:
        log.debug("parse_format: unknown chip %r", chip_text)
        return AdFormat.UNKNOWN
    return fmt


# ---------------------------------------------------------------------------
# Country parsing
# ---------------------------------------------------------------------------


def parse_countries(region_text: str) -> list[str]:
    """Turn a comma-separated region string into ISO 3166-1 alpha-2 codes.

    Examples:
        "United States, Germany"     -> ["US", "DE"]
        "France"                     -> ["FR"]
        "Atlantis"                   -> []          (unknown, logged)

    Already-valid ISO codes are preserved untouched (Google sometimes
    renders codes directly in tooltips).
    """
    if not region_text:
        return []

    out: list[str] = []
    for part in region_text.split(","):
        token = part.strip()
        if not token:
            continue
        # Already an ISO code?
        if len(token) == 2 and token.isupper():
            out.append(token)
            continue
        iso = _COUNTRY_NAME_TO_ISO.get(token.lower())
        if iso is None:
            log.warning("parse_countries: unknown country %r", token)
            continue
        out.append(iso)
    return out


# ---------------------------------------------------------------------------
# AdRecord construction
# ---------------------------------------------------------------------------


def build_ad_record(
    raw: dict[str, Any],
    *,
    seen_at: Optional[datetime] = None,
) -> AdRecord:
    """Construct a validated `AdRecord` from a normalized extraction dict.

    Expected keys in `raw` (all optional except `id` and `advertiser`):
        id: str                  - Google creative ID
        advertiser: str          - advertiser display name
        format_chip: str         - "Image" / "Video" / "Text" / ...
        first_shown: str         - raw date string from the DOM
        last_shown: str          - raw date string ("present" is fine)
        regions: str             - "United States, Germany"
        creative_urls: list[str] - image / video URLs
        landing_url: str
        headline: str
        body: str
        source_url: str          - URL of the ad detail page on Google

    Anything not understood is dropped quietly (with a log warning for
    dates and countries — see `parse_date` / `parse_countries`).
    """
    ad_id = str(raw.get("id") or "").strip()
    advertiser = str(raw.get("advertiser") or "").strip()
    if not ad_id:
        raise ValueError("build_ad_record: 'id' is required")
    if not advertiser:
        raise ValueError("build_ad_record: 'advertiser' is required")

    first_seen = parse_date(raw.get("first_shown") or "")
    last_seen = parse_date(raw.get("last_shown") or "")
    countries = parse_countries(raw.get("regions") or "")
    ad_format = parse_format(raw.get("format_chip") or "")

    # is_active: if last_shown literally says "present" / "ongoing", flag it.
    raw_last = (raw.get("last_shown") or "").lower()
    is_active: Optional[bool] = None
    if "present" in raw_last or "ongoing" in raw_last or "now" in raw_last:
        is_active = True
    elif last_seen is not None:
        is_active = False

    creative_urls = raw.get("creative_urls") or []
    if not isinstance(creative_urls, list):
        creative_urls = [str(creative_urls)]
    # Filter out empties — DOM scraping occasionally yields "" placeholders.
    creative_urls = [u for u in creative_urls if u]

    return AdRecord(
        id=ad_id,
        platform=Platform.GOOGLE,
        advertiser=advertiser,
        seen_at=seen_at or datetime.now(timezone.utc),
        first_seen=first_seen,
        last_seen=last_seen,
        is_active=is_active,
        headline=(raw.get("headline") or None),
        body=(raw.get("body") or None),
        cta=(raw.get("cta") or None),
        landing_url=(raw.get("landing_url") or None),
        creative_urls=list(creative_urls),
        ad_format=ad_format,
        countries=countries,
        source_url=(raw.get("source_url") or None),
    )
