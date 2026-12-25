"""Deliverable 2 pytest suite: costs, taxes, FX stress, coindcx_greeks.py math, look-ahead, capital/ruin, and pass criteria."""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd
import pytest

import coindcx_greeks as g
from src.backtest_engine import BacktestConfig, HoldoutViolationError, run_backtest
from src.costs import (
    CostParams,
    apply_taxes,
    compute_leg_entry_inr,
    compute_leg_settlement_inr,
    fx_rate_cut_stress,
    option_delivery_fee_usd,
    option_entry_fee_usd,
    spread_adjusted_entry_price,
    spread_adjusted_exit_price,
)
from src.signals import LookAheadError, build_signal_table, first_friday_min_dte
from src.stats import (
    bootstrap_mean_ci,
    evaluate_pass_criteria,
    longest_losing_streak,
    profit_without_top_k,
)
from src.strike_selector import OptionQuoteFill


# ---------------------------------------------------------------------------
# 1. Greeks & Black-Scholes tests (coindcx_greeks.py)
# ---------------------------------------------------------------------------

def test_greeks_put_call_parity_and_iv_roundtrip() -> None:
    S, K, T, v = 50_000.0, 52_000.0, 14.0 / 365.0, 0.65
    c = g.bs("call", S, K, T, v)
    p = g.bs("put", S, K, T, v)
    # Zero-rate put-call parity: C - P = S - K
    assert math.isclose(c - p, S - K, abs_tol=1e-8)
    assert math.isclose(g.implied_vol("call", c, S, K, T), v, abs_tol=1e-10)
    assert math.isclose(g.implied_vol("put", p, S, K, T), v, abs_tol=1e-10)


def test_greeks_match_finite_differences() -> None:
    S, K, T, v = 50_000.0, 55_000.0, 10.0 / 365.0, 0.72
    eps_s = 1.0
    eps_v = 1e-4
    eps_t = 1e-5

    for kind in ("call", "put"):
        delta, gamma, theta_day, vega_pt = g.greeks(kind, S, K, T, v)
        d_fd = (g.bs(kind, S + eps_s, K, T, v) - g.bs(kind, S - eps_s, K, T, v)) / (2 * eps_s)
        gam_fd = (g.bs(kind, S + eps_s, K, T, v) - 2 * g.bs(kind, S, K, T, v) + g.bs(kind, S - eps_s, K, T, v)) / (eps_s**2)
        vega_fd = (g.bs(kind, S, K, T, v + eps_v) - g.bs(kind, S, K, T, v - eps_v)) / (2 * eps_v) / 100.0
        # As T decreases by eps_t, price falls by -theta_annual * eps_t
        theta_fd_day = (g.bs(kind, S, K, T - eps_t, v) - g.bs(kind, S, K, T, v)) / eps_t / 365.0

        assert math.isclose(delta, d_fd, rel_tol=1e-5, abs_tol=1e-6)
        assert math.isclose(gamma, gam_fd, rel_tol=1e-3, abs_tol=1e-8)
        assert math.isclose(vega_pt, vega_fd, rel_tol=1e-5, abs_tol=1e-6)
        assert math.isclose(theta_day, theta_fd_day, rel_tol=1e-3, abs_tol=1e-3)


def test_greeks_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        g.bs("call", -100.0, 50_000.0, 0.1, 0.5)
    with pytest.raises(SystemExit):
        # Call below intrinsic value violates arbitrage bounds
        g.implied_vol("call", 100.0, 50_000.0, 40_000.0, 0.1)


# ---------------------------------------------------------------------------
# 2. Costs, spreads, taxes, and FX stress tests
# ---------------------------------------------------------------------------

def test_fee_notional_vs_premium_cap_and_gst() -> None:
    # Uncapped: notional = 0.01 * 50,000 = $500; 0.01% = $0.05; premium = $20 -> 4% cap = $0.80
    # So fee = 0.05 * 1.18 = 0.059
    f_uncapped = option_entry_fee_usd(notional_usd=500.0, premium_usd=20.0)
    assert math.isclose(f_uncapped, 0.05 * 1.18, rel_tol=1e-12)

    # Capped (cheap deep-OTM option!): notional = $500 -> 0.01% = $0.05; premium = $0.50 -> 4% cap = $0.02
    f_capped = option_entry_fee_usd(notional_usd=500.0, premium_usd=0.50)
    assert math.isclose(f_capped, 0.02 * 1.18, rel_tol=1e-12)  # 4.72% of premium

    # GST-inclusive cap sensitivity: cap stays exactly 4.00% = $0.02
    f_capped_incl = option_entry_fee_usd(notional_usd=500.0, premium_usd=0.50, gst_inclusive_cap=True)
    assert math.isclose(f_capped_incl, 0.02, rel_tol=1e-12)

    # ITM delivery fee only triggers when ITM payoff > 0
    assert option_delivery_fee_usd(500.0, 4.0, itm_payoff_usd=0.0) == 0.0
    assert math.isclose(option_delivery_fee_usd(500.0, 4.0, itm_payoff_usd=10.0), 0.000127 * 500.0 * 1.18, rel_tol=1e-12)


def test_spread_adjustment_and_whole_lot_entry_matches_coindcx_greeks() -> None:
    # Check 1%, 3%, 5% half-spread entry adjustment
    for sp in (0.01, 0.03, 0.05):
        assert math.isclose(spread_adjusted_entry_price(400.0, sp), 400.0 * (1.0 + sp / 2.0), rel_tol=1e-12)
        assert spread_adjusted_exit_price(400.0, sp, cash_settled_expiry=True) == 400.0
        assert math.isclose(spread_adjusted_exit_price(400.0, sp, cash_settled_expiry=False), 400.0 * (1.0 - sp / 2.0), rel_tol=1e-12)

    # With spread=0, cost must match coindcx_greeks.py formula verbatim
    spot, ask = 49_600.0, 450.0
    params = CostParams(fx_rate_inr=106.0, lot_size_btc=0.01, spread_pct=0.0)
    entry = compute_leg_entry_inr(ask, spot, params, lots=1)
    rs = 0.01 * 106.0
    expected_cost = ask * rs + min(0.0001 * spot, 0.04 * ask) * rs * 1.18
    assert math.isclose(entry["total_cost_inr"], expected_cost, rel_tol=1e-12)

    # Settlement check
    s_itm = compute_leg_settlement_inr("call", 50_000.0, 52_000.0, entry, params)
    assert math.isclose(s_itm["payoff_inr"], 2000.0 * 0.01 * 106.0, rel_tol=1e-12)
    s_otm = compute_leg_settlement_inr("call", 50_000.0, 49_000.0, entry, params)
    assert s_otm["payoff_inr"] == 0.0
    assert math.isclose(s_otm["pretax_pnl_inr"], -expected_cost, rel_tol=1e-12)


def test_taxes_slab_vs_harsher_vda_no_loss_setoff() -> None:
    pnls = [1000.0, -400.0, -400.0]  # Net profit = +200
    exits = [
        dt.datetime(2024, 5, 1, 8, 0, tzinfo=dt.timezone.utc),
        dt.datetime(2024, 6, 1, 8, 0, tzinfo=dt.timezone.utc),
        dt.datetime(2024, 7, 1, 8, 0, tzinfo=dt.timezone.utc),
    ]
    res = apply_taxes(pnls, exits, slab_rate_pct=0.30, vda_rate_pct=0.30, include_cess=False)
    # Slab (loss set-off within FY2024-25): 30% of 200 = 60 -> after tax +140
    assert math.isclose(res["slab_tax_total_inr"], 60.0, rel_tol=1e-12)
    assert math.isclose(res["after_slab_total_inr"], 140.0, rel_tol=1e-12)
    # Harsher VDA (NO loss set-off): 30% of 1000 = 300 -> after tax -100!
    assert math.isclose(res["vda_tax_total_inr"], 300.0, rel_tol=1e-12)
    assert math.isclose(res["after_vda_total_inr"], -100.0, rel_tol=1e-12)

    res_cess = apply_taxes(pnls, exits, slab_rate_pct=0.30, vda_rate_pct=0.30, include_cess=True, cess_pct=0.04)
    assert math.isclose(res_cess["vda_tax_total_inr"], 312.0, rel_tol=1e-12)


def test_fx_rate_cut_stress() -> None:
    out = fx_rate_cut_stress(start_inr=5000.0, end_inr_at_entry_fx=5000.0, entry_fx_inr=106.0, stress_rates_inr=[95.4])
    # 10% cut in USDT/INR -> Rs 4500 left, -Rs 500 FX loss
    assert math.isclose(out[0]["stressed_end_inr"], 4500.0, abs_tol=0.01)
    assert math.isclose(out[0]["fx_pnl_impact_inr"], -500.0, abs_tol=0.01)


# ---------------------------------------------------------------------------
# 3. Look-ahead & signal causality tests
# ---------------------------------------------------------------------------

def _make_perp_and_dvol(n: int = 60) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    base = dt.datetime(2023, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    times = [int((base + dt.timedelta(days=i)).timestamp() * 1000) for i in range(n)]
    closes = [30_000.0 + (i % 5) * 100.0 for i in range(n)]
    closes[35] = 35_000.0  # clear 20-day upside breakout on bar 35
    perp = pd.DataFrame(
        {
            "time_ms": times,
            "open": closes,
            "high": [c + 150.0 for c in closes],
            "low": [c - 150.0 for c in closes],
            "close": closes,
            "volume": [1000.0] * n,
        }
    )
    dv_base = dt.datetime(2023, 1, 1, 0, 0, tzinfo=dt.timezone.utc)
    dv_times = [int((dv_base + dt.timedelta(days=i)).timestamp() * 1000) for i in range(n)]
    dvol = pd.DataFrame({"time_ms": dv_times, "open": [50.0] * n, "high": [52.0] * n, "low": [48.0] * n, "close": [50.0] * n})
    macro = pd.DataFrame({"event_date": ["2023-02-10"], "event_type": ["CPI"]})
    return perp, dvol, macro


def test_signals_have_zero_lookahead_under_future_mutation() -> None:
    perp, dvol, macro = _make_perp_and_dvol(60)
    sig1 = build_signal_table(perp, dvol, macro)

    # Mutate ALL bars strictly after index 35 (prices, highs, lows, DVOL!)
    perp2 = perp.copy()
    dvol2 = dvol.copy()
    perp2.loc[36:, ["open", "high", "low", "close"]] = 999_999.0
    dvol2.loc[36:, "close"] = 1.0
    sig2 = build_signal_table(perp2, dvol2, macro)

    # Rows 0..35 MUST be byte-for-byte identical
    cols = ["prior_high", "prior_low", "rv_30d", "dvol_prior_close_pct", "e1_dir", "e2_dir", "e3_signal", "e4_e3_signal"]
    pd.testing.assert_frame_equal(sig1.loc[:35, cols], sig2.loc[:35, cols])
    assert sig1.loc[35, "e1_dir"] == "call"
    # Verify prior_high at 35 excluded bar 35's own high (35150)
    assert sig1.loc[35, "prior_high"] < 31_000.0
    # E3 enters on decision_date == 2023-02-09 (day before 2023-02-10 CPI); E4-E3 enters on 2023-02-10
    assert bool(sig1.loc[sig1["decision_date"] == dt.date(2023, 2, 9), "e3_signal"].iloc[0]) is True
    assert bool(sig1.loc[sig1["decision_date"] == dt.date(2023, 2, 10), "e4_e3_signal"].iloc[0]) is True


def test_first_friday_min_dte_enforces_7_days() -> None:
    entry = dt.datetime(2024, 6, 7, 8, 0, tzinfo=dt.timezone.utc)  # Friday
    exp = first_friday_min_dte(entry, 7.0)
    assert exp == dt.date(2024, 6, 14)
    # 1 hour later -> 2024-06-14 is only 6.96 days away, so MUST jump to 2024-06-21
    entry_late = dt.datetime(2024, 6, 7, 9, 0, tzinfo=dt.timezone.utc)
    assert first_friday_min_dte(entry_late, 7.0) == dt.date(2024, 6, 21)


class _FakeProvider:
    def __init__(self, fill_offset_hours: float = 0.0, settle_spot: float = 35_000.0, mid_usd: float = 300.0) -> None:
        self.fill_offset_hours = fill_offset_hours
        self.settle_spot = settle_spot
        self.mid_usd = mid_usd

    def select_affordable_strike(
        self,
        decision_utc: dt.datetime,
        spot_usd: float,
        opt_type: str,
        expiry_date: dt.date,
        budget_inr: float,
        cost_params: CostParams,
        dvol_pct: float | None = None,
        min_volume_btc: float = 0.1,
    ) -> OptionQuoteFill | None:
        exp_utc = dt.datetime(expiry_date.year, expiry_date.month, expiry_date.day, 8, 0, tzinfo=dt.timezone.utc)
        fill_utc = decision_utc + dt.timedelta(hours=self.fill_offset_hours)
        return OptionQuoteFill(
            instrument_name=f"BTC-FAKE-{int(spot_usd)}-{'C' if opt_type == 'call' else 'P'}",
            opt_type=opt_type,
            strike=spot_usd + (2000.0 if opt_type == "call" else -2000.0),
            expiry_date=expiry_date,
            expiry_utc=exp_utc,
            fill_utc=fill_utc,
            fill_source="synthetic",
            mid_price_btc=self.mid_usd / spot_usd,
            mid_price_usd_per_btc=self.mid_usd,
            spot_at_entry_usd=spot_usd,
            entry_day_volume_btc=5.0,
            settlement_spot_usd=self.settle_spot,
        )


def test_engine_blocks_lookahead_fill_and_oos_holdout() -> None:
    perp, dvol, macro = _make_perp_and_dvol(60)
    sig = build_signal_table(perp, dvol, macro)
    cp = CostParams(spread_pct=0.03)

    # 1) Look-ahead fill BEFORE decision_utc must raise LookAheadError
    with pytest.raises(LookAheadError):
        run_backtest(
            sig,
            _FakeProvider(fill_offset_hours=-1.0),
            BacktestConfig(strategy_id="E1", oos_start_utc="2025-04-02", allow_oos=False),
            cp,
        )

    # 2) Touching >= OOS start with allow_oos=False must raise HoldoutViolationError
    with pytest.raises(HoldoutViolationError):
        run_backtest(
            sig,
            _FakeProvider(fill_offset_hours=0.0),
            BacktestConfig(strategy_id="E1", oos_start_utc="2023-02-01", allow_oos=False),
            cp,
        )


def test_engine_stops_permanently_when_capital_exhausted() -> None:
    # Make 20 sequential non-overlapping daily signals (E4_E1) that expire worthless (-~₹330 each).
    # With start capital ₹1,000, engine should execute 3 trades and STOP permanently!
    base = dt.datetime(2023, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    rows = []
    for i in range(15):
        dec = base + dt.timedelta(days=i + 1)
        rows.append(
            {
                "decision_utc": dec,
                "decision_date": dec.date(),
                "close": 30_000.0,
                "dvol_prior_close_pct": 50.0,
                "e1_dir": "call",
                "e2_dir": "call",
                "e3_signal": False,
                "e3_macro_events": None,
                "e4_e3_signal": False,
                "e4_e3_macro_events": None,
            }
        )
    sig = pd.DataFrame(rows)
    res = run_backtest(
        sig,
        _FakeProvider(fill_offset_hours=0.0, settle_spot=20_000.0, mid_usd=300.0),
        BacktestConfig(strategy_id="E4_E1", start_capital_inr=1000.0, max_trade_cost_inr=500.0, bootstrap_resamples=500, ruin_sim_paths=500),
        CostParams(spread_pct=0.03),
    )
    assert res["stopped_due_to_ruin"] is True
    # Entry cost = 300*1.015*1.06 + min(0.01%*30000, 4%*304.5)*0.01*106*1.18 = ₹326.52 -> 3 trades fit (₹20.43 left), then stops permanently.
    assert res["orders_count"] == 3
    assert math.isclose(res["ending_equity_after_vda_inr"], 20.43, abs_tol=0.05)


def test_engine_does_not_double_spend_locked_capital() -> None:
    # Two overlapping weekly E1 signals on consecutive days with ₹600 capital and ~₹326.52 cost each:
    # Trade 1 locks ₹326.52 until Friday (>=7d later); Trade 2 only sees ₹273.48 free cash -> skipped!
    d1 = dt.datetime(2023, 1, 2, 8, 0, tzinfo=dt.timezone.utc)
    d2 = dt.datetime(2023, 1, 3, 8, 0, tzinfo=dt.timezone.utc)
    sig = pd.DataFrame(
        [
            {"decision_utc": d, "decision_date": d.date(), "close": 30_000.0, "dvol_prior_close_pct": 50.0, "e1_dir": "call", "e2_dir": "call", "e3_signal": False, "e3_macro_events": None, "e4_e3_signal": False, "e4_e3_macro_events": None}
            for d in (d1, d2)
        ]
    )
    res = run_backtest(
        sig,
        _FakeProvider(fill_offset_hours=0.0, settle_spot=35_000.0, mid_usd=300.0),
        BacktestConfig(strategy_id="E1", start_capital_inr=600.0, bootstrap_resamples=500, ruin_sim_paths=500),
        CostParams(spread_pct=0.03),
    )
    assert res["orders_count"] == 1
    assert res["skipped_count"] == 1
    assert res["skipped"][0]["reason"] == "insufficient_free_cash"


def test_strike_selector_orders_nearest_atm_first() -> None:
    from src.strike_selector import _generate_strikes
    c_strikes = _generate_strikes(49_600.0, "call", 1000)
    assert c_strikes[0] == 50_000
    assert c_strikes[1] == 49_000
    assert all(abs(c_strikes[i] - 49_600.0) <= abs(c_strikes[i + 1] - 49_600.0) for i in range(len(c_strikes) - 1))
    p_strikes = _generate_strikes(49_600.0, "put", 1000)
    assert p_strikes[0] == 50_000
    assert all(abs(p_strikes[i] - 49_600.0) <= abs(p_strikes[i + 1] - 49_600.0) for i in range(len(p_strikes) - 1))


def test_e3_enforces_combined_500_limit_and_separate_order_vda_tax() -> None:
    base = dt.datetime(2023, 2, 9, 8, 0, tzinfo=dt.timezone.utc)
    sig = pd.DataFrame(
        [
            {
                "decision_utc": base,
                "decision_date": base.date(),
                "close": 30_000.0,
                "dvol_prior_close_pct": 50.0,
                "e1_dir": None,
                "e2_dir": None,
                "e3_signal": True,
                "e3_macro_events": "CPI",
                "e4_e3_signal": False,
                "e4_e3_macro_events": None,
            }
        ]
    )
    # Each leg $200 -> 0.01 BTC * 200 * 106 ≈ ₹212 (+spread/fees ≈ ₹225 each -> ₹450 combined <= ₹500!)
    # Settle at 33,000 -> call wins (+1000/BTC = ₹1,060 gross), put expires 0.
    res = run_backtest(
        sig,
        _FakeProvider(fill_offset_hours=0.0, settle_spot=33_000.0, mid_usd=200.0),
        BacktestConfig(strategy_id="E3", bootstrap_resamples=500, ruin_sim_paths=500),
        CostParams(spread_pct=0.03),
    )
    assert res["orders_count"] == 2
    assert res["orders_df"]["total_cost_inr"].sum() <= 500.0
    # Put leg lost money, call leg won -> VDA tax MUST apply to call leg ONLY with zero offset from put loss!
    call_pre = float(res["orders_df"].loc[res["orders_df"]["opt_type"] == "call", "pretax_pnl_inr"].iloc[0])
    assert math.isclose(res["taxes"]["vda_tax_total_inr"], 0.30 * call_pre, rel_tol=1e-9)


# ---------------------------------------------------------------------------
# 4. Pass-criteria & stats tests
# ---------------------------------------------------------------------------

def test_pass_criteria_rejects_insufficient_trades_and_outlier_driven_profit() -> None:
    # 50 winning trades -> fails min 100 trades
    ev1 = evaluate_pass_criteria([50.0] * 50, bootstrap_resamples=1000, ruin_sim_paths=500)
    assert ev1["PASSED"] is False
    assert ev1["checks"]["min_100_trades"] is False

    # 120 trades where 5 huge winners carry all profit -> fails without-top-5
    outlier_pnls = [500.0] * 5 + [-10.0] * 115
    ev2 = evaluate_pass_criteria(outlier_pnls, bootstrap_resamples=1000, ruin_sim_paths=500)
    assert ev2["total_profit_inr"] > 0
    assert ev2["profit_without_top5_inr"] < 0
    assert ev2["checks"]["profitable_without_top5"] is False
    assert ev2["PASSED"] is False

    # 120 consistently profitable trades -> passes all checks
    ev3 = evaluate_pass_criteria([100.0] * 120, bootstrap_resamples=1000, ruin_sim_paths=500)
    assert ev3["PASSED"] is True
    assert longest_losing_streak([10, -1, -2, 0, 5, -3]) == 3
    assert profit_without_top_k([1, 2, 3, 4, 5], k=5) == 0.0
    ci = bootstrap_mean_ci([50.0] * 100, n_resamples=500, seed=42)
    assert math.isclose(ci["ci95_low"], 50.0, abs_tol=1e-9)
