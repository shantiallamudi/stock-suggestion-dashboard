#!/usr/bin/env python3
"""Stock Suggestion Dashboard.

Streamlit frontend over the existing pipeline:
    stock_aggregator.build_payload()  -> data layer (yfinance)
    rules engine below                -> instant deterministic suggestion
    generate_brief.generate_brief()   -> optional Claude-written brief

Run:
    .venv/bin/streamlit run dashboard.py
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import anthropic
import pandas as pd
import streamlit as st
import yfinance as yf

import generate_brief
import morning_scan
from rules import final_suggestion, score_sentiment
from rules import classify_technicals_values, classify_valuation_values
from stock_aggregator import RSI_PERIOD, build_payload, fetch_history

RSI_KEY = f"rsi_{RSI_PERIOD}"

# ---------------------------------------------------------------------------
# Config & constants
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Stock Suggestion Dashboard", page_icon="📈", layout="wide")

# tabular figures so prices, scores, and P/Es align digit-for-digit, plus a
# few restrained motion touches (entrance fade, hover lift, a slow pulse on
# the Strong Buy card only). Nothing here alters color identity or contrast —
# purely decorative, and easy on triggers: opacity/shadow only, no strobing,
# no auto-playing loops longer than a couple seconds' worth of subtlety.
st.markdown(
    """<style>
    [data-testid="stMetricValue"], [data-testid="stMetricDelta"],
    [data-testid="stProgress"], [data-testid="stCaptionContainer"] {
        font-variant-numeric: tabular-nums;
    }

    @keyframes fadeInUp {
        from { opacity: 0; transform: translateY(6px); }
        to   { opacity: 1; transform: translateY(0); }
    }
    @keyframes softPulse {
        0%, 100% { box-shadow: 0 0 0 0 var(--pulse-color, transparent); }
        50%      { box-shadow: 0 0 22px 2px var(--pulse-color, transparent); }
    }
    @keyframes shimmer {
        0%   { background-position: 0% 0%; }
        100% { background-position: 100% 0%; }
    }

    .sugg-card { animation: fadeInUp .35s ease-out both; }
    .sugg-pulse { animation: softPulse 2.6s ease-in-out infinite; }

    .title-underline {
        height: 3px; margin: -0.6rem 0 1.1rem 0; border-radius: 99px;
        background-size: 200% 100%;
        animation: shimmer 3.4s ease-in-out infinite alternate;
    }

    /* subtle hover lift on buttons and bordered containers (pick rows, news cards) */
    .stButton button, .stLinkButton a, .stDownloadButton button {
        transition: transform .15s ease, box-shadow .15s ease, border-color .15s ease;
    }
    .stButton button:hover, .stLinkButton a:hover, .stDownloadButton button:hover {
        transform: translateY(-1px);
        box-shadow: 0 6px 16px rgba(0,0,0,.35);
    }
    [data-testid="stVerticalBlockBorderWrapper"] {
        animation: fadeInUp .3s ease-out both;
        transition: transform .15s ease, border-color .15s ease;
    }
    [data-testid="stVerticalBlockBorderWrapper"]:hover {
        transform: translateY(-1px);
        border-color: rgba(255,255,255,0.25) !important;
    }

    @media (prefers-reduced-motion: reduce) {
        .sugg-card, .sugg-pulse, .title-underline,
        [data-testid="stVerticalBlockBorderWrapper"] { animation: none !important; }
        .stButton button:hover, .stLinkButton a:hover,
        [data-testid="stVerticalBlockBorderWrapper"]:hover { transform: none !important; }
    }

    @keyframes dotPulse {
        0%, 100% { opacity: 1; transform: scale(1); }
        50%      { opacity: .45; transform: scale(0.75); }
    }
    .live-dot {
        display: inline-block; width: 8px; height: 8px; border-radius: 50%;
        background: #0ca30c; margin-right: 6px; vertical-align: middle;
        animation: dotPulse 1.6s ease-in-out infinite;
    }

    /* Morning Brief — a mesh-glow "hero" card (Stripe-style soft color wash),
       purely decorative chrome: none of this gradient encodes buy/watch/avoid
       identity, so it can't be confused with the CVD-validated status colors. */
    @keyframes driftGlow {
        0%   { transform: translate(0, 0) scale(1); }
        100% { transform: translate(4%, 5%) scale(1.08); }
    }
    div[class*="st-key-morning_brief_card"] {
        position: relative;
        border-radius: 18px;
        padding: 1.7rem 1.9rem 1.5rem 1.9rem;
        overflow: hidden;
        background: #181816;
        box-shadow: 0 0 0 1px rgba(57,135,229,0.22), 0 10px 34px rgba(0,0,0,0.4);
        animation: fadeInUp .4s ease-out both;
    }
    div[class*="st-key-morning_brief_card"]::before {
        content: "";
        position: absolute; inset: -30% -10% auto -10%; height: 260px;
        background:
            radial-gradient(circle at 25% 35%, rgba(57,135,229,0.38), transparent 60%),
            radial-gradient(circle at 75% 55%, rgba(53,194,193,0.30), transparent 55%),
            radial-gradient(circle at 50% 5%,  rgba(111,107,234,0.28), transparent 50%);
        filter: blur(36px);
        animation: driftGlow 11s ease-in-out infinite alternate;
        pointer-events: none;
    }
    div[class*="st-key-morning_brief_card"] * { position: relative; z-index: 1; }
    .brief-eyebrow {
        font-size: 0.75rem; font-weight: 700; letter-spacing: 0.14em;
        text-transform: uppercase; color: #8fb8ec; margin-bottom: 0.3rem;
    }
    .brief-title {
        font-size: 1.65rem; font-weight: 800; display: inline-block;
        background: linear-gradient(90deg, #3987e5, #6f6bea 45%, #35c2c1 90%);
        background-size: 200% 100%;
        -webkit-background-clip: text; background-clip: text; color: transparent;
        animation: shimmer 7s ease-in-out infinite alternate;
    }
    .brief-badges { display: flex; gap: 0.6rem; flex-wrap: wrap; margin: 1rem 0 1.15rem 0; }
    .brief-badge {
        display: flex; flex-direction: column; gap: 0.15rem;
        background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.09);
        border-radius: 10px; padding: 0.5rem 0.95rem;
    }
    .brief-badge-label { font-size: 0.7rem; color: #898781; letter-spacing: 0.02em; }
    .brief-badge-value {
        font-size: 0.95rem; font-weight: 700; color: #ffffff;
        font-variant-numeric: tabular-nums;
    }
    div[class*="st-key-morning_brief_card"] [data-testid="stMarkdownContainer"] p {
        line-height: 1.65; font-size: 0.98rem;
    }

    /* Section eyebrow bar — thin accent rule above each major group */
    .section-bar {
        height: 2px; width: 46px; border-radius: 99px; margin: 0 0 0.5rem 0;
        background: linear-gradient(90deg, #3987e5, #35c2c1);
    }

    /* Rank-1 pick cards get a subtle accent ring to crown the top pick */
    div[class*="st-key-rank1_"] {
        box-shadow: 0 0 0 1px rgba(57,135,229,0.35) !important;
        background: linear-gradient(180deg, rgba(57,135,229,0.07), transparent 65%) !important;
    }

    @media (prefers-reduced-motion: reduce) {
        div[class*="st-key-morning_brief_card"]::before, .brief-title { animation: none !important; }
    }
    </style>""",
    unsafe_allow_html=True,
)

# Design tokens — dark theme, paired with .streamlit/config.toml.
# Status colors are CVD-validated against the #111110 surface; chart series
# colors pass all palette checks (worst adjacent CVD deltaE 41).
ACCENT = "#3987e5"
INK_SECONDARY = "#c3c2b7"
INK_MUTED = "#898781"
STATUS = {
    "good": {"color": "#0ca30c", "tint": "rgba(12,163,12,0.12)"},
    "warning": {"color": "#fab219", "tint": "rgba(250,178,25,0.12)"},
    "critical": {"color": "#d03b3b", "tint": "rgba(208,59,59,0.12)"},
}
CHART_COLORS = ["#3987e5", "#c98500", "#199e70"]  # Close, SMA 50, SMA 200

SUGGESTION_STYLES = {
    "Strong Buy": {**STATUS["good"], "icon": "▲"},
    "Watchlist": {**STATUS["warning"], "icon": "◆"},
    "Avoid": {**STATUS["critical"], "icon": "▼"},
}

# {ticker} is substituted into each template at render time
BROKER_LINKS = {
    "TradingView": "https://www.tradingview.com/chart/?symbol={ticker}",
    "Yahoo Finance": "https://finance.yahoo.com/quote/{ticker}",
    "Finviz": "https://finviz.com/quote.ashx?t={ticker}",
    "Robinhood": "https://robinhood.com/stocks/{ticker}",
    "Fidelity": "https://digital.fidelity.com/prgw/digital/research/quote/dashboard/summary?symbol={ticker}",
    "E*TRADE": "https://us.etrade.com/etx/mkt/quotes?symbol={ticker}",
}

TOP_PICKS_PATH = Path(__file__).parent / "data" / "top_picks.json"
BRIEF_CACHE_PATH = Path(__file__).parent / "data" / "brief_cache.json"
BRIEF_CACHE_MAX_AGE_HOURS = 24


# ---------------------------------------------------------------------------
# Data layer
# ---------------------------------------------------------------------------

@st.cache_data(ttl=300, show_spinner=False)
def load_data(ticker: str) -> tuple[dict, pd.DataFrame]:
    """Fetch the aggregated payload plus 1y of closes with SMAs for charting."""
    hist = fetch_history(yf.Ticker(ticker))  # fetched once, shared with build_payload
    payload = build_payload(ticker, news_limit=5, hist=hist)
    chart = pd.DataFrame({
        "Close": hist["Close"],
        "SMA 50": hist["Close"].rolling(50).mean(),
        "SMA 200": hist["Close"].rolling(200).mean(),
    }).dropna(subset=["Close"]).tail(252)
    chart.index = chart.index.date
    return payload, chart


@st.cache_data(ttl=3600, show_spinner=False)
def search_symbols(query: str) -> list[dict]:
    """Yahoo symbol search — lets users type company names instead of tickers."""
    try:
        quotes = yf.Search(query, max_results=8).quotes
    except Exception:
        return []
    return [
        {
            "symbol": q["symbol"],
            "name": q.get("shortname") or q.get("longname") or q["symbol"],
            "exchange": q.get("exchDisp", ""),
        }
        for q in quotes
        if q.get("symbol") and q.get("quoteType") in ("EQUITY", "ETF")
    ]


def resolve_ticker(query: str) -> tuple[str, list[dict], str | None]:
    """Map free-text input to a ticker. Returns (symbol, alternatives, note)."""
    up = query.upper()
    matches = search_symbols(query)
    if not matches:
        return up, [], None  # try the raw input; load_data will error if bogus
    if any(m["symbol"] == up for m in matches):
        return up, [m for m in matches if m["symbol"] != up][:3], None
    top = matches[0]
    note = f"Interpreted “{query}” as **{top['symbol']} — {top['name']}** ({top['exchange']})"
    return top["symbol"], matches[1:4], note


# ---------------------------------------------------------------------------
# Rules engine adapters — the rules live in rules.py, shared with morning_scan
# and mirrored by prompts/investment_brief_system.md
# ---------------------------------------------------------------------------

def classify_technicals(t: dict) -> str:
    return classify_technicals_values(
        t.get("current_price"), t.get("sma_50"), t.get("sma_200"), t.get(RSI_KEY)
    )


def classify_valuation(f: dict) -> str:
    return classify_valuation_values(
        f.get("trailing_pe"), f.get("forward_pe"), f.get("eps_trailing"), f.get("sector")
    )


# ---------------------------------------------------------------------------
# UI components
# ---------------------------------------------------------------------------

def render_suggestion_card(ticker: str, name: str, suggestion: str, rule: str) -> None:
    s = SUGGESTION_STYLES[suggestion]
    # Only the best-case call gets the extra sparkle — a slow, low-amplitude
    # glow pulse in the card's own status color. Watchlist/Avoid just fade in.
    pulse_class = " sugg-pulse" if suggestion == "Strong Buy" else ""
    st.markdown(
        f"""
        <div class="sugg-card{pulse_class}" style="--pulse-color:{s['color']}66;
                    border: 1px solid {s['color']}; background: {s['tint']};
                    border-radius: 12px; padding: 1.2rem 1.5rem; margin: 0.5rem 0 1rem 0;">
          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem;">
            <div>
              <div style="font-size:0.85rem; color:{INK_MUTED}; letter-spacing:0.05em;">AI SUGGESTION — {ticker} · {name}</div>
              <div style="font-size:2rem; font-weight:700; color:{s['color']};">{s['icon']} {suggestion}</div>
            </div>
            <div style="max-width:45%; font-size:0.9rem; color:{INK_SECONDARY}; text-align:right;">{rule}</div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_technicals(t: dict, technical: str, valuation: str, f: dict, chart: pd.DataFrame) -> None:
    st.subheader("📐 Technical Indicators")
    st.caption(f"Setup: **{technical}** · Valuation: **{valuation}** · as of {t.get('as_of', 'N/A')}")

    price, sma50, sma200 = t.get("current_price"), t.get("sma_50"), t.get("sma_200")
    c1, c2, c3 = st.columns(3)
    c1.metric("Price", f"${price:,.2f}" if price else "N/A",
              delta=f"{t['price_vs_sma_50_pct']:+.1f}% vs SMA50" if t.get("price_vs_sma_50_pct") is not None else None)
    c2.metric("SMA 50", f"${sma50:,.2f}" if sma50 else "N/A")
    c3.metric("SMA 200", f"${sma200:,.2f}" if sma200 else "N/A")

    rsi = t.get(RSI_KEY)
    if rsi is not None:
        zone = t.get("rsi_signal", "")
        st.markdown(f"**RSI ({RSI_PERIOD}): {rsi:.1f}** · {zone}")
        st.progress(min(rsi, 100.0) / 100.0)
        st.caption("◁ 30 oversold · · · 70 overbought ▷")

    pe_1, pe_2 = st.columns(2)
    pe_1.metric("Trailing P/E", f"{f['trailing_pe']:.1f}" if f.get("trailing_pe") else "N/A")
    pe_2.metric("Forward P/E", f"{f['forward_pe']:.1f}" if f.get("forward_pe") else "N/A")

    if not chart.empty:
        st.line_chart(chart, height=260, color=CHART_COLORS)


def render_news(news: list[dict], sentiment: int, per_item: list[int], heuristic: bool) -> None:
    st.subheader("📰 News Sentiment")
    status = STATUS["good"] if sentiment >= 6 else STATUS["critical"] if sentiment <= 4 else STATUS["warning"]
    method = "keyword heuristic" if heuristic else "Claude analysis"
    st.markdown(
        f"""<span style="background:{status['tint']}; color:{status['color']};
             border:1px solid {status['color']}; padding:0.25rem 0.8rem;
             border-radius:99px; font-weight:700;">Score: {sentiment}/10</span>
             <span style="color:{INK_MUTED}; font-size:0.85rem;">&nbsp; via {method}</span>""",
        unsafe_allow_html=True,
    )
    st.write("")
    if not news:
        st.info("No recent headlines found for this ticker.")
        return
    for item, item_score in zip(news, per_item):
        with st.container(border=True):
            title = item.get("title", "Untitled")
            if item.get("url"):
                st.markdown(f"**[{title}]({item['url']})**")
            else:
                st.markdown(f"**{title}**")
            if item.get("summary"):
                st.caption(item["summary"])
            meta = " · ".join(x for x in [item.get("publisher"), (item.get("published_at") or "")[:10]] if x)
            st.markdown(
                f"<span style='color:{INK_MUTED}; font-size:0.8rem;'>{meta} · item score {item_score}/10</span>",
                unsafe_allow_html=True,
            )


def render_broker_links(ticker: str) -> None:
    st.subheader("🔗 Open in your brokerage / charting tool")
    cols = st.columns(len(BROKER_LINKS))
    for col, (name, template) in zip(cols, BROKER_LINKS.items()):
        col.link_button(name, template.format(ticker=ticker), use_container_width=True)


def _load_brief_cache() -> dict:
    if not BRIEF_CACHE_PATH.exists():
        return {}
    try:
        return json.loads(BRIEF_CACHE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _cached_brief(ticker: str) -> tuple[str, float] | None:
    """Return (brief_text, age_hours) for a not-yet-stale on-disk brief, else None."""
    entry = _load_brief_cache().get(ticker)
    if not entry:
        return None
    try:
        generated = datetime.fromisoformat(entry["generated_at_utc"])
        brief = entry["brief"]
    except (KeyError, ValueError):
        return None
    age_hours = (datetime.now(timezone.utc) - generated).total_seconds() / 3600
    if age_hours > BRIEF_CACHE_MAX_AGE_HOURS:
        return None
    return brief, age_hours


def _store_brief(ticker: str, brief: str) -> None:
    cache = _load_brief_cache()
    cache[ticker] = {"brief": brief, "generated_at_utc": datetime.now(timezone.utc).isoformat()}
    BRIEF_CACHE_PATH.parent.mkdir(exist_ok=True)
    BRIEF_CACHE_PATH.write_text(json.dumps(cache, indent=2) + "\n", encoding="utf-8")


def render_ai_brief(payload: dict) -> None:
    meta = payload.get("meta", {})
    ticker = meta.get("ticker", "")
    cache_key = f"brief_{ticker}"

    # session_state is per-browser-session and vanishes when you switch to a
    # different stock's *first* view of it, or restart the app — hydrate it
    # from the on-disk cache (data/brief_cache.json) so a brief generated
    # earlier today survives both, without spending fresh Claude tokens.
    if cache_key not in st.session_state:
        cached = _cached_brief(ticker)
        if cached:
            st.session_state[cache_key], st.session_state[f"{cache_key}_age"] = cached

    with st.expander("🤖 Full AI Investment Brief (Claude)"):
        st.caption("Runs the deterministic rulebook with sector-aware valuation and LLM-scored sentiment.")
        has_brief = cache_key in st.session_state
        if has_brief:
            age = st.session_state.get(f"{cache_key}_age", 0)
            st.caption(f"📦 Cached brief from ~{age:.0f}h ago — no tokens spent showing this.")
        label = "🔄 Regenerate brief" if has_brief else "Generate brief"
        if st.button(label, type="primary" if not has_brief else "secondary"):
            try:
                with st.spinner("Asking Claude…"):
                    brief = generate_brief.generate_brief(anthropic.Anthropic(), payload)
                st.session_state[cache_key] = brief
                st.session_state[f"{cache_key}_age"] = 0
                _store_brief(ticker, brief)
            except TypeError as e:
                if "authentication method" not in str(e):
                    raise
                st.warning("No Anthropic credentials found — set `ANTHROPIC_API_KEY` or run `ant auth login`, "
                           "then restart the app. The card above uses the built-in rules engine instead.")
            except anthropic.APIError as e:
                st.error(f"API request failed: {e}")
        if cache_key in st.session_state:
            # escape $ so Streamlit doesn't render "$X ... $Y" spans as LaTeX math
            st.markdown(st.session_state[cache_key].replace("$", r"\$"))


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

VIEW_PICKS = "🌅 Today's Top Picks"
VIEW_ANALYZE = "🔍 Analyze a Stock"


def _goto_analyze(symbol: str) -> None:
    """on_click callback: jump from a pick to the full analysis view."""
    st.session_state["ticker_override"] = symbol
    st.session_state["view"] = VIEW_ANALYZE


def render_pick_row(pick: dict, rank: int, section: str) -> None:
    # #1 in each group gets a subtle accent ring (see .st-key-rank1_ CSS) —
    # crowns the top pick per group without adding a new color to the palette.
    container_key = f"rank1_{section}_{pick['symbol']}" if rank == 1 else None
    with st.container(border=True, key=container_key):
        c_head, c_score, c_btn = st.columns([5, 2, 2])
        c_head.markdown(f"**{rank}. {pick['symbol']}** · {pick['name'][:30]}")
        c_head.caption(f"{pick['sector']} · ${pick['price']:,.2f}" if pick.get("price") else pick["sector"])
        c_score.metric("Score", f"{pick['score']:.0f}", label_visibility="collapsed",
                       delta=pick["technical"], delta_color="normal" if pick["technical"] == "Bullish" else "off")
        # a symbol can appear in several sections (e.g. top emerging AND its
        # sector card), so the key must include the section to stay unique
        c_btn.button("Analyze →", key=f"pick_{section}_{pick['symbol']}_{rank}",
                     on_click=_goto_analyze, args=(pick["symbol"],), use_container_width=True)
        bits = []
        if pick.get("pct_vs_sma_200") is not None:
            bits.append(f"{pick['pct_vs_sma_200']:+.1f}% vs SMA200")
        if pick.get("rsi_14") is not None:
            bits.append(f"RSI {pick['rsi_14']:.0f}")
        if pick.get("trailing_pe"):
            bits.append(f"P/E {pick['trailing_pe']:.0f} ({pick['valuation']})")
        if pick.get("chg_52w_pct") is not None:
            bits.append(f"52w {pick['chg_52w_pct']:+.0f}%")
        st.caption(" · ".join(bits))


def _all_picks(picks: dict) -> list[dict]:
    all_picks = list(picks.get("large_cap", [])) + list(picks.get("emerging", []))
    for sector_picks in picks.get("sectors", {}).values():
        all_picks.extend(sector_picks)
    return all_picks


def render_morning_brief(picks: dict) -> None:
    brief = picks.get("morning_brief")
    if not brief:
        return

    combined = _all_picks(picks)
    bullish = sum(1 for p in combined if p.get("technical") == "Bullish")
    total = len(combined) or 1
    top_large = (picks.get("large_cap") or [{}])[0]
    top_emerging = (picks.get("emerging") or [{}])[0]

    badges = []
    if top_large.get("symbol"):
        badges.append(("🏦 Top large cap", f"{top_large['symbol']} · score {top_large.get('score', 0):.0f}"))
    if top_emerging.get("symbol"):
        badges.append(("🚀 Top emerging", f"{top_emerging['symbol']} · score {top_emerging.get('score', 0):.0f}"))
    badges.append(("📊 Bullish breadth", f"{bullish}/{total} picks"))
    badge_html = "".join(
        f'<div class="brief-badge"><span class="brief-badge-label">{label}</span>'
        f'<span class="brief-badge-value">{value}</span></div>'
        for label, value in badges
    )

    with st.container(key="morning_brief_card"):
        st.markdown(
            f"""<div class="brief-eyebrow">AI Morning Brief</div>
                <div class="brief-title">☕ Morning Brief</div>
                <div class="brief-badges">{badge_html}</div>""",
            unsafe_allow_html=True,
        )
        # kept as its own st.markdown (not embedded in the raw HTML above) so
        # Claude's **bold** ticker emphasis in the brief still renders as markdown
        st.markdown(brief.replace("$", r"\$"))


def render_top_picks_view() -> None:
    picks = None
    if TOP_PICKS_PATH.exists():
        picks = json.loads(TOP_PICKS_PATH.read_text(encoding="utf-8"))
        generated = datetime.fromisoformat(picks["generated_at_utc"])
        age_hours = (datetime.now(timezone.utc) - generated).total_seconds() / 3600
        dot = '<span class="live-dot"></span>' if age_hours < 1 else ""
        st.markdown(
            f"<span style='color:{INK_MUTED}; font-size:0.875rem;'>{dot}"
            f"Scan of <strong>{picks['universe_size']}</strong> US stocks · generated "
            f"{generated.strftime('%Y-%m-%d %H:%M UTC')} ({age_hours:.0f}h ago) · refreshes daily at 8:00 AM</span>",
            unsafe_allow_html=True,
        )
        if age_hours > 26:
            st.info("This scan is more than a day old — your Mac may have been asleep at 8 AM.")
    else:
        st.info("No scan results yet.")

    if st.button("🔄 Run scan now (1–3 min)"):
        with st.spinner("Screening the market — sector by sector…"):
            try:
                fresh = morning_scan.run_scan()
                TOP_PICKS_PATH.parent.mkdir(exist_ok=True)
                TOP_PICKS_PATH.write_text(json.dumps(fresh, indent=2) + "\n", encoding="utf-8")
                st.rerun()
            except Exception as e:
                st.error(f"Scan failed: {e}")

    if not picks:
        return

    render_morning_brief(picks)

    col_large, col_emerging = st.columns(2, gap="large")
    with col_large:
        st.markdown('<div class="section-bar"></div>', unsafe_allow_html=True)
        st.subheader("🏦 Large Caps — Top 5")
        st.caption("Market cap above $100B")
        for i, pick in enumerate(picks["large_cap"], 1):
            render_pick_row(pick, i, "large")
    with col_emerging:
        st.markdown('<div class="section-bar"></div>', unsafe_allow_html=True)
        st.subheader("🚀 Emerging — Top 5")
        st.caption(r"Market cap \$1B–\$20B, liquid names")
        for i, pick in enumerate(picks["emerging"], 1):
            render_pick_row(pick, i, "emerging")

    st.divider()
    st.markdown('<div class="section-bar"></div>', unsafe_allow_html=True)
    st.subheader("🗂 Best of Each Sector")
    sectors = picks.get("sectors", {})
    for row_start in range(0, len(sectors), 3):
        cols = st.columns(3, gap="medium")
        for col, sector in zip(cols, list(sectors)[row_start:row_start + 3]):
            with col:
                st.markdown(f"**{sector}**")
                for i, pick in enumerate(sectors[sector], 1):
                    render_pick_row(pick, i, sector)

    st.caption(picks.get("method", ""))


def render_analyze_view() -> None:
    with st.form("search", border=False):
        col_input, col_btn = st.columns([5, 1])
        ticker_input = col_input.text_input(
            "Ticker or company name", value="AAPL",
            placeholder="Ticker or company name, e.g. AAPL, Cisco, Nvidia",
            label_visibility="collapsed",
        )
        submitted = col_btn.form_submit_button("Analyze", type="primary", use_container_width=True)

    if submitted:  # a fresh search wins over a previously clicked suggestion
        st.session_state.pop("ticker_override", None)

    query = (st.session_state.get("ticker_override") or ticker_input).strip()
    if not query:
        st.info("Enter a ticker symbol or company name to get started.")
        return

    ticker, alternatives, note = resolve_ticker(query)
    if note:
        st.caption(note)
    if alternatives:
        cols = st.columns([1] + [2] * len(alternatives) + [max(1, 8 - 2 * len(alternatives))])
        cols[0].markdown(f"<div style='padding-top:0.35rem; color:{INK_MUTED};'>Not it?</div>", unsafe_allow_html=True)
        for col, alt in zip(cols[1:], alternatives):
            if col.button(f"{alt['symbol']} · {alt['name'][:28]}", key=f"alt_{alt['symbol']}"):
                st.session_state["ticker_override"] = alt["symbol"]
                st.rerun()

    try:
        with st.spinner(f"Fetching data for {ticker}…"):
            payload, chart = load_data(ticker)
    except Exception as e:
        st.error(f"Could not load data for **{ticker}** — check the symbol. ({e})")
        return

    technicals = payload.get("technicals", {})
    fundamentals = payload.get("fundamentals", {})
    news = payload.get("recent_news", [])

    technical_label = classify_technicals(technicals)
    valuation_label = classify_valuation(fundamentals)
    sentiment_score, per_item_scores = score_sentiment(news)
    suggestion, rule = final_suggestion(technical_label, valuation_label, sentiment_score)

    render_suggestion_card(ticker, fundamentals.get("company_name", ""), suggestion, rule)
    st.caption(
        f"Prices as of **{technicals.get('as_of', 'N/A')}** (daily close) · payload fetched "
        f"{payload.get('meta', {}).get('generated_at_utc', 'N/A')} · Yahoo Finance quotes may be delayed up to 15 minutes."
    )

    left, right = st.columns(2, gap="large")
    with left:
        render_technicals(technicals, technical_label, valuation_label, fundamentals, chart)
    with right:
        render_news(news, sentiment_score, per_item_scores, heuristic=True)

    st.divider()
    render_broker_links(ticker)
    render_ai_brief(payload)


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

st.title("📈 Stock Suggestion Dashboard")
st.markdown(
    f"""<div class="title-underline" style="background-image:
        linear-gradient(90deg, {ACCENT}00, {ACCENT}, {ACCENT}00);"></div>""",
    unsafe_allow_html=True,
)

if "view" not in st.session_state:
    st.session_state["view"] = VIEW_PICKS if TOP_PICKS_PATH.exists() else VIEW_ANALYZE
view = st.segmented_control("View", [VIEW_PICKS, VIEW_ANALYZE], key="view",
                            label_visibility="collapsed")

if view == VIEW_ANALYZE:
    render_analyze_view()
else:
    render_top_picks_view()

# Static guardrails — always rendered, independent of any model call
st.divider()
st.warning(
    "⚠️ **AI & Data Disclaimer**\n\n"
    "- **Hallucination warning:** parts of this analysis are AI-generated. Language models can "
    "occasionally misinterpret financial figures or mix up dates — treat every number and headline "
    "here as a claim to verify, not a fact.\n"
    "- **Double-check before trading:** the price and indicators above come from Yahoo Finance and may "
    "be delayed. Before acting, confirm them against your brokerage's live feed — the links above open "
    "this exact ticker in your broker or charting tool.\n"
    "- **Live data, not training data:** suggestions are computed only from the data snapshot fetched at "
    "the timestamp shown under the card, never from the AI model's built-in (and outdated) knowledge.\n"
    "- This tool is rule-based decision support for research purposes. It is **not investment advice**."
)
