#!/usr/bin/env python3
"""Morning market scan — ranks US stocks into Top Picks sections.

Universes come from Yahoo's screener (one query per sector per size band),
so every candidate carries sector attribution. Scoring is deterministic:

    trend (45)     golden cross, price vs SMAs, overextension penalty
    momentum (20)  52-week change, scaled
    valuation (20) sector-aware P/E bands (rules.py)
    rsi (15)       sweet-spot bonus, overbought penalty

Writes data/top_picks.json. Run manually or via the LaunchAgent:
    .venv/bin/python morning_scan.py
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

from rules import classify_technicals_values, classify_valuation_values
from stock_aggregator import compute_rsi

OUTPUT_PATH = Path(__file__).parent / "data" / "top_picks.json"

MORNING_BRIEF_PROMPT = """You are a market analyst writing a short morning brief from a JSON \
scan of US stocks (deterministic screen: trend, momentum, sector-aware valuation, RSI).

Rules:
- Use ONLY facts present in the JSON. Never add recalled news, prices, or predictions.
- 5-7 sentences of flowing Markdown prose (no headings, no bullet lists).
- Cover: what the leaderboard is concentrated in (sectors/themes), the standout large-cap \
and emerging picks with one cited number each, any valuation or overextension caution \
visible in the data (e.g. big 52-week run-ups), and one sentence on what to verify before acting.
- Plain, direct tone. No hype, no disclaimers (the app displays its own), no preamble."""


def generate_morning_brief(picks: dict) -> str | None:
    """Optional Claude-written summary of the scan. Returns None without credentials."""
    try:
        import anthropic
        client = anthropic.Anthropic()
        response = client.messages.create(
            model="claude-opus-4-8",
            max_tokens=2000,
            thinking={"type": "adaptive"},
            system=MORNING_BRIEF_PROMPT,
            messages=[{"role": "user", "content": json.dumps(picks)}],
        )
        if response.stop_reason != "end_turn":
            return None
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        return text or None
    except Exception as exc:
        print(f"warning: morning brief skipped ({exc})", file=sys.stderr)
        return None

LARGE_CAP_MIN = 100e9
EMERGING_BAND = (1e9, 20e9)
MIN_AVG_VOLUME = 500_000
SHORTLIST_PER_SECTION = 15  # candidates that get an RSI refinement pass


# ---------------------------------------------------------------------------
# Universe construction (Yahoo screener, sector-attributed)
# ---------------------------------------------------------------------------

def _screen(sector: str, band: str) -> list[dict]:
    filters = [
        yf.EquityQuery("eq", ["region", "us"]),
        yf.EquityQuery("eq", ["sector", sector]),
        yf.EquityQuery("gt", ["avgdailyvol3m", MIN_AVG_VOLUME]),
    ]
    if band == "large":
        filters.append(yf.EquityQuery("gt", ["intradaymarketcap", LARGE_CAP_MIN]))
        size = 20
    else:
        filters.append(yf.EquityQuery("btwn", ["intradaymarketcap", *EMERGING_BAND]))
        size = 30
    try:
        result = yf.screen(
            yf.EquityQuery("and", filters),
            sortField="intradaymarketcap", sortAsc=False, size=size,
        )
        quotes = result.get("quotes", [])
    except Exception as exc:
        print(f"warning: screener failed for {sector}/{band}: {exc}", file=sys.stderr)
        return []

    rows = []
    for q in quotes:
        if not q.get("symbol") or q.get("regularMarketPrice") is None:
            continue
        rows.append({
            "symbol": q["symbol"],
            "name": q.get("shortName") or q.get("longName") or q["symbol"],
            "sector": sector,
            "band": band,
            "price": q.get("regularMarketPrice"),
            "market_cap": q.get("marketCap"),
            "sma_50": q.get("fiftyDayAverage"),
            "sma_200": q.get("twoHundredDayAverage"),
            "trailing_pe": q.get("trailingPE"),
            "forward_pe": q.get("forwardPE"),
            "eps_trailing": q.get("epsTrailingTwelveMonths"),
            "chg_52w_pct": q.get("fiftyTwoWeekChangePercent"),
        })
    return rows


def fetch_universe() -> list[dict]:
    from rules import SECTOR_PE_BANDS
    rows: list[dict] = []
    seen: set[str] = set()
    for sector in SECTOR_PE_BANDS:
        for band in ("large", "emerging"):
            for row in _screen(sector, band):
                if row["symbol"] not in seen:
                    seen.add(row["symbol"])
                    rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def prescore(row: dict) -> float:
    """Score from screener data alone (trend 45 + momentum 20 + valuation 20)."""
    price, sma50, sma200 = row["price"], row["sma_50"], row["sma_200"]
    score = 0.0

    if sma50 and sma200 and price:
        if sma50 > sma200:
            score += 15
        if price > sma50:
            score += 10
        vs200 = (price / sma200 - 1) * 100
        score += max(0.0, min(15.0, vs200 * 0.6))  # full 15 pts at +25%
        vs50 = (price / sma50 - 1) * 100
        if vs50 > 15:  # parabolic overextension penalty
            score -= min(5.0, (vs50 - 15) * 0.5)

    chg = row.get("chg_52w_pct")
    if chg is not None:
        score += max(0.0, min(20.0, chg * 0.25))  # full 20 pts at +80% over 52w

    valuation = classify_valuation_values(
        row.get("trailing_pe"), row.get("forward_pe"),
        row.get("eps_trailing"), row["sector"],
    )
    row["valuation"] = valuation
    score += {"Undervalued": 20, "Fairly Valued": 14, "Overvalued": 4}[valuation]

    return round(score, 1)


def add_rsi_scores(rows: list[dict]) -> None:
    """Bulk-fetch 6mo closes for shortlisted rows; add RSI bonus (0-15)."""
    symbols = [r["symbol"] for r in rows]
    if not symbols:
        return
    data = yf.download(symbols, period="6mo", interval="1d", auto_adjust=True,
                       progress=False, group_by="ticker")
    for row in rows:
        rsi = None
        try:
            closes = data[row["symbol"]]["Close"].dropna()
            rsi = compute_rsi(closes)
        except Exception:
            pass
        row["rsi_14"] = round(rsi, 1) if rsi is not None else None
        bonus = 0.0
        if rsi is not None:
            # peak bonus at RSI 55 (healthy momentum, room to run), tapering
            # to 0 at 25/85; extra penalty when overbought
            bonus = max(0.0, 15.0 - abs(rsi - 55) * 0.5)
            if rsi > 75:
                bonus -= 5
        row["score"] = round(row["score"] + bonus, 1)
        row["technical"] = classify_technicals_values(
            row["price"], row["sma_50"], row["sma_200"], rsi
        )


# ---------------------------------------------------------------------------
# Scan
# ---------------------------------------------------------------------------

def _present(row: dict) -> dict:
    price, sma50, sma200 = row["price"], row["sma_50"], row["sma_200"]
    return {
        "symbol": row["symbol"],
        "name": row["name"],
        "sector": row["sector"],
        "price": round(price, 2) if price else None,
        "market_cap": row["market_cap"],
        "score": row["score"],
        "technical": row.get("technical", "Neutral"),
        "valuation": row["valuation"],
        "rsi_14": row.get("rsi_14"),
        "trailing_pe": round(row["trailing_pe"], 1) if row.get("trailing_pe") else None,
        "pct_vs_sma_50": round((price / sma50 - 1) * 100, 1) if price and sma50 else None,
        "pct_vs_sma_200": round((price / sma200 - 1) * 100, 1) if price and sma200 else None,
        "chg_52w_pct": round(row["chg_52w_pct"], 1) if row.get("chg_52w_pct") is not None else None,
    }


def run_scan() -> dict:
    universe = fetch_universe()
    if not universe:
        raise RuntimeError("screener returned no candidates — Yahoo may be rate-limiting")

    for row in universe:
        row["score"] = prescore(row)

    large = sorted((r for r in universe if r["band"] == "large"),
                   key=lambda r: r["score"], reverse=True)
    emerging = sorted((r for r in universe if r["band"] == "emerging"),
                      key=lambda r: r["score"], reverse=True)

    # RSI refinement only for plausible winners (keeps the scan fast)
    shortlist = {r["symbol"]: r for r in large[:SHORTLIST_PER_SECTION]}
    shortlist.update({r["symbol"]: r for r in emerging[:SHORTLIST_PER_SECTION]})
    for sector in {r["sector"] for r in universe}:
        best = sorted((r for r in universe if r["sector"] == sector),
                      key=lambda r: r["score"], reverse=True)[:3]
        shortlist.update({r["symbol"]: r for r in best})
    add_rsi_scores(list(shortlist.values()))

    def top(rows, n):
        ranked = sorted((r for r in rows if r["symbol"] in shortlist),
                        key=lambda r: r["score"], reverse=True)
        return [_present(r) for r in ranked[:n]]

    sectors = {}
    for sector in sorted({r["sector"] for r in universe}):
        sectors[sector] = top([r for r in universe if r["sector"] == sector], 3)

    picks = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe_size": len(universe),
        "method": (
            "Deterministic screen of US stocks (Yahoo screener). Score = trend (45) "
            "+ 52-week momentum (20) + sector-aware valuation (20) + RSI positioning (15). "
            "Large caps: market cap > $100B. Emerging: $1B-$20B, avg volume > 500k."
        ),
        "large_cap": top(large, 5),
        "emerging": top(emerging, 5),
        "sectors": sectors,
    }
    picks["morning_brief"] = generate_morning_brief(picks)
    return picks


def main() -> int:
    picks = run_scan()
    OUTPUT_PATH.parent.mkdir(exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(picks, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUTPUT_PATH} — universe of {picks['universe_size']}, "
          f"top large cap: {picks['large_cap'][0]['symbol'] if picks['large_cap'] else 'n/a'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
