"""Unit tests for V2 research causality (signals, early TP exit, Bonferroni CI, and gates)."""

from __future__ import annotations

import datetime as dt

import pandas as pd

from src.costs import CostParams, compute_leg_entry_inr
from src.v2_research import _bonferroni_ci, build_v2_signals, causal_tp_exit


def _synth_perp_dvol(n: int = 120) -> tuple[pd.DataFrame, pd.DataFrame]:
    base = dt.datetime(2023, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    times = [int((base + dt.timedelta(days=i)).timestamp() * 1000) for i in range(n)]
    closes = [30_000.0 + i * 50.0 for i in range(n)]
    closes[70] = 38_000.0
    perp = pd.DataFrame(
        {
            "time_ms": times,
            "open": closes,
            "high": [c + 100.0 for c in closes],
            "low": [c - 100.0 for c in closes],
            "close": closes,
            "volume": [500.0] * n,
        }
    )
    dv_base = dt.datetime(2023, 1, 1, 0, 0, tzinfo=dt.timezone.utc)
    dv_times = [int((dv_base + dt.timedelta(days=i)).timestamp() * 1000) for i in range(n)]
    dvol = pd.DataFrame({"time_ms": dv_times, "open": [50.0] * n, "high": [52.0] * n, "low": [48.0] * n, "close": [50.0] * n})
    return perp, dvol


def test_v2_signals_zero_lookahead() -> None:
    p, dv = _synth_perp_dvol(120)
    s1 = build_v2_signals(p, dv)
    p2 = p.copy()
    dv2 = dv.copy()
    p2.loc[71:, ["open", "high", "low", "close"]] = 999_999.0
    dv2.loc[71:, "close"] = 1.0
    s2 = build_v2_signals(p2, dv2)
    cols = ["sig_v1", "sig_v2", "sig_v3", "sig_v4a", "sig_v4b", "sig_v4c", "sig_v5", "sig_v6", "sig_v7", "sig_v8"]
    pd.testing.assert_frame_equal(s1.loc[:70, cols], s2.loc[:70, cols])


def test_causal_tp_exit_fills_next_hour_open_not_trigger_close() -> None:
    fill_ms = int(dt.datetime(2023, 5, 1, 8, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
    exp_ms = fill_ms + 86_400_000
    h_rows = [
        {"time_ms": fill_ms, "open": 0.01, "high": 0.012, "low": 0.009, "close": 0.011, "volume": 1.0},
        # Bar 1 closes at 0.026 (>= 2.5 * 0.01 = 0.025) -> triggers TP!
        {"time_ms": fill_ms + 3_600_000, "open": 0.011, "high": 0.030, "low": 0.011, "close": 0.026, "volume": 2.0},
        # Bar 2 opens at 0.022 (gap back down!) -> MUST fill at 0.022 minus half-spread, NOT 0.026 or 0.025!
        {"time_ms": fill_ms + 7_200_000, "open": 0.022, "high": 0.024, "low": 0.018, "close": 0.019, "volume": 1.5},
    ]
    leg = {
        "opt_type": "call",
        "strike": 30_000.0,
        "spot_at_entry_usd": 30_000.0,
        "settlement_spot_usd": 29_000.0,
        "mid_price_btc": 0.01,
        "mid_price_usd_per_btc": 300.0,
        "fill_ms": fill_ms,
        "expiry_utc": dt.datetime.fromtimestamp(exp_ms / 1000.0, tz=dt.timezone.utc).isoformat(),
        "h_rows": h_rows,
    }
    cp = CostParams(spread_pct=0.04, fx_rate_inr=106.0)
    ent = compute_leg_entry_inr(300.0, 30_000.0, cp)
    # Test inverse-BTC->USD conversion uses exit-bar spot (33,000), NOT entry spot (30,000)!
    exit_map = {fill_ms + 7_200_000: 33_000.0}
    ex = causal_tp_exit(leg, tp_mult=2.5, spread_pct=0.04, cost_params=cp, entry_info=ent, perp_open_by_ms=exit_map)
    assert ex["exit_reason"] == "tp_150pct"
    # Expected gross payoff: 0.022 * 33000 * (1 - 0.02) * 0.01 * 106
    assert abs(ex["payoff_inr"] - (0.022 * 33_000.0 * 0.98 * 0.01 * 106.0)) < 1e-6


def test_bonferroni_ci_wider_than_unadjusted() -> None:
    from src.stats import bootstrap_mean_ci
    pnls = [100.0 if i % 2 == 0 else -50.0 for i in range(120)]
    u_lo = bootstrap_mean_ci(pnls, 2000, 42)["ci95_low"]
    b_lo, _ = _bonferroni_ci(pnls, 2000, 42)
    assert b_lo is not None and u_lo is not None and b_lo < u_lo
