# adscope

> OSINT-style aggregator for public ad libraries. One CLI, multiple platforms, honest scope.

Most "ad spying" tools cost USD 99–499 per month (AdSpy, BigSpy, Anstrex, Adbeat) and bake their own opaque data into a SaaS dashboard. `adscope` is the opposite: a single Python CLI that queries public ad libraries directly, returns typed records, and renders JSON / CSV / HTML reports you fully own.

![status](https://img.shields.io/badge/status-alpha-yellow)
![python](https://img.shields.io/badge/python-3.11%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)
![tests](https://img.shields.io/badge/tests-48%20passing-brightgreen)

---

## What this is and is not

**It IS** a tool to inspect what ads a brand is publicly running:

- Meta Ad Library (Facebook + Instagram) — both Graph API and public web search paths
- Google Ad Transparency Center — Playwright-driven DOM scrape
- Aggregates to one schema (`AdRecord`) regardless of source
- Outputs JSON (machine), CSV (spreadsheets), or self-contained HTML (humans)
- Designed to be runnable from CI / cron / a one-off researcher session

**It is NOT** a magical spy tool:

- It does **not** see ads the platforms don't publish. Most non-political ads on Meta outside the EU never enter the Ad Library at all. Most Google Display ads are missing from the Transparency Center.
- It does **not** bypass anti-bot defenses. Meta and Google may throttle, captcha, or IP-block aggressive use. Default delays in this tool are conservative; you can lower them at your risk.
- It does **not** infer targeting beyond country. Ad libraries simply don't publish the actual audience definitions.
- It does **not** include spend numbers for most ads. Both platforms only disclose impressions/spend for political or issue ads. Commercial ad spend is invisible.

This is a research and competitive-intelligence tool. **Read the legal notes at the bottom before using it commercially.**

---

## Install

```bash
git clone https://github.com/freyesperales/adscope
cd adscope
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium   # needed once, for the Google source
```

Python 3.11+ required (uses `from __future__ import annotations`, modern typing).

---

## Quickstart

```bash
# Default: Meta + Google, last 90 days, HTML to stdout
python -m src --brand "Coca-Cola"

# Save an HTML report you can email someone
python -m src --brand "Nike" --since 30d --format html -o nike.html

# JSON for piping into other tools
python -m src --brand "Apple" --format json -o apple.json

# Only Meta, with an API token (recommended for production)
python -m src --brand "Spotify" --sources meta --meta-token "$META_TOKEN"

# Filter by country
python -m src --brand "Tesla" --countries us,de,cl --limit 200
```

A typical Google-source run for one brand takes 30–90 seconds end-to-end (Playwright needs to render the SPA). Meta via API takes 2–5 seconds; via web scraping, 10–30 seconds.

---

## How it works

```
                         ┌────────────────┐
                         │   adscope CLI  │
                         └───────┬────────┘
                                 │ asyncio.gather()
            ┌────────────────────┼────────────────────┐
            ▼                                         ▼
    ┌──────────────┐                          ┌──────────────┐
    │ MetaAdSource │                          │GoogleAdSource│
    │              │                          │              │
    │  Graph API   │                          │  Playwright  │
    │   or scrape  │                          │     SPA      │
    └──────┬───────┘                          └──────┬───────┘
           │                                         │
           └────────────────► AdRecord ◄─────────────┘
                                 │
                                 ▼
                         ┌────────────────┐
                         │  to_html /     │
                         │  to_json /     │
                         │  to_csv        │
                         └────────────────┘
```

The shared `AdRecord` schema lives in `src/sources/base.py`. Every source returns instances of it; CLI and report renderers work against `AdRecord` only and don't know which platform produced any individual record.

**Meta source** (`src/sources/meta.py`) supports two paths:
- **Graph API** (`https://graph.facebook.com/v18.0/ads_archive`) — official, stable schema, requires an access token. Preferred when `--meta-token` is set.
- **Public web search** — scrapes the JSON embedded in the Ad Library page. No auth, brittle to layout changes, isolated to small helpers so a future fix touches one function.

**Google source** (`src/sources/google.py`) launches a headless Chromium via Playwright, opens https://adstransparency.google.com/, lets the SPA render, then extracts via DOM selectors. Selectors are collected in a single `_SELECTORS` dict near the top of the file — that's the maintenance hot-spot when Google ships a UI change. Parsing is split into `src/sources/google_parser.py` (pure functions) so it tests without a browser.

---

## Output formats

### `--format json`

```json
{
  "generated_at": "2026-05-27T12:00:00Z",
  "count": 42,
  "ads": [
    {
      "id": "1234567890",
      "platform": "meta",
      "advertiser": "Coca-Cola",
      "first_seen": "2026-04-01T00:00:00",
      "last_seen": "2026-05-15T00:00:00",
      "headline": "Taste the feeling",
      "body": "...",
      "countries": ["US", "MX"],
      "source_url": "https://www.facebook.com/ads/library/?id=..."
    }
  ]
}
```

### `--format csv`

Standard CSV with one row per ad. Multi-valued fields (`countries`, `creative_urls`) collapse to `|`-separated strings so it lands cleanly in Excel / Google Sheets.

### `--format html`

A single self-contained HTML file (no external CSS or JS) you can drop on disk, email, or attach to a Slack thread. Auto light/dark via `color-scheme`. Mobile-friendly.

---

## Flags

| Flag | Default | What it does |
|---|---|---|
| `--brand <name>` | (required) | Advertiser name to search. |
| `--sources <list>` | `meta,google` | Comma-separated subset. Currently `meta`, `google`. |
| `--countries <list>` | (none) | ISO 3166-1 codes filter, e.g. `us,de,cl`. |
| `--since <window>` | `90` | How far back to look. Accepts `30d`, `2w`, `6h`, or a number of days. |
| `--limit <n>` | `50` | Per-source result cap. Soft — sources may slightly overshoot. |
| `--format <fmt>` | `html` | `json` / `csv` / `html`. |
| `-o <path>` | `-` (stdout) | Output file path. |
| `--meta-token <token>` | (none) | Meta Graph API access token; activates the official API path. |
| `--no-headless` | off | Show the Playwright browser window (debugging). |
| `-v` / `--verbose` | off | Debug-level logging to stderr. |

---

## Development

```bash
pip install -r requirements.txt
pytest tests/ -q              # 48 tests + 1 skipped (live integration)
python -m src --brand "Test"  # smoke
```

### Project layout

```
src/
├── __init__.py
├── __main__.py            # python -m src
├── cli.py                 # argparse + async fan-out + render dispatch
├── report.py              # to_json / to_csv / to_html — pure functions
└── sources/
    ├── base.py            # AdRecord schema + AdSource Protocol
    ├── meta.py            # MetaAdSource (Graph API + web)
    ├── google.py          # GoogleAdSource (Playwright)
    └── google_parser.py   # pure parsers — DOM-string → typed
tests/
├── test_meta.py           # 8 tests, respx-mocked HTTP
├── test_google.py         # 1 live test, marked @skip
├── test_google_parser.py  # 28 tests, parse_date / parse_format / build_ad_record
└── test_report.py         # 12 tests
```

### The interesting bit

**`AdRecord` is the lingua franca.** Adding a new source (TikTok, LinkedIn, Bing) is one new file in `src/sources/` that:
1. Implements the `AdSource` Protocol from `base.py`.
2. Returns `list[AdRecord]` from `search(...)`.
3. Gets wired into `cli.py` `sources` dict.

The CLI fans sources out with `asyncio.gather`; one source crashing doesn't kill the run. Reports never need to know about new sources — they iterate `AdRecord`s only.

---

## Roadmap (v0.2)

- **TikTok Creative Center** source — requires login session cookie; document a fixture pattern
- **LinkedIn Ad Library** source
- **Bing Ads Transparency** source
- **Historical tracking**: persist runs to SQLite + show diff ("Coca-Cola pivoted from copy X to copy Y on April 12")
- **Sentiment / theme clustering** of headlines + bodies via local embeddings
- **Spend trend chart** in the HTML report (for political ads where we have ranges)
- **Web dashboard** (`Next.js`) that reads the JSON output — for non-CLI users

---

## Legal & ethical notes

The default user-agent identifies as `adscope` with a link back to this repo. We do this on purpose — operators of the libraries we touch should be able to identify, throttle, or contact us.

Public ad transparency data is, by design, public. The EU Digital Services Act (DSA) mandates it for large platforms. Meta's and Google's own ToS prohibit "automated access," which is the legal-vs-policy tension every academic, journalist, and competitive analyst lives with.

Use this tool:

- For competitive research, journalism, academic analysis, accessibility audits, brand safety reviews
- Within the rate limits we ship (or lower them at your own risk)
- With the understanding that **the platforms can and do block automated access** — when they do, that's their right and not a bug in this tool

Do **not** use this tool:

- To reconstruct user-level data the platforms deliberately do not publish
- To resell the raw scraped data as a paid feed (you're free to fork and run a paid service, but read the platforms' ToS first)
- To bypass rate limits or anti-bot defenses through proxies, headless detection evasion, or distributed scraping

---

## Contributing

PRs welcome:

1. Open an issue first for non-trivial changes (especially new sources).
2. `python -m pytest tests/ -q` must stay green.
3. New sources MUST ship with parser tests that don't require network or browser.
4. Be honest about brittleness — document where your selectors / endpoints can break, in the source's module docstring.

## License

[MIT](./LICENSE) © Francisco Reyes
