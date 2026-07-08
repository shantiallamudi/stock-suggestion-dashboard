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

# tabular figures so prices, scores, and P/Es align digit-for-digit
st.markdown(
    """<style>
    [data-testid="stMetricValue"], [data-testid="stMetricDelta"],
    [data-testid="stProgress"], [data-testid="stCaptionContainer"] {
        font-variant-numeric: tabular-nums;
    }
    </style>""",
    unsafe_allow_html=True,
)

# Design tokens — dark theme, paired with .streamlit/config.toml.
# Status colors are CVD-validated against the #111110 surface; chart series
# colors pass all palette checks (worst adjacent CVD deltaE 41).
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
    st.markdown(
        f"""
        <div style="border: 1px solid {s['color']}; background: {s['tint']};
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


def render_ai_brief(payload: dict) -> None:
    meta = payload.get("meta", {})
    # key on ticker + fetch time: same data snapshot -> reuse, fresh data -> new brief
    cache_key = f"brief_{meta.get('ticker')}_{meta.get('generated_at_utc')}"
    with st.expander("🤖 Full AI Investment Brief (Claude)"):
        st.caption("Runs the deterministic rulebook with sector-aware valuation and LLM-scored sentiment.")
        if cache_key not in st.session_state and st.button("Generate brief", type="primary"):
            try:
                with st.spinner("Asking Claude…"):
                    st.session_state[cache_key] = generate_brief.generate_brief(
                        anthropic.Anthropic(), payload
                    )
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
    with st.container(border=True):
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


def render_top_picks_view() -> None:
    picks = None
    if TOP_PICKS_PATH.exists():
        picks = json.loads(TOP_PICKS_PATH.read_text(encoding="utf-8"))
        generated = datetime.fromisoformat(picks["generated_at_utc"])
        age_hours = (datetime.now(timezone.utc) - generated).total_seconds() / 3600
        st.caption(
            f"Scan of **{picks['universe_size']}** US stocks · generated "
            f"{generated.strftime('%Y-%m-%d %H:%M UTC')} ({age_hours:.0f}h ago) · refreshes daily at 8:00 AM"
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

    if picks.get("morning_brief"):
        with st.container(border=True):
            st.markdown("#### ☕ Morning Brief")
            st.markdown(picks["morning_brief"].replace("$", r"\$"))

    col_large, col_emerging = st.columns(2, gap="large")
    with col_large:
        st.subheader("🏦 Large Caps — Top 5")
        st.caption("Market cap above $100B")
        for i, pick in enumerate(picks["large_cap"], 1):
            render_pick_row(pick, i, "large")
    with col_emerging:
        st.subheader("🚀 Emerging — Top 5")
        st.caption(r"Market cap \$1B–\$20B, liquid names")
        for i, pick in enumerate(picks["emerging"], 1):
            render_pick_row(pick, i, "emerging")

    st.divider()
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
