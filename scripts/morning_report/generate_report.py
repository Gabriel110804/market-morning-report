#!/usr/bin/env python3
"""Daily capital-markets morning report.

Fetches yesterday's close for a handful of key indices/FX/rates/commodities
(via Yahoo Finance through yfinance) and the latest headlines from a few
finance/business RSS feeds, then asks Claude to pick and summarize the 3 most
market-relevant headlines and write one short overview sentence.

Writes:
  data/morning-report/latest.json         (always overwritten)
  data/morning-report/<YYYY-MM-DD>.json   (dated archive)

Required secret: ANTHROPIC_API_KEY (an Anthropic API key from
console.anthropic.com - this is separate from whatever credential the
Claude Code GitHub Action uses).
"""

import json
import os
import re
import sys
from datetime import datetime, timezone

import feedparser
import yfinance as yf
import anthropic

# Ticker -> display name. Values come from Yahoo Finance via yfinance (no key needed).
TICKERS = {
    "DAX": "^GDAXI",
    "S&P 500": "^GSPC",
    "Euro Stoxx 50": "^STOXX50E",
    "EUR/USD": "EURUSD=X",
    "US 10Y Treasury": "^TNX",  # already the yield in percent, e.g. 4.23 -> 4.23%
    "Brent Crude": "BZ=F",
    "Bitcoin": "BTC-USD",
    "Ethereum": "ETH-USD",
}
CRYPTO_NAMES = {"Bitcoin", "Ethereum"}

# (display source, feed url) - finance/business media plus dedicated AI and crypto sources,
# so the model has real candidates for those categories, not just whatever a markets feed
# happens to carry.
RSS_FEEDS = [
    ("Bloomberg", "https://feeds.bloomberg.com/markets/news.rss"),
    ("Financial Times", "https://www.ft.com/markets?format=rss"),
    ("MarketWatch", "https://feeds.marketwatch.com/marketwatch/topstories"),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss"),
]

OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data", "morning-report")
DOCS_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "docs")
MODEL = "claude-sonnet-5"


def fetch_market_data():
    rows = []
    for name, ticker in TICKERS.items():
        try:
            hist = yf.Ticker(ticker).history(period="14d")
            closes = hist["Close"].dropna()
            if len(closes) < 2:
                print(f"WARN: not enough data for {name} ({ticker})", file=sys.stderr)
                continue
            now, was = float(closes.iloc[-1]), float(closes.iloc[-2])
            value = now  # yfinance's ^TNX already returns the yield directly in percent
            pct = round((now / was - 1) * 100, 2)
            row = {"name": name, "value": round(value, 4), "pct": pct}
            if name == "DAX":
                # last 10 closes for the widget's small history chart/bars
                row["history"] = [round(float(v), 2) for v in closes.tail(10)]
            rows.append(row)
        except Exception as exc:  # keep going even if one ticker fails
            print(f"WARN: could not fetch {name} ({ticker}): {exc}", file=sys.stderr)
    return rows


def fetch_headlines(max_per_feed=8):
    items = []
    for source, url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:max_per_feed]:
                title = re.sub(r"\s+", " ", entry.get("title", "")).strip()
                summary = re.sub(r"<[^>]+>", "", entry.get("summary", "")).strip()[:300]
                if title:
                    items.append({"source": source, "title": title, "summary": summary})
        except Exception as exc:
            print(f"WARN: could not fetch feed {source} ({url}): {exc}", file=sys.stderr)
    return items


def summarize(market_rows, headlines):
    # Forcing a tool call with a strict input_schema makes the SDK hand back already-parsed
    # JSON (message.content[0].input), instead of free-text that we'd have to json.loads()
    # ourselves - that free-text parsing broke in production the moment a headline contained
    # a quote the model didn't escape cleanly ("Unterminated string..."). Tool-use input is
    # built by the API to match the schema, so it can't come back as broken JSON like that.
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment
    prompt = (
        "You get raw data on yesterday's capital-market closes (incl. Bitcoin and Ethereum) "
        "and a list of raw RSS headlines from finance, macro, crypto and AI/tech publications. "
        "Pick a well-rounded set of 5 headlines that together give a real round-up of the day, "
        "spanning different areas - not just markets. Prioritize: broad macro trends (central "
        "banks, rates, inflation, growth data, geopolitics with market impact), M&A and "
        "earnings, crypto market developments, and genuine AI/tech advancements (new models, "
        "research breakthroughs, major product launches - not routine corporate news). Pick at "
        "least 1 crypto headline and at least 1 AI headline if the raw list has any genuine "
        "candidates for them; skip tabloid or lifestyle filler. Tag each with its category. "
        "Summarize each in exactly 1 sharp sentence in English. Also write 1 short overview "
        "sentence on the day overall, covering the broad macro picture (not just index "
        "closes) in English.\n\n"
        "Additionally, separately from the headline picks: scan the SAME raw headlines for any "
        "that attribute a market view to a named analyst, strategist, bank or research house "
        "(e.g. 'Goldman says...', 'JPMorgan expects...', 'strategists at X warn...'). If you "
        "find any, write a short, neutral 'analyst_views' paragraph (2-4 sentences) reporting "
        "what they are saying, naming the firm/person each time, and including both bullish and "
        "bearish framing if both appear - this is reported third-party opinion, not your own "
        "view. Do not add forecasts, firms or figures that are not actually backed by one of the "
        "raw headlines, and do not phrase anything as advice to the reader ('you should...', "
        "'now is a good time to...') - report what others are saying, never a recommendation of "
        "your own. If none of the raw headlines carry an attributable analyst view, set "
        "analyst_views to an empty string rather than inventing one. Call the emit_summary tool "
        "with the results.\n\n"
        f"Market data (JSON):\n{json.dumps(market_rows, ensure_ascii=False)}\n\n"
        f"Raw headlines (JSON):\n{json.dumps(headlines, ensure_ascii=False)}"
    )
    tool = {
        "name": "emit_summary",
        "description": "Delivers a well-rounded set of headlines (markets/macro, crypto, AI) with a short explanatory note each, 1 overview sentence for the day, and an optional neutral summary of named analysts' reported views.",
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "1 short overview sentence on the day overall, in English, covering the broad macro picture."},
                "headlines": {
                    "type": "array",
                    "minItems": 4,
                    "maxItems": 6,
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "source": {"type": "string"},
                            "category": {"type": "string", "enum": ["macro", "crypto", "ai"], "description": "macro covers markets, rates, M&A, earnings and geopolitics."},
                            "note": {"type": "string", "description": "1 sharp explanatory sentence, in English."},
                        },
                        "required": ["title", "source", "category", "note"],
                    },
                },
                "analyst_views": {
                    "type": "string",
                    "description": "2-4 neutral sentences reporting named analysts'/strategists' views found in the raw headlines, attributed by firm or person, bull and bear framing both included where present. Empty string if the raw headlines carry no attributable analyst view. Never phrased as advice to the reader.",
                },
            },
            "required": ["summary", "headlines", "analyst_views"],
        },
    }
    message = client.messages.create(
        model=MODEL,
        max_tokens=1024,
        tools=[tool],
        tool_choice={"type": "tool", "name": "emit_summary"},
        messages=[{"role": "user", "content": prompt}],
    )
    for block in message.content:
        if getattr(block, "type", None) == "tool_use" and block.name == "emit_summary":
            return block.input
    raise RuntimeError(f"no emit_summary tool call in response (stop_reason={message.stop_reason})")


def _fmt_value(row):
    name = row["name"]
    if "/" in name:
        return f'{row["value"]:.4f}'
    if "Treasury" in name or "Bund" in name:
        return f'{row["value"]:.2f}%'
    if "Crude" in name or "Oil" in name:
        return f'${row["value"]:.2f}'
    if name in CRYPTO_NAMES:
        return f'${row["value"]:,.0f}'
    return f'{row["value"]:,.0f}'


def _fmt_pct(pct):
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.2f}%"


CATEGORY_LABELS = {"macro": "MACRO", "crypto": "CRYPTO", "ai": "AI"}
CATEGORY_COLORS = {"macro": "#7AA2F7", "crypto": "#F0B65A", "ai": "#B78CF2"}


def render_html(report):
    """A short, readable page for the day's report - what the widget's tap links to."""
    market_rows = (
        report.get("indices", []) + report.get("fx", [])
        + report.get("rates", []) + report.get("commodities", [])
    )
    crypto_rows = report.get("crypto", [])
    date_str = report.get("date", "")
    try:
        weekday = datetime.strptime(date_str, "%Y-%m-%d").strftime("%A, %B %d, %Y")
    except ValueError:
        weekday = date_str

    def row_html(r):
        pct = r["pct"]
        color = "#3DDC84" if pct > 0 else ("#FF6B6B" if pct < 0 else "#FFFFFFB3")
        return (
            '<div class="row">'
            f'<span class="name">{r["name"]}</span>'
            f'<span class="value">{_fmt_value(r)}</span>'
            f'<span class="pct" style="color:{color}">{_fmt_pct(pct)}</span>'
            "</div>"
        )

    rows_html = "\n".join(row_html(r) for r in market_rows)
    crypto_html = "\n".join(row_html(r) for r in crypto_rows)

    def headline_html(h):
        cat = h.get("category", "macro")
        label = CATEGORY_LABELS.get(cat, cat.upper())
        color = CATEGORY_COLORS.get(cat, "#7AA2F7")
        return (
            '<div class="headline">'
            f'<span class="h-cat" style="color:{color};border-color:{color}66">{label}</span>'
            f'<div class="h-title">{h.get("title", "")}</div>'
            f'<div class="h-note">{h.get("note", "")}</div>'
            f'<div class="h-source">{h.get("source", "")}</div>'
            "</div>"
        )

    headlines = report.get("headlines", [])
    if headlines:
        headlines_html = "\n".join(headline_html(h) for h in headlines)
    else:
        headlines_html = '<p class="muted">No round-up yet - the repo secret ANTHROPIC_API_KEY needs to be set for this.</p>'

    summary = report.get("summary") or ""
    summary_html = f'<p class="summary">{summary}</p>' if summary else ""

    analyst_views = report.get("analyst_views") or ""
    if analyst_views:
        analyst_html = (
            '<h2>What Analysts Are Saying</h2>'
            f'<p class="analyst">{analyst_views}</p>'
            '<p class="disclaimer">Reported third-party opinion from the headlines above, '
            "not Claude's own view or a recommendation. Not investment advice - talk to a "
            "licensed advisor before acting on anything here.</p>"
        )
    else:
        analyst_html = ""

    generated_at = report.get("generated_at", "")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Markets Brief - {date_str}</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ margin:0; padding:24px 20px 48px; background:#0B1220; color:#fff;
          font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }}
  .wrap {{ max-width:560px; margin:0 auto; }}
  h1 {{ font-size:22px; margin:0 0 2px; }}
  .date {{ color:#FFFFFFB3; font-size:15px; margin:0 0 2px; }}
  .subtitle {{ color:#FFFFFF66; font-size:13px; letter-spacing:.04em; text-transform:uppercase; margin:0 0 24px; }}
  .summary {{ font-size:17px; line-height:1.5; background:#121a2b; border-radius:12px;
              padding:16px; margin:0 0 24px; }}
  h2 {{ font-size:13px; text-transform:uppercase; letter-spacing:.04em; color:#FFFFFF8C;
        margin:28px 0 10px; }}
  .row {{ display:flex; align-items:center; gap:10px; padding:10px 0;
          border-bottom:1px solid #FFFFFF1A; font-size:16px; }}
  .row .name {{ flex:1 1 auto; font-weight:600; }}
  .row .value {{ color:#FFFFFFB3; font-variant-numeric:tabular-nums; }}
  .row .pct {{ font-weight:600; font-variant-numeric:tabular-nums; min-width:70px; text-align:right; }}
  .headline {{ padding:14px 0; border-bottom:1px solid #FFFFFF1A; }}
  .h-cat {{ display:inline-block; font-size:11px; font-weight:700; letter-spacing:.06em;
            border:1px solid; border-radius:6px; padding:2px 6px; margin-bottom:6px; }}
  .h-title {{ font-weight:600; font-size:16px; margin-bottom:4px; }}
  .h-note {{ color:#FFFFFFD9; font-size:15px; line-height:1.4; margin-bottom:4px; }}
  .h-source {{ color:#FFFFFF8C; font-size:13px; }}
  .muted {{ color:#FFFFFF8C; font-size:15px; }}
  .analyst {{ font-size:15px; line-height:1.5; color:#FFFFFFD9; margin:0 0 8px; }}
  .disclaimer {{ font-size:12px; line-height:1.4; color:#FFFFFF66; margin:0; }}
  .footer {{ color:#FFFFFF66; font-size:12px; margin-top:32px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Markets Brief</h1>
  <p class="date">{weekday}</p>
  <p class="subtitle">Macro &middot; Crypto &middot; AI round-up</p>
  {summary_html}
  <h2>Markets</h2>
  {rows_html}
  {'<h2>Crypto</h2>' + chr(10) + crypto_html if crypto_html else ''}
  <h2>Round-Up</h2>
  {headlines_html}
  {analyst_html}
  <p class="footer">Generated {generated_at} UTC &middot; GitHub Actions + Claude</p>
</div>
</body>
</html>
"""


def main():
    now = datetime.now(timezone.utc)
    market_rows = fetch_market_data()
    headlines_raw = fetch_headlines()

    try:
        synthesized = summarize(market_rows, headlines_raw)
    except Exception as exc:
        print(f"ERROR: summarization failed: {exc}", file=sys.stderr)
        synthesized = {"summary": "", "headlines": []}

    by_name = {r["name"]: r for r in market_rows}
    report = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "date": now.strftime("%Y-%m-%d"),
        "indices": [by_name[n] for n in ("DAX", "S&P 500", "Euro Stoxx 50") if n in by_name],
        "fx": [by_name[n] for n in ("EUR/USD",) if n in by_name],
        "rates": [by_name[n] for n in ("US 10Y Treasury",) if n in by_name],
        "commodities": [by_name[n] for n in ("Brent Crude",) if n in by_name],
        "crypto": [by_name[n] for n in ("Bitcoin", "Ethereum") if n in by_name],
        "headlines": synthesized.get("headlines", []),
        "summary": synthesized.get("summary", ""),
        "analyst_views": synthesized.get("analyst_views", ""),
    }

    os.makedirs(OUT_DIR, exist_ok=True)
    latest_path = os.path.join(OUT_DIR, "latest.json")
    dated_path = os.path.join(OUT_DIR, f"{report['date']}.json")
    for path in (latest_path, dated_path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"Wrote {latest_path} and {dated_path}")

    os.makedirs(DOCS_DIR, exist_ok=True)
    docs_path = os.path.join(DOCS_DIR, "index.html")
    with open(docs_path, "w", encoding="utf-8") as f:
        f.write(render_html(report))
    print(f"Wrote {docs_path}")


if __name__ == "__main__":
    main()
