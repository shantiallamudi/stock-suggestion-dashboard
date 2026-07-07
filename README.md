# 📈 Stock Suggestion Dashboard

A local, rules-first stock research tool with optional Claude-powered analysis.
Type a ticker (or company name) and get a color-coded suggestion card, technical
indicators, news sentiment, and one-click links into your brokerage. A daily
morning scan ranks ~470 US stocks into Top Picks — large caps, emerging names,
and the best of each sector.

> **Not investment advice.** This is deterministic decision-support tooling for
> research. Verify every number against your broker's live feed before acting.

## Architecture

```
stock_aggregator.py   data layer — yfinance (prices, SMAs, RSI, P/E, news) -> LLM-ready JSON
rules.py              shared deterministic rules engine (T/V/S/F rules)
morning_scan.py       daily screener: ~470 US stocks -> data/top_picks.json (+ Claude brief)
generate_brief.py     Claude investment brief (CLI + library)
dashboard.py          Streamlit UI: Top Picks view + single-stock Analyze view
prompts/investment_brief_system.md   system prompt; rules.py mirrors it 1:1
```

The rules engine and the Claude system prompt implement the **same decision
matrix** (technical setup, sector-aware valuation bands, news sentiment,
F1–F4 suggestion rules), so the instant card and the LLM brief agree.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install yfinance streamlit anthropic
.venv/bin/streamlit run dashboard.py
```

Optional (enables the Claude brief + morning brief):

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
```

## CLI usage

```bash
.venv/bin/python stock_aggregator.py AAPL              # LLM-ready JSON payload
.venv/bin/python stock_aggregator.py AAPL | .venv/bin/python generate_brief.py -   # Claude brief
.venv/bin/python morning_scan.py                       # writes data/top_picks.json
```

## Scheduling (macOS)

Two LaunchAgents keep it hands-off (plists not included in the repo — see
`docs/` snippets in the files themselves or recreate):

- `com.shanti.stock-dashboard` — keeps the Streamlit app running at
  `localhost:8501` (RunAtLoad + KeepAlive)
- `com.shanti.stock-scan` — runs `morning_scan.py` daily at 8:00 AM

## Features

- **Search by name** — "Cisco" resolves to CSCO via Yahoo symbol search, with
  "Not it?" alternatives
- **Color-coded suggestion card** — Strong Buy / Watchlist / Avoid, always
  showing which decision rule fired
- **Technicals vs news side-by-side** — SMAs, RSI, P/E, price chart on the
  left; scored headlines with source links on the right
- **Broker deep links** — TradingView, Yahoo, Finviz, Robinhood, Fidelity,
  E*TRADE, formatted per ticker
- **Morning scan** — Top 5 large caps, Top 5 emerging ($1B–$20B), best of each
  sector, each pick showing the numbers behind its score
- **Claude extras (optional)** — a full investment brief per stock and a
  5-sentence morning brief over the scan, both grounded strictly in the
  fetched JSON snapshot
