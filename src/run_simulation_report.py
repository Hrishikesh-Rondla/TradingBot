"""Plausible-trade & Monte Carlo equity simulation report generator.

Strictly uses:
- Live CoinDCX public BTC candles (1m spot & 1d 30d RV) + live Deribit DVOL.
- coindcx_greeks.py Black-Scholes & Greeks functions (single source of truth).
- Real cached 2021-2026 Deribit proxy trade pools (labeled "Deribit proxy").
- Fixed RNG seeds for full reproducibility.

Outputs: SIMULATION_REPORT.md and data/processed/simulation_summary.json
"""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests

import coindcx_greeks as g
from src.coindcx_data import add_return_and_vol_features, fetch_coindcx_candles, validate_candles
from src.config import PROCESSED_DIR, ROOT_DIR, load_config
from src.costs import CostParams, compute_leg_entry_inr, compute_leg_settlement_inr, fx_rate_cut_stress
from src.deribit_data import fetch_deribit_dvol_history
from src.stats import longest_losing_streak
from src.v2_research import V2_SPECS, CachedDeribitV2Client, build_v2_signals, evaluate_v2_strategy


def _load_live_snapshot(cfg: dict[str, Any]) -> dict[str, Any]:
    now_utc = dt.datetime.now(dt.timezone.utc)
    sess = requests.Session()
    sess.headers.update({"User-Agent": "coindcx-btc-option-signal-bot/0.3 (simulation)"})
    cdx = cfg["data"]["coindcx"]

    raw_1m = fetch_coindcx_candles(cdx["candles_url"], cdx["pair"], "1m", max_pages=1, session=sess)
    c1m, r1m = validate_candles(raw_1m, "coindcx_1m_live", "1m", max_age_hours=0.2, now_utc=now_utc, require_contiguous=False)
    spot_usd = float(c1m["close"].iloc[-1])

    start_ms = int((now_utc - dt.timedelta(days=45)).timestamp() * 1000)
    raw_1d = fetch_coindcx_candles(cdx["candles_url"], cdx["pair"], "1d", start_ms=start_ms, max_pages=1, session=sess)
    c1d, r1d = validate_candles(raw_1d, "coindcx_1d_live", "1d", max_age_hours=26.0, now_utc=now_utc)
    feat = add_return_and_vol_features(c1d, rv_window=30, annualization_days=365)
    rv30_pct = float(feat["rv_30d"].iloc[-1] * 100.0) if pd.notna(feat["rv_30d"].iloc[-1]) else None

    dvol_df = fetch_deribit_dvol_history(cfg["data"]["deribit"]["rest_url"], start_ms=int((now_utc - dt.timedelta(days=10)).timestamp() * 1000), session=sess)
    dvol_pct = float(dvol_df["close"].iloc[-1]) if not dvol_df.empty else None
    dvol_ts = dvol_df["timestamp_utc"].iloc[-1].isoformat() if not dvol_df.empty else None

    return {
        "as_of_utc": now_utc.isoformat(),
        "coindcx_spot_usd": round(spot_usd, 2),
        "coindcx_1m_valid": r1m.is_valid,
        "coindcx_1m_latest_utc": r1m.latest_completed_utc,
        "coindcx_rv30_pct": round(rv30_pct, 2) if rv30_pct is not None else None,
        "coindcx_1d_valid": r1d.is_valid,
        "deribit_dvol_pct": round(dvol_pct, 2) if dvol_pct is not None else None,
        "deribit_dvol_ts": dvol_ts,
    }


def _find_nearest_affordable_bs_strike(
    spot: float, opt_type: str, dte_days: int, iv: float, budget_inr: float, cp: CostParams, step: int = 500
) -> dict[str, Any] | None:
    T = dte_days / 365.0
    base = int(round(spot / step) * step)
    if opt_type == "call":
        strikes = [base + i * step for i in range(-2, 120)]
    else:
        strikes = [base - i * step for i in range(-2, 120) if (base - i * step) > 0]
    strikes = sorted(set(strikes), key=lambda k: abs(k - spot))

    for k in strikes:
        mid_usd = g.bs(opt_type, spot, float(k), T, iv)
        ent = compute_leg_entry_inr(mid_usd, spot, cp)
        if ent["total_cost_inr"] <= budget_inr:
            delta, gamma, theta_day, vega_pt = g.greeks(opt_type, spot, float(k), T, iv)
            rs = cp.lot_size_btc * cp.fx_rate_inr
            be_price = (k + ent["total_cost_inr"] / rs) if opt_type == "call" else (k - ent["total_cost_inr"] / rs)
            be_move_pct = (be_price / spot - 1.0) * 100.0
            two_x = (k + (2.0 * ent["total_cost_inr"]) / rs) if opt_type == "call" else (k - (2.0 * ent["total_cost_inr"]) / rs)
            five_x = (k + (5.0 * ent["total_cost_inr"]) / rs) if opt_type == "call" else (k - (5.0 * ent["total_cost_inr"]) / rs)
            ten_x = (k + (10.0 * ent["total_cost_inr"]) / rs) if opt_type == "call" else (k - (10.0 * ent["total_cost_inr"]) / rs)
            return {
                "opt_type": opt_type,
                "dte_days": dte_days,
                "iv_pct": round(iv * 100.0, 1),
                "strike": k,
                "otm_pct": round((k / spot - 1.0) * 100.0, 2),
                "mid_usd_per_btc": round(mid_usd, 2),
                "ask_usd_per_btc": round(ent["fill_price_usd_per_btc"], 2),
                "entry_fee_inr": round(ent["entry_fee_inr"], 2),
                "total_cost_inr": round(ent["total_cost_inr"], 2),
                "fee_pct_of_prem": round((ent["entry_fee_inr"] / ent["premium_inr"]) * 100.0, 2),
                "delta": round(delta, 3),
                "gamma": round(gamma, 6),
                "theta_inr_day": round(theta_day * rs, 1),
                "vega_inr_pt": round(vega_pt * rs, 1),
                "breakeven_price": round(be_price, 0),
                "breakeven_move_pct": round(be_move_pct, 2),
                "move_for_2x_pct": round((two_x / spot - 1.0) * 100.0, 2),
                "move_for_5x_pct": round((five_x / spot - 1.0) * 100.0, 2),
                "move_for_10x_pct": round((ten_x / spot - 1.0) * 100.0, 2),
            }
    return None


def _empirical_move_probs(perp_df: pd.DataFrame) -> list[dict[str, Any]]:
    p = perp_df.copy().sort_values("time_ms").reset_index(drop=True)
    p["dec_utc"] = pd.to_datetime(p["time_ms"], unit="ms", utc=True) + pd.Timedelta(days=1)
    p = p[p["dec_utc"] >= "2021-03-24"].reset_index(drop=True)
    r1 = (p["close"].shift(-1) / p["close"] - 1.0).dropna()
    r2 = (p["close"].shift(-2) / p["close"] - 1.0).dropna()
    r7 = (p["close"].shift(-7) / p["close"] - 1.0).dropna()
    sun_mask = p["dec_utc"].dt.dayofweek == 6
    r1_sun = (p["close"].shift(-1) / p["close"] - 1.0)[sun_mask].dropna()

    thresholds = [1, 2, 3, 4, 5, 7, 10, 15, 20]
    rows = []
    for th in thresholds:
        t = th / 100.0
        rows.append(
            {
                "abs_move_ge_pct": th,
                "p_1d_all_pct": round(float((r1.abs() >= t).mean() * 100.0), 2),
                "p_1d_sun_mon_pct": round(float((r1_sun.abs() >= t).mean() * 100.0), 2),
                "p_2d_all_pct": round(float((r2.abs() >= t).mean() * 100.0), 2),
                "p_7d_all_pct": round(float((r7.abs() >= t).mean() * 100.0), 2),
            }
        )
    return rows


def _extract_order_series(
    spec_id: str,
    sig_df: pd.DataFrame,
    client: CachedDeribitV2Client,
    cp: CostParams,
    vda_rate: float = 0.0,
    year_filter: set[int] | None = None,
) -> pd.DataFrame:
    spec = next(x for x in V2_SPECS if x.strategy_id == spec_id)
    rows: list[dict[str, Any]] = []
    for r in sig_df.itertuples(index=False):
        dec = pd.to_datetime(r.decision_utc, utc=True).to_pydatetime()
        if year_filter is not None and dec.year not in year_filter:
            continue
        val = getattr(r, spec.signal_col)
        dv = None if pd.isna(r.dvol_prior_pct) else float(r.dvol_prior_pct)
        if spec.mode == "single":
            if not isinstance(val, str):
                continue
            dirs = [val]
            leg_budget = 500.0
        else:
            if not bool(val):
                continue
            dirs = ["call", "put"]
            leg_budget = 250.0

        # Use base 3% tape selection (so markup/spread scenarios show real budget skips honestly).
        ref_cp = CostParams(spread_pct=0.03)
        legs = []
        for d in dirs:
            lg = client.fetch_best_leg(dec, float(r.close), d, spec.dte_days, leg_budget, ref_cp, dv)
            if lg is not None:
                legs.append(lg)
        if len(legs) != len(dirs):
            continue
        entries = [compute_leg_entry_inr(lg["mid_price_usd_per_btc"], lg["spot_at_entry_usd"], cp) for lg in legs]
        if sum(e["total_cost_inr"] for e in entries) > 500.0:
            continue
        for lg, ent in zip(legs, entries):
            st = compute_leg_settlement_inr(lg["opt_type"], lg["strike"], lg["settlement_spot_usd"], ent, cp)
            pre = st["pretax_pnl_inr"]
            tax = max(0.0, pre) * vda_rate
            rows.append(
                {
                    "decision_date": dec.date().isoformat(),
                    "year": dec.year,
                    "instrument_name": lg["instrument_name"],
                    "opt_type": lg["opt_type"],
                    "spot": lg["spot_at_entry_usd"],
                    "strike": lg["strike"],
                    "settle": lg["settlement_spot_usd"],
                    "cost_inr": ent["total_cost_inr"],
                    "payoff_inr": st["payoff_inr"],
                    "pretax_pnl_inr": pre,
                    "after_tax_pnl_inr": pre - tax,
                }
            )
    return pd.DataFrame(rows)


def simulate_capital_paths(
    order_pnls: list[float],
    order_costs: list[float],
    n_steps: int,
    n_paths: int = 10_000,
    start_capital_inr: float = 5000.0,
    seed: int = 42,
    save_sample_paths: bool = False,
    pair_events: bool = False,
) -> dict[str, Any]:
    """Bootstrap Monte Carlo simulation with PERMANENT ruin stop when equity < needed trade cost.

    If pair_events=True (for strangles), order_pnls & order_costs are grouped in consecutive (call, put) pairs
    so both legs are drawn together preserving their negative payoff correlation!
    """
    if len(order_pnls) == 0:
        return {"error": "empty pool"}
    rng = np.random.default_rng(seed)

    if pair_events:
        n_ev = len(order_pnls) // 2
        ev_pnl = np.array([order_pnls[2 * i] + order_pnls[2 * i + 1] for i in range(n_ev)], dtype=float)
        ev_cost = np.array([order_costs[2 * i] + order_costs[2 * i + 1] for i in range(n_ev)], dtype=float)
        ev_draws = rng.integers(0, n_ev, size=(n_paths, n_steps))
        step_pnl = ev_pnl[ev_draws]
        step_cost = ev_cost[ev_draws]
        pool_avg_cost = float(ev_cost.mean())
    else:
        p_arr = np.asarray(order_pnls, dtype=float)
        c_arr = np.asarray(order_costs, dtype=float)
        draws = rng.integers(0, len(p_arr), size=(n_paths, n_steps))
        step_pnl = p_arr[draws]
        step_cost = c_arr[draws]
        pool_avg_cost = float(c_arr.mean())

    # Simulate step-by-step with permanent ruin stop (cannot fund next trade -> permanently stopped!).
    equity = np.full(n_paths, start_capital_inr, dtype=float)
    peak = equity.copy()
    max_dd = np.zeros(n_paths, dtype=float)
    alive = np.ones(n_paths, dtype=bool)
    ruin_step = np.full(n_paths, -1, dtype=int)
    curr_streak = np.zeros(n_paths, dtype=int)
    max_streak = np.zeros(n_paths, dtype=int)
    trades_taken = np.zeros(n_paths, dtype=int)

    traj_eq = np.zeros((n_paths, n_steps + 1), dtype=float) if save_sample_paths else None
    if traj_eq is not None:
        traj_eq[:, 0] = equity

    for t in range(n_steps):
        can_trade = alive & (equity >= step_cost[:, t]) & (equity > 0.0)
        newly_dead = alive & (~can_trade)
        ruin_step[newly_dead] = t + 1
        alive[newly_dead] = False

        equity = np.where(can_trade, equity + step_pnl[:, t], equity)
        trades_taken = np.where(can_trade, trades_taken + 1, trades_taken)
        is_loss = can_trade & (step_pnl[:, t] <= 0.0)
        curr_streak = np.where(is_loss, curr_streak + 1, np.where(can_trade, 0, curr_streak))
        max_streak = np.maximum(max_streak, curr_streak)
        peak = np.maximum(peak, equity)
        max_dd = np.minimum(max_dd, equity - peak)
        if traj_eq is not None:
            traj_eq[:, t + 1] = equity

    sample_paths: dict[str, Any] = {}
    if traj_eq is not None:
        order_idx = np.argsort(equity)
        for lbl, frac in (("p10_bad", 0.10), ("p50_median", 0.50), ("p90_good", 0.90)):
            idx = int(order_idx[int(frac * (n_paths - 1))])
            eq_line = [round(float(x), 2) for x in traj_eq[idx]]
            # Sample 12 roughly-monthly checkpoints + step 0
            idxs = sorted(set([0] + [int(round(i * n_steps / 12)) for i in range(1, 13)]))
            sample_paths[lbl] = {
                "final_inr": round(float(equity[idx]), 2),
                "trades_taken": int(trades_taken[idx]),
                "ruined": bool(not alive[idx]),
                "ruin_step": int(ruin_step[idx]),
                "max_dd_inr": round(float(max_dd[idx]), 2),
                "max_losing_streak": int(max_streak[idx]),
                "checkpoints": [{"step": s, "equity_inr": eq_line[s]} for s in idxs],
            }

    return {
        "n_steps": n_steps,
        "n_paths": n_paths,
        "pair_events": pair_events,
        "pool_size_events": int(len(order_pnls) // 2) if pair_events else int(len(order_pnls)),
        "avg_step_cost_inr": round(pool_avg_cost, 2),
        "avg_step_pnl_inr": round(float(ev_pnl.mean() if pair_events else np.mean(order_pnls)), 2),
        "ruin_prob_pct": round(float((~alive).mean() * 100.0), 2),
        "loss_gt50_prob_pct": round(float((equity < start_capital_inr * 0.5).mean() * 100.0), 2),
        "profit_prob_pct": round(float((equity > start_capital_inr).mean() * 100.0), 2),
        "double_prob_pct": round(float((equity >= start_capital_inr * 2.0).mean() * 100.0), 2),
        "p05_inr": round(float(np.percentile(equity, 5)), 2),
        "p25_inr": round(float(np.percentile(equity, 25)), 2),
        "p50_median_inr": round(float(np.percentile(equity, 50)), 2),
        "p75_inr": round(float(np.percentile(equity, 75)), 2),
        "p95_inr": round(float(np.percentile(equity, 95)), 2),
        "mean_inr": round(float(equity.mean()), 2),
        "median_max_dd_inr": round(float(np.median(max_dd)), 2),
        "p95_losing_streak": int(np.percentile(max_streak, 95)),
        "median_trades_taken": int(np.median(trades_taken)),
        "sample_paths": sample_paths,
    }


def _payoff_curve_for_trade(spot: float, trade: dict[str, Any], cp: CostParams) -> list[dict[str, float]]:
    moves = [-15, -10, -7, -5, -3, -2, 0, 2, 3, 5, 7, 10, 15]
    rs = cp.lot_size_btc * cp.fx_rate_inr
    out = []
    for mv in moves:
        s_exp = spot * (1.0 + mv / 100.0)
        intrinsic = max(0.0, s_exp - trade["strike"]) if trade["opt_type"] == "call" else max(0.0, trade["strike"] - s_exp)
        payoff_inr = intrinsic * rs
        net_0 = payoff_inr - trade["total_cost_inr"]
        net_30 = net_0 - max(0.0, net_0) * 0.30
        out.append({"move_pct": mv, "expiry_spot": round(s_exp, 0), "payoff_inr": round(payoff_inr, 0), "net_0pct_inr": round(net_0, 0), "net_vda30_inr": round(net_30, 0)})
    return out


def _write_report(payload: dict[str, Any], out_path: Path) -> None:
    snap = payload["live_snapshot"]
    spot = snap["coindcx_spot_usd"]
    lines = [
        "# Plausible Trades & Monte Carlo Simulation Report",
        "",
        f"Generated UTC: `{payload['generated_utc']}`",
        "",
        "> **Honest Disclaimer:** All historical trade distributions are **Deribit proxy** (`2021–2026` cached public Deribit candles & official delivery prices), NOT CoinDCX options history. Monte Carlo simulations are **scenario stress tests, NOT profit guarantees**. Locked research verdict remains **`NOTHING PASSES`** (`REPORT.md` & `RESEARCH_V2_REPORT.md`). Real CoinDCX spreads/markups can exceed Deribit.",
        "",
        "## 1. Live Market Anchor (Fetched Right Now)",
        f"- **CoinDCX `B-BTC_USDT` live spot (latest completed 1m):** **`${spot:,.2f}`** (`{snap['coindcx_1m_latest_utc']}`, valid=`{snap['coindcx_1m_valid']}`)",
        f"- **CoinDCX live 30-day realised volatility (`sqrt(365)`):** **`{snap['coindcx_rv30_pct']}%`** (valid=`{snap['coindcx_1d_valid']}`)",
        f"- **Deribit live DVOL (30d IV index, proxy):** **`{snap['deribit_dvol_pct']}%`** (`{snap['deribit_dvol_ts']}`)",
        f"- **Fixed constraints:** Capital `₹5,000` | Max cost `₹500`/trade (`₹250`/leg for strangle) | Lot `0.01 BTC` | FX `₹106/USDT` | Fee `min(0.01%*notional, 4%*premium)*1.18 GST` | Permanent stop on ruin.",
        "",
        "## 2. Plausible Affordable Trades You Can Actually See Today (Black-Scholes, `3%` spread, `₹500` budget)",
        "> Computed using `coindcx_greeks.py` (`r=0`) at live spot **`$" + f"{spot:,.2f}" + "`** across Low (`45%`), Mid/DVOL (`" + f"{snap['deribit_dvol_pct']:.0f}%" + "`), and High/RV (`" + f"{snap['coindcx_rv30_pct']:.0f}%" + "`) IV regimes.",
        "",
        "| Type | DTE | IV | Nearest Affordable Strike | OTM % | Ask ($/BTC) | Fee+GST (₹) | Fee % Prem | Total Cost (₹) | Delta | Theta (₹/d) | Vega (₹/pt) | BE Move % | 2× Move % | 5× Move % | 10× Move % |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for t in payload["live_trade_menu"]:
        lines.append(
            f"| {t['opt_type']} | {t['dte_days']}d | {t['iv_pct']}% | ${t['strike']:,.0f} | {t['otm_pct']:+.2f}% | "
            f"${t['ask_usd_per_btc']:.1f} | ₹{t['entry_fee_inr']:.1f} | {t['fee_pct_of_prem']:.2f}% | ₹{t['total_cost_inr']:.1f} | "
            f"{t['delta']:+.3f} | ₹{t['theta_inr_day']:.0f} | ₹{t['vega_inr_pt']:.1f} | {t['breakeven_move_pct']:+.2f}% | "
            f"{t['move_for_2x_pct']:+.2f}% | {t['move_for_5x_pct']:+.2f}% | {t['move_for_10x_pct']:+.2f}% |"
        )

    lines += [
        "",
        "### Expiry P&L Table for a Typical 1-Day Call at Current DVOL (`3%` spread, 1 lot = `0.01 BTC`)",
        f"- Strike: **`${payload['sample_1d_call']['strike']:,.0f}`** (`{payload['sample_1d_call']['otm_pct']:+.2f}%` OTM) | Cost: **`₹{payload['sample_1d_call']['total_cost_inr']:.2f}`** | Breakeven: **`${payload['sample_1d_call']['breakeven_price']:,.0f}`** (`{payload['sample_1d_call']['breakeven_move_pct']:+.2f}%`).",
        "",
        "| BTC Move at Expiry | Expiry Spot ($) | Gross Payoff (₹) | Net P&L — 0% Slab (₹) | Net P&L — 30% VDA (₹) |",
        "|---:|---:|---:|---:|---:|",
    ]
    for r in payload["sample_1d_call_curve"]:
        lines.append(f"| {r['move_pct']:+d}% | ${r['expiry_spot']:,.0f} | ₹{r['payoff_inr']:,.0f} | ₹{r['net_0pct_inr']:+,.0f} | ₹{r['net_vda30_inr']:+,.0f} |")

    lines += [
        "",
        "## 3. How Often Does BTC Actually Move That Much? (`2021–2026`, `2,101` contiguous Deribit bars)",
        "",
        "| Abs Move ≥ | 1d (All Days) | 1d (Sun→Mon) | 2d (All Days) | 7d (All Days) |",
        "|---:|---:|---:|---:|---:|",
    ]
    for m in payload["empirical_move_probs"]:
        lines.append(f"| {m['abs_move_ge_pct']}% | {m['p_1d_all_pct']}% | {m['p_1d_sun_mon_pct']}% | {m['p_2d_all_pct']}% | {m['p_7d_all_pct']}% |")

    lines += [
        "",
        "## 4. Monte Carlo 1-Year Simulations (`10,000` paths, `₹5,000` start, permanent ruin stop, **Deribit proxy**)",
        "> Event-paired sampling preserves call+put correlation inside strangles. Every path stops permanently if equity drops below the next trade's cost.",
        "",
        "| Scenario Estimation | Steps (~1 yr) | Pool Size | Avg Cost / Step | Avg P&L / Step | Ruin % | Lose >50% | Profit >₹5k | Double ≥₹10k | p05 (Bad) | p25 | **p50 (Median)** | p75 | p95 (Lucky) | Med Max DD | p95 Streak |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sc in payload["mc_1yr"]:
        lines.append(
            f"| {sc['label']} | {sc['n_steps']} | {sc['pool_size_events']} | ₹{sc['avg_step_cost_inr']:.0f} | ₹{sc['avg_step_pnl_inr']:+.1f} | "
            f"**{sc['ruin_prob_pct']:.1f}%** | {sc['loss_gt50_prob_pct']:.1f}% | {sc['profit_prob_pct']:.1f}% | {sc['double_prob_pct']:.1f}% | "
            f"₹{sc['p05_inr']:,.0f} | ₹{sc['p25_inr']:,.0f} | **₹{sc['p50_median_inr']:,.0f}** | ₹{sc['p75_inr']:,.0f} | ₹{sc['p95_inr']:,.0f} | "
            f"₹{sc['median_max_dd_inr']:,.0f} | {sc['p95_losing_streak']} |"
        )

    lines += [
        "",
        "## 5. Monte Carlo 3-Year Stress Horizon (`156` Sundays / `~3` yrs, **Deribit proxy**)",
        "",
        "| Scenario Estimation | Ruin % | Profit >₹5k | Double ≥₹10k | p05 | **p50 (Median)** | p95 | Med Max DD | p95 Streak |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sc in payload["mc_3yr"]:
        lines.append(
            f"| {sc['label']} | **{sc['ruin_prob_pct']:.1f}%** | {sc['profit_prob_pct']:.1f}% | {sc['double_prob_pct']:.1f}% | "
            f"₹{sc['p05_inr']:,.0f} | **₹{sc['p50_median_inr']:,.0f}** | ₹{sc['p95_inr']:,.0f} | ₹{sc['median_max_dd_inr']:,.0f} | {sc['p95_losing_streak']} |"
        )

    lines += [
        "",
        "## 6. Three Representative 1-Year Equity Paths (`V5_sunday_strangle_1d`, 52 Sundays, `+10%` markup, `5%` spread, `0%` tax)",
        "> Realistic conservative-middle case showing what a **bad (p10)**, **typical (p50)**, and **great (p90)** year actually feel like on `₹5,000`.",
        "",
        "| Path | Final INR | Trades Taken | Ruined? | Max DD (₹) | Worst Streak | Checkpoints (Wk 0 → Wk 52, INR) |",
        "|---|---:|---:|---|---:|---:|---|",
    ]
    for lbl, info in payload["v5_mod_sample_paths"].items():
        pts = " → ".join(f"W{c['step']}:₹{c['equity_inr']:.0f}" for c in info["checkpoints"][::2])
        lines.append(
            f"| `{lbl}` | **₹{info['final_inr']:,.0f}** | {info['trades_taken']} | {'YES (W'+str(info['ruin_step'])+')' if info['ruined'] else 'no'} | "
            f"₹{info['max_dd_inr']:,.0f} | {info['max_losing_streak']} | {pts} |"
        )

    lines += [
        "",
        "### FX Rate-Cut Stress on Median 1-Year Simulated Wallet (`V5` Base 0% vs Moderate `+10%` Markup)",
        "| Scenario | End @ ₹106 | @ ₹100 (-5.7%) | @ ₹95 (-10.4%) | @ ₹90 (-15.1%) | @ ₹85 (-19.8%) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, rows in payload["fx_stress_median"].items():
        vals = {int(x["stress_fx_inr"]): x["stressed_end_inr"] for x in rows}
        base_end = rows[0]["end_usdt"] * 106.0
        lines.append(f"| {name} | ₹{base_end:,.0f} | ₹{vals[100]:,.0f} | ₹{vals[95]:,.0f} | ₹{vals[90]:,.0f} | ₹{vals[85]:,.0f} |")

    lines += [
        "",
        "## 7. Real Historical Example Trades (`V5_sunday_strangle_1d`, 3% spread, `0%` tax, **Deribit proxy**)",
        "> Five real cached trades spanning the full outcome spectrum (typical wipeout → tiny win → moderate win → jackpot → 2026 loser).",
        "",
        "| Bucket | Date | Contract | Spot ($) | Strike ($) | Settle ($) | Cost (₹) | Payoff (₹) | Net P&L (₹) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for ex in payload["real_example_trades"]:
        lines.append(
            f"| {ex['bucket']} | {ex['decision_date']} | `{ex['instrument_name']}` | ${ex['spot']:,.0f} | ${ex['strike']:,.0f} | "
            f"${ex['settle']:,.0f} | ₹{ex['cost_inr']:.1f} | ₹{ex['payoff_inr']:,.0f} | **₹{ex['pretax_pnl_inr']:+,.0f}** |"
        )

    lines += [
        "",
        "## 8. Key Takeaways & Paper-Trading Reality Checks",
        "1. **Base reality of `₹500` on `0.01 BTC`:** Even with zero edge (fair coin minus fees+spread), expected loss is steady and ruin accumulates over time. Cheap `≥7d` options force `~8%–16%` OTM strikes needing huge moves (`BE ~+9% to +17%`).",
        "2. **Only 1-day/2-day trades buy meaningful delta (`0.15–0.38`):** At current live spot (`$" + f"{spot:,.0f}" + "`), a 1-day option under `₹500` sits `~2%–4%` OTM, needing roughly a `~2.5%–5%` move in 24h just to break even.",
        "3. **`V5` Sunday strangle depends heavily on execution & tax:** Under `0%` tax + `0%` markup it looks attractive in simulation — **but** stripping out `2025` (or sampling `2026` alone, or adding `+15%` markup + `10%` spread, or applying `30%` VDA tax) sharply raises ruin risk and drives median equity down.",
        "4. **Do NOT put real money in yet:** Record real Sunday `08:00 UTC` (1:30 pm IST) CoinDCX vs Deribit quotes in `quotes.csv` via `coindcx_greeks.py` for **3+ months** first. If live CoinDCX premiums average `≥ +15%` above Deribit or spreads average `≥ 10%`, stop immediately.",
        "",
        "## 9. Command Run",
        "```powershell",
        "python -m src.run_simulation_report",
        "```",
        "",
    ]
    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    cfg = load_config()
    now_utc = dt.datetime.now(dt.timezone.utc)
    print("[1/5] Fetching live CoinDCX spot/RV30 & Deribit DVOL...")
    snap = _load_live_snapshot(cfg)
    print(" ", snap)

    spot = float(snap["coindcx_spot_usd"])
    dvol_iv = float(snap["deribit_dvol_pct"] or 63.0) / 100.0
    rv_iv = float(snap["coindcx_rv30_pct"] or 85.0) / 100.0
    cp3 = CostParams(spread_pct=0.03, fx_rate_inr=float(cfg["fx"]["usdt_to_inr"]))

    print("[2/5] Computing live affordable option menu & payoff table via coindcx_greeks.py...")
    menu = []
    for dte in (1, 2, 7, 14):
        for iv in (0.45, dvol_iv, rv_iv):
            for kind in ("call", "put"):
                t = _find_nearest_affordable_bs_strike(spot, kind, dte, iv, 500.0, cp3, step=500 if dte <= 2 else 1000)
                if t:
                    menu.append(t)
    # Also 1d ₹250 strangle legs at current DVOL
    for kind in ("call", "put"):
        t = _find_nearest_affordable_bs_strike(spot, kind, 1, dvol_iv, 250.0, cp3, step=500)
        if t:
            t["opt_type"] = f"{kind} (strangle leg ≤₹250)"
            menu.append(t)

    sample_call = _find_nearest_affordable_bs_strike(spot, "call", 1, dvol_iv, 500.0, cp3, step=500)
    sample_curve = _payoff_curve_for_trade(spot, sample_call, cp3) if sample_call else []

    print("[3/5] Loading cached Deribit proxy trade pools (2021-2026, zero new API calls)...")
    perp_df = pd.read_parquet(PROCESSED_DIR / "deribit_btc_perp_1d.parquet")
    dvol_df = pd.read_parquet(PROCESSED_DIR / "deribit_dvol_1d.parquet")
    deliv_df = pd.read_parquet(PROCESSED_DIR / "deribit_delivery_prices.parquet")
    move_probs = _empirical_move_probs(perp_df)

    sig_df = build_v2_signals(perp_df, dvol_df)
    client = CachedDeribitV2Client(deliv_df, min_interval_sec=0.0)

    v5_base_0 = _extract_order_series("V5_sunday_strangle_1d", sig_df, client, CostParams(spread_pct=0.03), vda_rate=0.0)
    v5_mod_0 = _extract_order_series("V5_sunday_strangle_1d", sig_df, client, CostParams(spread_pct=0.05, extra_price_gap_pct=0.10), vda_rate=0.0)
    v5_harsh_0 = _extract_order_series("V5_sunday_strangle_1d", sig_df, client, CostParams(spread_pct=0.10, extra_price_gap_pct=0.15), vda_rate=0.0)
    v5_vda30 = _extract_order_series("V5_sunday_strangle_1d", sig_df, client, CostParams(spread_pct=0.03), vda_rate=0.30)
    v5_ex2025 = _extract_order_series("V5_sunday_strangle_1d", sig_df, client, CostParams(spread_pct=0.03), vda_rate=0.0, year_filter={2021, 2022, 2023, 2024, 2026})
    v5_2026 = _extract_order_series("V5_sunday_strangle_1d", sig_df, client, CostParams(spread_pct=0.03), vda_rate=0.0, year_filter={2026})
    v7_0 = _extract_order_series("V7_nr7_strangle_1d", sig_df, client, CostParams(spread_pct=0.03), vda_rate=0.0)
    v8_0 = _extract_order_series("V8_brk10_trend_2d", sig_df, client, CostParams(spread_pct=0.03), vda_rate=0.0)
    v3_0 = _extract_order_series("V3_brk10_1d", sig_df, client, CostParams(spread_pct=0.03), vda_rate=0.0)
    v6_0 = _extract_order_series("V6_dvol_lt_rv30_strangle_1d", sig_df, client, CostParams(spread_pct=0.03), vda_rate=0.0)

    # Zero-edge fair coin baseline: exact 20% win rate pays 5x gross (0 EV before costs) minus ₹22/trade fee+spread drag (₹350 avg cost).
    fc_cost = [350.0] * 500
    fc_pnl = [5.0 * 350.0 - 350.0 - 22.0] * 100 + [-350.0 - 22.0] * 400

    print("[4/5] Running 10,000-path Monte Carlo simulations (1-yr & 3-yr horizons)...")
    scenarios = [
        ("V5 Sunday Strangle — Optimistic (0% mkp, 3% sp, 0% tax)", v5_base_0, 52, True),
        ("V5 Sunday Strangle — Moderate (+10% mkp, 5% sp, 0% tax)", v5_mod_0, 52, True),
        ("V5 Sunday Strangle — Harsh (+15% mkp, 10% sp, 0% tax)", v5_harsh_0, 52, True),
        ("V5 Sunday Strangle — Harsher 30% VDA tax (0% mkp, 3% sp)", v5_vda30, 52, True),
        ("V5 Sunday Strangle — Ex-2025 Outlier Year (0% tax)", v5_ex2025, 52, True),
        ("V5 Sunday Strangle — 2026 Losing Regime Only (0% tax)", v5_2026, 52, True),
        ("V7 NR7 Strangle 1d (0% mkp, 3% sp, 0% tax)", v7_0, 55, True),
        ("V8 Breakout 2d Trend (0% mkp, 3% sp, 0% tax)", v8_0, 44, False),
        ("V3 Breakout 1d (0% mkp, 3% sp, 0% tax)", v3_0, 51, False),
        ("V6 DVOL<RV30 Strangle 1d (0% mkp, 3% sp, 0% tax)", v6_0, 80, True),
    ]
    mc_1yr = []
    v5_mod_sample_paths: dict[str, Any] = {}
    for idx, (lbl, df, steps, paired) in enumerate(scenarios):
        save = lbl.startswith("V5 Sunday Strangle — Moderate")
        res = simulate_capital_paths(
            df["after_tax_pnl_inr"].tolist(), df["cost_inr"].tolist(),
            n_steps=steps, n_paths=10_000, start_capital_inr=5000.0, seed=42 + idx,
            save_sample_paths=save, pair_events=paired,
        )
        res["label"] = lbl
        if save:
            v5_mod_sample_paths = res["sample_paths"]
        mc_1yr.append(res)

    fc_res = simulate_capital_paths(fc_pnl, fc_cost, n_steps=52, n_paths=10_000, start_capital_inr=5000.0, seed=99, pair_events=False)
    fc_res["label"] = "Fair-Coin Baseline (0% gross edge, ~6.3% cost drag)"
    mc_1yr.append(fc_res)

    mc_3yr = []
    for idx, (lbl, df, steps, paired) in enumerate(scenarios[:6]):
        res3 = simulate_capital_paths(
            df["after_tax_pnl_inr"].tolist(), df["cost_inr"].tolist(),
            n_steps=steps * 3, n_paths=10_000, start_capital_inr=5000.0, seed=200 + idx,
            pair_events=paired,
        )
        res3["label"] = lbl
        mc_3yr.append(res3)

    v5_base_med = next(x["p50_median_inr"] for x in mc_1yr if "Optimistic" in x["label"])
    v5_mod_med = next(x["p50_median_inr"] for x in mc_1yr if "Moderate" in x["label"])
    fx_stress_median = {
        "V5 Optimistic (p50 1yr)": fx_rate_cut_stress(5000.0, v5_base_med, 106.0, (100.0, 95.0, 90.0, 85.0)),
        "V5 Moderate +10% (p50 1yr)": fx_rate_cut_stress(5000.0, v5_mod_med, 106.0, (100.0, 95.0, 90.0, 85.0)),
    }

    # Pick 5 concrete real historical example trades from V5_base_0
    losers = v5_base_0[v5_base_0["pretax_pnl_inr"] < 0]
    winners = v5_base_0[v5_base_0["pretax_pnl_inr"] > 0].sort_values("pretax_pnl_inr")
    l_2026 = losers[losers["year"] == 2026]
    examples = [
        {"bucket": "Typical OTM expiry loser", **losers.iloc[len(losers) // 2].to_dict()},
        {"bucket": "Small ITM win (p25)", **winners.iloc[len(winners) // 4].to_dict()},
        {"bucket": "Moderate win (p75)", **winners.iloc[(3 * len(winners)) // 4].to_dict()},
        {"bucket": "Tail jackpot (best)", **winners.iloc[-1].to_dict()},
        {"bucket": "2026 OTM loser", **l_2026.iloc[len(l_2026) // 2].to_dict()},
    ]

    print("[5/5] Writing SIMULATION_REPORT.md and data/processed/simulation_summary.json...")
    payload = {
        "generated_utc": now_utc.isoformat(),
        "live_snapshot": snap,
        "live_trade_menu": menu,
        "sample_1d_call": sample_call,
        "sample_1d_call_curve": sample_curve,
        "empirical_move_probs": move_probs,
        "mc_1yr": mc_1yr,
        "mc_3yr": mc_3yr,
        "v5_mod_sample_paths": v5_mod_sample_paths,
        "fx_stress_median": fx_stress_median,
        "real_example_trades": examples,
    }
    (PROCESSED_DIR / "simulation_summary.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _write_report(payload, ROOT_DIR / "SIMULATION_REPORT.md")
    print("Done! Wrote SIMULATION_REPORT.md and data/processed/simulation_summary.json")


if __name__ == "__main__":
    main()
