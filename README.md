# Daily capital-markets morning report

Scheduled GitHub Action that, every weekday morning, fetches yesterday's
close for a handful of key indices/FX/rates/commodities plus the latest
headlines from a few finance/business RSS feeds, asks Claude to pick and
summarize the 3 most market-relevant headlines, and commits the result as
`data/morning-report/latest.json` (+ a dated archive file).

The iPhone Home-Screen widget reads `latest.json` straight from
`raw.githubusercontent.com`, so no extra hosting is needed.

## Files to add to Gabriel110804/Getting-Started
- `.github/workflows/morning-report.yml`
- `scripts/morning_report/generate_report.py`

## One-time setup
1. Add a repo secret **`ANTHROPIC_API_KEY`** (Settings -> Secrets and
   variables -> Actions -> New repository secret). Get a key at
   console.anthropic.com. This is a plain Anthropic API key - separate from
   whatever credential the existing Claude Code GitHub Action / `@claude`
   mentions use.
2. Push these two files to the repo (on `main`, or whichever branch the repo
   uses as default - the workflow pushes back to the branch it ran on).
3. Trigger it once by hand: Actions tab -> "Daily Market Morning Report" ->
   "Run workflow", to confirm it writes `data/morning-report/latest.json`.
   After that it runs automatically on the cron schedule.

## Data sources
- Market data: Yahoo Finance via the `yfinance` package (no API key) -
  DAX, S&P 500, Euro Stoxx 50, EUR/USD, US 10Y Treasury yield, Brent crude.
  (No free, reliable Yahoo ticker for the German 10Y Bund yield was found -
  US 10Y Treasury is used as the rates benchmark for now. The Bundesbank's
  public SDMX API could add the real Bund yield later if wanted.)
- Headlines: Bloomberg Markets, Financial Times Markets, MarketWatch Top
  Stories, CNBC Top News, Handelsblatt Finanzen - all public RSS, no key.

## Output schema (`data/morning-report/latest.json`)
```json
{
  "generated_at": "2026-12-22T05:31:00Z",
  "date": "2026-12-22",
  "indices": [{"name": "DAX", "value": 24150.32, "pct": 0.85}, ...],
  "fx": [{"name": "EUR/USD", "value": 1.0532, "pct": -0.12}],
  "rates": [{"name": "US 10Y Treasury", "value": 4.23, "pct": 0.47}],
  "commodities": [{"name": "Brent Crude", "value": 73.5, "pct": 1.2}],
  "headlines": [
    {"title": "...", "source": "Reuters", "note": "1-sentence German summary"},
    ...
  ],
  "summary": "1-sentence overview of the trading day"
}
```
