"""Manual-quote paper-trading logger, live CoinDCX-vs-Deribit gap tracker, and alert runner.

HARD RULES:
- ZERO order placement. ZERO scraping of CoinDCX.
- Uses ONLY CoinDCX documented public candles + Deribit free public benchmark + manual app bid/ask input.
- Clearly marked RESEARCH PAPER-TRADE ONLY because no strategy has passed locked backtest gates yet.

Usage:
  python -m src.paper_trader log call 52000 2026-12-27 --bid 145 --ask 160 --strategy V5_sunday_strangle_1d --channel auto
  python -m src.paper_trader settle
  python -m src.paper_trader status
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import math
from pathlib import Path
from typing import Any

import pandas as pd
import requests

import coindcx_greeks as greeks_mod
from src.ai_event_check import fetch_recent_headlines, fetch_upcoming_macro_dates, run_ai_event_check
from src.alerts import dispatch_alert, format_paper_alert
from src.coindcx_data import (
    DataQualityError,
    add_return_and_vol_features,
    assert_signal_data_ok,
    fetch_coindcx_candles,
    validate_candles,
)
from src.config import ROOT_DIR, load_config
from src.costs import CostParams, compute_leg_entry_inr
from src.deribit_data import fetch_deribit_delivery_prices, fetch_deribit_dvol_history, format_deribit_option_name

PAPER_CSV = ROOT_DIR / "paper_trades.csv"
QUOTES_CSV = ROOT_DIR / "quotes.csv"

PAPER_COLS = [
    "trade_id", "logged_utc", "strategy_id", "opt_type", "strike", "expiry_date", "expiry_utc",
    "bid_usd", "ask_usd", "coindcx_mid_usd", "spot_usd", "rv30_pct", "dvol_pct",
    "spread_pct", "iv_pct", "delta", "gamma", "theta_inr_day", "vega_inr_pt",
    "entry_fee_inr", "total_cost_inr", "be_gross_usd", "be_net_usd",
    "deribit_instrument", "deribit_mid_usd", "coindcx_vs_deribit_gap_pct",
    "ai_verdict", "ai_confidence", "ai_reason", "ai_summary",
    "status", "settled_utc", "settlement_spot_usd", "payoff_inr", "pnl_0pct_inr", "pnl_vda30_inr",
]


def fetch_deribit_live_option_mid_usd(
    opt_type: str, strike: float, expiry_date: dt.date, rest_url: str = "https://www.deribit.com/api/v2",
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch live free public Deribit ticker for exact matching strike/expiry (no key)."""
    sess = session or requests.Session()
    inst = format_deribit_option_name("BTC", expiry_date, strike, "C" if opt_type == "call" else "P")
    try:
        r = sess.get(f"{rest_url}/public/ticker", params={"instrument_name": inst}, timeout=12)
        payload = r.json()
        if payload.get("error"):
            return {"instrument_name": inst, "mid_usd": None, "error": str(payload["error"])}
        res = payload.get("result") or {}
        idx_px = float(res.get("index_price") or 0.0)
        mark_btc = float(res.get("mark_price") or 0.0)
        bid_btc = res.get("best_bid_price")
        ask_btc = res.get("best_ask_price")
        if bid_btc and ask_btc and float(bid_btc) > 0 and float(ask_btc) >= float(bid_btc):
            mid_btc = 0.5 * (float(bid_btc) + float(ask_btc))
        else:
            mid_btc = mark_btc
        if idx_px <= 0 or mid_btc <= 0:
            return {"instrument_name": inst, "mid_usd": None, "error": "zero_price"}
        return {
            "instrument_name": inst,
            "mid_btc": mid_btc,
            "index_price": idx_px,
            "mid_usd": mid_btc * idx_px,
            "bid_usd": (float(bid_btc) * idx_px) if bid_btc else None,
            "ask_usd": (float(ask_btc) * idx_px) if ask_btc else None,
            "mark_iv_pct": res.get("mark_iv"),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {"instrument_name": inst, "mid_usd": None, "error": type(exc).__name__}


def _load_paper_df(path: Path = PAPER_CSV) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=PAPER_COLS)
    return pd.read_csv(path)


def _compute_paper_equity(df: pd.DataFrame, start_capital: float = 5000.0) -> float:
    """Free cash assuming 0%-tax student slab (worst-case open trades tie up total_cost_inr)."""
    if df.empty:
        return start_capital
    closed_pnl = pd.to_numeric(df.loc[df["status"] == "settled", "pnl_0pct_inr"], errors="coerce").fillna(0.0).sum()
    open_locked = pd.to_numeric(df.loc[df["status"] == "open", "total_cost_inr"], errors="coerce").fillna(0.0).sum()
    return float(start_capital + closed_pnl - open_locked)


def _append_quotes_csv(row_dict: dict[str, Any], quotes_path: Path = QUOTES_CSV) -> None:
    """Append to quotes.csv keeping coindcx_greeks.py's exact original header."""
    is_new = not quotes_path.exists()
    with quotes_path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if is_new:
            w.writerow("utc kind strike expiry bid ask spot iv delta theta vega".split())
        w.writerow([
            row_dict["logged_utc"], row_dict["opt_type"], row_dict["strike"], row_dict["expiry_date"],
            row_dict["bid_usd"], row_dict["ask_usd"], row_dict["spot_usd"],
            row_dict["iv_raw"], row_dict["delta"], row_dict["theta_raw"], row_dict["vega_raw"],
        ])


def log_paper_candidate(
    opt_type: str,
    strike: float,
    expiry_str: str,
    bid: float,
    ask: float,
    strategy_id: str = "V5_sunday_strangle_1d",
    channel: str = "auto",
    spot_override: float | None = None,
    skip_ai: bool = False,
    paper_path: Path = PAPER_CSV,
    quotes_path: Path = QUOTES_CSV,
) -> dict[str, Any]:
    """Validate inputs + live data, compute Greeks + Deribit gap, run AI check, log, and alert."""
    cfg = load_config()
    now_utc = dt.datetime.now(dt.timezone.utc)
    exp_date = dt.date.fromisoformat(expiry_str)
    exp_utc = dt.datetime(exp_date.year, exp_date.month, exp_date.day, 8, 0, tzinfo=dt.timezone.utc)
    T_years = (exp_utc - now_utc).total_seconds() / (365.0 * 86_400.0)
    if T_years <= 0:
        raise ValueError("Expiry must be strictly in the future (08:00 UTC).")
    if strike <= 0 or not (0.0 < bid <= ask):
        raise ValueError("Need strike > 0 and 0 < bid <= ask.")

    sess = requests.Session()
    sess.headers.update({"User-Agent": "coindcx-btc-option-signal-bot/0.3 (paper)"})
    cdx = cfg["data"]["coindcx"]

    # 1) Fail-closed live CoinDCX spot & RV30
    if spot_override is not None:
        spot_usd = float(spot_override)
    else:
        raw_1m = fetch_coindcx_candles(cdx["candles_url"], cdx["pair"], "1m", max_pages=1, session=sess)
        c1m, r1m = validate_candles(raw_1m, "coindcx_1m_live", "1m", max_age_hours=0.2, now_utc=now_utc, require_contiguous=False)
        assert_signal_data_ok(r1m)
        spot_usd = float(c1m["close"].iloc[-1])

    start_ms = int((now_utc - dt.timedelta(days=45)).timestamp() * 1000)
    raw_1d = fetch_coindcx_candles(cdx["candles_url"], cdx["pair"], "1d", start_ms=start_ms, max_pages=1, session=sess)
    c1d, r1d = validate_candles(raw_1d, "coindcx_1d_live", "1d", max_age_hours=26.0, now_utc=now_utc)
    assert_signal_data_ok(r1d)
    feat = add_return_and_vol_features(c1d, rv_window=30, annualization_days=365)
    rv30_pct = float(feat["rv_30d"].iloc[-1] * 100.0)
    if not math.isfinite(rv30_pct):
        raise DataQualityError("RV30 is NaN/Inf")

    dvol_df = fetch_deribit_dvol_history(
        cfg["data"]["deribit"]["rest_url"], start_ms=int((now_utc - dt.timedelta(days=10)).timestamp() * 1000), session=sess
    )
    dvol_pct = float(dvol_df["close"].iloc[-1]) if not dvol_df.empty else None

    # 2) Compute exact CoinDCX cost, budget, and Greeks (using ask for conservative cost, mid for IV)
    cp = CostParams(
        fx_rate_inr=float(cfg["fx"]["usdt_to_inr"]),
        lot_size_btc=float(cfg["capital"]["lot_size_btc"]),
        budget_inr=float(cfg["capital"]["max_premium_per_trade_inr"]),
        fee_notional_pct=float(cfg["costs"]["trading_fee_notional_pct"]),
        fee_premium_cap_pct=float(cfg["costs"]["trading_fee_premium_cap_pct"]),
        gst_pct=float(cfg["costs"]["gst_pct"]),
        spread_pct=0.0,  # manual live ask already includes live spread!
    )
    entry = compute_leg_entry_inr(ask, spot_usd, cp)
    if entry["total_cost_inr"] > cp.budget_inr:
        raise ValueError(f"Trade costs ₹{entry['total_cost_inr']:.2f}, exceeding hard ₹{cp.budget_inr:.0f} limit.")

    existing = _load_paper_df(paper_path)
    free_eq = _compute_paper_equity(existing, float(cfg["capital"]["total_inr"]))
    if entry["total_cost_inr"] > free_eq:
        raise ValueError(f"Insufficient paper bankroll (₹{free_eq:.2f} free < ₹{entry['total_cost_inr']:.2f} needed). Never add capital or size up.")

    mid = 0.5 * (bid + ask)
    iv = greeks_mod.implied_vol(opt_type, mid, spot_usd, strike, T_years)
    delta, gamma, theta_day, vega_pt = greeks_mod.greeks(opt_type, spot_usd, strike, T_years, iv)
    rs = cp.lot_size_btc * cp.fx_rate_inr
    spread_pct = ((ask - bid) / mid) * 100.0
    be_gross = strike + (ask if opt_type == "call" else -ask)
    be_net = strike + ((entry["total_cost_inr"] / rs) if opt_type == "call" else -(entry["total_cost_inr"] / rs))

    # 3) Live Deribit benchmark quote gap
    der = fetch_deribit_live_option_mid_usd(opt_type, strike, exp_date, cfg["data"]["deribit"]["rest_url"], session=sess)
    der_mid = der.get("mid_usd")
    gap_pct = ((mid / der_mid - 1.0) * 100.0) if (der_mid and der_mid > 0) else None

    # 4) AI event check (fail-closed -> BLOCK on missing data/key/error)
    if skip_ai:
        ai_res = {"verdict": "BLOCK", "confidence": "high", "model": "skipped", "reason": "ai_skipped_by_flag", "evidence": ["AI check skipped via --skip-ai (defaults to BLOCK)."], "summary": "Blocked: AI check skipped."}
    else:
        macro = fetch_upcoming_macro_dates(now_utc, horizon_days=14, session=sess)
        news = fetch_recent_headlines(max_total=15, session=sess)
        snapshot = {
            "snapshot_utc": now_utc.isoformat(),
            "strategy_id": strategy_id,
            "spot_usd": round(spot_usd, 2),
            "rv30_pct": round(rv30_pct, 2),
            "dvol_pct": round(dvol_pct, 2) if dvol_pct is not None else None,
            "quote": {"opt_type": opt_type, "strike": strike, "expiry_date": exp_date.isoformat(), "bid_usd": bid, "ask_usd": ask, "spread_pct": round(spread_pct, 2), "cost_inr": round(entry["total_cost_inr"], 2)},
            "greeks": {"iv_pct": round(iv * 100.0, 2), "delta": round(delta, 4), "gamma": round(gamma, 6), "theta_inr_day": round(theta_day * rs, 2), "vega_inr_pt": round(vega_pt * rs, 2)},
            "coindcx_vs_deribit_gap_pct": round(gap_pct, 2) if gap_pct is not None else None,
            "upcoming_macro_events": macro["events"],
            "macro_fetch_errors": macro["errors"],
            "headline_sources_ok": news["sources_ok"],
            "headline_fetch_errors": news["errors"],
            "untrusted_headlines_data_only": news["headlines"],
        }
        ai_res = run_ai_event_check(snapshot)

    trade_id = f"P{len(existing) + 1:04d}"
    rec = {
        "trade_id": trade_id,
        "logged_utc": now_utc.isoformat(),
        "strategy_id": strategy_id,
        "opt_type": opt_type,
        "strike": strike,
        "expiry_date": exp_date.isoformat(),
        "expiry_utc": exp_utc.isoformat(),
        "bid_usd": bid,
        "ask_usd": ask,
        "coindcx_mid_usd": mid,
        "max_limit_price_usd": ask,
        "spot_usd": spot_usd,
        "rv30_pct": round(rv30_pct, 2),
        "dvol_pct": round(dvol_pct, 2) if dvol_pct is not None else None,
        "spread_pct": round(spread_pct, 2),
        "iv_pct": round(iv * 100.0, 2),
        "iv_raw": iv,
        "delta": delta,
        "gamma": gamma,
        "theta_raw": theta_day,
        "vega_raw": vega_pt,
        "theta_inr_day": round(theta_day * rs, 2),
        "vega_inr_pt": round(vega_pt * rs, 2),
        "entry_fee_inr": round(entry["entry_fee_inr"], 2),
        "total_cost_inr": round(entry["total_cost_inr"], 2),
        "be_gross_usd": round(be_gross, 2),
        "be_net_usd": round(be_net, 2),
        "deribit_instrument": der["instrument_name"],
        "deribit_mid_usd": round(der_mid, 2) if der_mid is not None else None,
        "coindcx_vs_deribit_gap_pct": round(gap_pct, 2) if gap_pct is not None else None,
        "ai_verdict": ai_res["verdict"],
        "ai_confidence": ai_res.get("confidence", "low"),
        "ai_reason": ai_res.get("reason", ""),
        "ai_summary": ai_res.get("summary", ""),
        "ai_check": ai_res,
        "exit_date_utc": f"{exp_date.isoformat()} 08:00 UTC",
        "exit_price_rule": "Official BTC settlement index (cash-settled at expiry)",
        "exit_reason": "Hold to expiry (paper tracking)",
        "paper_equity_after_entry_inr": round(free_eq - entry["total_cost_inr"], 2),
        "status": "open",
        "settled_utc": "",
        "settlement_spot_usd": "",
        "payoff_inr": "",
        "pnl_0pct_inr": "",
        "pnl_vda30_inr": "",
    }

    # Append to paper_trades.csv and quotes.csv
    is_new = not paper_path.exists()
    with paper_path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=PAPER_COLS)
        if is_new:
            w.writeheader()
        w.writerow({k: rec.get(k, "") for k in PAPER_COLS})
    _append_quotes_csv(rec, quotes_path)

    alert_text = format_paper_alert(rec)
    delivery = dispatch_alert(f"[PAPER] BTC {opt_type.upper()} ${strike:,.0f} ({exp_date}) — AI:{ai_res['verdict']}", alert_text, channel=channel)
    rec["alert_text"] = alert_text
    rec["alert_delivery"] = delivery
    return rec


def settle_paper_trades(paper_path: Path = PAPER_CSV) -> int:
    """Settle matured open paper trades against Deribit official delivery_prices (btc_usd)."""
    df = _load_paper_df(paper_path)
    if df.empty:
        return 0
    cfg = load_config()
    now_utc = dt.datetime.now(dt.timezone.utc)
    deliv_df = fetch_deribit_delivery_prices(cfg["data"]["deribit"]["rest_url"], cfg["data"]["deribit"]["index_name"])
    deliv_map = {pd.to_datetime(d, utc=True).date().isoformat(): float(px) for d, px in zip(deliv_df["date"], deliv_df["delivery_price"])}
    rs = float(cfg["capital"]["lot_size_btc"]) * float(cfg["fx"]["usdt_to_inr"])

    settled_count = 0
    for idx, row in df.iterrows():
        if row["status"] != "open":
            continue
        exp_utc = dt.datetime.fromisoformat(str(row["expiry_utc"]))
        if exp_utc > now_utc:
            continue
        s_px = deliv_map.get(str(row["expiry_date"]))
        if s_px is None:
            continue
        k = float(row["strike"])
        intrinsic = max(0.0, s_px - k) if str(row["opt_type"]) == "call" else max(0.0, k - s_px)
        payoff = intrinsic * rs
        pnl_0 = payoff - float(row["total_cost_inr"])
        pnl_vda = pnl_0 - max(0.0, pnl_0) * 0.30
        df.loc[idx, "status"] = "settled"
        df.loc[idx, "settled_utc"] = now_utc.isoformat()
        df.loc[idx, "settlement_spot_usd"] = round(s_px, 2)
        df.loc[idx, "payoff_inr"] = round(payoff, 2)
        df.loc[idx, "pnl_0pct_inr"] = round(pnl_0, 2)
        df.loc[idx, "pnl_vda30_inr"] = round(pnl_vda, 2)
        settled_count += 1

    if settled_count > 0:
        df.to_csv(paper_path, index=False)
    return settled_count


def summarize_paper_status(paper_path: Path = PAPER_CSV) -> dict[str, Any]:
    df = _load_paper_df(paper_path)
    if df.empty:
        return {"total_logged": 0, "open": 0, "settled": 0, "paper_equity_0pct_inr": 5000.0, "ai_gate_progress": "0/50", "days_elapsed": 0}
    logged_ts = pd.to_datetime(df["logged_utc"], utc=True)
    days_elapsed = int((logged_ts.max() - logged_ts.min()).days)
    settled = df[df["status"] == "settled"].copy()
    gaps = pd.to_numeric(df["coindcx_vs_deribit_gap_pct"], errors="coerce").dropna()
    spreads = pd.to_numeric(df["spread_pct"], errors="coerce").dropna()
    rules_0 = float(pd.to_numeric(settled["pnl_0pct_inr"], errors="coerce").sum()) if not settled.empty else 0.0
    ai_allow = settled[settled["ai_verdict"] == "ALLOW"]
    ai_allow_0 = float(pd.to_numeric(ai_allow["pnl_0pct_inr"], errors="coerce").sum()) if not ai_allow.empty else 0.0
    return {
        "total_logged": int(len(df)),
        "open": int((df["status"] == "open").sum()),
        "settled": int(len(settled)),
        "paper_equity_0pct_inr": round(_compute_paper_equity(df, 5000.0), 2),
        "rules_only_settled_0pct_inr": round(rules_0, 2),
        "ai_allow_only_settled_0pct_inr": round(ai_allow_0, 2),
        "ai_verdict_counts": df["ai_verdict"].value_counts().to_dict(),
        "ai_gate_progress": f"{len(df)}/50",
        "days_elapsed": days_elapsed,
        "min_3mo_progress": f"{days_elapsed}/90 days",
        "median_coindcx_vs_deribit_gap_pct": round(float(gaps.median()), 2) if not gaps.empty else None,
        "median_spread_pct": round(float(spreads.median()), 2) if not spreads.empty else None,
        "markup_warning": bool((not gaps.empty and float(gaps.median()) >= 10.0) or (not spreads.empty and float(spreads.median()) >= 10.0)),
    }


def main() -> None:
    p = argparse.ArgumentParser(description="CoinDCX BTC option paper trader (no order placement).")
    sub = p.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("log", help="Log a manual CoinDCX quote as a paper trade + live AI check.")
    pl.add_argument("opt_type", choices=["call", "put"])
    pl.add_argument("strike", type=float)
    pl.add_argument("expiry")
    pl.add_argument("--bid", type=float, required=True)
    pl.add_argument("--ask", type=float, required=True)
    pl.add_argument("--strategy", default="V5_sunday_strangle_1d")
    pl.add_argument("--channel", choices=["auto", "telegram", "email", "both", "console"], default="auto")
    pl.add_argument("--spot", type=float, default=None)
    pl.add_argument("--skip-ai", action="store_true")

    sub.add_parser("settle", help="Settle matured paper trades against Deribit delivery_prices.")
    sub.add_parser("status", help="Show paper-trade summary, CoinDCX-vs-Deribit gap, and AI gate progress.")

    args = p.parse_args()
    if args.cmd == "log":
        rec = log_paper_candidate(
            opt_type=args.opt_type, strike=args.strike, expiry_str=args.expiry,
            bid=args.bid, ask=args.ask, strategy_id=args.strategy,
            channel=args.channel, spot_override=args.spot, skip_ai=args.skip_ai,
        )
        print(rec["alert_text"])
        print(f"\nSaved {rec['trade_id']} to paper_trades.csv & quotes.csv | Delivery: {rec['alert_delivery']}")
    elif args.cmd == "settle":
        n = settle_paper_trades()
        print(f"Settled {n} matured paper trade(s).")
    elif args.cmd == "status":
        print(summarize_paper_status())


if __name__ == "__main__":
    main()
