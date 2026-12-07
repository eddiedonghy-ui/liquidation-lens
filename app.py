"""Liquidation Lens - position viewer and stress test for Aave v3 (Ethereum).

Run:  uv run streamlit run app.py
"""
from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv
from web3 import Web3

from aave_reader import AaveReader
from dataclasses import asdict

from risk import (Reserve, apply_shock, drop_to_liquidation, health_factor, hf_curve,
                  is_stable, liquidation_price, simulate_liquidation)

load_dotenv()
st.set_page_config(page_title="Liquidation Lens", layout="wide")

INK, MUTED, RED, AMBER, GREEN = "#1B2430", "#5B6B7F", "#C0392B", "#B7791F", "#2E7D5B"
EXAMPLE = "0x8986F93988D415ABFb7B9bb700ccd3580C2F5298"


@st.cache_resource(show_spinner=False)
def get_reader():
    return AaveReader()


@st.cache_data(ttl=60, show_spinner=False)
def load_position(addr):
    """Cached as plain dicts/lists only: caching custom classes breaks when
    Streamlit reloads a changed module (old vs. new class object)."""
    r = get_reader()
    summary = {k: (v if isinstance(v, (str, float, type(None))) else
                   int(v) if isinstance(v, int) else float(v))
               for k, v in r.account_summary(addr).items()}
    return summary, [asdict(x) for x in r.position(addr)]


def hf_color(hf):
    return RED if hf < 1 else AMBER if hf < 1.1 else GREEN


def usd(x):
    return f"${x:,.0f}" if abs(x) >= 100 else f"${x:,.2f}"


# ---------------------------------------------------------------- header
st.title("Liquidation Lens")
st.write("See how far an Aave v3 position is from liquidation, and what a liquidation would cost.")

addr = st.text_input("Ethereum address", placeholder=EXAMPLE)
if not addr:
    st.caption(f"Try a real position: `{EXAMPLE}` (USDe collateral, USDC debt, e-mode).")
    st.stop()
if not Web3.is_address(addr.strip()):
    st.error("That isn't an Ethereum address. It should start with 0x and be 42 characters long.")
    st.stop()

addr = Web3.to_checksum_address(addr.strip())
with st.spinner("Reading the position from Ethereum..."):
    try:
        summary, rows = load_position(addr)
        pos = [Reserve(**x) for x in rows]
    except Exception as e:
        st.error(f"Couldn't read this address from the RPC node: {e}")
        st.stop()

if summary["debt_usd"] < 0.01:
    st.info("This address has no debt on Aave v3, so it can't be liquidated.")
    st.stop()

# ---------------------------------------------------------------- summary
hf = health_factor(pos)
c1, c2, c3, c4 = st.columns(4)
c1.metric("Health factor", f"{hf:.3f}")
c1.caption(f"Aave reports {summary['health_factor']:.3f}. Liquidation is allowed below 1.")
c2.metric("Collateral", usd(summary["collateral_usd"]))
c3.metric("Debt", usd(summary["debt_usd"]))
c4.metric("Mode", "E-mode" if summary["emode"] else "Standard")
if summary["emode"]:
    c4.caption(f"{summary['emode_label']}: correlated assets get a higher liquidation threshold.")

# ---------------------------------------------------------------- positions
st.subheader("Where each asset gets liquidated")
DASH = "—"
rows = []
for r in pos:
    lp = liquidation_price(pos, r.symbol) if r.collateral > 0 else None
    rows.append({
        "Asset": r.symbol,
        "Oracle price": f"${r.price:,.4f}",
        "Supplied as collateral": f"{r.collateral:,.2f}" if r.collateral > 0 else DASH,
        "Borrowed": f"{r.debt:,.2f}" if r.debt > 0 else DASH,
        "Liquidation threshold": f"{r.liq_threshold:.0%}" if r.collateral > 0 else DASH,
        "Liquidated if price falls to": f"${lp:,.4f}" if lp else DASH,
        "Distance": f"{lp / r.price - 1:+.2%}" if lp else DASH,
    })
st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
st.caption("Each row moves one asset's price and holds the others fixed. "
           "Prices are the Aave oracle prices that decide liquidation, not exchange prices.")

# ---------------------------------------------------------------- oracle panel
@st.cache_data(ttl=60, show_spinner=False)
def load_oracles(symbols):
    r = get_reader()
    out = []
    for s in symbols:
        try:
            out.append(r.oracle_info(s))
        except Exception:
            out.append({"asset": s, "source": "", "description": "unavailable", "updated_at": None})
    return out


st.subheader("Which oracle decides it")
now = datetime.now(timezone.utc)
orows = []
oracles = load_oracles(tuple(r.symbol for r in pos))
for o in oracles:
    ts = datetime.fromtimestamp(o["updated_at"], timezone.utc) if o["updated_at"] else None
    age = (now - ts).total_seconds() / 60 if ts else None
    orows.append({
        "Asset": o["asset"],
        "Price source": o["description"] or "\u2014",
        "Underlying Chainlink feed": o.get("underlying_description") or ("\u2014" if not o.get("underlying") else o["underlying"][:10] + "\u2026"),
        "Contract": f"https://etherscan.io/address/{o['source']}" if o["source"] else None,
        "Last price update (UTC)": ts.strftime("%Y-%m-%d %H:%M") if ts else "\u2014",
        "Minutes ago": f"{age:,.0f}" if age is not None else "\u2014",
    })
st.dataframe(pd.DataFrame(orows), hide_index=True, width="stretch",
             column_config={"Contract": st.column_config.LinkColumn(display_text="View on Etherscan")})
st.caption("Aave liquidates on this on-chain price, not the price on an exchange screen. "
           "Chainlink only pushes a new price when it moves past a set threshold or a heartbeat "
           "interval passes, so the on-chain price can lag the market in a fast crash. "
           "Liquidation bots watch for each update and race to act on it; for many assets Aave now "
           "auctions that first slot through Chainlink SVR and keeps part of the proceeds.")

# ---------------------------------------------------------------- stress test
# Sliders move PRICE FEEDS, not assets: when Aave prices two assets off the same
# Chainlink feed (e.g. USDe off USDT/USD), a move in that feed moves both.
feeds = {}
for o in oracles:
    key = o.get("underlying") or o.get("source") or o["asset"]
    label = (o.get("underlying_description") or o.get("description") or o["asset"]).replace("Capped ", "")
    feeds.setdefault(key, {"label": label, "assets": []})["assets"].append(o["asset"])
size = {r.symbol: (r.collateral + r.debt) * r.price for r in pos}
flist = sorted(feeds.values(), key=lambda f: -sum(size.get(a, 0) for a in f["assets"]))

st.subheader("Stress test")
st.caption("Each slider moves one Chainlink price feed. Assets that Aave prices off the same feed move together.")
shocks = {}
left, right = st.columns([1, 2])
with left:
    for f in flist:
        name = f"{f['label']} feed  \u00B7  prices {', '.join(f['assets'])}"
        key = "feed_" + "_".join(f["assets"])
        if all(is_stable(a) for a in f["assets"]):
            d = st.slider(name, -10.0, 2.0, 0.0, 0.5, format="%.1f%%", key=key)
        else:
            d = st.slider(name, -60, 30, 0, format="%d%%", key=key)
        for a in f["assets"]:
            shocks[a] = 1 + d / 100

    shocked = apply_shock(pos, shocks)
    hf2 = health_factor(shocked)
    st.markdown(f"Health factor after this move: "
                f"<span style='color:{hf_color(hf2)};font-weight:600;font-size:1.4rem'>{hf2:.3f}</span>",
                unsafe_allow_html=True)

# Chart x-axis: one price feed that prices some collateral; everything else held at its slider value.
coll_syms = {r.symbol for r in pos if r.collateral > 0}
options = {f"{f['label']} feed": f["assets"] for f in flist if coll_syms & set(f["assets"])}

with right:
    choice = st.selectbox("Chart the health factor against", list(options))
    group = options[choice]
    base = apply_shock(pos, {k: v for k, v in shocks.items() if k not in group})
    stable_axis = all(is_stable(s) for s in group)
    lo, hi, step = (-15.0, 5.0, 0.25) if stable_axis else (-60.0, 30.0, 1.0)
    xs = [lo + i * step for i in range(int((hi - lo) / step) + 1)]
    curve = hf_curve(base, group, [x / 100 for x in xs])

    fig = go.Figure()
    fig.add_hrect(y0=-1, y1=1, fillcolor=RED, opacity=0.08, line_width=0)
    fig.add_hline(y=1, line_color=RED, line_dash="dot",
                  annotation_text="Liquidation line", annotation_position="bottom right")
    fig.add_trace(go.Scatter(x=xs, y=curve, mode="lines", line=dict(color=INK, width=2.5),
                             hovertemplate="%{x:.2f}% move: HF %{y:.3f}<extra></extra>"))
    now = (shocks.get(group[0], 1) - 1) * 100
    fig.add_trace(go.Scatter(x=[now], y=[hf2], mode="markers",
                             marker=dict(color=hf_color(hf2), size=11),
                             hovertemplate="Current sliders: HF %{y:.3f}<extra></extra>"))
    if stable_axis:   # small moves: zoom the y-axis so the crossing is visible
        pad = max((max(curve) - min(curve)) * 0.15, 0.01)
        y_lo, top = min(min(curve), 1) - pad, max(max(curve), 1) + pad
    else:
        y_lo, top = 0, max(1.6, min(max(curve) * 1.05, 4))
    fig.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10), showlegend=False,
                      xaxis=dict(title=f"{choice} price move (%)", ticksuffix="%"),
                      yaxis=dict(title="Health factor", range=[y_lo, top]), plot_bgcolor="white")
    st.plotly_chart(fig, width="stretch")

    names = f"the {choice}"
    cliff = drop_to_liquidation(base, group)
    if cliff is None:
        st.caption(f"With the other sliders where they are, no drop in {names} alone triggers liquidation.")
    elif cliff == 0:
        st.caption("At the current slider settings this position can already be liquidated.")
    else:
        st.caption(f"With the other sliders where they are, a {abs(cliff):.2%} drop in {names} "
                   f"triggers liquidation.")

# ---------------------------------------------------------------- liquidation cost
st.subheader("What a liquidation would cost")
out = simulate_liquidation(shocked)
if not out.triggered:
    st.write("At these prices the position is safe. Move the sliders until the health factor "
             "falls below 1 to see what a liquidator could take.")
else:
    st.write(f"A liquidator can repay {usd(out.debt_repaid_usd)} of your {out.debt_symbol} debt "
             f"and take {usd(out.collateral_seized_usd)} of your {out.collateral_symbol} in return.")
    k1, k2, k3 = st.columns(3)
    k1.metric("You lose beyond the repaid debt", usd(out.penalty_usd))
    k2.metric("Liquidator keeps", usd(out.liquidator_gain_usd))
    k3.metric("Aave protocol fee", usd(out.protocol_fee_usd))
    st.caption("The liquidator's bonus is a discount on your collateral. Liquidators compete for it, "
               "often paying much of it to block builders for priority (MEV). "
               "Simplified: one liquidation call, close factor 50% (100% below HF 0.95).")
