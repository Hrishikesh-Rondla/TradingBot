"""Cost, spread, budget, tax, and FX stress calculations for CoinDCX BTC options.

Matches the frozen config and coindcx_greeks.py fee convention:
- Ignores temporary fee offers (e.g., 0% brokerage up to 1M USDT notional).
- Base entry fee (per order): min(0.01% * notional, 4% * premium) * 1.18 GST.
- Sensitivity toggles: GST-inclusive 4% cap, and ITM expiry delivery fee (0.0127% notional, capped at 12.5% premium * 1.18).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class CostParams:
    fx_rate_inr: float = 106.0
    lot_size_btc: float = 0.01
    budget_inr: float = 500.0
    fee_notional_pct: float = 0.0001
    fee_premium_cap_pct: float = 0.04
    gst_pct: float = 0.18
    spread_pct: float = 0.03
    gst_inclusive_cap: bool = False
    include_delivery_fee: bool = False
    delivery_notional_pct: float = 0.000127
    delivery_premium_cap_pct: float = 0.125
    extra_price_gap_pct: float = 0.0  # Live CoinDCX-vs-Deribit price gap applied in paper trading / stress


def option_entry_fee_usd(
    notional_usd: float,
    premium_usd: float,
    fee_notional_pct: float = 0.0001,
    fee_premium_cap_pct: float = 0.04,
    gst_pct: float = 0.18,
    gst_inclusive_cap: bool = False,
) -> float:
    """Compute entry trading fee + GST in USD for one option order."""
    if notional_usd < 0 or premium_usd < 0:
        raise ValueError("notional_usd and premium_usd must be non-negative")
    raw_notional_fee = fee_notional_pct * notional_usd
    cap_fee = fee_premium_cap_pct * premium_usd
    if gst_inclusive_cap:
        return min(raw_notional_fee * (1.0 + gst_pct), cap_fee)
    return min(raw_notional_fee, cap_fee) * (1.0 + gst_pct)


def option_delivery_fee_usd(
    notional_usd: float,
    premium_usd: float,
    itm_payoff_usd: float,
    delivery_notional_pct: float = 0.000127,
    delivery_premium_cap_pct: float = 0.125,
    gst_pct: float = 0.18,
) -> float:
    """Compute CoinDCX ITM cash-settlement/delivery fee + GST (sensitivity toggle)."""
    if itm_payoff_usd <= 0.0:
        return 0.0
    return min(delivery_notional_pct * notional_usd, delivery_premium_cap_pct * premium_usd) * (1.0 + gst_pct)


def spread_adjusted_entry_price(trade_price_usd_per_btc: float, spread_pct: float, extra_price_gap_pct: float = 0.0) -> float:
    """Convert traded mid-proxy price to ask-adjusted buy fill price."""
    if trade_price_usd_per_btc <= 0:
        raise ValueError("trade_price_usd_per_btc must be positive")
    if spread_pct < 0:
        raise ValueError("spread_pct must be non-negative")
    return trade_price_usd_per_btc * (1.0 + extra_price_gap_pct) * (1.0 + spread_pct / 2.0)


def spread_adjusted_exit_price(
    trade_price_usd_per_btc: float,
    spread_pct: float,
    cash_settled_expiry: bool = True,
) -> float:
    """At European cash-settled expiry, intrinsic payoff has no bid/ask spread; early exits cross half-spread."""
    if trade_price_usd_per_btc < 0:
        raise ValueError("trade_price_usd_per_btc must be non-negative")
    if cash_settled_expiry:
        return trade_price_usd_per_btc
    return max(0.0, trade_price_usd_per_btc * (1.0 - spread_pct / 2.0))


def compute_leg_entry_inr(
    mid_price_usd_per_btc: float,
    spot_usd: float,
    params: CostParams,
    lots: int = 1,
) -> dict[str, float]:
    """Compute exact entry cost breakdown for whole 0.01 BTC lots."""
    if lots <= 0 or int(lots) != lots:
        raise ValueError("lots must be a positive integer (whole 0.01 BTC lots)")
    qty_btc = lots * params.lot_size_btc
    fill_price_usd_per_btc = spread_adjusted_entry_price(
        mid_price_usd_per_btc, params.spread_pct, params.extra_price_gap_pct
    )
    notional_usd = qty_btc * spot_usd
    premium_usd = qty_btc * fill_price_usd_per_btc
    fee_usd = option_entry_fee_usd(
        notional_usd=notional_usd,
        premium_usd=premium_usd,
        fee_notional_pct=params.fee_notional_pct,
        fee_premium_cap_pct=params.fee_premium_cap_pct,
        gst_pct=params.gst_pct,
        gst_inclusive_cap=params.gst_inclusive_cap,
    )
    total_usd = premium_usd + fee_usd
    return {
        "qty_btc": qty_btc,
        "mid_price_usd_per_btc": mid_price_usd_per_btc,
        "fill_price_usd_per_btc": fill_price_usd_per_btc,
        "notional_usd": notional_usd,
        "premium_usd": premium_usd,
        "entry_fee_usd": fee_usd,
        "total_cost_usd": total_usd,
        "premium_inr": premium_usd * params.fx_rate_inr,
        "entry_fee_inr": fee_usd * params.fx_rate_inr,
        "total_cost_inr": total_usd * params.fx_rate_inr,
    }


def compute_leg_settlement_inr(
    opt_type: str,
    strike: float,
    settlement_spot_usd: float,
    entry_breakdown: dict[str, float],
    params: CostParams,
) -> dict[str, float]:
    """Compute expiry cash settlement payoff, optional ITM delivery fee, and pre-tax net PnL in INR."""
    kind = opt_type.lower()
    if kind in ("c", "call"):
        intrinsic_per_btc = max(0.0, settlement_spot_usd - strike)
    elif kind in ("p", "put"):
        intrinsic_per_btc = max(0.0, strike - settlement_spot_usd)
    else:
        raise ValueError(f"Unknown opt_type: {opt_type}")

    qty_btc = entry_breakdown["qty_btc"]
    payoff_usd = qty_btc * intrinsic_per_btc
    deliv_fee_usd = 0.0
    if params.include_delivery_fee and payoff_usd > 0.0:
        deliv_fee_usd = option_delivery_fee_usd(
            notional_usd=qty_btc * settlement_spot_usd,
            premium_usd=entry_breakdown["premium_usd"],
            itm_payoff_usd=payoff_usd,
            delivery_notional_pct=params.delivery_notional_pct,
            delivery_premium_cap_pct=params.delivery_premium_cap_pct,
            gst_pct=params.gst_pct,
        )
    net_usd = payoff_usd - entry_breakdown["total_cost_usd"] - deliv_fee_usd
    return {
        "intrinsic_usd_per_btc": intrinsic_per_btc,
        "payoff_usd": payoff_usd,
        "delivery_fee_usd": deliv_fee_usd,
        "payoff_inr": payoff_usd * params.fx_rate_inr,
        "delivery_fee_inr": deliv_fee_usd * params.fx_rate_inr,
        "pretax_pnl_inr": net_usd * params.fx_rate_inr,
    }


def indian_fy_label(ts_utc: dt.datetime | pd.Timestamp) -> str:
    """Indian Financial Year runs Apr 1 to Mar 31 (e.g., 2025-04-02 -> 'FY2025-26')."""
    if ts_utc.month >= 4:
        return f"FY{ts_utc.year}-{(ts_utc.year + 1) % 100:02d}"
    return f"FY{ts_utc.year - 1}-{ts_utc.year % 100:02d}"


def apply_taxes(
    order_pnls_inr: Sequence[float],
    exit_timestamps_utc: Sequence[dt.datetime | pd.Timestamp],
    slab_rate_pct: float = 0.30,
    vda_rate_pct: float = 0.30,
    include_cess: bool = False,
    cess_pct: float = 0.04,
) -> dict[str, Any]:
    """Apply both Indian tax regimes to a sequence of closed option orders.

    1) Harsher crypto VDA tax: flat 30% on EACH winning order independently; NO loss set-off.
    2) Slab-rate business income: taxed on positive net profit per Indian financial year (Apr-Mar).
    """
    if len(order_pnls_inr) != len(exit_timestamps_utc):
        raise ValueError("order_pnls_inr and exit_timestamps_utc must have equal length")

    mult = (1.0 + cess_pct) if include_cess else 1.0
    eff_vda = vda_rate_pct * mult
    eff_slab = slab_rate_pct * mult

    pnls = np.asarray(order_pnls_inr, dtype=float)
    vda_tax_per_order = np.maximum(0.0, pnls) * eff_vda
    after_vda_per_order = pnls - vda_tax_per_order

    fy_totals: dict[str, float] = {}
    for pnl, ts in zip(pnls, exit_timestamps_utc):
        fy = indian_fy_label(ts)
        fy_totals[fy] = fy_totals.get(fy, 0.0) + float(pnl)
    fy_taxes = {fy: max(0.0, tot) * eff_slab for fy, tot in sorted(fy_totals.items())}
    slab_tax_total = float(sum(fy_taxes.values()))
    pretax_total = float(pnls.sum()) if len(pnls) else 0.0

    return {
        "effective_vda_rate": eff_vda,
        "effective_slab_rate": eff_slab,
        "pretax_total_inr": pretax_total,
        "vda_tax_total_inr": float(vda_tax_per_order.sum()) if len(pnls) else 0.0,
        "after_vda_total_inr": float(after_vda_per_order.sum()) if len(pnls) else 0.0,
        "after_vda_per_order_inr": after_vda_per_order.tolist(),
        "slab_fy_totals_inr": fy_totals,
        "slab_fy_taxes_inr": fy_taxes,
        "slab_tax_total_inr": slab_tax_total,
        "after_slab_total_inr": pretax_total - slab_tax_total,
    }


def fx_rate_cut_stress(
    start_inr: float,
    end_inr_at_entry_fx: float,
    entry_fx_inr: float = 106.0,
    stress_rates_inr: Sequence[float] = (100.0, 95.0, 90.0, 85.0),
) -> list[dict[str, float]]:
    """Stress a USDT/INR rate cut while funds remain inside the USDT-denominated options wallet."""
    if entry_fx_inr <= 0:
        raise ValueError("entry_fx_inr must be positive")
    end_usdt = end_inr_at_entry_fx / entry_fx_inr
    out: list[dict[str, float]] = []
    for fx in stress_rates_inr:
        stressed_end = end_usdt * float(fx)
        out.append(
            {
                "stress_fx_inr": float(fx),
                "fx_change_pct": round((float(fx) / entry_fx_inr - 1.0) * 100.0, 2),
                "end_usdt": round(end_usdt, 4),
                "stressed_end_inr": round(stressed_end, 2),
                "fx_pnl_impact_inr": round(stressed_end - end_inr_at_entry_fx, 2),
                "total_pnl_inr": round(stressed_end - start_inr, 2),
            }
        )
    return out
