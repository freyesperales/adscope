"""Command-line interface for adscope.

Usage:

    adscope --brand "Coca-Cola" --since 30d --format html -o report.html
    adscope --brand "Nike" --sources meta --countries us,de --limit 50
    adscope --brand "Apple" --meta-token $TOKEN --format json

We deliberately keep the CLI thin: it picks which sources to run, fans
them out concurrently, collects `AdRecord`s, and renders. All the real
logic lives in `src/sources/*` and `src/report.py`.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .report import to_csv, to_html, to_json
from .sources.base import AdRecord
from .sources.google import GoogleAdSource
from .sources.meta import MetaAdSource

log = logging.getLogger("adscope")


def _parse_since(value: str) -> int:
    """`30d` → 30, `12h` → 1 (rounded up to a day), `90` → 90."""
    m = re.fullmatch(r"(\d+)\s*([dhw])?", value.strip().lower())
    if not m:
        raise argparse.ArgumentTypeError(
            f"--since must look like '30d', '6h', '2w', or a plain number of days; got {value!r}"
        )
    n = int(m.group(1))
    unit = m.group(2) or "d"
    if unit == "w":
        return n * 7
    if unit == "h":
        # round up — sub-day windows aren't really supported by either source
        return max(1, n // 24 + (1 if n % 24 else 0))
    return n


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="adscope",
        description=(
            "OSINT-style aggregator for public ad libraries. "
            "Currently supports Meta Ad Library and Google Ad Transparency Center."
        ),
    )
    p.add_argument(
        "--brand",
        required=True,
        help="Advertiser name to search for (e.g. 'Coca-Cola', 'Nike').",
    )
    p.add_argument(
        "--sources",
        default="meta,google",
        help="Comma-separated subset of sources to query. Default: meta,google.",
    )
    p.add_argument(
        "--countries",
        default="",
        help="Comma-separated ISO-3166 codes (e.g. 'us,de,cl'). Empty = no filter.",
    )
    p.add_argument(
        "--since",
        type=_parse_since,
        default=90,
        metavar="WINDOW",
        help="How far back to look. Accepts e.g. '30d', '2w', or a number of days.",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Per-source result cap. Soft limit — sources may slightly overshoot.",
    )
    p.add_argument(
        "--format",
        choices=("json", "csv", "html"),
        default="html",
        help="Output format. Default: html.",
    )
    p.add_argument(
        "-o",
        "--out",
        default="-",
        help="Output file. Default '-' writes to stdout.",
    )
    p.add_argument(
        "--meta-token",
        default=None,
        help=(
            "Meta Graph API access token. When set, MetaAdSource uses the "
            "official API instead of scraping. Recommended for production use."
        ),
    )
    p.add_argument(
        "--no-headless",
        action="store_true",
        help="Run Google's Playwright browser visibly (useful for debugging).",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Verbose logging to stderr.",
    )
    return p


async def _run_source(
    name: str,
    source,
    *,
    brand: str,
    countries: list[str] | None,
    since_days: int,
    limit: int,
) -> tuple[str, list[AdRecord] | Exception]:
    """One source's full run, wrapped so a single failure doesn't poison the rest."""
    try:
        records = await source.search(
            brand,
            countries=countries,
            since_days=since_days,
            limit=limit,
        )
        log.info("%s: %d ads", name, len(records))
        return name, records
    except Exception as exc:  # noqa: BLE001
        log.error("%s: failed with %s: %s", name, type(exc).__name__, exc)
        return name, exc
    finally:
        close = getattr(source, "close", None)
        if close is not None:
            try:
                await close()
            except Exception:  # noqa: BLE001
                pass


async def _main(argv: Sequence[str]) -> int:
    args = _build_parser().parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stderr,
    )

    requested = [s.strip().lower() for s in args.sources.split(",") if s.strip()]
    countries = [c.strip().upper() for c in args.countries.split(",") if c.strip()] or None

    sources: dict[str, object] = {}
    if "meta" in requested:
        sources["meta"] = MetaAdSource(access_token=args.meta_token)
    if "google" in requested:
        sources["google"] = GoogleAdSource(headless=not args.no_headless)
    if not sources:
        print(
            f"error: no known sources in --sources={args.sources!r}; "
            "valid: meta, google",
            file=sys.stderr,
        )
        return 2

    results = await asyncio.gather(
        *[
            _run_source(
                name, src,
                brand=args.brand,
                countries=countries,
                since_days=args.since,
                limit=args.limit,
            )
            for name, src in sources.items()
        ]
    )

    combined: list[AdRecord] = []
    any_failed = False
    for name, outcome in results:
        if isinstance(outcome, Exception):
            any_failed = True
            continue
        combined.extend(outcome)

    if args.format == "json":
        rendered = to_json(combined)
    elif args.format == "csv":
        rendered = to_csv(combined)
    else:
        rendered = to_html(combined, brand=args.brand)

    if args.out == "-":
        sys.stdout.write(rendered)
        sys.stdout.write("\n" if not rendered.endswith("\n") else "")
    else:
        Path(args.out).write_text(rendered, encoding="utf-8")
        log.info("wrote %d ads to %s", len(combined), args.out)

    # Soft signal: exit 0 if any source returned something useful, 1 if all
    # sources failed. Failing fast helps CI/cron callers detect total outages.
    if not combined and any_failed:
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_main(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    sys.exit(main())
