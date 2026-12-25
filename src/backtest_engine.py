"""Backtest engine for CoinDCX BTC long-only option ideas (E1, E2, E3, E4).

Enforces:
- Hard long-only rule (buy calls and puts only; no shorting, futures, or leverage).
- Whole 0.01 BTC lots, ₹500 max premium+fees per trade (combined for E3), ₹5,000 capital.
- Never average down or size up after a loss. Stop permanently when capital is gone.
- Strict anti-look-ahead assertions: fill_utc >= decision_utc and expiry_utc > fill_utc.
- Untouched 30% OOS holdout guard: raises HoldoutViolationError unless allow_oos=True.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

import pandas as pd

from src.costs import (
    CostParams,
    apply_taxes,
    compute_leg_entry_inr,
    compute_leg_settlement_inr,
    fx_rate_cut_stress,
)
from src.signals import LookAheadError, first_friday_min_dte
from src.stats import evaluate_pass_criteria
from src.strike_selector import OptionDataProvider, OptionQuoteFill


class HoldoutViolationError(RuntimeError):
    """Raised when a backtest tries to touch the locked 30% out-of-sample holdout unexpectedly."""


@dataclass(frozen=True)
class BacktestConfig:
    strategy_id: str                 # "E1" | "E2" | "E3" | "E4_E1" | "E4_E2" | "E4_E3"
    start_capital_inr: float = 5000.0
    max_trade_cost_inr: float = 500.0
    min_dte_days: int = 7
    min_entry_day_volume_btc: float = 0.1
    slab_rate_pct: float = 0.30
    vda_rate_pct: float = 0.30
    include_cess: bool = False
    cess_pct: float = 0.04
    stress_rates_inr: tuple[float, ...] = (100.0, 95.0, 90.0, 85.0)
    oos_start_utc: str = "2025-04-02"
    allow_oos: bool = False
    bootstrap_resamples: int = 10_000
    bootstrap_seed: int = 42
    ruin_sim_paths: int = 10_000
    ruin_sim_seed: int = 42


def _make_order_record(
    strategy_id: str,
    event_id: int,
    decision_utc: dt.datetime,
    fill: OptionQuoteFill,
    entry: dict[str, float],
    settle: dict[str, float],
    vda_rate_eff: float,
    macro_events: str | None = None,
) -> dict[str, Any]:
    if fill.fill_utc < decision_utc:
        raise LookAheadError(f"Fill {fill.fill_utc} precedes signal decision {decision_utc}")
    if fill.expiry_utc <= fill.fill_utc:
        raise LookAheadError(f"Expiry {fill.expiry_utc} does not follow fill {fill.fill_utc}")

    pretax_pnl = settle["pretax_pnl_inr"]
    order_vda_tax = max(0.0, pretax_pnl) * vda_rate_eff
    return {
        "proxy_label": "Deribit proxy",
        "strategy_id": strategy_id,
        "event_id": event_id,
        "decision_utc": decision_utc,
        "fill_utc": fill.fill_utc,
        "fill_source": fill.fill_source,
        "expiry_utc": fill.expiry_utc,
        "dte_days_at_fill": (fill.expiry_utc - fill.fill_utc).total_seconds() / 86_400.0,
        "instrument_name": fill.instrument_name,
        "opt_type": fill.opt_type,
        "strike": fill.strike,
        "spot_at_entry_usd": fill.spot_at_entry_usd,
        "settlement_spot_usd": fill.settlement_spot_usd,
        "entry_day_volume_btc": fill.entry_day_volume_btc,
        "mid_price_btc": fill.mid_price_btc,
        "mid_price_usd_per_btc": fill.mid_price_usd_per_btc,
        "fill_price_usd_per_btc": entry["fill_price_usd_per_btc"],
        "premium_inr": entry["premium_inr"],
        "entry_fee_inr": entry["entry_fee_inr"],
        "total_cost_inr": entry["total_cost_inr"],
        "payoff_inr": settle["payoff_inr"],
        "delivery_fee_inr": settle["delivery_fee_inr"],
        "pretax_pnl_inr": pretax_pnl,
        "vda_tax_inr": order_vda_tax,
        "after_vda_pnl_inr": pretax_pnl - order_vda_tax,
        "iv": fill.iv,
        "delta": fill.delta,
        "gamma": fill.gamma,
        "theta_usd_per_day": fill.theta_usd_per_day,
        "vega_usd_per_pt": fill.vega_usd_per_pt,
        "macro_events": macro_events,
    }


def _select_e3_pair(
    provider: OptionDataProvider,
    decision_utc: dt.datetime,
    spot_usd: float,
    expiry_date: dt.date,
    budget_inr: float,
    cost_params: CostParams,
    dvol_pct: float | None,
    min_volume_btc: float,
) -> tuple[OptionQuoteFill, OptionQuoteFill] | None:
    """Select (call, put) pair with combined entry cost <= budget_inr (two separate orders)."""
    half_budget = budget_inr / 2.0
    call_fill = provider.select_affordable_strike(
        decision_utc, spot_usd, "call", expiry_date, half_budget, cost_params, dvol_pct, min_volume_btc
    )
    put_fill = provider.select_affordable_strike(
        decision_utc, spot_usd, "put", expiry_date, half_budget, cost_params, dvol_pct, min_volume_btc
    )
    if call_fill is None or put_fill is None:
        return None
    c_cost = compute_leg_entry_inr(call_fill.mid_price_usd_per_btc, spot_usd, cost_params)["total_cost_inr"]
    p_cost = compute_leg_entry_inr(put_fill.mid_price_usd_per_btc, spot_usd, cost_params)["total_cost_inr"]
    if c_cost + p_cost > budget_inr:
        return None
    return call_fill, put_fill


def run_backtest(
    signals_df: pd.DataFrame,
    provider: OptionDataProvider,
    bt_cfg: BacktestConfig,
    cost_params: CostParams,
) -> dict[str, Any]:
    """Execute one strategy configuration with strict capital, cost, tax, and anti-look-ahead rules."""
    valid_strats = {"E1", "E2", "E3", "E4_E1", "E4_E2", "E4_E3"}
    if bt_cfg.strategy_id not in valid_strats:
        raise ValueError(f"Unsupported strategy_id: {bt_cfg.strategy_id}")

    df = signals_df.sort_values("decision_utc").reset_index(drop=True)
    oos_cutoff = dt.datetime.strptime(bt_cfg.oos_start_utc, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    if not bt_cfg.allow_oos and not df.empty:
        max_dec = pd.to_datetime(df["decision_utc"].max(), utc=True).to_pydatetime()
        if max_dec >= oos_cutoff:
            raise HoldoutViolationError(
                f"Holdout guard triggered: signals contain {max_dec.date()} >= OOS start {oos_cutoff.date()}. "
                "Pass allow_oos=True only for frozen out-of-sample evaluation."
            )

    eff_vda = bt_cfg.vda_rate_pct * ((1.0 + bt_cfg.cess_pct) if bt_cfg.include_cess else 1.0)
    orders: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    # Track actual capital-constrained equity (stop permanently once capital cannot fund the trade!).
    equity_vda = bt_cfg.start_capital_inr
    stopped_due_to_ruin = False
    ruin_utc: dt.datetime | None = None
    event_id = 0
    # Pending cash settlements queue: release proceeds only on expiry_utc <= decision_utc (realistic capital lockup!).
    # Wait: track free cash + open positions separately so capital cannot be double-spent across overlapping weeklies!
    pending_settlements: list[tuple[dt.datetime, float]] = []

    def _settle_matured(as_of: dt.datetime) -> None:
        nonlocal equity_vda, pending_settlements
        still_open: list[tuple[dt.datetime, float]] = []
        for exp_dt, payout_after_vda in pending_settlements:
            if exp_dt <= as_of:
                equity_vda += payout_after_vda
            else:
                still_open.append((exp_dt, payout_after_vda))
        pending_settlements = still_open

    for row in df.itertuples(index=False):
        decision_utc = pd.to_datetime(row.decision_utc, utc=True).to_pydatetime()
        _settle_matured(decision_utc)
        spot_usd = float(row.close)
        dvol_pct = None if pd.isna(row.dvol_prior_close_pct) else float(row.dvol_prior_close_pct)

        # Determine if strategy fires on this bar
        is_strangle = bt_cfg.strategy_id in ("E3", "E4_E3")
        direction: str | None = None
        macro_events: str | None = None
        if bt_cfg.strategy_id in ("E1", "E4_E1"):
            direction = row.e1_dir if pd.notna(row.e1_dir) else None
            if direction is None:
                continue
        elif bt_cfg.strategy_id in ("E2", "E4_E2"):
            direction = row.e2_dir if pd.notna(row.e2_dir) else None
            if direction is None:
                continue
        elif bt_cfg.strategy_id == "E3":
            if not bool(row.e3_signal):
                continue
            macro_events = row.e3_macro_events
        elif bt_cfg.strategy_id == "E4_E3":
            if not bool(row.e4_e3_signal):
                continue
            macro_events = row.e4_e3_macro_events

        # Determine expiry
        if bt_cfg.strategy_id.startswith("E4_"):
            expiry_date = decision_utc.date() + dt.timedelta(days=1)
        else:
            expiry_date = first_friday_min_dte(decision_utc, float(bt_cfg.min_dte_days))

        # Check permanent ruin stop (account cash + pending settlements = total equity)
        if stopped_due_to_ruin:
            skipped.append({"decision_utc": decision_utc.isoformat(), "reason": "stopped_after_ruin"})
            continue

        event_id += 1
        if is_strangle:
            pair = _select_e3_pair(
                provider,
                decision_utc,
                spot_usd,
                expiry_date,
                bt_cfg.max_trade_cost_inr,
                cost_params,
                dvol_pct,
                bt_cfg.min_entry_day_volume_btc,
            )
            if pair is None:
                skipped.append({"decision_utc": decision_utc.isoformat(), "reason": "no_liquid_affordable_strangle"})
                continue
            c_fill, p_fill = pair
            c_entry = compute_leg_entry_inr(c_fill.mid_price_usd_per_btc, spot_usd, cost_params)
            p_entry = compute_leg_entry_inr(p_fill.mid_price_usd_per_btc, spot_usd, cost_params)
            total_req = c_entry["total_cost_inr"] + p_entry["total_cost_inr"]
            if total_req > bt_cfg.max_trade_cost_inr:
                skipped.append({"decision_utc": decision_utc.isoformat(), "reason": "exceeds_500_budget"})
                continue
            if total_req > equity_vda:
                if not pending_settlements:
                    stopped_due_to_ruin = True
                    ruin_utc = decision_utc
                skipped.append({"decision_utc": decision_utc.isoformat(), "reason": "insufficient_free_cash"})
                continue
            c_settle = compute_leg_settlement_inr("call", c_fill.strike, c_fill.settlement_spot_usd, c_entry, cost_params)
            p_settle = compute_leg_settlement_inr("put", p_fill.strike, p_fill.settlement_spot_usd, p_entry, cost_params)
            c_rec = _make_order_record(bt_cfg.strategy_id, event_id, decision_utc, c_fill, c_entry, c_settle, eff_vda, macro_events)
            p_rec = _make_order_record(bt_cfg.strategy_id, event_id, decision_utc, p_fill, p_entry, p_settle, eff_vda, macro_events)
            orders.extend([c_rec, p_rec])
            # Reserve cost now; receive payoff minus VDA tax on expiry.
            equity_vda -= total_req
            pending_settlements.append((c_fill.expiry_utc, c_settle["payoff_inr"] - c_settle["delivery_fee_inr"] - c_rec["vda_tax_inr"]))
            pending_settlements.append((p_fill.expiry_utc, p_settle["payoff_inr"] - p_settle["delivery_fee_inr"] - p_rec["vda_tax_inr"]))
        else:
            assert direction is not None
            fill = provider.select_affordable_strike(
                decision_utc,
                spot_usd,
                direction,
                expiry_date,
                bt_cfg.max_trade_cost_inr,
                cost_params,
                dvol_pct,
                bt_cfg.min_entry_day_volume_btc,
            )
            if fill is None:
                skipped.append({"decision_utc": decision_utc.isoformat(), "reason": "no_liquid_affordable_strike"})
                continue
            entry = compute_leg_entry_inr(fill.mid_price_usd_per_btc, spot_usd, cost_params)
            total_req = entry["total_cost_inr"]
            if total_req > bt_cfg.max_trade_cost_inr:
                skipped.append({"decision_utc": decision_utc.isoformat(), "reason": "exceeds_500_budget"})
                continue
            if total_req > equity_vda:
                if not pending_settlements:
                    stopped_due_to_ruin = True
                    ruin_utc = decision_utc
                skipped.append({"decision_utc": decision_utc.isoformat(), "reason": "insufficient_free_cash"})
                continue
            settle = compute_leg_settlement_inr(fill.opt_type, fill.strike, fill.settlement_spot_usd, entry, cost_params)
            rec = _make_order_record(bt_cfg.strategy_id, event_id, decision_utc, fill, entry, settle, eff_vda, macro_events)
            orders.append(rec)
            equity_vda -= total_req
            pending_settlements.append((fill.expiry_utc, settle["payoff_inr"] - settle["delivery_fee_inr"] - rec["vda_tax_inr"]))

    # Settle remaining open positions at end of backtest window
    if pending_settlements:
        far_future = max(x[0] for x in pending_settlements) + dt.timedelta(seconds=1)
        _settle_matured(far_future)

    orders_df = pd.DataFrame(orders)
    if orders_df.empty:
        tax_res = apply_taxes([], [], bt_cfg.slab_rate_pct, bt_cfg.vda_rate_pct, bt_cfg.include_cess, bt_cfg.cess_pct)
        stats = evaluate_pass_criteria(
            [],
            start_capital_inr=bt_cfg.start_capital_inr,
            bootstrap_resamples=bt_cfg.bootstrap_resamples,
            bootstrap_seed=bt_cfg.bootstrap_seed,
            ruin_sim_paths=bt_cfg.ruin_sim_paths,
            ruin_sim_seed=bt_cfg.ruin_sim_seed,
        )
        end_vda_inr = bt_cfg.start_capital_inr
    else:
        tax_res = apply_taxes(
            orders_df["pretax_pnl_inr"].tolist(),
            orders_df["expiry_utc"].tolist(),
            slab_rate_pct=bt_cfg.slab_rate_pct,
            vda_rate_pct=bt_cfg.vda_rate_pct,
            include_cess=bt_cfg.include_cess,
            cess_pct=bt_cfg.cess_pct,
        )
        # Pass criteria evaluated on after-harsher-tax per-order PnL (matches locked PASS_CRITERIA.md)
        stats = evaluate_pass_criteria(
            tax_res["after_vda_per_order_inr"],
            start_capital_inr=bt_cfg.start_capital_inr,
            bootstrap_resamples=bt_cfg.bootstrap_resamples,
            bootstrap_seed=bt_cfg.bootstrap_seed,
            ruin_sim_paths=bt_cfg.ruin_sim_paths,
            ruin_sim_seed=bt_cfg.ruin_sim_seed,
        )
        end_vda_inr = equity_vda

    # Also compute trade-level (event-level) summary for E3 transparency
    event_vda_after_tax = None
    if not orders_df.empty and bt_cfg.strategy_id in ("E3", "E4_E3"):
        ev_pre = orders_df.groupby("event_id")["pretax_pnl_inr"].sum()
        ev_after_vda = ev_pre - ev_pre.clip(lower=0.0) * eff_vda
        event_vda_after_tax = round(float(ev_after_vda.sum()), 2)

    fx_stress = fx_rate_cut_stress(
        start_inr=bt_cfg.start_capital_inr,
        end_inr_at_entry_fx=end_vda_inr,
        entry_fx_inr=cost_params.fx_rate_inr,
        stress_rates_inr=bt_cfg.stress_rates_inr,
    )

    return {
        "proxy_label": "Deribit proxy",
        "strategy_id": bt_cfg.strategy_id,
        "spread_pct": cost_params.spread_pct,
        "orders_count": len(orders),
        "skipped_count": len(skipped),
        "stopped_due_to_ruin": stopped_due_to_ruin,
        "ruin_utc": ruin_utc.isoformat() if ruin_utc else None,
        "ending_equity_after_vda_inr": round(end_vda_inr, 2),
        "event_level_after_vda_inr": event_vda_after_tax,
        "taxes": tax_res,
        "pass_evaluation": stats,
        "fx_stress": fx_stress,
        "orders_df": orders_df,
        "skipped": skipped,
    }
