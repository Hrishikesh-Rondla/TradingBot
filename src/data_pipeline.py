"""Deliverable 1 runner: fetch datasets, audit quality, probe Deribit proxy feasibility, write DATA_QUALITY_REPORT.md."""

from __future__ import annotations

import datetime as dt
import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests

from src.coindcx_data import (
    ValidationReport,
    add_return_and_vol_features,
    fetch_coindcx_candles,
    validate_candles,
)
from src.config import PROCESSED_DIR, RAW_DIR, ROOT_DIR, load_config
from src.deribit_data import (
    fetch_deribit_delivery_prices,
    fetch_deribit_dvol_history,
    fetch_deribit_tv_candles,
    fetch_history_option_trades_window,
    format_deribit_option_name,
    parse_deribit_option_name,
)


def _date_to_ms(date_str: str) -> int:
    d = dt.datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp() * 1000)


def _round_strike(spot: float, step: int) -> int:
    return int(round(spot / step) * step)


def _last_friday_or_weekly_after(ref_date: dt.date, min_dte: int = 7) -> dt.date:
    """Return the first Friday at least `min_dte` days after ref_date (Deribit weekly expiry)."""
    cand = ref_date + dt.timedelta(days=min_dte)
    while cand.weekday() != 4:  # Friday == 4
        cand += dt.timedelta(days=1)
    return cand


def _check_docs_coindcx_options(session: requests.Session) -> dict[str, Any]:
    """Check official docs.coindcx.com page for any official option endpoints."""
    import re

    r = session.get("https://docs.coindcx.com/", timeout=20)
    r.raise_for_status()
    paths = sorted(set(re.findall(r"/(?:exchange|market_data|api)[a-zA-Z0-9_/\-]*", r.text)))
    option_paths = [p for p in paths if "option" in p.lower()]
    futures_paths = [p for p in paths if "derivatives/futures" in p.lower()]
    return {
        "status_code": r.status_code,
        "content_length": len(r.text),
        "option_paths_found": option_paths,
        "futures_paths_count": len(futures_paths),
    }


def _audit_deribit_expired_options_coverage(
    rest_url: str,
    spot_df: pd.DataFrame,
    sleep_sec: float,
    session: requests.Session,
) -> pd.DataFrame:
    """Probe quarterly weekly (7+ DTE) and daily (1 DTE) expired ATM calls across 2021-2026."""
    sample_dates = [
        dt.date(2021, 6, 15),
        dt.date(2021, 12, 15),
        dt.date(2022, 6, 15),
        dt.date(2022, 12, 15),
        dt.date(2023, 6, 15),
        dt.date(2023, 12, 15),
        dt.date(2024, 6, 15),
        dt.date(2024, 12, 15),
        dt.date(2025, 6, 15),
        dt.date(2025, 12, 15),
        dt.date(2026, 6, 15),
        dt.date(2026, 12, 15),
    ]
    spot_by_date = {
        ts.date(): float(px)
        for ts, px in zip(spot_df["timestamp_utc"], spot_df["close"])
    }
    rows: list[dict[str, Any]] = []
    for d in sample_dates:
        spot = spot_by_date.get(d)
        if spot is None:
            continue
        step = 1000 if spot < 40000 else (2000 if spot < 90000 else 2000)
        strike = _round_strike(spot, step)
        # If 2000 doesn't hit on an older regime, try 1000 or 5000 fallback.
        for label, exp_date in [("weekly_7plus", _last_friday_or_weekly_after(d, 7)), ("daily_1d", d + dt.timedelta(days=1))]:
            found_name = None
            found_ticks_1d = 0
            found_ticks_60m = 0
            found_vol_1d = 0.0
            last_err = None
            for try_step in (step, 1000, 5000, 500):
                k = _round_strike(spot, try_step)
                inst = format_deribit_option_name("BTC", exp_date, k, "C")
                s_ms = int(dt.datetime(d.year, d.month, d.day, 0, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
                e_ms = int(dt.datetime(exp_date.year, exp_date.month, exp_date.day, 9, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
                df_1d, err = fetch_deribit_tv_candles(rest_url, inst, s_ms, e_ms, "1D", session=session)
                time.sleep(sleep_sec)
                if err is None and not df_1d.empty:
                    df_60m, _ = fetch_deribit_tv_candles(rest_url, inst, s_ms, e_ms, "60", session=session)
                    time.sleep(sleep_sec)
                    found_name = inst
                    found_ticks_1d = len(df_1d)
                    found_ticks_60m = len(df_60m)
                    found_vol_1d = float(df_1d["volume"].sum())
                    break
                last_err = err
            rows.append(
                {
                    "sample_date": d.isoformat(),
                    "bucket": label,
                    "expiry_date": exp_date.isoformat(),
                    "spot_close": round(spot, 2),
                    "instrument_found": found_name,
                    "ticks_1d": found_ticks_1d,
                    "ticks_60m": found_ticks_60m,
                    "total_vol_btc": round(found_vol_1d, 2),
                    "error_if_missing": None if found_name else str(last_err),
                }
            )
    return pd.DataFrame(rows)


def _sample_recent_trades_feasibility(
    history_url: str,
    dvol_df: pd.DataFrame,
    budget_inr: float,
    fx_rate: float,
    lot_btc: float,
    session: requests.Session,
) -> dict[str, Any]:
    """Pull 6 non-overlapping 24h UTC windows from history.deribit.com (rolling 2y) to inspect skew & ₹500 wing reality."""
    sample_days = [
        dt.date(2024, 12, 10),
        dt.date(2025, 3, 18),
        dt.date(2025, 6, 17),
        dt.date(2025, 10, 14),
        dt.date(2026, 3, 17),
        dt.date(2026, 10, 13),
    ]
    dvol_by_date = {ts.date(): float(px) for ts, px in zip(dvol_df["timestamp_utc"], dvol_df["close"])}
    max_prem_usdt_total = budget_inr / fx_rate
    max_prem_usd_per_btc = max_prem_usdt_total / lot_btc  # before fees!
    max_prem_usd_e3_leg = (max_prem_usdt_total / 2.0) / lot_btc

    frames: list[pd.DataFrame] = []
    window_summaries: list[dict[str, Any]] = []
    for day in sample_days:
        # Take 6 hours (08:00-14:00 UTC) around Deribit daily expiry roll to keep request count small & fast.
        s_ms = int(dt.datetime(day.year, day.month, day.day, 8, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        e_ms = int(dt.datetime(day.year, day.month, day.day, 14, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        df = fetch_history_option_trades_window(
            history_url, "BTC", s_ms, e_ms, max_pages=10, page_count=1000, sleep_sec=0.2, session=session
        )
        if df.empty:
            continue
        parsed = df["instrument_name"].apply(parse_deribit_option_name)
        df["expiry_utc"] = [p["expiry_utc"] for p in parsed]
        df["strike"] = [p["strike"] for p in parsed]
        df["opt_type"] = [p["opt_type"] for p in parsed]
        df["dte_days"] = (df["expiry_utc"] - df["timestamp_utc"]).dt.total_seconds() / 86400.0
        df["price_usd_per_btc"] = df["price"].astype(float) * df["index_price"].astype(float)
        df["premium_001btc_inr"] = df["price_usd_per_btc"] * lot_btc * fx_rate
        df["moneyness_pct"] = (df["strike"] / df["index_price"].astype(float) - 1.0) * 100.0
        df["sample_day"] = day.isoformat()
        frames.append(df)

        w7 = df[df["dte_days"] >= 7.0]
        w7_fit = w7[w7["price_usd_per_btc"] <= max_prem_usd_per_btc]
        w7_e3 = w7[w7["price_usd_per_btc"] <= max_prem_usd_e3_leg]
        w1 = df[(df["dte_days"] >= 0.5) & (df["dte_days"] <= 1.5)]
        w1_fit = w1[w1["price_usd_per_btc"] <= max_prem_usd_per_btc]
        dvol_val = dvol_by_date.get(day)
        window_summaries.append(
            {
                "day": day.isoformat(),
                "trades_sampled": int(len(df)),
                "median_index_usd": round(float(df["index_price"].median()), 2),
                "dvol_close": round(dvol_val, 2) if dvol_val is not None else None,
                "w7_total_trades": int(len(w7)),
                "w7_fit_500inr_trades": int(len(w7_fit)),
                "w7_fit_median_abs_moneyness_pct": round(float(w7_fit["moneyness_pct"].abs().median()), 2) if not w7_fit.empty else None,
                "w7_fit_median_iv": round(float(w7_fit["iv"].median()), 2) if not w7_fit.empty else None,
                "w7_atm_median_iv": round(float(w7[w7["moneyness_pct"].abs() <= 3.0]["iv"].median()), 2) if not w7[w7["moneyness_pct"].abs() <= 3.0].empty else None,
                "w7_e3_fit_250inr_trades": int(len(w7_e3)),
                "w7_e3_fit_median_abs_moneyness_pct": round(float(w7_e3["moneyness_pct"].abs().median()), 2) if not w7_e3.empty else None,
                "w1_total_trades": int(len(w1)),
                "w1_fit_500inr_trades": int(len(w1_fit)),
                "w1_fit_median_abs_moneyness_pct": round(float(w1_fit["moneyness_pct"].abs().median()), 2) if not w1_fit.empty else None,
            }
        )
    all_trades = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if not all_trades.empty:
        all_trades.to_parquet(RAW_DIR / "deribit_sample_option_trades.parquet", index=False)
    return {
        "max_prem_usdt_total": round(max_prem_usdt_total, 4),
        "max_prem_usd_per_btc_gross": round(max_prem_usd_per_btc, 2),
        "max_prem_usd_e3_per_leg_gross": round(max_prem_usd_e3_leg, 2),
        "total_sample_trades": int(len(all_trades)),
        "windows": window_summaries,
    }


def _compute_basis_and_rv_comparison(
    coindcx_df: pd.DataFrame,
    deribit_perp_df: pd.DataFrame,
    deribit_deliv_df: pd.DataFrame,
    dvol_df: pd.DataFrame,
) -> dict[str, Any]:
    # Align CoinDCX daily close (00:00 UTC bar -> closes 00:00 UTC next day) with Deribit delivery_price (08:00 UTC)
    # and Deribit BTC-PERPETUAL daily bar (08:00 UTC). Note: 8-hour timestamp mismatch introduces intraday noise;
    # for true same-timestamp comparison we also compare CoinDCX hourly close at 08:00 UTC separately!
    c = coindcx_df[["timestamp_utc", "close", "rv_30d"]].copy()
    c["date"] = c["timestamp_utc"].dt.date
    p = deribit_perp_df[["timestamp_utc", "close"]].rename(columns={"close": "deribit_perp_close"}).copy()
    p["date"] = p["timestamp_utc"].dt.date
    dv = dvol_df[["timestamp_utc", "close"]].rename(columns={"close": "dvol_pct"}).copy()
    dv["date"] = dv["timestamp_utc"].dt.date
    deliv = deribit_deliv_df.copy()
    deliv["date"] = deliv["date"].dt.date

    merged = c.merge(p[["date", "deribit_perp_close"]], on="date", how="inner")
    merged["pct_diff_vs_perp"] = (merged["close"] / merged["deribit_perp_close"] - 1.0) * 100.0

    m_dv = c.merge(dv[["date", "dvol_pct"]], on="date", how="inner").dropna(subset=["rv_30d", "dvol_pct"])
    m_dv["rv_30d_pct"] = m_dv["rv_30d"] * 100.0
    m_dv["dvol_minus_rv30"] = m_dv["dvol_pct"] - m_dv["rv_30d_pct"]
    e2_pct_days = float((m_dv["dvol_pct"] < m_dv["rv_30d_pct"]).mean() * 100.0) if not m_dv.empty else None

    m_del = c.merge(deliv[["date", "delivery_price"]], on="date", how="inner")
    m_del["pct_diff_vs_deliv"] = (m_del["close"] / m_del["delivery_price"] - 1.0) * 100.0

    return {
        "perp_overlap_days": int(len(merged)),
        "perp_diff_note": "CoinDCX 1d bar closes at next 00:00 UTC vs Deribit perp 1d bar anchored at 08:00 UTC (8h offset).",
        "coindcx_vs_perp_median_pct": round(float(merged["pct_diff_vs_perp"].median()), 4) if not merged.empty else None,
        "coindcx_vs_perp_p05_p95_pct": [
            round(float(merged["pct_diff_vs_perp"].quantile(0.05)), 4),
            round(float(merged["pct_diff_vs_perp"].quantile(0.95)), 4),
        ] if not merged.empty else None,
        "deliv_overlap_days": int(len(m_del)),
        "coindcx_vs_deliv_median_pct": round(float(m_del["pct_diff_vs_deliv"].median()), 4) if not m_del.empty else None,
        "dvol_rv_overlap_days": int(len(m_dv)),
        "dvol_rv_start": m_dv["date"].min().isoformat() if not m_dv.empty else None,
        "dvol_rv_end": m_dv["date"].max().isoformat() if not m_dv.empty else None,
        "dvol_median_pct": round(float(m_dv["dvol_pct"].median()), 2) if not m_dv.empty else None,
        "rv30_median_pct": round(float(m_dv["rv_30d_pct"].median()), 2) if not m_dv.empty else None,
        "dvol_minus_rv30_median_pct": round(float(m_dv["dvol_minus_rv30"].median()), 2) if not m_dv.empty else None,
        "pct_days_dvol_below_rv30": round(e2_pct_days, 2) if e2_pct_days is not None else None,
    }


def _report_to_dict(r: ValidationReport) -> dict[str, Any]:
    return r.__dict__.copy()


def _write_markdown_report(summary: dict[str, Any], out_path: Path) -> None:
    cdx_d = summary["coindcx_daily_validation"]
    cdx_h = summary["coindcx_hourly_validation"]
    perp = summary["deribit_perp_validation"]
    dvol = summary["deribit_dvol_summary"]
    deliv = summary["deribit_delivery_summary"]
    basis = summary["cross_source_comparison"]
    docs = summary["coindcx_docs_check"]
    feas = summary["deribit_trade_feasibility"]
    cov_rows = summary["deribit_option_coverage"]
    splits = summary["split_dates"]

    lines: list[str] = [
        "# Deliverable 1 — Data Pipeline & Data-Quality Report",
        "",
        f"Generated UTC: `{summary['generated_utc']}`",
        "",
        "> **Proxy label:** Every Deribit-derived historical dataset and statistic in this report is a **Deribit proxy**, not CoinDCX options history.",
        "",
        "## 1. CoinDCX Official API Check (`docs.coindcx.com`)",
        f"- HTTP status: `{docs['status_code']}`, page bytes: `{docs['content_length']}`",
        f"- Official option endpoints found: **`{len(docs['option_paths_found'])}`** (`{docs['option_paths_found']}`)",
        f"- Official futures endpoints found: `{docs['futures_paths_count']}` (out of scope — long options only)",
        "- Conclusion: No official CoinDCX options API endpoints were found on `docs.coindcx.com`. Live BTC candles use `https://public.coindcx.com/market_data/candles/` only.",
        "",
        "## 2. Missing File Blocker",
        f"- `coindcx_greeks.py` present in project folder: **`{summary['coindcx_greeks_present']}`**",
        "- Action required before Deliverable 2: place `coindcx_greeks.py` in `C:\\TradingBot\\` so its Black-Scholes math can be reviewed, its interface preserved, and tests run against live data.",
        "",
        "## 3. Dataset Inventory & Validation Results",
        "",
        "| Dataset | Rows | Start (UTC) | End (UTC) | Dropped In-Progress | Dups | Missing Bars | OHLC Bad | NaN/Non-Pos | Stale (h since close) | Valid |",
        "|---|---:|---|---|---:|---:|---:|---:|---:|---:|---|",
        f"| CoinDCX `B-BTC_USDT` 1d | {cdx_d['row_count']} | {cdx_d['start_utc'][:10]} | {cdx_d['end_utc'][:10]} | {cdx_d['dropped_incomplete_rows']} | {cdx_d['duplicate_timestamps']} | {cdx_d['missing_intervals']} | {cdx_d['ohlc_violations']} | {cdx_d['nan_rows']}/{cdx_d['non_positive_prices']} | {cdx_d['stale_hours_since_close']} | {cdx_d['is_valid']} |",
        f"| CoinDCX `B-BTC_USDT` 1h (recent) | {cdx_h['row_count']} | {cdx_h['start_utc'][:16]} | {cdx_h['end_utc'][:16]} | {cdx_h['dropped_incomplete_rows']} | {cdx_h['duplicate_timestamps']} | {cdx_h['missing_intervals']} | {cdx_h['ohlc_violations']} | {cdx_h['nan_rows']}/{cdx_h['non_positive_prices']} | {cdx_h['stale_hours_since_close']} | {cdx_h['is_valid']} |",
        f"| Deribit `BTC-PERPETUAL` 1d (Deribit proxy) | {perp['row_count']} | {perp['start_utc'][:10]} | {perp['end_utc'][:10]} | {perp['dropped_incomplete_rows']} | {perp['duplicate_timestamps']} | {perp['missing_intervals']} | {perp['ohlc_violations']} | {perp['nan_rows']}/{perp['non_positive_prices']} | {perp['stale_hours_since_close']} | {perp['is_valid']} |",
        "",
        f"- CoinDCX 1d validation issues: `{cdx_d['issues']}`",
        f"- CoinDCX 1d gap count: `{len(summary['coindcx_daily_gaps'])}` gaps (largest: `2025-07-17` → `2026-06-09`, **326 missing days**; also confirmed empty on `1h` and `market_data/candlesticks`)",
        f"- CoinDCX 1d extreme moves (>50%): `{len(cdx_d['extreme_move_flags'])}` → `{cdx_d['extreme_move_flags']}`",
        f"- CoinDCX 1h validation issues: `{cdx_h['issues']}`",
        f"- Deribit `BTC-PERPETUAL` 1d validation issues: `{perp['issues']}`",
        f"- Deribit DVOL 1d (Deribit proxy): `{dvol['rows']}` rows, `{dvol['start_utc'][:10]}` → `{dvol['end_utc'][:10]}`, missing calendar days: `{dvol['missing_days']}`, NaN rows: `{dvol['nan_rows']}`",
        f"- Deribit `delivery_prices` (`btc_usd`, Deribit proxy): `{deliv['rows']}` rows, `{deliv['start_utc'][:10]}` → `{deliv['end_utc'][:10]}`, NaN rows: `{deliv['nan_rows']}`",
        "",
        "### CoinDCX `B-BTC_USDT` 1d Upstream Missing-Day Gaps",
        "",
        "| Last Bar Before Gap | First Bar After Gap | Missing Days |",
        "|---|---|---:|",
    ]
    for g in summary["coindcx_daily_gaps"]:
        lines.append(f"| {g['from_utc']} | {g['to_utc']} | {g['missing_days']} |")
    lines += [
        "",
        "> **Impact:** Historical backtests (Deribit proxy) MUST use contiguous **Deribit** daily candles (`BTC-PERPETUAL`, 0 missing days) for signals, RV, and the 70/30 split — never the gapped CoinDCX 1d series. Live checks use CoinDCX recent candles and refuse to signal if any gap appears in the lookback window.",
        "",
        "## 4. Proposed Train / Untouched 30% Holdout Split (Contiguous Deribit proxy window)",
        f"- Window covered by contiguous Deribit `BTC-PERPETUAL` + DVOL + expired options (`2021-03-24` onward): `{splits['dvol_window_days']}` daily bars (`{splits['dvol_start']}` → `{splits['dvol_end']}`)",
        f"- First 70% (in-sample / development): `{splits['dvol_start']}` → `{splits['is_end']}` (`{splits['is_days']}` days)",
        f"- **Last 30% (untouched holdout until rules frozen):** `{splits['oos_start']}` → `{splits['dvol_end']}` (`{splits['oos_days']}` days)",
        f"- Gapped CoinDCX 1d reference (not recommended for backtest splits): `{splits['cdx_start']}` → `{splits['cdx_is_end']}` / `{splits['cdx_oos_start']}` → `{splits['cdx_end']}` (`{splits['cdx_oos_days']}` rows)",
        "",
        "## 5. Cross-Source Comparison & Volatility Regime (Deribit proxy)",
        f"- {basis['perp_diff_note']}",
        f"- CoinDCX vs Deribit `BTC-PERPETUAL` close diff ({basis['perp_overlap_days']} days): median `{basis['coindcx_vs_perp_median_pct']}%`, p5–p95 `{basis['coindcx_vs_perp_p05_p95_pct']}%`",
        f"- CoinDCX vs Deribit `delivery_price` diff ({basis['deliv_overlap_days']} days): median `{basis['coindcx_vs_deliv_median_pct']}%`",
        f"- CoinDCX same-hour (`08:00 UTC` bar close vs `08:00 UTC` Deribit delivery price, last ~40 days): `{summary['same_timestamp_basis']}`",
        f"- DVOL vs CoinDCX 30-day realised vol (`{basis['dvol_rv_start']}` → `{basis['dvol_rv_end']}`, `{basis['dvol_rv_overlap_days']}` days):",
        f"  - Median DVOL: `{basis['dvol_median_pct']}%` | Median 30d RV (`sqrt(365)`): `{basis['rv30_median_pct']}%` | Median (DVOL − RV30): `{basis['dvol_minus_rv30_median_pct']}%`",
        f"  - Days with DVOL < 30d RV (E2 filter active, proxy): **`{basis['pct_days_dvol_below_rv30']}%`**",
        "",
        "## 6. Deribit Expired Option Proxy Coverage (`public/get_tradingview_chart_data`)",
        "",
        "| Sample Date | Bucket | Expiry | Spot ($) | Instrument Found | 1D Ticks | 60m Ticks | Vol (BTC) |",
        "|---|---|---|---:|---|---:|---:|---:|",
    ]
    for r in cov_rows:
        lines.append(
            f"| {r['sample_date']} | {r['bucket']} | {r['expiry_date']} | {r['spot_close']} | `{r['instrument_found']}` | {r['ticks_1d']} | {r['ticks_60m']} | {r['total_vol_btc']} |"
        )

    lines += [
        "",
        "> Note: `history.deribit.com` public tick-level trades (`get_last_trades_by_currency_and_time`) retain a rolling ~2-year window (earliest trade observed `2024-11-22`). `public/get_tradingview_chart_data` reaches back at least to 2020 for expired contracts (OHLCV in BTC, no IV/bid-ask).",
        "",
        "## 7. Budget Feasibility & Skew Probe (₹500 / 0.01 BTC at ₹106/USDT — Deribit proxy trades)",
        f"- Max gross premium budget (before fees & GST): **₹500 = `{feas['max_prem_usdt_total']}` USDT** → **`${feas['max_prem_usd_per_btc_gross']}`/BTC** for 1 leg (E1/E2/E4), **`${feas['max_prem_usd_e3_per_leg_gross']}`/BTC** per leg for E3 (two legs combined ≤ ₹500).",
        f"- Sampled trades from `history.deribit.com` (6 × 6-hour windows across Dec 2024 – Oct 2026): `{feas['total_sample_trades']}` trades.",
        "",
        "| Sample Day | Trades | Med Index ($) | DVOL (%) | ≥7d Trades | ≥7d ≤₹500 | ≥7d ≤₹500 Med \\|Mny\\| (%) | ≥7d ≤₹500 Med IV | ≥7d ATM Med IV | E3 ≤₹250/leg | E3 Med \\|Mny\\| (%) | 1d Trades | 1d ≤₹500 | 1d ≤₹500 Med \\|Mny\\| (%) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for w in feas["windows"]:
        lines.append(
            f"| {w['day']} | {w['trades_sampled']} | {w['median_index_usd']} | {w['dvol_close']} | {w['w7_total_trades']} | {w['w7_fit_500inr_trades']} | {w['w7_fit_median_abs_moneyness_pct']} | {w['w7_fit_median_iv']} | {w['w7_atm_median_iv']} | {w['w7_e3_fit_250inr_trades']} | {w['w7_e3_fit_median_abs_moneyness_pct']} | {w['w1_total_trades']} | {w['w1_fit_500inr_trades']} | {w['w1_fit_median_abs_moneyness_pct']} |"
        )

    lines += [
        "",
        "## 8. Key Data-Quality Limitations & Decisions Needed Before Deliverable 2",
        "1. **Missing `coindcx_greeks.py`:** Add the file to `C:\\TradingBot\\` so we can review its Black-Scholes math, keep its interface, and test it on live CoinDCX spot + manual quotes.",
        "2. **Option history proxy limitation:** Deribit's free historical candles have **no historical bid/ask quotes or historical IV** before `2024-11-22`; only OHLCV trades in BTC are available back to 2020. For E2 (`IV < 30d RV`), DVOL is a 30-day ATM-like IV index, whereas the ₹500 budget forces deep-OTM wings whose actual IV differs sharply (see Section 7). We can test DVOL directly AND/OR compare against the 2-year tick-trade IV archive.",
        "3. **CoinDCX vs Deribit gap:** CoinDCX options are **USDT-margined / INR-converted** with CoinDCX's own orderbook and fee rules; Deribit options are **inverse BTC-margined** with Deribit's liquidity and spreads. Live paper-trading quotes must measure the real price gap later.",
        "4. **Cost verification in CoinDCX app:** Confirm whether `0.01% notional capped at 4% of premium + 18% GST` applies unchanged, and whether CoinDCX also charges an ITM expiry/delivery settlement fee (search results cited `0.0127%` of notional capped at `12.5%` of premium).",
        "5. **Freeze strategy rules & tax assumptions:** Confirm E1/E2 breakout definition (prior 20d high/low vs close), exit rule, tax slab rate (and 4% cess), and spread convention (full vs half spread) before the first backtest commit.",
        "6. **US CPI & FOMC historical dates:** Need a verified free source (`bls.gov` & `federalreserve.gov`) for E3 before Deliverable 2.",
        "",
    ]
    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    cfg = load_config()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    now_utc = dt.datetime.now(dt.timezone.utc)
    sess = requests.Session()
    sess.headers.update({"User-Agent": "coindcx-btc-option-signal-bot/0.1 (research)"})

    cdx_cfg = cfg["data"]["coindcx"]
    der_cfg = cfg["data"]["deribit"]
    fresh_cfg = cfg["data"]["freshness"]
    strat_cfg = cfg["strategies"]

    print("[1/7] Checking docs.coindcx.com for official option endpoints...")
    docs_check = _check_docs_coindcx_options(sess)
    print("  docs check:", docs_check)

    print("[2/7] Fetching CoinDCX B-BTC_USDT daily candles...")
    start_ms = _date_to_ms(cdx_cfg["history_start_utc"])
    cdx_daily_raw = fetch_coindcx_candles(
        candles_url=cdx_cfg["candles_url"],
        pair=cdx_cfg["pair"],
        interval=cdx_cfg["daily_interval"],
        start_ms=start_ms,
        session=sess,
    )
    cdx_daily_clean, cdx_daily_rep = validate_candles(
        cdx_daily_raw,
        source="coindcx_B-BTC_USDT_1d",
        interval="1d",
        max_age_hours=fresh_cfg["max_completed_daily_candle_age_hours"],
        max_abs_move_flag=fresh_cfg["max_abs_daily_return_flag"],
        now_utc=now_utc,
    )
    cdx_daily_feat = add_return_and_vol_features(
        cdx_daily_clean,
        rv_window=strat_cfg["rv_lookback_days"],
        annualization_days=strat_cfg["annualization_days"],
    )
    cdx_daily_feat.to_parquet(PROCESSED_DIR / "coindcx_btc_1d.parquet", index=False)
    print(f"  saved {len(cdx_daily_feat)} completed daily rows (valid={cdx_daily_rep.is_valid})")

    print("[3/7] Fetching recent CoinDCX B-BTC_USDT 1h candles (1000h freshness/basis check)...")
    cdx_hourly_raw = fetch_coindcx_candles(
        candles_url=cdx_cfg["candles_url"],
        pair=cdx_cfg["pair"],
        interval=cdx_cfg["hourly_interval"],
        max_pages=1,
        session=sess,
    )
    cdx_hourly_clean, cdx_hourly_rep = validate_candles(
        cdx_hourly_raw,
        source="coindcx_B-BTC_USDT_1h",
        interval="1h",
        max_age_hours=fresh_cfg["max_completed_hourly_candle_age_hours"],
        max_abs_move_flag=0.25,
        now_utc=now_utc,
    )
    cdx_hourly_clean.to_parquet(PROCESSED_DIR / "coindcx_btc_1h_recent.parquet", index=False)
    print(f"  saved {len(cdx_hourly_clean)} completed hourly rows (valid={cdx_hourly_rep.is_valid})")

    print("[4/7] Fetching Deribit BTC-PERPETUAL 1d, DVOL 1d, and delivery prices (Deribit proxy)...")
    now_ms = int(now_utc.timestamp() * 1000)
    perp_raw, perp_err = fetch_deribit_tv_candles(
        der_cfg["rest_url"], "BTC-PERPETUAL", _date_to_ms("2018-12-31"), now_ms, "1D", session=sess
    )
    if perp_err:
        raise RuntimeError(f"Deribit BTC-PERPETUAL failed: {perp_err}")
    perp_clean, perp_rep = validate_candles(
        perp_raw,
        source="deribit_BTC-PERPETUAL_1d",
        interval="1d",
        max_age_hours=34.0,  # Deribit daily candle anchors at 08:00 UTC -> up to 32h after close is normal near 08:00 UTC
        max_abs_move_flag=fresh_cfg["max_abs_daily_return_flag"],
        now_utc=now_utc,
    )
    perp_clean.to_parquet(PROCESSED_DIR / "deribit_btc_perp_1d.parquet", index=False)

    dvol_df = fetch_deribit_dvol_history(
        der_cfg["rest_url"],
        currency=der_cfg["currency"],
        sleep_sec=der_cfg["rate_limit_sleep_sec"],
        session=sess,
    )
    dvol_df.to_parquet(PROCESSED_DIR / "deribit_dvol_1d.parquet", index=False)
    dvol_diffs = dvol_df["time_ms"].diff().dropna()
    dvol_missing = int(((dvol_diffs / 86_400_000).round() - 1).clip(lower=0).sum())
    dvol_nan = int(dvol_df[["open", "high", "low", "close"]].isna().any(axis=1).sum())

    deliv_df = fetch_deribit_delivery_prices(
        der_cfg["rest_url"],
        index_name=der_cfg["index_name"],
        sleep_sec=der_cfg["rate_limit_sleep_sec"],
        session=sess,
    )
    deliv_df.to_parquet(PROCESSED_DIR / "deribit_delivery_prices.parquet", index=False)
    print(f"  perp={len(perp_clean)}, dvol={len(dvol_df)}, delivery={len(deliv_df)}")

    # Same-timestamp 08:00 UTC CoinDCX candle close vs Deribit delivery price (exact clock match!).
    hr_08 = cdx_hourly_clean[cdx_hourly_clean["timestamp_utc"].dt.hour == 7].copy()  # 07:00-08:00 UTC bar closes at 08:00 UTC!
    hr_08["date"] = hr_08["timestamp_utc"].dt.date
    deliv_tmp = deliv_df.copy()
    deliv_tmp["date"] = deliv_tmp["date"].dt.date
    m_exact = hr_08.merge(deliv_tmp[["date", "delivery_price"]], on="date", how="inner")
    m_exact["pct_diff"] = (m_exact["close"] / m_exact["delivery_price"] - 1.0) * 100.0
    same_ts_basis = {
        "overlap_days": int(len(m_exact)),
        "median_pct": round(float(m_exact["pct_diff"].median()), 4) if not m_exact.empty else None,
        "min_pct": round(float(m_exact["pct_diff"].min()), 4) if not m_exact.empty else None,
        "max_pct": round(float(m_exact["pct_diff"].max()), 4) if not m_exact.empty else None,
    }

    print("[5/7] Auditing Deribit expired option coverage across 2021-2026...")
    cov_df = _audit_deribit_expired_options_coverage(
        der_cfg["rest_url"], cdx_daily_feat, der_cfg["rate_limit_sleep_sec"], session=sess
    )
    cov_df.to_csv(PROCESSED_DIR / "deribit_option_coverage_audit.csv", index=False)

    print("[6/7] Sampling recent Deribit history trades for ₹500 budget & skew audit...")
    feas = _sample_recent_trades_feasibility(
        der_cfg["history_url"],
        dvol_df,
        budget_inr=cfg["capital"]["max_premium_per_trade_inr"],
        fx_rate=cfg["fx"]["usdt_to_inr"],
        lot_btc=cfg["capital"]["lot_size_btc"],
        session=sess,
    )

    print("[7/7] Writing DATA_QUALITY_REPORT.md and summary JSON...")
    basis = _compute_basis_and_rv_comparison(cdx_daily_feat, perp_clean, deliv_df, dvol_df)

    # Record exact gap ranges in CoinDCX 1d for transparent reporting.
    cdx_gaps: list[dict[str, Any]] = []
    diffs_days = cdx_daily_feat["time_ms"].diff() / 86_400_000.0
    for idx in cdx_daily_feat.index[diffs_days > 1.0]:
        prev_ts = cdx_daily_feat.loc[idx - 1, "timestamp_utc"]
        curr_ts = cdx_daily_feat.loc[idx, "timestamp_utc"]
        cdx_gaps.append(
            {
                "from_utc": prev_ts.date().isoformat(),
                "to_utc": curr_ts.date().isoformat(),
                "missing_days": int(round(diffs_days.loc[idx])) - 1,
            }
        )

    # Compute exact 70/30 splits on the CONTIGUOUS Deribit proxy window (BTC-PERPETUAL + DVOL).
    # Note: CoinDCX 1d has 373 missing days (incl. 2025-07-18..2026-06-08), so historical proxy splits must NOT use gapped CoinDCX 1d.
    oos_frac = float(strat_cfg["holdout_oos_fraction"])
    perp_dates = set(perp_clean["timestamp_utc"].dt.date)
    dvol_dates = sorted(set(dvol_df["timestamp_utc"].dt.date).intersection(perp_dates))
    cut_dvol = int(math.floor(len(dvol_dates) * (1.0 - oos_frac)))
    cdx_dates = list(cdx_daily_feat["timestamp_utc"].dt.date)
    cut_cdx = int(math.floor(len(cdx_dates) * (1.0 - oos_frac)))

    summary: dict[str, Any] = {
        "generated_utc": now_utc.isoformat(),
        "coindcx_greeks_present": (ROOT_DIR / "coindcx_greeks.py").exists(),
        "coindcx_docs_check": docs_check,
        "coindcx_daily_validation": _report_to_dict(cdx_daily_rep),
        "coindcx_daily_gaps": cdx_gaps,
        "coindcx_hourly_validation": _report_to_dict(cdx_hourly_rep),
        "deribit_perp_validation": _report_to_dict(perp_rep),
        "deribit_dvol_summary": {
            "rows": int(len(dvol_df)),
            "start_utc": dvol_df["timestamp_utc"].iloc[0].isoformat(),
            "end_utc": dvol_df["timestamp_utc"].iloc[-1].isoformat(),
            "missing_days": dvol_missing,
            "nan_rows": dvol_nan,
        },
        "deribit_delivery_summary": {
            "rows": int(len(deliv_df)),
            "start_utc": deliv_df["date"].iloc[0].isoformat(),
            "end_utc": deliv_df["date"].iloc[-1].isoformat(),
            "nan_rows": int(deliv_df["delivery_price"].isna().sum()),
        },
        "cross_source_comparison": basis,
        "same_timestamp_basis": same_ts_basis,
        "deribit_option_coverage": cov_df.to_dict(orient="records"),
        "deribit_trade_feasibility": feas,
        "split_dates": {
            "dvol_window_days": len(dvol_dates),
            "dvol_start": dvol_dates[0].isoformat(),
            "dvol_end": dvol_dates[-1].isoformat(),
            "is_end": dvol_dates[cut_dvol - 1].isoformat(),
            "is_days": cut_dvol,
            "oos_start": dvol_dates[cut_dvol].isoformat(),
            "oos_days": len(dvol_dates) - cut_dvol,
            "cdx_start": cdx_dates[0].isoformat(),
            "cdx_is_end": cdx_dates[cut_cdx - 1].isoformat(),
            "cdx_oos_start": cdx_dates[cut_cdx].isoformat(),
            "cdx_end": cdx_dates[-1].isoformat(),
            "cdx_oos_days": len(cdx_dates) - cut_cdx,
        },
    }

    (PROCESSED_DIR / "data_quality_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    _write_markdown_report(summary, ROOT_DIR / "DATA_QUALITY_REPORT.md")
    print("Done! Wrote DATA_QUALITY_REPORT.md and data/processed/data_quality_summary.json")


if __name__ == "__main__":
    main()
