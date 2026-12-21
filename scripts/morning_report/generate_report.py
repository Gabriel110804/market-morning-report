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
}

# (display source, feed url) - a mix of global and German finance/business media.
RSS_FEEDS = [
    ("Bloomberg", "https://feeds.bloomberg.com/markets/news.rss"),
    ("Financial Times", "https://www.ft.com/markets?format=rss"),
    ("MarketWatch", "https://feeds.marketwatch.com/marketwatch/topstories"),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("Handelsblatt", "https://www.handelsblatt.com/contentexport/feed/finanzen"),
]

OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data", "morning-report")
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
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment
    prompt = (
        "Du bekommst Rohdaten zu gestrigen Kapitalmarkt-Schlusskursen und eine Liste "
        "roher RSS-Schlagzeilen aus Finanz- und Wirtschaftsmedien. Waehle daraus die 3 "
        "wichtigsten, marktrelevantesten Schlagzeilen aus (Zentralbanken, M&A, Earnings, "
        "Makrodaten, Geopolitik mit Marktbezug - keine Boulevard- oder Ratgeberthemen) und "
        "fasse jede in genau 1 praegnantem Satz auf Deutsch zusammen. Schreibe zusaetzlich "
        "1 knappen Ueberblickssatz zum gestrigen Handelstag insgesamt, basierend auf den "
        "Marktdaten.\n\n"
        f"Marktdaten (JSON):\n{json.dumps(market_rows, ensure_ascii=False)}\n\n"
        f"Rohe Schlagzeilen (JSON):\n{json.dumps(headlines, ensure_ascii=False)}\n\n"
        "Antworte NUR mit JSON in genau dieser Form, ohne Markdown-Codeblock:\n"
        '{"summary": "...", "headlines": ['
        '{"title": "...", "source": "...", "note": "..."}, '
        '{"title": "...", "source": "...", "note": "..."}, '
        '{"title": "...", "source": "...", "note": "..."}]}'
    )
    message = client.messages.create(
        model=MODEL,
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(block.text for block in message.content if hasattr(block, "text")).strip()
    text = re.sub(r"^```(json)?|```$", "", text, flags=re.MULTILINE).strip()
    return json.loads(text)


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
        "headlines": synthesized.get("headlines", []),
        "summary": synthesized.get("summary", ""),
    }

    os.makedirs(OUT_DIR, exist_ok=True)
    latest_path = os.path.join(OUT_DIR, "latest.json")
    dated_path = os.path.join(OUT_DIR, f"{report['date']}.json")
    for path in (latest_path, dated_path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"Wrote {latest_path} and {dated_path}")


if __name__ == "__main__":
    main()
