#!/usr/bin/env python3
"""Aggregate technical indicators, valuation, and news for a ticker into an
LLM-ready JSON payload.

Usage:
    python stock_aggregator.py AAPL
    python stock_aggregator.py MSFT --news 5 --out msft.json

Data source: Yahoo Finance via `yfinance` (no API key required).
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf

# used to name the payload key (rsi_14) — prompts/investment_brief_system.md
# spells that key out, so update the prompt if you change this
RSI_PERIOD = 14
MAX_SUMMARY_CHARS = 400  # keep news summaries short to conserve LLM tokens


# ---------------------------------------------------------------------------
# Technical indicators
# ---------------------------------------------------------------------------

def compute_sma(closes: pd.Series, window: int) -> float | None:
    if len(closes) < window:
        return None
    return float(closes.rolling(window).mean().iloc[-1])


def compute_rsi(closes: pd.Series, period: int = RSI_PERIOD) -> float | None:
    """RSI with Wilder's exponential smoothing (the standard variant)."""
    if len(closes) < period + 1:
        return None
    delta = closes.diff()
    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)
    avg_gain = gains.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = losses.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    last_gain = avg_gain.iloc[-1]
    last_loss = avg_loss.iloc[-1]
    if pd.isna(last_gain) or pd.isna(last_loss):
        return None
    if last_loss == 0:
        return 100.0
    rs = last_gain / last_loss
    return float(100 - 100 / (1 + rs))


def rsi_zone(rsi: float | None) -> str | None:
    if rsi is None:
        return None
    if rsi >= 70:
        return "overbought"
    if rsi <= 30:
        return "oversold"
    return "neutral"


# ---------------------------------------------------------------------------
# Data fetching
# ---------------------------------------------------------------------------

def fetch_history(ticker: yf.Ticker) -> pd.DataFrame:
    # ~2 years of daily bars gives SMA-200 plenty of runway
    return ticker.history(period="2y", interval="1d", auto_adjust=True)


def fetch_technicals(ticker: yf.Ticker, hist: pd.DataFrame | None = None) -> dict:
    if hist is None:
        hist = fetch_history(ticker)
    if hist.empty:
        raise ValueError("no price history returned — invalid or delisted ticker?")

    closes = hist["Close"].dropna()
    price = float(closes.iloc[-1])
    sma_50 = compute_sma(closes, 50)
    sma_200 = compute_sma(closes, 200)
    rsi = compute_rsi(closes)

    trend = None
    if sma_50 is not None and sma_200 is not None:
        trend = "bullish (50d above 200d)" if sma_50 > sma_200 else "bearish (50d below 200d)"

    return {
        "as_of": closes.index[-1].date().isoformat(),
        "current_price": round(price, 2),
        "sma_50": round(sma_50, 2) if sma_50 is not None else None,
        "sma_200": round(sma_200, 2) if sma_200 is not None else None,
        "price_vs_sma_50_pct": round((price / sma_50 - 1) * 100, 2) if sma_50 else None,
        "price_vs_sma_200_pct": round((price / sma_200 - 1) * 100, 2) if sma_200 else None,
        "sma_trend": trend,
        f"rsi_{RSI_PERIOD}": round(rsi, 2) if rsi is not None else None,
        "rsi_signal": rsi_zone(rsi),
    }


def fetch_fundamentals(ticker: yf.Ticker) -> dict:
    try:
        info = ticker.info or {}
    except Exception as exc:  # Yahoo's info endpoint is flaky; degrade gracefully
        print(f"warning: could not fetch fundamentals ({exc})", file=sys.stderr)
        info = {}

    def num(key: str, digits: int = 2) -> float | None:
        value = info.get(key)
        return round(float(value), digits) if isinstance(value, (int, float)) else None

    return {
        "company_name": info.get("longName") or info.get("shortName"),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "trailing_pe": num("trailingPE"),
        "forward_pe": num("forwardPE"),
        "eps_trailing": num("trailingEps"),
        "market_cap": info.get("marketCap"),
    }


def clean_text(text: str | None) -> str | None:
    if not text:
        return None
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))  # strip HTML tags/entities
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_SUMMARY_CHARS:
        text = text[: MAX_SUMMARY_CHARS].rsplit(" ", 1)[0] + "…"
    return text or None


def fetch_news(ticker: yf.Ticker, limit: int = 5) -> list[dict]:
    try:
        raw_items = ticker.news or []
    except Exception as exc:
        print(f"warning: could not fetch news ({exc})", file=sys.stderr)
        return []

    articles = []
    for item in raw_items:
        # newer yfinance nests fields under "content"; older versions are flat
        content = item.get("content", item)
        title = clean_text(content.get("title"))
        if not title:
            continue
        published = content.get("pubDate") or content.get("providerPublishTime")
        if isinstance(published, (int, float)):  # legacy epoch-seconds format
            published = datetime.fromtimestamp(published, tz=timezone.utc).isoformat()
        provider = content.get("provider")
        canonical = content.get("canonicalUrl") or content.get("clickThroughUrl")
        url = canonical.get("url") if isinstance(canonical, dict) else item.get("link")
        articles.append({
            "title": title,
            "summary": clean_text(content.get("summary") or content.get("description")),
            "publisher": provider.get("displayName") if isinstance(provider, dict) else provider,
            "published_at": published,
            "url": url,
        })
        if len(articles) >= limit:
            break
    return articles


# ---------------------------------------------------------------------------
# Payload assembly
# ---------------------------------------------------------------------------

def prune(obj):
    """Drop null/empty values recursively so the payload spends no tokens on them."""
    if isinstance(obj, dict):
        return {k: prune(v) for k, v in obj.items() if v not in (None, "", [], {})}
    if isinstance(obj, list):
        return [prune(v) for v in obj if v not in (None, "", [], {})]
    return obj


def build_payload(symbol: str, news_limit: int, hist: pd.DataFrame | None = None) -> dict:
    ticker = yf.Ticker(symbol)
    technicals = fetch_technicals(ticker, hist)  # raises if the ticker is invalid
    payload = {
        "meta": {
            "ticker": symbol.upper(),
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "yahoo_finance",
            "note": (
                "Snapshot for analysis. sma_* are simple moving averages of daily "
                f"closes; rsi_{RSI_PERIOD} uses Wilder smoothing; pe ratios are "
                "from Yahoo Finance fundamentals."
            ),
        },
        "fundamentals": fetch_fundamentals(ticker),
        "technicals": technicals,
        "recent_news": fetch_news(ticker, news_limit),
    }
    return prune(payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ticker", help="ticker symbol, e.g. AAPL")
    parser.add_argument("--news", type=int, default=5, help="number of headlines (default 5)")
    parser.add_argument("--out", help="write JSON to this file instead of stdout")
    args = parser.parse_args()

    try:
        payload = build_payload(args.ticker, args.news)
    except Exception as exc:
        print(f"error: failed to build payload for {args.ticker!r}: {exc}", file=sys.stderr)
        return 1

    output = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(output + "\n")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
