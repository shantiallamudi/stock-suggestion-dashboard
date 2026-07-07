"""Shared deterministic rules engine.

Mirrors prompts/investment_brief_system.md (rules T, V, S, F) so every
consumer — the dashboard card, the morning scanner, and the Claude brief —
classifies the same data the same way.
"""

from __future__ import annotations

import re

# typical trailing P/E ranges per Yahoo sector — keep aligned with rule V2 in
# prompts/investment_brief_system.md
SECTOR_PE_BANDS = {
    "Technology": (20, 35),
    "Communication Services": (15, 30),
    "Consumer Cyclical": (15, 30),
    "Consumer Defensive": (15, 25),
    "Financial Services": (8, 18),
    "Healthcare": (15, 30),
    "Industrials": (15, 25),
    "Energy": (8, 18),
    "Utilities": (8, 20),
    "Real Estate": (15, 35),
    "Basic Materials": (10, 20),
}
DEFAULT_PE_BAND = (15, 30)

POSITIVE_WORDS = {
    "beat", "beats", "surge", "surges", "rally", "record", "upgrade", "upgrades",
    "growth", "gain", "gains", "optimism", "bullish", "strong", "jump", "jumps",
    "soar", "soars", "breakthrough", "wins", "approval",
}
NEGATIVE_WORDS = {
    "miss", "misses", "fall", "falls", "drop", "drops", "plunge", "plunges",
    "downgrade", "downgrades", "lawsuit", "recall", "cut", "cuts", "weak",
    "bearish", "fraud", "probe", "decline", "crash", "shortage", "warns", "warning",
}


def classify_technicals_values(price, sma_50, sma_200, rsi) -> str:
    """Rule T: Bullish / Bearish / Neutral from raw values."""
    if None in (sma_50, sma_200, price, rsi):
        return "Neutral"
    if sma_50 > sma_200 and price > sma_50 and 40 <= rsi <= 70:
        return "Bullish"
    if sma_50 < sma_200 and price < sma_50:
        return "Bearish"
    return "Neutral"


def classify_valuation_values(trailing, forward, eps, sector) -> str:
    """Rules V1-V3: Undervalued / Fairly Valued / Overvalued."""
    if trailing is None:
        return "Overvalued" if (eps is not None and eps < 0) else "Fairly Valued"
    low, high = SECTOR_PE_BANDS.get(sector, DEFAULT_PE_BAND)
    if trailing < low * 0.75:
        return "Undervalued"
    if trailing > high * 1.25:
        # V3: soften when forward earnings growth is priced in
        if forward is not None and forward <= trailing * 0.85 and trailing < high * 2:
            return "Fairly Valued"
        return "Overvalued"
    return "Fairly Valued"


def score_sentiment(news: list[dict]) -> tuple[int, list[int]]:
    """Keyword heuristic per headline: 5 = neutral. Returns (overall, per-item)."""
    if not news:
        return 5, []
    per_item = []
    for item in news:
        words = set(re.findall(r"[a-z']+", (item.get("title", "") + " " + (item.get("summary") or "")).lower()))
        delta = len(words & POSITIVE_WORDS) - len(words & NEGATIVE_WORDS)
        per_item.append(max(1, min(10, 5 + 2 * delta)))
    overall = round(sum(per_item) / len(per_item))
    return max(1, min(10, overall)), per_item


def final_suggestion(technical: str, valuation: str, sentiment: int) -> tuple[str, str]:
    """Decision matrix F1-F4 from the system prompt. Returns (label, rule fired)."""
    if sentiment <= 2:
        return "Avoid", "F3: severely negative news flow overrides other factors"
    if technical == "Bullish" and valuation != "Overvalued" and sentiment >= 6:
        return "Strong Buy", "F1: bullish technicals + acceptable valuation + positive sentiment"
    if technical == "Bearish" and (valuation == "Overvalued" or sentiment <= 4):
        return "Avoid", "F2: bearish technicals compounded by valuation or sentiment"
    return "Watchlist", "F4: mixed signals — monitor for confirmation"
