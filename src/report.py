"""Convert `AdRecord` lists to user-facing output formats.

Three formats, all serializing from the same in-memory list:

- `to_json`   : machine-readable, one JSON object per run. Stable schema.
- `to_csv`    : spreadsheet-friendly. Multi-valued fields (countries,
                creative_urls) collapse to `|`-separated strings since
                CSV can't carry nested lists.
- `to_html`   : a single self-contained HTML file with the styling
                inlined — drop it on disk and email it to whoever asked
                for the report. No external CSS or JS dependencies.

Keep this file pure-functional. It must not import httpx / Playwright /
anything platform-specific so it stays trivially testable.
"""

from __future__ import annotations

import csv
import html
import io
import json
from dataclasses import asdict
from datetime import datetime
from typing import Iterable

from .sources.base import AdRecord


def to_json(records: Iterable[AdRecord], *, indent: int = 2) -> str:
    payload = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "count": 0,
        "ads": [],
    }
    ads = []
    for r in records:
        ads.append(_record_to_dict(r))
    payload["ads"] = ads
    payload["count"] = len(ads)
    return json.dumps(payload, indent=indent, ensure_ascii=False, default=str)


def to_csv(records: Iterable[AdRecord]) -> str:
    rows = list(records)
    fieldnames = [
        "platform",
        "id",
        "advertiser",
        "first_seen",
        "last_seen",
        "is_active",
        "headline",
        "body",
        "cta",
        "landing_url",
        "ad_format",
        "countries",
        "impressions_low",
        "impressions_high",
        "spend_low",
        "spend_high",
        "currency",
        "creative_urls",
        "source_url",
        "seen_at",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        d = _record_to_dict(r)
        # Lists collapsed for spreadsheet compatibility.
        d["countries"] = "|".join(d.get("countries") or [])
        d["creative_urls"] = "|".join(d.get("creative_urls") or [])
        writer.writerow(d)
    return buf.getvalue()


def to_html(records: Iterable[AdRecord], *, brand: str | None = None) -> str:
    rows = list(records)
    by_platform: dict[str, list[AdRecord]] = {}
    for r in rows:
        by_platform.setdefault(r.platform.value, []).append(r)

    cards = []
    for r in rows:
        cards.append(_card(r))

    title = f"adscope · {html.escape(brand)}" if brand else "adscope report"
    summary_chips = " ".join(
        f'<span class="chip"><b>{html.escape(p)}</b>: {len(items)}</span>'
        for p, items in sorted(by_platform.items())
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html.escape(title)}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  :root {{ color-scheme: light dark; }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
    margin: 0; padding: 24px; max-width: 1100px; margin-inline: auto;
    background: Canvas; color: CanvasText; line-height: 1.55;
  }}
  header {{ border-bottom: 1px solid color-mix(in srgb, CanvasText 15%, transparent);
    padding-bottom: 16px; margin-bottom: 24px; }}
  h1 {{ margin: 0 0 6px; font-size: 24px; }}
  .muted {{ color: color-mix(in srgb, CanvasText 60%, transparent); font-size: 13px; }}
  .chip {{ display: inline-block; padding: 4px 10px; border-radius: 999px;
    background: color-mix(in srgb, CanvasText 8%, transparent); margin-right: 6px;
    font-size: 12px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill,minmax(320px,1fr));
    gap: 16px; }}
  .card {{ border: 1px solid color-mix(in srgb, CanvasText 12%, transparent);
    border-radius: 10px; padding: 14px; background: Canvas;
    display: flex; flex-direction: column; gap: 6px; }}
  .card h2 {{ font-size: 15px; margin: 0; }}
  .platform {{ font-size: 11px; text-transform: uppercase; letter-spacing: .05em;
    color: color-mix(in srgb, CanvasText 55%, transparent); }}
  .body {{ font-size: 13px; margin: 4px 0 8px; }}
  .meta-row {{ font-size: 12px; color: color-mix(in srgb, CanvasText 60%, transparent); }}
  .meta-row b {{ color: CanvasText; font-weight: 600; }}
  a {{ color: AccentColor; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  .creatives img {{ max-width: 100%; border-radius: 6px; margin-top: 6px; }}
  footer {{ margin-top: 32px; font-size: 12px;
    color: color-mix(in srgb, CanvasText 50%, transparent); text-align: center; }}
</style>
</head>
<body>
<header>
  <h1>{html.escape(title)}</h1>
  <div class="muted">
    {len(rows)} ad{'' if len(rows) == 1 else 's'} ·
    generated {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}
  </div>
  <div style="margin-top:10px">{summary_chips}</div>
</header>
<main class="grid">
  {"".join(cards) if cards else '<p class="muted">No ads found for this query.</p>'}
</main>
<footer>
  Generated with <a href="https://github.com/freyesperales/adscope">adscope</a>.
  Sources: Meta Ad Library, Google Ad Transparency Center. Public data only.
</footer>
</body>
</html>"""


def _card(r: AdRecord) -> str:
    """Render a single ad as an HTML card. Inlined-style; no template engine."""
    parts: list[str] = ['<article class="card">']
    parts.append(f'<div class="platform">{html.escape(r.platform.value)}</div>')
    parts.append(f'<h2>{html.escape(r.advertiser)}</h2>')

    if r.headline:
        parts.append(f'<div><b>{html.escape(r.headline)}</b></div>')
    if r.body:
        body = html.escape(r.body)
        if len(body) > 280:
            body = body[:280] + "…"
        parts.append(f'<div class="body">{body}</div>')

    meta: list[str] = []
    if r.first_seen:
        meta.append(f"first seen <b>{r.first_seen:%Y-%m-%d}</b>")
    if r.last_seen:
        meta.append(f"last seen <b>{r.last_seen:%Y-%m-%d}</b>")
    if r.countries:
        meta.append(f"regions <b>{html.escape(', '.join(r.countries))}</b>")
    if r.ad_format and r.ad_format.value != "unknown":
        meta.append(f"format <b>{html.escape(r.ad_format.value)}</b>")
    if r.impressions_low is not None or r.impressions_high is not None:
        lo = r.impressions_low or 0
        hi = r.impressions_high or 0
        meta.append(f"impressions <b>{lo:,}–{hi:,}</b>")
    if r.spend_low is not None or r.spend_high is not None:
        lo = r.spend_low or 0
        hi = r.spend_high or 0
        cur = r.currency or ""
        meta.append(f"spend <b>{lo:,.0f}–{hi:,.0f} {html.escape(cur)}</b>")
    if meta:
        parts.append(f'<div class="meta-row">{" · ".join(meta)}</div>')

    if r.creative_urls:
        thumbs = "".join(
            f'<img loading="lazy" src="{html.escape(u)}" alt="">'
            for u in r.creative_urls[:3]
        )
        parts.append(f'<div class="creatives">{thumbs}</div>')

    if r.source_url:
        parts.append(
            f'<div style="margin-top:6px"><a href="{html.escape(r.source_url)}" target="_blank" rel="noopener">View on platform →</a></div>'
        )

    parts.append("</article>")
    return "".join(parts)


def _record_to_dict(r: AdRecord) -> dict:
    """Dataclass → primitives, with enums + datetimes turned into strings."""
    d = asdict(r)
    d["platform"] = r.platform.value
    d["ad_format"] = r.ad_format.value
    for key in ("first_seen", "last_seen", "seen_at"):
        if d.get(key) is not None:
            d[key] = d[key].isoformat() if hasattr(d[key], "isoformat") else str(d[key])
    return d
