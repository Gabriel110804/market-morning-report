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
        "Du bekommst Rohdaten zu gestrigen Kapitalmarkt-Schlusskursen und eine Liste "
        "roher RSS-Schlagzeilen aus Finanz- und Wirtschaftsmedien. Waehle daraus die 3 "
        "wichtigsten, marktrelevantesten Schlagzeilen aus (Zentralbanken, M&A, Earnings, "
        "Makrodaten, Geopolitik mit Marktbezug - keine Boulevard- oder Ratgeberthemen) und "
        "fasse jede in genau 1 praegnantem Satz auf Deutsch zusammen. Schreibe zusaetzlich "
        "1 knappen Ueberblickssatz zum gestrigen Handelstag insgesamt, basierend auf den "
        "Marktdaten. Rufe dafuer das Werkzeug emit_summary mit den Ergebnissen auf.\n\n"
        f"Marktdaten (JSON):\n{json.dumps(market_rows, ensure_ascii=False)}\n\n"
        f"Rohe Schlagzeilen (JSON):\n{json.dumps(headlines, ensure_ascii=False)}"
    )
    tool = {
        "name": "emit_summary",
        "description": "Liefert die 3 wichtigsten Schlagzeilen mit Kurz-Einordnung plus 1 Uebersichtssatz zum Handelstag.",
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "1 knapper Uebersichtssatz zum gestrigen Handelstag, auf Deutsch."},
                "headlines": {
                    "type": "array",
                    "minItems": 3,
                    "maxItems": 3,
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "source": {"type": "string"},
                            "note": {"type": "string", "description": "1 praegnanter erklaerender Satz auf Deutsch."},
                        },
                        "required": ["title", "source", "note"],
                    },
                },
            },
            "required": ["summary", "headlines"],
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
    return f'{row["value"]:,.0f}'.replace(",", ".")


def _fmt_pct(pct):
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.2f}%".replace(".", ",")


def render_html(report):
    """A short, readable page for the day's report - what the widget's tap links to."""
    rows = (
        report.get("indices", []) + report.get("fx", [])
        + report.get("rates", []) + report.get("commodities", [])
    )
    date_str = report.get("date", "")
    try:
        weekday = datetime.strptime(date_str, "%Y-%m-%d").strftime("%A, %d.%m.%Y")
        WEEKDAYS_DE = {"Monday": "Montag", "Tuesday": "Dienstag", "Wednesday": "Mittwoch",
                       "Thursday": "Donnerstag", "Friday": "Freitag", "Saturday": "Samstag",
                       "Sunday": "Sonntag"}
        for en, de in WEEKDAYS_DE.items():
            weekday = weekday.replace(en, de)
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

    rows_html = "\n".join(row_html(r) for r in rows)

    headlines = report.get("headlines", [])
    if headlines:
        headlines_html = "\n".join(
            '<div class="headline">'
            f'<div class="h-title">{h.get("title", "")}</div>'
            f'<div class="h-note">{h.get("note", "")}</div>'
            f'<div class="h-source">{h.get("source", "")}</div>'
            "</div>"
            for h in headlines
        )
    else:
        headlines_html = '<p class="muted">Noch keine Zusammenfassung - dazu muss das Repo-Secret ANTHROPIC_API_KEY gesetzt sein.</p>'

    summary = report.get("summary") or ""
    summary_html = f'<p class="summary">{summary}</p>' if summary else ""

    generated_at = report.get("generated_at", "")

    return f"""<!DOCTYPE html>
<html lang="de">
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
  .date {{ color:#FFFFFFB3; font-size:15px; margin:0 0 24px; }}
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
  .h-title {{ font-weight:600; font-size:16px; margin-bottom:4px; }}
  .h-note {{ color:#FFFFFFD9; font-size:15px; line-height:1.4; margin-bottom:4px; }}
  .h-source {{ color:#FFFFFF8C; font-size:13px; }}
  .muted {{ color:#FFFFFF8C; font-size:15px; }}
  .footer {{ color:#FFFFFF66; font-size:12px; margin-top:32px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Markets Brief</h1>
  <p class="date">{weekday}</p>
  {summary_html}
  <h2>Marktdaten</h2>
  {rows_html}
  <h2>Top-Schlagzeilen</h2>
  {headlines_html}
  <p class="footer">Erzeugt {generated_at} UTC &middot; GitHub Actions + Claude</p>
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

    os.makedirs(DOCS_DIR, exist_ok=True)
    docs_path = os.path.join(DOCS_DIR, "index.html")
    with open(docs_path, "w", encoding="utf-8") as f:
        f.write(render_html(report))
    print(f"Wrote {docs_path}")


if __name__ == "__main__":
    main()
