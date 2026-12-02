"""Liquidation Lens - risk math (pure functions, no network).

All USD values are floats. A position is a list of Reserve rows, one per asset
the user supplies and/or borrows on Aave v3.
"""
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional


@dataclass
class Reserve:
    symbol: str
    price: float              # USD per token (Aave oracle price)
    collateral: float         # tokens supplied AND enabled as collateral
    debt: float               # tokens borrowed (variable + stable)
    liq_threshold: float      # e.g. 0.83
    liq_bonus: float          # e.g. 0.05 (Aave stores 10500 -> 5% bonus)
    protocol_fee: float = 0.1 # share of the bonus kept by the protocol


# Aave v3 constants
CLOSE_FACTOR_DEFAULT = 0.5
CLOSE_FACTOR_HF_THRESHOLD = 0.95   # below this HF, up to 100% of a debt can be repaid


def health_factor(pos: List[Reserve]) -> float:
    """HF = sum(collateral_i * price_i * LT_i) / total debt (USD)."""
    debt = sum(r.debt * r.price for r in pos)
    if debt == 0:
        return float("inf")
    weighted = sum(r.collateral * r.price * r.liq_threshold for r in pos)
    return weighted / debt


def apply_shock(pos: List[Reserve], shocks: Dict[str, float]) -> List[Reserve]:
    """Return a copy of the position with prices multiplied, e.g. {'WETH': 0.7} = -30%."""
    return [replace(r, price=r.price * shocks.get(r.symbol, 1.0)) for r in pos]


def liquidation_price(pos: List[Reserve], symbol: str) -> Optional[float]:
    """Price of `symbol` at which HF hits exactly 1, all other prices fixed.

    The asset can appear on both sides (e.g. WETH collateral and WETH debt),
    so solve  m * (C_i*LT_i - D_i) * p_i + other_coll = other_debt + 0
    for the price multiplier m. Returns None if no positive price triggers it.
    """
    tgt = next((r for r in pos if r.symbol == symbol), None)
    if tgt is None:
        return None
    other_coll = sum(r.collateral * r.price * r.liq_threshold for r in pos if r.symbol != symbol)
    other_debt = sum(r.debt * r.price for r in pos if r.symbol != symbol)
    slope = (tgt.collateral * tgt.liq_threshold - tgt.debt) * tgt.price
    if slope == 0:
        return None
    m = (other_debt - other_coll) / slope
    return tgt.price * m if m > 0 else None


@dataclass
class LiquidationOutcome:
    triggered: bool
    health_factor: float
    debt_symbol: str = ""
    collateral_symbol: str = ""
    debt_repaid_usd: float = 0.0
    collateral_seized_usd: float = 0.0
    penalty_usd: float = 0.0          # what the user loses beyond repaid debt
    liquidator_gain_usd: float = 0.0  # bonus kept by the liquidator (before gas/MEV)
    protocol_fee_usd: float = 0.0     # bonus share kept by Aave
    hf_after: float = 0.0


def simulate_liquidation(pos: List[Reserve], debt_symbol: Optional[str] = None,
                         collateral_symbol: Optional[str] = None) -> LiquidationOutcome:
    """One liquidation call, the way a profit-maximising liquidator would do it:
    repay the largest debt with the most valuable collateral, up to the close factor.
    Simplified: ignores e-mode, isolation mode and the small-position (dust) rules."""
    hf = health_factor(pos)
    if hf >= 1:
        return LiquidationOutcome(False, hf)

    debts = [r for r in pos if r.debt > 0]
    colls = [r for r in pos if r.collateral > 0]
    d = next(r for r in debts if r.symbol == debt_symbol) if debt_symbol else max(debts, key=lambda r: r.debt * r.price)
    c = next(r for r in colls if r.symbol == collateral_symbol) if collateral_symbol else max(colls, key=lambda r: r.collateral * r.price)

    close_factor = 1.0 if hf < CLOSE_FACTOR_HF_THRESHOLD else CLOSE_FACTOR_DEFAULT
    repay = d.debt * d.price * close_factor
    seized = repay * (1 + c.liq_bonus)
    # cannot seize more collateral than exists
    if seized > c.collateral * c.price:
        seized = c.collateral * c.price
        repay = seized / (1 + c.liq_bonus)

    bonus = seized - repay
    fee = bonus * c.protocol_fee

    after = []
    for r in pos:
        r2 = replace(r)
        if r.symbol == d.symbol:
            r2.debt = r.debt - repay / r.price
        if r.symbol == c.symbol:
            r2.collateral = r2.collateral - seized / r.price
        after.append(r2)

    return LiquidationOutcome(True, hf, d.symbol, c.symbol, repay, seized,
                              penalty_usd=bonus, liquidator_gain_usd=bonus - fee,
                              protocol_fee_usd=fee, hf_after=health_factor(after))


STABLECOINS = {"USDC", "USDT", "DAI", "USDe", "GHO", "PYUSD", "FRAX", "LUSD", "crvUSD",
               "USDS", "RLUSD", "USDtb", "EURC"}


def is_stable(symbol: str) -> bool:
    return symbol in STABLECOINS


def hf_curve(pos: List[Reserve], symbols: List[str], moves: List[float]) -> List[float]:
    """Health factor when every asset in `symbols` moves by each % in `moves` (e.g. -0.3)."""
    return [health_factor(apply_shock(pos, {s: 1 + m for s in symbols})) for m in moves]


def drop_to_liquidation(pos: List[Reserve], symbols: List[str]) -> Optional[float]:
    """Smallest common % move of `symbols` (searching -99%..+0) that pushes HF below 1.
    Returns e.g. -0.18 for an 18% drop, 0.0 if already liquidatable, None if never."""
    if health_factor(pos) < 1:
        return 0.0
    lo, hi = -0.99, 0.0
    if health_factor(apply_shock(pos, {s: 1 + lo for s in symbols})) >= 1:
        return None
    for _ in range(60):                      # bisection
        mid = (lo + hi) / 2
        if health_factor(apply_shock(pos, {s: 1 + mid for s in symbols})) < 1:
            lo = mid
        else:
            hi = mid
    return lo
