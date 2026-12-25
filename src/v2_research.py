"""V2 multi-strategy long-only BTC option research harness (Deribit proxy).

Strictly enforces:
- Causal signals (zero look-ahead) + causal early take-profit (trigger on 60m close, fill next 60m open - half-spread).
- Whole 0.01 BTC lots, ₹500 max premium+fees (combined for strangles), ₹5,000 capital, permanent ruin stop.
- Real CoinDCX fees (0.01% notional capped at 4% premium + 18% GST), spreads 1%/3%/5%/10%, no temp offers.
- Both 0% student business-income slab and harsher 30% crypto VDA tax (no loss set-off).
- Multiple-testing Bonferroni-adjusted CI (M = 12) + 2-half & 4-block walk-forward stability checks.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests

import coindcx_greeks as greeks_mod
from src.config import PROCESSED_DIR, RAW_DIR, ROOT_DIR, load_config
from src.costs import (
    CostParams,
    apply_taxes,
    compute_leg_entry_inr,
    compute_leg_settlement_inr,
    fx_rate_cut_stress,
    spread_adjusted_exit_price,
)
from src.deribit_data import fetch_deribit_tv_candles, format_deribit_option_name
from src.stats import bootstrap_mean_ci, longest_losing_streak, profit_without_top_k, simulate_ruin_probability
from src.strike_selector import _candidate_steps, _generate_strikes, compute_greeks_safe

M_STRATEGIES = 12
BONF_ALPHA = 0.05 / M_STRATEGIES  # 0.004167 -> 99.583% two-sided CI


@dataclass(frozen=True)
class V2StrategySpec:
    strategy_id: str
    mode: str            # "single" | "strangle"
    dte_days: int        # 1 or 2
    signal_col: str      # column name in v2 signal table
    tp_mult: float | None = None  # e.g., 2.5 for +150% causal take-profit


V2_SPECS: list[V2StrategySpec] = [
    V2StrategySpec("V1_trend_ma_1d", "single", 1, "sig_v1"),
    V2StrategySpec("V2_squeeze_brk10_1d", "single", 1, "sig_v2"),
    V2StrategySpec("V3_brk10_1d", "single", 1, "sig_v3"),
    V2StrategySpec("V4a_rsi2_rev_1d", "single", 1, "sig_v4a"),
    V2StrategySpec("V4b_bigmove_fade_1d", "single", 1, "sig_v4b"),
    V2StrategySpec("V4c_bigmove_follow_1d", "single", 1, "sig_v4c"),
    V2StrategySpec("V5_sunday_strangle_1d", "strangle", 1, "sig_v5"),
    V2StrategySpec("V6_dvol_lt_rv30_strangle_1d", "strangle", 1, "sig_v6"),
    V2StrategySpec("V7_nr7_strangle_1d", "strangle", 1, "sig_v7"),
    V2StrategySpec("V8_brk10_trend_2d", "single", 2, "sig_v8"),
    V2StrategySpec("V9_brk10_tp150_1d", "single", 1, "sig_v3", tp_mult=2.5),
    V2StrategySpec("V10_bigmove_follow_tp150_1d", "single", 1, "sig_v4c", tp_mult=2.5),
]


def build_v2_signals(perp_1d_df: pd.DataFrame, dvol_1d_df: pd.DataFrame) -> pd.DataFrame:
    """Build strictly causal daily signals for all 12 locked V2 strategies."""
    p = perp_1d_df.copy().sort_values("time_ms").drop_duplicates(subset=["time_ms"]).reset_index(drop=True)
    diffs = p["time_ms"].diff().dropna()
    if (diffs != 86_400_000).any():
        raise ValueError("Signal underlying must be contiguous daily bars.")

    p["bar_open_utc"] = pd.to_datetime(p["time_ms"], unit="ms", utc=True)
    p["decision_utc"] = p["bar_open_utc"] + pd.Timedelta(days=1)
    p["bar_date"] = p["bar_open_utc"].dt.date
    p["decision_date"] = p["decision_utc"].dt.date

    # Strictly causal rolling indicators (all use bars <= i; breakout/NR7 shift(1) exclude bar i!).
    p["ret1"] = p["close"].pct_change()
    p["log_ret"] = np.log(p["close"] / p["close"].shift(1))
    p["rv7"] = p["log_ret"].rolling(7, min_periods=7).std(ddof=1) * math.sqrt(365.0)
    p["rv30"] = p["log_ret"].rolling(30, min_periods=30).std(ddof=1) * math.sqrt(365.0)
    p["sma20"] = p["close"].rolling(20, min_periods=20).mean()
    p["sma50"] = p["close"].rolling(50, min_periods=50).mean()
    p["hi10"] = p["high"].shift(1).rolling(10, min_periods=10).max()
    p["lo10"] = p["low"].shift(1).rolling(10, min_periods=10).min()
    p["rng"] = p["high"] - p["low"]
    p["prior_6_min_rng"] = p["rng"].shift(1).rolling(6, min_periods=6).min()

    # Wilder RSI(2) (strictly causal recursive EWM).
    delta = p["close"].diff()
    gain = delta.clip(lower=0.0).ewm(alpha=0.5, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=0.5, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    p["rsi2"] = np.where(loss == 0.0, np.where(gain == 0.0, 50.0, 100.0), 100.0 - 100.0 / (1.0 + rs))

    # Align DVOL stamped `D 00:00 UTC` (closes `D+1 00:00 UTC`, 8h strictly BEFORE decision_utc).
    dv = dvol_1d_df.copy().sort_values("time_ms").drop_duplicates(subset=["time_ms"])
    dv["bar_date"] = pd.to_datetime(dv["time_ms"], unit="ms", utc=True).dt.date
    dv["dvol_close_utc"] = pd.to_datetime(dv["time_ms"], unit="ms", utc=True) + pd.Timedelta(days=1)
    p = p.merge(
        dv[["bar_date", "close", "dvol_close_utc"]].rename(columns={"close": "dvol_prior_pct"}),
        on="bar_date",
        how="left",
    )
    ok_dv = p["dvol_close_utc"].notna()
    if (p.loc[ok_dv, "dvol_close_utc"] >= p.loc[ok_dv, "decision_utc"]).any():
        raise RuntimeError("DVOL look-ahead detected!")

    p = p[(p["decision_date"] >= dt.date(2021, 3, 24)) & (p["decision_date"] <= dt.date(2026, 12, 23))].reset_index(drop=True)

    # Signals
    v1_c = (p["close"] > p["sma20"]) & (p["sma20"] > p["sma50"]) & (p["ret1"] > 0)
    v1_p = (p["close"] < p["sma20"]) & (p["sma20"] < p["sma50"]) & (p["ret1"] < 0)
    p["sig_v1"] = np.where(v1_c, "call", np.where(v1_p, "put", None))

    brk10_c = p["hi10"].notna() & (p["close"] > p["hi10"])
    brk10_p = p["lo10"].notna() & (p["close"] < p["lo10"])
    p["sig_v3"] = np.where(brk10_c, "call", np.where(brk10_p, "put", None))

    sqz = p["rv7"].notna() & p["rv30"].notna() & (p["rv7"] < p["rv30"])
    p["sig_v2"] = np.where(sqz & brk10_c, "call", np.where(sqz & brk10_p, "put", None))

    p["sig_v4a"] = np.where(p["rsi2"] < 10.0, "call", np.where(p["rsi2"] > 90.0, "put", None))
    p["sig_v4b"] = np.where(p["ret1"] < -0.04, "call", np.where(p["ret1"] > 0.04, "put", None))
    p["sig_v4c"] = np.where(p["ret1"] > 0.04, "call", np.where(p["ret1"] < -0.04, "put", None))

    p["sig_v5"] = p["decision_utc"].dt.dayofweek == 6  # Sunday 08:00 UTC -> Monday 08:00 UTC
    p["sig_v6"] = p["dvol_prior_pct"].notna() & p["rv30"].notna() & ((p["dvol_prior_pct"] / 100.0) < p["rv30"])
    p["sig_v7"] = p["prior_6_min_rng"].notna() & (p["rng"] < p["prior_6_min_rng"])

    v8_c = brk10_c & p["sma50"].notna() & (p["close"] > p["sma50"])
    v8_p = brk10_p & p["sma50"].notna() & (p["close"] < p["sma50"])
    p["sig_v8"] = np.where(v8_c, "call", np.where(v8_p, "put", None))
    return p


class CachedDeribitV2Client:
    """Thread-safe disk-cached Deribit option candle client with polite rate limiting."""

    def __init__(self, deliv_df: pd.DataFrame, cache_dir: Path | None = None, min_interval_sec: float = 0.09) -> None:
        self.rest_url = "https://www.deribit.com/api/v2"
        self.cache_dir = cache_dir or (RAW_DIR / "deribit_option_cache")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_interval_sec = min_interval_sec
        self._rate_lock = threading.Lock()
        self._last_req = 0.0
        self._mem_lock = threading.Lock()
        self._mem: dict[str, list[dict[str, Any]]] = {}
        self._tl = threading.local()
        self.deliv_by_date: dict[dt.date, float] = {
            pd.to_datetime(d, utc=True).date(): float(px)
            for d, px in zip(deliv_df["date"], deliv_df["delivery_price"])
        }

    def _session(self) -> requests.Session:
        s = getattr(self._tl, "sess", None)
        if s is None:
            s = requests.Session()
            s.headers.update({"User-Agent": "coindcx-btc-option-signal-bot/0.2 (research)"})
            self._tl.sess = s
        return s

    def _throttle(self) -> None:
        with self._rate_lock:
            now = time.monotonic()
            wait = self.min_interval_sec - (now - self._last_req)
            if wait > 0:
                time.sleep(wait)
            self._last_req = time.monotonic()

    def get_candles(
        self, instrument_name: str, start_ms: int, end_ms: int, resolution: str, cache_tag: str
    ) -> list[dict[str, Any]]:
        key = f"{instrument_name}_{resolution}_{cache_tag}"
        with self._mem_lock:
            if key in self._mem:
                return self._mem[key]
        cf = self.cache_dir / f"{key}.json"
        if cf.exists():
            try:
                rows = json.loads(cf.read_text(encoding="utf-8")).get("rows", [])
                with self._mem_lock:
                    self._mem[key] = rows
                return rows
            except Exception:
                pass

        self._throttle()
        df, err = fetch_deribit_tv_candles(
            self.rest_url, instrument_name, start_ms, end_ms, resolution=resolution, session=self._session()
        )
        rows = []
        if err is None and not df.empty:
            for rec in df.to_dict(orient="records"):
                rows.append(
                    {
                        "time_ms": int(rec["time_ms"]),
                        "open": float(rec["open"]),
                        "high": float(rec["high"]),
                        "low": float(rec["low"]),
                        "close": float(rec["close"]),
                        "volume": float(rec["volume"]),
                    }
                )
        payload = {"instrument_name": instrument_name, "resolution": resolution, "error": err, "rows": rows}
        tmp = cf.with_suffix(f".{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(cf)
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            if not cf.exists():
                cf.write_text(json.dumps(payload), encoding="utf-8")
        with self._mem_lock:
            self._mem[key] = rows
        return rows

    def get_perp_hourly_open_map(self, start_date: dt.date, end_date: dt.date) -> dict[int, float]:
        """Fetch BTC-PERPETUAL 60m candle opens (cached by quarter) for exact inverse-BTC->USD exit pricing."""
        out: dict[int, float] = {}
        cur = dt.date(start_date.year, ((start_date.month - 1) // 3) * 3 + 1, 1)
        while cur <= end_date:
            # Next quarter start
            m = cur.month + 3
            y = cur.year + (1 if m > 12 else 0)
            m = m if m <= 12 else m - 12
            nxt = dt.date(y, m, 1)
            q_end = min(end_date + dt.timedelta(days=2), nxt)
            s_ms = int(dt.datetime(cur.year, cur.month, cur.day, 0, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
            e_ms = int(dt.datetime(q_end.year, q_end.month, q_end.day, 23, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
            tag = f"{cur.year}Q{(cur.month - 1) // 3 + 1}"
            rows = self.get_candles("BTC-PERPETUAL", s_ms, e_ms, "60", tag)
            for r in rows:
                out[int(r["time_ms"])] = float(r["open"])
            cur = nxt
        return out

    def fetch_best_leg(
        self,
        decision_utc: dt.datetime,
        spot_usd: float,
        opt_type: str,
        dte_days: int,
        budget_inr: float,
        ref_cost_params: CostParams,
        dvol_pct: float | None,
        min_volume_btc: float = 0.1,
    ) -> dict[str, Any] | None:
        """Fetch nearest-ATM affordable strike and full 60m path (for causal TP evaluation & exact spread re-pricing)."""
        expiry_date = decision_utc.date() + dt.timedelta(days=dte_days)
        expiry_utc = dt.datetime(expiry_date.year, expiry_date.month, expiry_date.day, 8, 0, tzinfo=dt.timezone.utc)
        settle = self.deliv_by_date.get(expiry_date)
        if settle is None or expiry_utc <= decision_utc:
            return None

        dec_ms = int(decision_utc.timestamp() * 1000)
        exp_ms = int(expiry_utc.timestamp() * 1000)
        T_years = (expiry_utc - decision_utc).total_seconds() / (365.0 * 86_400.0)
        opt_code = "C" if opt_type == "call" else "P"
        vol = max(0.20, min(2.00, (dvol_pct / 100.0) if dvol_pct else 0.60))

        for step in _candidate_steps(spot_usd):
            strikes = _generate_strikes(spot_usd, opt_type, step, max_moneyness_pct=0.25 if dte_days <= 2 else 0.65)
            if not strikes:
                continue
            start_idx = len(strikes) - 1
            for i, k in enumerate(strikes):
                try:
                    est_usd = greeks_mod.bs(opt_type, spot_usd, float(k), T_years, vol)
                    c = compute_leg_entry_inr(est_usd, spot_usd, ref_cost_params)["total_cost_inr"]
                    if c <= budget_inr:
                        start_idx = max(0, i - 1)
                        break
                except ValueError:
                    continue

            def _probe(k_val: int) -> dict[str, Any] | None:
                inst = format_deribit_option_name("BTC", expiry_date, k_val, opt_code)
                d_start = min(dec_ms - 86_400_000, exp_ms - 40 * 86_400_000)
                d_rows = self.get_candles(inst, d_start, exp_ms + 3_600_000, "1D", "full")
                if not d_rows:
                    return None
                post_d = [r for r in d_rows if dec_ms - 3_600_000 <= r["time_ms"] < dec_ms + 86_400_000]
                vol_btc = float(sum(r["volume"] for r in post_d)) if post_d else 0.0
                if vol_btc < min_volume_btc:
                    return None
                # Fetch full 60m path from decision_utc to expiry (for BOTH exact entry open & causal TP checks!)
                h_tag = decision_utc.strftime("%Y%m%d%H") + "_life"
                h_rows = self.get_candles(inst, dec_ms, exp_ms, "60", h_tag)
                max_wait_ms = 4 * 3_600_000
                valid_entry_h = [
                    r for r in h_rows
                    if dec_ms <= r["time_ms"] <= dec_ms + max_wait_ms and r["open"] > 0.0 and r["volume"] > 0.0
                ]
                if valid_entry_h:
                    first = min(valid_entry_h, key=lambda r: r["time_ms"])
                    fill_ms, px_btc, src = int(first["time_ms"]), float(first["open"]), "60m_open"
                else:
                    strict_d = [r for r in d_rows if r["time_ms"] >= dec_ms and r["open"] > 0.0 and r["volume"] > 0.0]
                    if not strict_d:
                        return None
                    first = min(strict_d, key=lambda r: r["time_ms"])
                    fill_ms, px_btc, src = int(first["time_ms"]), float(first["open"]), "1d_open"
                return {
                    "instrument_name": inst,
                    "opt_type": opt_type,
                    "strike": float(k_val),
                    "expiry_date": expiry_date.isoformat(),
                    "expiry_utc": expiry_utc.isoformat(),
                    "decision_utc": decision_utc.isoformat(),
                    "fill_utc": dt.datetime.fromtimestamp(fill_ms / 1000.0, tz=dt.timezone.utc).isoformat(),
                    "fill_ms": fill_ms,
                    "fill_source": src,
                    "mid_price_btc": px_btc,
                    "mid_price_usd_per_btc": px_btc * spot_usd,
                    "spot_at_entry_usd": spot_usd,
                    "entry_day_volume_btc": vol_btc,
                    "settlement_spot_usd": settle,
                    "h_rows": h_rows,
                }

            best: dict[str, Any] | None = None
            best_idx: int | None = None
            saw_any = False
            for idx in range(start_idx, len(strikes)):
                rec = _probe(strikes[idx])
                if rec is None:
                    continue
                saw_any = True
                if compute_leg_entry_inr(rec["mid_price_usd_per_btc"], spot_usd, ref_cost_params)["total_cost_inr"] <= budget_inr:
                    best, best_idx = rec, idx
                    break
            if best_idx is not None and best_idx > 0:
                misses = 0
                for idx in range(best_idx - 1, -1, -1):
                    rec = _probe(strikes[idx])
                    if rec is None:
                        continue
                    if compute_leg_entry_inr(rec["mid_price_usd_per_btc"], spot_usd, ref_cost_params)["total_cost_inr"] <= budget_inr:
                        best = rec
                        misses = 0
                    else:
                        misses += 1
                        if misses >= 2:
                            break
            if best is not None:
                return best
            if saw_any:
                return None
        return None


def causal_tp_exit(
    leg: dict[str, Any],
    tp_mult: float,
    spread_pct: float,
    cost_params: CostParams,
    entry_info: dict[str, float],
    perp_open_by_ms: dict[int, float] | None = None,
) -> dict[str, Any]:
    """Strictly causal take-profit: trigger when a COMPLETED 60m bar close >= tp_mult * entry_mid_btc; fill at NEXT 60m bar open - half-spread.

    Converts inverse BTC-denominated option price to USD using BTC-PERPETUAL open AT exit bar timestamp (prevents inverse-coin valuation bias!).
    """
    fill_ms = int(leg["fill_ms"])
    exp_ms = int(dt.datetime.fromisoformat(leg["expiry_utc"]).timestamp() * 1000)
    h_rows = sorted((r for r in leg["h_rows"] if fill_ms <= r["time_ms"] < exp_ms), key=lambda r: r["time_ms"])
    target_btc = leg["mid_price_btc"] * tp_mult

    trigger_idx: int | None = None
    for i, r in enumerate(h_rows):
        if r["close"] >= target_btc and r["volume"] > 0:
            trigger_idx = i
            break

    if trigger_idx is not None and (trigger_idx + 1) < len(h_rows):
        nxt = h_rows[trigger_idx + 1]
        exit_spot = (
            perp_open_by_ms.get(int(nxt["time_ms"])) if perp_open_by_ms is not None else leg["spot_at_entry_usd"]
        )
        if nxt["open"] > 0 and nxt["volume"] > 0 and exit_spot is not None and exit_spot > 0:
            # Fill at next bar open minus half-spread (strictly causal; no intrabar fill!).
            exit_mid_usd = nxt["open"] * exit_spot
            exit_fill_usd = spread_adjusted_exit_price(exit_mid_usd, spread_pct, cash_settled_expiry=False)
            qty = entry_info["qty_btc"]
            gross_usd = qty * exit_fill_usd
            # Exit fee uses same CoinDCX formula (0.01% notional capped at 4% premium + 18% GST).
            from src.costs import option_entry_fee_usd
            exit_fee_usd = option_entry_fee_usd(
                notional_usd=qty * exit_spot,
                premium_usd=gross_usd,
                fee_notional_pct=cost_params.fee_notional_pct,
                fee_premium_cap_pct=cost_params.fee_premium_cap_pct,
                gst_pct=cost_params.gst_pct,
                gst_inclusive_cap=cost_params.gst_inclusive_cap,
            )
            payoff_inr = gross_usd * cost_params.fx_rate_inr
            exit_fee_inr = exit_fee_usd * cost_params.fx_rate_inr
            return {
                "exit_reason": "tp_150pct",
                "exit_utc": dt.datetime.fromtimestamp(nxt["time_ms"] / 1000.0, tz=dt.timezone.utc).isoformat(),
                "payoff_inr": payoff_inr,
                "exit_fee_inr": exit_fee_inr,
                "pretax_pnl_inr": payoff_inr - entry_info["total_cost_inr"] - exit_fee_inr,
            }

    # Otherwise hold to expiry cash settlement.
    settle = compute_leg_settlement_inr(leg["opt_type"], leg["strike"], leg["settlement_spot_usd"], entry_info, cost_params)
    return {
        "exit_reason": "expiry",
        "exit_utc": leg["expiry_utc"],
        "payoff_inr": settle["payoff_inr"],
        "exit_fee_inr": settle["delivery_fee_inr"],
        "pretax_pnl_inr": settle["pretax_pnl_inr"],
    }


def _bonferroni_ci(pnls: list[float], n_resamples: int = 10_000, seed: int = 42) -> tuple[float | None, float | None]:
    if not pnls:
        return None, None
    arr = np.asarray(pnls, dtype=float)
    rng = np.random.default_rng(seed)
    boot = arr[rng.integers(0, len(arr), size=(n_resamples, len(arr)))].mean(axis=1)
    return float(np.percentile(boot, 100.0 * (BONF_ALPHA / 2.0))), float(np.percentile(boot, 100.0 * (1.0 - BONF_ALPHA / 2.0)))


def evaluate_v2_strategy(
    spec: V2StrategySpec,
    sig_df: pd.DataFrame,
    leg_lookup: dict[tuple[str, int, str, int], dict[str, Any] | None],
    cost_params: CostParams,
    start_capital_inr: float = 5000.0,
    max_trade_cost_inr: float = 500.0,
    vda_rate: float = 0.30,
    constrain_capital: bool = True,
    perp_open_by_ms: dict[int, float] | None = None,
) -> dict[str, Any]:
    """Simulate one V2 strategy on pre-fetched causal option tape."""
    equity_vda = start_capital_inr
    stopped = False
    ruin_utc: str | None = None
    pending: list[tuple[dt.datetime, float]] = []
    orders: list[dict[str, Any]] = []
    skips = 0

    def _settle(as_of: dt.datetime) -> None:
        nonlocal equity_vda, pending
        keep = []
        for exp_dt, cash_in in pending:
            if exp_dt <= as_of:
                equity_vda += cash_in
            else:
                keep.append((exp_dt, cash_in))
        pending = keep

    for row in sig_df.itertuples(index=False):
        dec_utc = pd.to_datetime(row.decision_utc, utc=True).to_pydatetime()
        _settle(dec_utc)
        val = getattr(row, spec.signal_col)
        if spec.mode == "single":
            if not isinstance(val, str):
                continue
            dirs = [val]
            leg_budget = int(max_trade_cost_inr)
        else:
            if not bool(val):
                continue
            dirs = ["call", "put"]
            leg_budget = int(max_trade_cost_inr // 2)

        if constrain_capital and stopped:
            skips += 1
            continue

        d_str = dec_utc.date().isoformat()
        legs: list[dict[str, Any]] = []
        for d in dirs:
            leg = leg_lookup.get((d_str, spec.dte_days, d, leg_budget))
            if leg is not None:
                legs.append(leg)
        if len(legs) != len(dirs):
            skips += 1
            continue

        entries = [compute_leg_entry_inr(lg["mid_price_usd_per_btc"], lg["spot_at_entry_usd"], cost_params) for lg in legs]
        req = sum(e["total_cost_inr"] for e in entries)
        if req > max_trade_cost_inr:
            skips += 1
            continue
        if constrain_capital and req > equity_vda:
            if not pending:
                stopped = True
                ruin_utc = dec_utc.isoformat()
            skips += 1
            continue

        equity_vda -= req
        for lg, ent in zip(legs, entries):
            if spec.tp_mult is not None:
                ex = causal_tp_exit(lg, spec.tp_mult, cost_params.spread_pct, cost_params, ent, perp_open_by_ms=perp_open_by_ms)
            else:
                settle = compute_leg_settlement_inr(lg["opt_type"], lg["strike"], lg["settlement_spot_usd"], ent, cost_params)
                ex = {
                    "exit_reason": "expiry",
                    "exit_utc": lg["expiry_utc"],
                    "payoff_inr": settle["payoff_inr"],
                    "exit_fee_inr": settle["delivery_fee_inr"],
                    "pretax_pnl_inr": settle["pretax_pnl_inr"],
                }
            pretax = ex["pretax_pnl_inr"]
            vda_tax = max(0.0, pretax) * vda_rate
            after_vda = pretax - vda_tax
            ex_dt = dt.datetime.fromisoformat(ex["exit_utc"])
            pending.append((ex_dt, ex["payoff_inr"] - ex["exit_fee_inr"] - vda_tax))
            orders.append(
                {
                    "strategy_id": spec.strategy_id,
                    "decision_utc": dec_utc,
                    "fill_utc": lg["fill_utc"],
                    "exit_utc": ex["exit_utc"],
                    "exit_reason": ex["exit_reason"],
                    "instrument_name": lg["instrument_name"],
                    "opt_type": lg["opt_type"],
                    "strike": lg["strike"],
                    "spot_at_entry_usd": lg["spot_at_entry_usd"],
                    "total_cost_inr": ent["total_cost_inr"],
                    "entry_fee_inr": ent["entry_fee_inr"],
                    "exit_fee_inr": ex["exit_fee_inr"],
                    "payoff_inr": ex["payoff_inr"],
                    "pretax_pnl_inr": pretax,
                    "vda_tax_inr": vda_tax,
                    "after_vda_pnl_inr": after_vda,
                }
            )

    if pending:
        _settle(max(x[0] for x in pending) + dt.timedelta(seconds=1))

    odf = pd.DataFrame(orders)
    if odf.empty:
        return {
            "strategy_id": spec.strategy_id,
            "spread_pct": cost_params.spread_pct,
            "constrain_capital": constrain_capital,
            "orders_count": 0,
            "skips": skips,
            "stopped_due_to_ruin": stopped,
            "ruin_utc": ruin_utc,
            "slab0_net_inr": 0.0,
            "vda30_net_inr": 0.0,
            "PASSED_V2_VDA30": False,
            "PASSED_V2_SLAB0": False,
        }

    s0_pnls = odf["pretax_pnl_inr"].tolist()
    v30_pnls = odf["after_vda_pnl_inr"].tolist()
    b_s0 = bootstrap_mean_ci(s0_pnls, n_resamples=10_000, seed=42)
    b_v30 = bootstrap_mean_ci(v30_pnls, n_resamples=10_000, seed=42)
    bonf_s0_lo, _ = _bonferroni_ci(s0_pnls, 10_000, 42)
    bonf_v30_lo, _ = _bonferroni_ci(v30_pnls, 10_000, 42)
    ex5_s0 = profit_without_top_k(s0_pnls, 5)
    ex5_v30 = profit_without_top_k(v30_pnls, 5)
    ruin_s0 = simulate_ruin_probability(s0_pnls, start_capital_inr, n_paths=10_000, seed=42)
    ruin_v30 = simulate_ruin_probability(v30_pnls, start_capital_inr, n_paths=10_000, seed=42)

    # 2-half & 4-block chronological breakdown
    dates = pd.to_datetime(odf["decision_utc"], utc=True).dt.date
    h_cut = dt.date(2024, 2, 1)
    h1_s0 = float(odf.loc[dates < h_cut, "pretax_pnl_inr"].sum())
    h2_s0 = float(odf.loc[dates >= h_cut, "pretax_pnl_inr"].sum())
    h1_v30 = float(odf.loc[dates < h_cut, "after_vda_pnl_inr"].sum())
    h2_v30 = float(odf.loc[dates >= h_cut, "after_vda_pnl_inr"].sum())

    blocks = [
        ("2021-03..2022-08", dt.date(2021, 3, 24), dt.date(2022, 8, 31)),
        ("2022-09..2024-01", dt.date(2022, 9, 1), dt.date(2024, 1, 31)),
        ("2024-02..2025-06", dt.date(2024, 2, 1), dt.date(2025, 6, 30)),
        ("2025-07..2026-12", dt.date(2025, 7, 1), dt.date(2026, 12, 31)),
    ]
    block_stats = []
    for lbl, b0, b1 in blocks:
        sub = odf[(dates >= b0) & (dates <= b1)]
        block_stats.append(
            {
                "block": lbl,
                "orders": int(len(sub)),
                "slab0_inr": round(float(sub["pretax_pnl_inr"].sum()), 2),
                "vda30_inr": round(float(sub["after_vda_pnl_inr"].sum()), 2),
            }
        )

    c_n = len(odf) >= 100
    pass_v30 = bool(
        (not stopped)
        and c_n
        and (b_v30["ci95_low"] is not None and b_v30["ci95_low"] > 0.0)
        and (bonf_v30_lo is not None and bonf_v30_lo > 0.0)
        and ex5_v30 > 0.0
        and h1_v30 > 0.0
        and h2_v30 > 0.0
    )
    pass_s0 = bool(
        (not stopped)
        and c_n
        and (b_s0["ci95_low"] is not None and b_s0["ci95_low"] > 0.0)
        and (bonf_s0_lo is not None and bonf_s0_lo > 0.0)
        and ex5_s0 > 0.0
        and h1_s0 > 0.0
        and h2_s0 > 0.0
    )

    tp_hits = int((odf["exit_reason"] == "tp_150pct").sum())
    call_sub = odf[odf["opt_type"] == "call"]
    put_sub = odf[odf["opt_type"] == "put"]

    return {
        "strategy_id": spec.strategy_id,
        "spread_pct": cost_params.spread_pct,
        "constrain_capital": constrain_capital,
        "orders_count": int(len(odf)),
        "wins_pretax": int((odf["pretax_pnl_inr"] > 0).sum()),
        "win_rate_pct": round(float((odf["pretax_pnl_inr"] > 0).mean() * 100.0), 2),
        "tp_hits": tp_hits,
        "skips": int(skips),
        "stopped_due_to_ruin": bool(stopped),
        "ruin_utc": ruin_utc,
        "avg_mny_pct": round(float(((odf["strike"] / odf["spot_at_entry_usd"] - 1.0).abs() * 100.0).mean()), 2),
        "total_entry_cost_inr": round(float(odf["total_cost_inr"].sum()), 2),
        "slab0_net_inr": round(float(sum(s0_pnls)), 2),
        "slab0_avg_inr": round(float(b_s0["mean"]), 2),
        "slab0_boot95_lo_inr": round(float(b_s0["ci95_low"]), 2),
        "slab0_bonf_lo_inr": round(float(bonf_s0_lo), 2),
        "slab0_ex_top5_inr": round(float(ex5_s0), 2),
        "slab0_streak": int(longest_losing_streak(s0_pnls)),
        "slab0_ruin_zero_pct": round(ruin_s0["prob_hit_zero"] * 100.0, 2),
        "slab0_h1_inr": round(h1_s0, 2),
        "slab0_h2_inr": round(h2_s0, 2),
        "vda30_net_inr": round(float(sum(v30_pnls)), 2),
        "vda30_avg_inr": round(float(b_v30["mean"]), 2),
        "vda30_boot95_lo_inr": round(float(b_v30["ci95_low"]), 2),
        "vda30_bonf_lo_inr": round(float(bonf_v30_lo), 2),
        "vda30_ex_top5_inr": round(float(ex5_v30), 2),
        "vda30_streak": int(longest_losing_streak(v30_pnls)),
        "vda30_ruin_zero_pct": round(ruin_v30["prob_hit_zero"] * 100.0, 2),
        "vda30_h1_inr": round(h1_v30, 2),
        "vda30_h2_inr": round(h2_v30, 2),
        "call_diag": {"n": int(len(call_sub)), "slab0_inr": round(float(call_sub["pretax_pnl_inr"].sum()), 2), "vda30_inr": round(float(call_sub["after_vda_pnl_inr"].sum()), 2)},
        "put_diag": {"n": int(len(put_sub)), "slab0_inr": round(float(put_sub["pretax_pnl_inr"].sum()), 2), "vda30_inr": round(float(put_sub["after_vda_pnl_inr"].sum()), 2)},
        "blocks": block_stats,
        "PASSED_V2_VDA30": pass_v30,
        "PASSED_V2_SLAB0": pass_s0,
    }


def main() -> None:
    cfg = load_config()
    perp_df = pd.read_parquet(PROCESSED_DIR / "deribit_btc_perp_1d.parquet")
    dvol_df = pd.read_parquet(PROCESSED_DIR / "deribit_dvol_1d.parquet")
    deliv_df = pd.read_parquet(PROCESSED_DIR / "deribit_delivery_prices.parquet")

    sig_df = build_v2_signals(perp_df, dvol_df)
    print(f"V2 signals built: {len(sig_df)} days ({sig_df['decision_date'].min()} -> {sig_df['decision_date'].max()})")

    # Build deduplicated task list of unique (decision_date, dte_days, opt_type, leg_budget) lookups!
    tasks: dict[tuple[str, int, str, int], tuple[dt.datetime, float, float | None]] = {}
    for row in sig_df.itertuples(index=False):
        dec_utc = pd.to_datetime(row.decision_utc, utc=True).to_pydatetime()
        d_str = dec_utc.date().isoformat()
        spot = float(row.close)
        dv = None if pd.isna(row.dvol_prior_pct) else float(row.dvol_prior_pct)
        for spec in V2_SPECS:
            val = getattr(row, spec.signal_col)
            if spec.mode == "single" and isinstance(val, str):
                tasks[(d_str, spec.dte_days, val, 500)] = (dec_utc, spot, dv)
            elif spec.mode == "strangle" and bool(val):
                tasks[(d_str, spec.dte_days, "call", 250)] = (dec_utc, spot, dv)
                tasks[(d_str, spec.dte_days, "put", 250)] = (dec_utc, spot, dv)

    print(f"Unique (date, dte, side, budget) lookups required: {len(tasks)}", flush=True)
    client = CachedDeribitV2Client(deliv_df, min_interval_sec=0.07)
    print("Fetching cached BTC-PERPETUAL 60m opens for exact inverse-BTC->USD TP exit pricing...", flush=True)
    perp_open_by_ms = client.get_perp_hourly_open_map(dt.date(2021, 3, 24), dt.date(2026, 12, 24))
    print(f"  loaded {len(perp_open_by_ms)} hourly perp opens", flush=True)
    ref_cp = CostParams(spread_pct=0.03)
    leg_lookup: dict[tuple[str, int, str, int], dict[str, Any] | None] = {}

    t0 = time.time()
    done = 0
    total = len(tasks)
    with ThreadPoolExecutor(max_workers=4) as ex:
        fut_map = {
            ex.submit(client.fetch_best_leg, dec_utc, spot, opt_type, dte, budget, ref_cp, dv): key
            for key, (dec_utc, spot, dv) in tasks.items()
            for (d_str, dte, opt_type, budget) in [key]
        }
        for fut in as_completed(fut_map):
            key = fut_map[fut]
            try:
                leg_lookup[key] = fut.result()
            except Exception as exc:  # noqa: BLE001
                leg_lookup[key] = None
                if done < 5:
                    print(f"  warn {key}: {exc}", flush=True)
            done += 1
            if done % 250 == 0 or done == total:
                print(f"  fetched {done}/{total} ({time.time()-t0:.1f}s)", flush=True)

    print("\nRunning all 12 V2 strategies (capital-constrained ₹5,000 + unconstrained diagnostic)...")
    primary_3pct = []
    spread_sweep = []
    uncon_3pct = []
    sens_3pct = []
    for spec in V2_SPECS:
        r3 = evaluate_v2_strategy(spec, sig_df, leg_lookup, CostParams(spread_pct=0.03), constrain_capital=True, perp_open_by_ms=perp_open_by_ms)
        primary_3pct.append(r3)
        u3 = evaluate_v2_strategy(spec, sig_df, leg_lookup, CostParams(spread_pct=0.03), constrain_capital=False, perp_open_by_ms=perp_open_by_ms)
        uncon_3pct.append(u3)
        for sp in (0.01, 0.03, 0.05, 0.10):
            spread_sweep.append(evaluate_v2_strategy(spec, sig_df, leg_lookup, CostParams(spread_pct=sp), constrain_capital=True, perp_open_by_ms=perp_open_by_ms))
        r_deliv = evaluate_v2_strategy(spec, sig_df, leg_lookup, CostParams(spread_pct=0.03, include_delivery_fee=True), constrain_capital=False, perp_open_by_ms=perp_open_by_ms)
        r_gincl = evaluate_v2_strategy(spec, sig_df, leg_lookup, CostParams(spread_pct=0.03, gst_inclusive_cap=True), constrain_capital=False, perp_open_by_ms=perp_open_by_ms)
        sens_3pct.append(
            {
                "strategy_id": spec.strategy_id,
                "uncon_slab0_inr": u3["slab0_net_inr"],
                "uncon_gst_incl_slab0_inr": r_gincl["slab0_net_inr"],
                "uncon_with_deliv_slab0_inr": r_deliv["slab0_net_inr"],
                "uncon_vda30_inr": u3["vda30_net_inr"],
            }
        )
        print(
            f"  {spec.strategy_id:30s} | cap: n={r3['orders_count']:3d} ruin={str(r3['stopped_due_to_ruin']):5s} "
            f"s0=₹{r3['slab0_net_inr']:9.2f} v30=₹{r3['vda30_net_inr']:9.2f} "
            f"PASS(v30/s0)={r3['PASSED_V2_VDA30']}/{r3['PASSED_V2_SLAB0']} | "
            f"uncon: n={u3['orders_count']:3d} s0=₹{u3['slab0_net_inr']:9.2f} "
            f"b95={u3['slab0_boot95_lo_inr']:7.2f} ex5={u3['slab0_ex_top5_inr']:9.2f}",
            flush=True,
        )

    payload = {
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "window": "2021-03-24 -> 2026-12-23",
        "bonferroni_m": M_STRATEGIES,
        "bonferroni_ci_pct": round((1.0 - BONF_ALPHA) * 100.0, 3),
        "primary_3pct_constrained": primary_3pct,
        "unconstrained_3pct_diag": uncon_3pct,
        "spread_sweep_constrained": spread_sweep,
        "sensitivities_uncon_3pct": sens_3pct,
    }
    (PROCESSED_DIR / "v2_research_summary.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _write_v2_report(payload, ROOT_DIR / "RESEARCH_V2_REPORT.md")
    print("Done! Wrote RESEARCH_V2_REPORT.md and data/processed/v2_research_summary.json")


def _write_v2_report(payload: dict[str, Any], out_path: Path) -> None:
    p3 = payload["primary_3pct_constrained"]
    u3 = payload["unconstrained_3pct_diag"]
    sw = payload["spread_sweep_constrained"]
    sens = payload["sensitivities_uncon_3pct"]

    vda_pass = [r["strategy_id"] for r in p3 if r["PASSED_V2_VDA30"]]
    s0_pass = [r["strategy_id"] for r in p3 if r["PASSED_V2_SLAB0"]]

    lines = [
        "# V2 Multi-Strategy Research Report (**Deribit proxy**)",
        "",
        f"Generated UTC: `{payload['generated_utc']}` | Window: `{payload['window']}` (`2,102` contiguous daily bars)",
        "",
        "> **Proxy & data-snooping notice:** Every price, fill, and P&L below is a **Deribit proxy** (free public Deribit historical candles & official delivery prices), not CoinDCX options history. Because `2025-04-02 → 2026-12-23` was already viewed once in Deliverable 3, **no strategy here can be certified live-ready without ≥3 months of forward paper trading on real CoinDCX quotes.** Multiple-testing correction: `M = 12` → Bonferroni two-sided CI = **`99.583%`**.",
        "",
        "## 1. Verdict (Locked `RESEARCH_PLAN_V2.md` Gates, 3% Spread, `₹5,000` Cap)",
        f"- **Harsher 30% Crypto VDA tax (no loss set-off):** **`{', '.join(vda_pass) if vda_pass else 'NOTHING PASSES'}`**",
        f"- **Student 0% business-income slab (informational alongside):** **`{', '.join(s0_pass) if s0_pass else 'NOTHING PASSES'}`**",
        "",
        "## 2. Capital-Constrained Results (`₹5,000` start, 3% spread, **Deribit proxy**)",
        "",
        "| Strategy | Orders (Win%) | TP | Ruin? | Avg \\|Mny\\|% | Business 0% Net (₹) | 0% Boot95 LB | 0% Bonf LB | 0% ex-Top5 | 0% H1 / H2 (₹) | VDA 30% Net (₹) | VDA Boot95 LB | VDA Bonf LB | VDA ex-Top5 | Ruin Sim (0%) | Gate (VDA/0%) |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---|",
    ]
    for r in p3:
        lines.append(
            f"| `{r['strategy_id']}` | {r['orders_count']} ({r['win_rate_pct']}%) | {r['tp_hits']} | {'YES' if r['stopped_due_to_ruin'] else 'no'} | "
            f"{r['avg_mny_pct']} | {r['slab0_net_inr']:.2f} | {r['slab0_boot95_lo_inr']:.2f} | {r['slab0_bonf_lo_inr']:.2f} | {r['slab0_ex_top5_inr']:.2f} | "
            f"{r['slab0_h1_inr']:.0f} / {r['slab0_h2_inr']:.0f} | {r['vda30_net_inr']:.2f} | {r['vda30_boot95_lo_inr']:.2f} | {r['vda30_bonf_lo_inr']:.2f} | "
            f"{r['vda30_ex_top5_inr']:.2f} | {r['slab0_ruin_zero_pct']:.1f}% | {'PASS' if r['PASSED_V2_VDA30'] else 'FAIL'} / {'PASS' if r['PASSED_V2_SLAB0'] else 'FAIL'} |"
        )

    lines += [
        "",
        "## 3. Diagnostic — Unconstrained Capital (ignores `₹5,000` ruin cap, 3% spread, **Deribit proxy**)",
        "> Reveals true underlying expectancy of all signals across `2021–2026` even when `₹5,000` blows up early.",
        "",
        "| Strategy | Orders (Win%) | Skips | Business 0% Net (₹) | 0% Avg/Order | 0% Boot95 LB | 0% Bonf LB | 0% ex-Top5 | 0% H1 / H2 (₹) | VDA 30% Net (₹) | VDA Boot95 LB | VDA ex-Top5 | Call / Put 0% (₹) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---|",
    ]
    for r in u3:
        lines.append(
            f"| `{r['strategy_id']}` | {r['orders_count']} ({r['win_rate_pct']}%) | {r['skips']} | {r['slab0_net_inr']:.2f} | {r['slab0_avg_inr']:.2f} | "
            f"{r['slab0_boot95_lo_inr']:.2f} | {r['slab0_bonf_lo_inr']:.2f} | {r['slab0_ex_top5_inr']:.2f} | {r['slab0_h1_inr']:.0f} / {r['slab0_h2_inr']:.0f} | "
            f"{r['vda30_net_inr']:.2f} | {r['vda30_boot95_lo_inr']:.2f} | {r['vda30_ex_top5_inr']:.2f} | "
            f"{r['call_diag']['slab0_inr']:.0f} (n={r['call_diag']['n']}) / {r['put_diag']['slab0_inr']:.0f} (n={r['put_diag']['n']}) |"
        )

    lines += [
        "",
        "## 4. 4-Block Walk-Forward Breakdown (Unconstrained, 3% spread, Business 0% / VDA 30%, **Deribit proxy**)",
        "",
        "| Strategy | 2021-03..2022-08 | 2022-09..2024-01 | 2024-02..2025-06 | 2025-07..2026-12 |",
        "|---|---|---|---|---|",
    ]
    for r in u3:
        cells = [f"₹{b['slab0_inr']:.0f} / ₹{b['vda30_inr']:.0f} (n={b['orders']})" for b in r["blocks"]]
        lines.append(f"| `{r['strategy_id']}` | " + " | ".join(cells) + " |")

    lines += [
        "",
        "## 5. Spread Stress (`1%`, `3%`, `5%`, `10%`, Capital-Constrained `₹5,000`, Business 0% / VDA 30%, **Deribit proxy**)",
        "",
        "| Strategy | 1% | 3% | 5% | 10% |",
        "|---|---|---|---|---|",
    ]
    for spec in V2_SPECS:
        row_s = []
        for sp in (0.01, 0.03, 0.05, 0.10):
            m = next(x for x in sw if x["strategy_id"] == spec.strategy_id and abs(x["spread_pct"] - sp) < 1e-6)
            ruin_tag = " (RUIN)" if m["stopped_due_to_ruin"] else ""
            row_s.append(f"₹{m['slab0_net_inr']:.0f} / ₹{m['vda30_net_inr']:.0f}{ruin_tag}")
        lines.append(f"| `{spec.strategy_id}` | " + " | ".join(row_s) + " |")

    lines += [
        "",
        "## 6. Cost-Model Sensitivity (Unconstrained, 3% spread, **Deribit proxy**)",
        "",
        "| Strategy | Base 0% (₹) | GST-Incl 4% Cap (₹) | +ITM Delivery Fee (₹) | Base VDA 30% (₹) |",
        "|---|---:|---:|---:|---:|",
    ]
    for s in sens:
        lines.append(
            f"| `{s['strategy_id']}` | {s['uncon_slab0_inr']:.2f} | {s['uncon_gst_incl_slab0_inr']:.2f} | {s['uncon_with_deliv_slab0_inr']:.2f} | {s['uncon_vda30_inr']:.2f} |"
        )

    lines += [
        "",
        "## 7. Command Run",
        "```powershell",
        "python -m src.v2_research",
        "```",
        "",
    ]
    out_path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
