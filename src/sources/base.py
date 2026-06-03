"""Shared types used by every ad-source client.

`AdRecord` is the lingua franca: every source returns instances of this
dataclass regardless of how the upstream data is shaped. CLI / reports
work against `AdRecord` only — they don't know or care which platform
each came from.

This file is the SOURCE OF TRUTH for the schema. If a source needs an
extra field, add it here first (Optional with a sensible default) so
existing callers don't break.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional, Protocol


class Platform(str, Enum):
    """Which ad library this record came from."""

    META = "meta"
    GOOGLE = "google"
    TIKTOK = "tiktok"  # reserved for v0.2
    LINKEDIN = "linkedin"  # reserved for v0.2
    BING = "bing"  # reserved for v0.2


class AdFormat(str, Enum):
    """High-level creative type. Sources may not always know this."""

    IMAGE = "image"
    VIDEO = "video"
    CAROUSEL = "carousel"
    TEXT = "text"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class AdRecord:
    """One ad as we see it across any platform.

    Most fields are Optional because no single platform exposes them all.
    `id`, `platform`, `advertiser`, and `seen_at` are the only ones every
    source MUST set.
    """

    # Always present
    id: str  # platform-native ad ID
    platform: Platform
    advertiser: str  # the brand / page name as the platform shows it
    seen_at: datetime  # when WE observed this ad (not when it started running)

    # Strongly recommended
    first_seen: Optional[datetime] = None  # advertiser's own "started running" date
    last_seen: Optional[datetime] = None  # advertiser's own "still running until" date
    is_active: Optional[bool] = None  # platform says it's currently running

    # Creative
    headline: Optional[str] = None
    body: Optional[str] = None
    cta: Optional[str] = None  # "Shop now", "Learn more", etc.
    landing_url: Optional[str] = None
    creative_urls: list[str] = field(default_factory=list)  # image/video URLs
    ad_format: AdFormat = AdFormat.UNKNOWN

    # Reach / spend (rare — Meta exposes for political ads, Google sometimes)
    impressions_low: Optional[int] = None
    impressions_high: Optional[int] = None
    spend_low: Optional[float] = None
    spend_high: Optional[float] = None
    currency: Optional[str] = None  # ISO 4217

    # Targeting (rare and coarse — usually country only)
    countries: list[str] = field(default_factory=list)  # ISO 3166-1 alpha-2

    # Provenance — useful when debugging or showing "source" in the UI
    source_url: Optional[str] = None  # link back to the ad library page

    # Anything the source extracted but doesn't fit elsewhere. Keep this
    # tiny — most "extra" fields should be promoted to first-class.
    extra: dict = field(default_factory=dict)


class AdSource(Protocol):
    """Every platform client implements this minimal contract.

    Async because all our sources do network I/O and we run them in
    parallel from the CLI. Sources should respect rate limits / robots
    internally — the CLI will not throttle for them.
    """

    name: str  # short identifier, e.g. "meta" or "google"

    async def search(
        self,
        brand: str,
        *,
        countries: Optional[list[str]] = None,
        since_days: int = 90,
        limit: int = 100,
    ) -> list[AdRecord]:
        """Return ads matching `brand` on this platform.

        - `countries`: optional ISO 3166-1 alpha-2 filter; None = all available.
        - `since_days`: how far back to look. Some sources may cap this.
        - `limit`: stop once we have this many. Soft cap — sources may
          slightly overshoot if a page boundary crosses it.

        Implementations must never raise on "no results" — return `[]`.
        Real errors (auth failed, network down, blocked) ARE allowed to
        raise; the CLI catches per-source so one failure doesn't kill
        the whole run.
        """
        ...
