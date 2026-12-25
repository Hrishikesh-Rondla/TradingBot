"""Deliverable 3 runner: execute locked in-sample and one-shot out-of-sample backtests (Deribit proxy) and write REPORT.md."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pandas as pd
import requests

from src.backtest_engine import BacktestConfig, run_backtest
from src.config import PROCESSED_DIR, ROOT_DIR, load_config
from src.costs import CostParams
from src.signals import build_signal_table
from src.stats import evaluate_pass_criteria
from src.strike_selector import DeribitProxyOptionProvider

STRATEGIES = ["E1", "E2", "E3", "E4_E1", "E4_E2", "E4_E3"]
SPREADS = [0.01, 0.03, 0.05]


def _compact_result(res: dict[str, Any], slab_eval: dict[str, Any], orders_df: pd.DataFrame) -> dict[str, Any]:
    tx = res["taxes"]
    pe = res["pass_evaluation"]
    avg_mny = None
    avg_dte = None
    avg_iv = None
    win_cnt = 0
    fill_sources: dict[str, int] = {}
    if not orders_df.empty:
        avg_mny = round(float(((orders_df["strike"] / orders_df["spot_at_entry_usd"] - 1.0).abs() * 100.0).mean()), 2)
        avg_dte = round(float(orders_df["dte_days_at_fill"].mean()), 2)
        valid_iv = orders_df["iv"].dropna()
        avg_iv = round(float(valid_iv.mean() * 100.0), 2) if not valid_iv.empty else None
        win_cnt = int((orders_df["pretax_pnl_inr"] > 0.0).sum())
        fill_sources = {str(k): int(v) for k, v in orders_df["fill_source"].value_counts().to_dict().items()}

    return {
        "proxy_label": "Deribit proxy",
        "strategy_id": res["strategy_id"],
        "spread_pct": res["spread_pct"],
        "orders_count": res["orders_count"],
        "winning_orders_pretax": win_cnt,
        "skipped_count": res["skipped_count"],
        "skip_reasons": pd.Series([s["reason"] for s in res["skipped"]]).value_counts().to_dict() if res["skipped"] else {},
        "stopped_due_to_ruin": res["stopped_due_to_ruin"],
        "ruin_utc": res["ruin_utc"],
        "fill_sources": fill_sources,
        "avg_abs_moneyness_pct": avg_mny,
        "avg_dte_days": avg_dte,
        "avg_iv_pct": avg_iv,
        "total_entry_cost_inr": round(float(orders_df["total_cost_inr"].sum()), 2) if not orders_df.empty else 0.0,
        "total_entry_fee_inr": round(float(orders_df["entry_fee_inr"].sum()), 2) if not orders_df.empty else 0.0,
        "total_delivery_fee_inr": round(float(orders_df["delivery_fee_inr"].sum()), 2) if not orders_df.empty else 0.0,
        "pretax_profit_inr": round(float(tx["pretax_total_inr"]), 2),
        "slab_0pct_tax_inr": round(float(tx["slab_tax_total_inr"]), 2),
        "after_slab_0pct_profit_inr": round(float(tx["after_slab_total_inr"]), 2),
        "vda_30pct_tax_inr": round(float(tx["vda_tax_total_inr"]), 2),
        "after_vda_30pct_profit_inr": round(float(tx["after_vda_total_inr"]), 2),
        "event_level_after_vda_inr": res["event_level_after_vda_inr"],
        "ending_equity_after_vda_inr": res["ending_equity_after_vda_inr"],
        "ending_equity_after_slab0_inr": round(5000.0 + float(tx["after_slab_total_inr"]), 2),
        "vda_pass_eval": pe,
        "slab0_pass_eval": slab_eval,
        "fx_stress_from_slab0": [],  # populated by caller where needed
        "fx_stress_from_vda": res["fx_stress"],
    }


def _fmt_num(x: Any, suffix: str = "") -> str:
    if x is None:
        return "n/a"
    return f"{x}{suffix}"


def _write_report(payload: dict[str, Any], out_path: Path) -> None:
    oos_primary = payload["oos_capital_constrained"]
    is_primary = payload["is_capital_constrained"]
    oos_uncon = payload["oos_unconstrained_diag"]
    sens = payload["oos_sensitivities_3pct"]
    any_vda_pass = any(r["vda_pass_eval"]["PASSED"] for r in oos_primary)
    any_slab0_pass = any(r["slab0_pass_eval"]["PASSED"] for r in oos_primary)
    vda_winners = [f"{r['strategy_id']}@{int(r['spread_pct']*100)}%" for r in oos_primary if r["vda_pass_eval"]["PASSED"]]
    slab0_winners = [f"{r['strategy_id']}@{int(r['spread_pct']*100)}%" for r in oos_primary if r["slab0_pass_eval"]["PASSED"]]

    lines: list[str] = [
        "# Deliverable 3 — Backtest Report & Verdict (**Deribit proxy**)",
        "",
        f"Generated UTC: `{payload['generated_utc']}`",
        "",
        "> **IMPORTANT LABEL:** Every option price, fill, IV, Greek, and profit figure in this report is a **Deribit proxy** (free public Deribit historical candles & delivery prices), **not** CoinDCX options history. CoinDCX has no documented options API or historical option feed, and its `B-BTC_USDT` 1d history has 373 missing days (incl. `2025-07-17` → `2026-06-09`). Live CoinDCX-vs-Deribit spreads, pricing gaps, and INR/USDT conversion can make real results worse.",
        "",
        "## 1. Verdict",
        f"- **Locked harsher-tax gate (`PASS_CRITERIA.md`, commit `35e437c`, 30% crypto tax, no loss set-off, OOS, ₹5,000 capital cap):** **`{'PASS: ' + ', '.join(vda_winners) if any_vda_pass else 'NOTHING PASSES'}`**",
        f"- **User student-slab business-income view (`0%` tax, OOS, ₹5,000 capital cap, informational — does not loosen locked criteria):** **`{'PASS: ' + ', '.join(slab0_winners) if any_slab0_pass else 'NOTHING PASSES'}`**",
        "- Note on taxes: Options were evaluated with **0% slab-rate business income** (per your student status) **and** **30% crypto tax with no loss set-off** (locked harsher tax case). Confirm with a qualified CA whether CoinDCX BTC options are taxable as business income or Section 115BBH VDAs before trading real money.",
        "",
        "## 2. Test Setup & Splits (**Deribit proxy**)",
        f"- Contiguous underlying: Deribit `BTC-PERPETUAL` 1d (`08:00 UTC` close, `0` gaps) + `DVOL` 1d (`00:00 UTC` close, strictly 8h before decision time) + official `delivery_prices` (`btc_usd`) + `reference/macro_events.csv` (48 FOMC + 71 CPI).",
        f"- In-sample (70%): `{payload['in_sample_window']}`",
        f"- **Out-of-sample holdout (30%, run once after rules/engine frozen):** `{payload['oos_window']}`",
        "- Capital: `₹5,000` start, max `₹500`/trade (incl. entry fee + 18% GST + half-spread; combined for E3), whole `0.01 BTC` lots, `₹106/USDT`, ignore temporary `₹0` fee offers, never average down or size up after a loss, stop permanently on ruin.",
        "- Entry fee (per order): `min(0.01% * notional, 4% * premium) * 1.18 GST`.",
        "- Liquidity filter: entry-day volume `>= 0.1 BTC`, fill at next available `60m_open` (or `1d_open` fallback) strictly `>= decision_utc`.",
        "",
        "## 3. Out-of-Sample Results — Capital-Constrained (`₹5,000` cap, **Deribit proxy**)",
        "",
        "| Strategy | Spread | Orders (Wins) | Skips | Ruined? | Avg \\|Mny\\| % | Avg DTE | Avg IV % | Entry Fees (₹) | Business 0% Net (₹) | 0% Slab Boot95 LB (₹) | 0% Slab ex-Top5 (₹) | 0% Streak | VDA 30% Net (₹) | VDA Boot95 LB (₹) | VDA ex-Top5 (₹) | VDA Streak | Ruin Prob (≤₹0 / <₹500) | Locked Gate |",
        "|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for r in oos_primary:
        vp = r["vda_pass_eval"]
        sp = r["slab0_pass_eval"]
        ruin_s = f"{vp['ruin_sim']['prob_hit_zero']*100:.1f}% / {vp['ruin_sim']['prob_below_min_trade']*100:.1f}%"
        lines.append(
            f"| `{r['strategy_id']}` | {int(r['spread_pct']*100)}% | {r['orders_count']} ({r['winning_orders_pretax']}) | {r['skipped_count']} | "
            f"{'YES' if r['stopped_due_to_ruin'] else 'no'} | {_fmt_num(r['avg_abs_moneyness_pct'])} | {_fmt_num(r['avg_dte_days'])} | {_fmt_num(r['avg_iv_pct'])} | "
            f"{r['total_entry_fee_inr']:.2f} | **{r['after_slab_0pct_profit_inr']:.2f}** | {_fmt_num(sp['bootstrap_ci95_low_inr'])} | {sp['profit_without_top5_inr']:.2f} | {sp['longest_losing_streak']} | "
            f"{r['after_vda_30pct_profit_inr']:.2f} | {_fmt_num(vp['bootstrap_ci95_low_inr'])} | {vp['profit_without_top5_inr']:.2f} | {vp['longest_losing_streak']} | {ruin_s} | {'PASS' if vp['PASSED'] else 'FAIL'} |"
        )

    lines += [
        "",
        "### Out-of-Sample Gate Breakdown (3% spread benchmark, **Deribit proxy**)",
        "| Strategy | Orders ≥ 100? | VDA 30% Boot95 LB > ₹0? | VDA 30% ex-Top5 > ₹0? | Slab 0% Boot95 LB > ₹0? | Slab 0% ex-Top5 > ₹0? | Fill Sources | Skip Reasons |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in oos_primary:
        if abs(r["spread_pct"] - 0.03) > 1e-6:
            continue
        vc = r["vda_pass_eval"]["checks"]
        sc = r["slab0_pass_eval"]["checks"]
        lines.append(
            f"| `{r['strategy_id']}` | {vc['min_100_trades']} ({r['orders_count']}) | {vc['bootstrap_95_lb_gt_0']} ({r['vda_pass_eval']['bootstrap_ci95_low_inr']}) | {vc['profitable_without_top5']} ({r['vda_pass_eval']['profit_without_top5_inr']}) | "
            f"{sc['bootstrap_95_lb_gt_0']} ({r['slab0_pass_eval']['bootstrap_ci95_low_inr']}) | {sc['profitable_without_top5']} ({r['slab0_pass_eval']['profit_without_top5_inr']}) | `{r['fill_sources']}` | `{r['skip_reasons']}` |"
        )

    lines += [
        "",
        "## 4. Diagnostic — Unconstrained Capital OOS (ignores `₹5,000` ruin cap, 3% spread, **Deribit proxy**)",
        "> Shown solely to inspect failure modes when `₹5,000` runs out early; **never** used to pass a strategy.",
        "",
        "| Strategy | Orders (Wins) | Skips | Total Cost (₹) | Business 0% Net (₹) | 0% Avg/Order (₹) | 0% Boot95 LB (₹) | 0% ex-Top5 (₹) | VDA 30% Net (₹) | VDA Boot95 LB (₹) | Longest Streak |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in oos_uncon:
        vp = r["vda_pass_eval"]
        sp = r["slab0_pass_eval"]
        lines.append(
            f"| `{r['strategy_id']}` | {r['orders_count']} ({r['winning_orders_pretax']}) | {r['skipped_count']} | {r['total_entry_cost_inr']:.2f} | "
            f"{r['after_slab_0pct_profit_inr']:.2f} | {_fmt_num(sp['avg_profit_inr'])} | {_fmt_num(sp['bootstrap_ci95_low_inr'])} | {sp['profit_without_top5_inr']:.2f} | "
            f"{r['after_vda_30pct_profit_inr']:.2f} | {_fmt_num(vp['bootstrap_ci95_low_inr'])} | {vp['longest_losing_streak']} |"
        )

    lines += [
        "",
        "## 5. In-Sample Reference (`2021-03-24` → `2025-04-01`, 3% spread, `₹5,000` cap, **Deribit proxy**)",
        "",
        "| Strategy | Orders (Wins) | Skips | Ruined? | Avg \\|Mny\\| % | Business 0% Net (₹) | 0% Boot95 LB (₹) | 0% ex-Top5 (₹) | VDA 30% Net (₹) | VDA Boot95 LB (₹) | Longest Streak |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in is_primary:
        vp = r["vda_pass_eval"]
        sp = r["slab0_pass_eval"]
        lines.append(
            f"| `{r['strategy_id']}` | {r['orders_count']} ({r['winning_orders_pretax']}) | {r['skipped_count']} | {'YES' if r['stopped_due_to_ruin'] else 'no'} | "
            f"{_fmt_num(r['avg_abs_moneyness_pct'])} | {r['after_slab_0pct_profit_inr']:.2f} | {_fmt_num(sp['bootstrap_ci95_low_inr'])} | {sp['profit_without_top5_inr']:.2f} | "
            f"{r['after_vda_30pct_profit_inr']:.2f} | {_fmt_num(vp['bootstrap_ci95_low_inr'])} | {vp['longest_losing_streak']} |"
        )

    lines += [
        "",
        "## 6. Sensitivity Checks (OOS, 3% spread, `₹5,000` cap, **Deribit proxy**)",
        "",
        "| Strategy | Base Business 0% (₹) | GST-Incl 4% Cap (₹) | +ITM Delivery Fee (₹) | Base VDA 30% (₹) | VDA 31.2% incl. Cess (₹) | E3 Event-Level VDA 30% (₹) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for s in sens:
        lines.append(
            f"| `{s['strategy_id']}` | {s['base_slab0_inr']:.2f} | {s['gst_incl_cap_slab0_inr']:.2f} | {s['with_delivery_fee_slab0_inr']:.2f} | "
            f"{s['base_vda30_inr']:.2f} | {s['vda_312_cess_inr']:.2f} | {_fmt_num(s['event_level_vda30_inr'])} |"
        )

    lines += [
        "",
        "### FX Rate-Cut Stress (Ending Wallet Revalued from `₹106/USDT`, OOS 3% spread, Business 0% view)",
        "| Strategy | End INR @ ₹106 | @ ₹100 (-5.7%) | @ ₹95 (-10.4%) | @ ₹90 (-15.1%) | @ ₹85 (-19.8%) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in oos_primary:
        if abs(r["spread_pct"] - 0.03) > 1e-6:
            continue
        end_s0 = r["ending_equity_after_slab0_inr"]
        fx_vals = {int(x["stress_fx_inr"]): x["stressed_end_inr"] for x in r["fx_stress_from_slab0"]}
        lines.append(
            f"| `{r['strategy_id']}` | ₹{end_s0:.2f} | ₹{fx_vals[100]:.2f} | ₹{fx_vals[95]:.2f} | ₹{fx_vals[90]:.2f} | ₹{fx_vals[85]:.2f} |"
        )

    lines += [
        "",
        "## 7. Failures, Structural Bottlenecks & Limitations",
        "1. **Proxy limitation (`Deribit proxy`):** Deribit options are inverse BTC-margined; CoinDCX options are USDT-margined / INR-converted with CoinDCX's own spreads, liquidity, and strike availability. Live paper-trading quotes have not yet measured the real price gap.",
        "2. **Small-budget deep-OTM constraint:** `₹500` total cost on a `0.01 BTC` lot at `₹106/USDT` caps the option price at `~$450/BTC` (gross `$471.70/BTC`; `$235.85/BTC` per leg for E3). On `≥7d` options this forces deep-OTM lottery tickets (`~15%–35%` OTM) with low win rates, high wing IV skew, and entry fees hitting the `4%` premium cap (`4.72%` with GST).",
        "3. **Sample-size constraint on E2:** `DVOL < 30d RV` is rare on breakout days (only `16` signals across `4` years in-sample!), making `100` out-of-sample trades structurally unattainable over a ~1.7-year holdout.",
        "4. **DVOL vs wing IV mismatch:** `DVOL` measures ~30-day ATM implied vol, not the deep-OTM wing IV actually traded under the `₹500` budget (Deliverable 1 sample showed wing IV up to ~20 vol points above ATM IV).",
        "5. **Candle OHLC vs live bid/ask:** Deribit historical `get_tradingview_chart_data` records executed trade OHLCV in BTC without historical bid/ask quotes; fills assume traded open + half-spread (`1%/3%/5%`) with `volume >= 0.1 BTC` entry-day filter. Real CoinDCX spreads on deep-OTM strikes can exceed 5% (the live test quote in `coindcx_greeks.py` was `11.1%`!).",
        "6. **No AI event check backtested:** Per hard rules, the AI event check (`ALLOW`/`BLOCK`/`UNSURE`) was NOT backtested.",
        "7. **No next-step deliverable triggered unless something passes:** Deliverable 4 (alerts & 3-month paper-trade log) is **only** built if a strategy passes.",
        "",
        "## 8. Commands Run",
        "```powershell",
        "python -m pytest -v",
        "python -m src.run_backtest_report",
        "```",
        "",
    ]
    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    cfg = load_config()
    now_utc = dt.datetime.now(dt.timezone.utc)
    perp_df = pd.read_parquet(PROCESSED_DIR / "deribit_btc_perp_1d.parquet")
    dvol_df = pd.read_parquet(PROCESSED_DIR / "deribit_dvol_1d.parquet")
    deliv_df = pd.read_parquet(PROCESSED_DIR / "deribit_delivery_prices.parquet")
    macro_df = pd.read_csv(ROOT_DIR / "reference" / "macro_events.csv")

    strat_cfg = cfg["strategies"]
    cap_cfg = cfg["capital"]
    cost_cfg = cfg["costs"]
    tax_cfg = cfg["tax"]
    fx_cfg = cfg["fx"]

    sig_all = build_signal_table(
        perp_df,
        dvol_df,
        macro_df,
        breakout_window=strat_cfg["breakout_lookback_days"],
        rv_window=strat_cfg["rv_lookback_days"],
        annualization_days=strat_cfg["annualization_days"],
    )

    is_start = strat_cfg["in_sample_start_utc"]
    is_end = strat_cfg["in_sample_end_utc"]
    oos_start = strat_cfg["oos_start_utc"]
    oos_end = strat_cfg["oos_end_utc"]

    sig_is = sig_all[(sig_all["decision_date"] >= dt.date.fromisoformat(is_start)) & (sig_all["decision_date"] <= dt.date.fromisoformat(is_end))].reset_index(drop=True)
    sig_oos = sig_all[(sig_all["decision_date"] >= dt.date.fromisoformat(oos_start)) & (sig_all["decision_date"] <= dt.date.fromisoformat(oos_end))].reset_index(drop=True)
    print(f"Signals loaded: IS={len(sig_is)} days ({is_start}..{is_end}), OOS={len(sig_oos)} days ({oos_start}..{oos_end})")

    sess = requests.Session()
    sess.headers.update({"User-Agent": "coindcx-btc-option-signal-bot/0.1 (research)"})
    provider = DeribitProxyOptionProvider(
        delivery_prices_df=deliv_df,
        rest_url=cfg["data"]["deribit"]["rest_url"],
        sleep_sec=0.06,
        session=sess,
    )

    def _run_one(
        sig_df: pd.DataFrame,
        strat_id: str,
        spread_pct: float,
        start_cap: float = float(cap_cfg["total_inr"]),
        allow_oos: bool = False,
        gst_inclusive_cap: bool = False,
        include_delivery_fee: bool = False,
        include_cess: bool = False,
        save_csv: str | None = None,
    ) -> dict[str, Any]:
        cp = CostParams(
            fx_rate_inr=float(fx_cfg["usdt_to_inr"]),
            lot_size_btc=float(cap_cfg["lot_size_btc"]),
            budget_inr=float(cap_cfg["max_premium_per_trade_inr"]),
            fee_notional_pct=float(cost_cfg["trading_fee_notional_pct"]),
            fee_premium_cap_pct=float(cost_cfg["trading_fee_premium_cap_pct"]),
            gst_pct=float(cost_cfg["gst_pct"]),
            spread_pct=spread_pct,
            gst_inclusive_cap=gst_inclusive_cap,
            include_delivery_fee=include_delivery_fee,
            delivery_notional_pct=float(cost_cfg["delivery_fee_notional_pct_to_verify"]),
            delivery_premium_cap_pct=float(cost_cfg["delivery_fee_premium_cap_pct_to_verify"]),
        )
        bt_cfg = BacktestConfig(
            strategy_id=strat_id,
            start_capital_inr=start_cap,
            max_trade_cost_inr=float(cap_cfg["max_premium_per_trade_inr"]),
            min_dte_days=int(strat_cfg["e1_e3_min_dte_days"]),
            min_entry_day_volume_btc=float(strat_cfg["min_entry_day_volume_btc"]),
            slab_rate_pct=float(tax_cfg["slab_rate_pct"]),
            vda_rate_pct=float(tax_cfg["crypto_vda_rate_pct"]),
            include_cess=include_cess,
            cess_pct=float(tax_cfg["cess_pct_note"]),
            stress_rates_inr=tuple(float(x) for x in fx_cfg["stress_rates_inr"]),
            oos_start_utc=oos_start,
            allow_oos=allow_oos,
            bootstrap_resamples=int(strat_cfg["bootstrap_resamples"]),
            bootstrap_seed=int(strat_cfg["bootstrap_seed"]),
            ruin_sim_paths=int(strat_cfg["ruin_sim_paths"]),
            ruin_sim_seed=int(strat_cfg["ruin_sim_seed"]),
        )
        res = run_backtest(sig_df, provider, bt_cfg, cp)
        orders_df = res["orders_df"]
        if save_csv and not orders_df.empty:
            orders_df.to_csv(PROCESSED_DIR / save_csv, index=False)
        slab_pnls = orders_df["pretax_pnl_inr"].tolist() if not orders_df.empty else []
        slab_eval = evaluate_pass_criteria(
            slab_pnls,
            start_capital_inr=float(cap_cfg["total_inr"]),
            bootstrap_resamples=bt_cfg.bootstrap_resamples,
            bootstrap_seed=bt_cfg.bootstrap_seed,
            ruin_sim_paths=bt_cfg.ruin_sim_paths,
            ruin_sim_seed=bt_cfg.ruin_sim_seed,
        )
        comp = _compact_result(res, slab_eval, orders_df)
        from src.costs import fx_rate_cut_stress
        comp["fx_stress_from_slab0"] = fx_rate_cut_stress(
            start_inr=float(cap_cfg["total_inr"]),
            end_inr_at_entry_fx=comp["ending_equity_after_slab0_inr"],
            entry_fx_inr=float(fx_cfg["usdt_to_inr"]),
            stress_rates_inr=tuple(float(x) for x in fx_cfg["stress_rates_inr"]),
        )
        return comp

    print("\n[1/4] Running IN-SAMPLE (2021-03-24..2025-04-01, 3% spread, warms Deribit cache)...")
    is_results: list[dict[str, Any]] = []
    for st in STRATEGIES:
        print(f"  IS {st} @ 3% ...", flush=True)
        r = _run_one(sig_is, st, 0.03, allow_oos=False, save_csv=f"trades_{st}_IS_3pct.csv")
        is_results.append(r)
        print(f"    orders={r['orders_count']} skips={r['skipped_count']} ruined={r['stopped_due_to_ruin']} slab0=₹{r['after_slab_0pct_profit_inr']} vda30=₹{r['after_vda_30pct_profit_inr']}", flush=True)

    print("\n[2/4] Running FROZEN OUT-OF-SAMPLE (2025-04-02..2026-12-23, spreads 1%/3%/5%)...")
    oos_results: list[dict[str, Any]] = []
    for st in STRATEGIES:
        for sp in SPREADS:
            print(f"  OOS {st} @ {int(sp*100)}% ...", flush=True)
            tag = f"trades_{st}_OOS_{int(sp*100)}pct.csv"
            r = _run_one(sig_oos, st, sp, allow_oos=True, save_csv=tag)
            oos_results.append(r)
            print(f"    orders={r['orders_count']} skips={r['skipped_count']} ruined={r['stopped_due_to_ruin']} slab0=₹{r['after_slab_0pct_profit_inr']} vda30=₹{r['after_vda_30pct_profit_inr']} pass={r['vda_pass_eval']['PASSED']}", flush=True)

    print("\n[3/4] Running OOS unconstrained diagnostic + sensitivities @ 3% spread...")
    oos_uncon: list[dict[str, Any]] = []
    oos_sens: list[dict[str, Any]] = []
    for st in STRATEGIES:
        u = _run_one(sig_oos, st, 0.03, start_cap=1_000_000_000.0, allow_oos=True, save_csv=f"trades_{st}_OOS_uncon_3pct.csv")
        oos_uncon.append(u)
        base_r = next(x for x in oos_results if x["strategy_id"] == st and abs(x["spread_pct"] - 0.03) < 1e-6)
        r_gincl = _run_one(sig_oos, st, 0.03, allow_oos=True, gst_inclusive_cap=True)
        r_deliv = _run_one(sig_oos, st, 0.03, allow_oos=True, include_delivery_fee=True)
        r_cess = _run_one(sig_oos, st, 0.03, allow_oos=True, include_cess=True)
        oos_sens.append(
            {
                "strategy_id": st,
                "base_slab0_inr": base_r["after_slab_0pct_profit_inr"],
                "gst_incl_cap_slab0_inr": r_gincl["after_slab_0pct_profit_inr"],
                "with_delivery_fee_slab0_inr": r_deliv["after_slab_0pct_profit_inr"],
                "base_vda30_inr": base_r["after_vda_30pct_profit_inr"],
                "vda_312_cess_inr": r_cess["after_vda_30pct_profit_inr"],
                "event_level_vda30_inr": base_r["event_level_after_vda_inr"],
            }
        )

    print("\n[4/4] Writing REPORT.md and data/processed/backtest_summary.json...")
    payload: dict[str, Any] = {
        "generated_utc": now_utc.isoformat(),
        "in_sample_window": f"{is_start} → {is_end} ({len(sig_is)} days)",
        "oos_window": f"{oos_start} → {oos_end} ({len(sig_oos)} days)",
        "is_capital_constrained": is_results,
        "oos_capital_constrained": oos_results,
        "oos_unconstrained_diag": oos_uncon,
        "oos_sensitivities_3pct": oos_sens,
    }
    (PROCESSED_DIR / "backtest_summary.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _write_report(payload, ROOT_DIR / "REPORT.md")
    print("Done! Wrote REPORT.md and data/processed/backtest_summary.json")


if __name__ == "__main__":
    main()
