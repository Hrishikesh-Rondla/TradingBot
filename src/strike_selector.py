"""Deribit proxy option chain provider with disk caching & nearest-ATM affordable strike selection.

All data returned by DeribitProxyOptionProvider is strictly labeled "Deribit proxy".
Uses ONLY free public Deribit API endpoints (get_tradingview_chart_data & cached delivery_prices).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import pandas as pd
import requests

import coindcx_greeks as greeks_mod
from src.config import RAW_DIR
from src.costs import CostParams, compute_leg_entry_inr
from src.deribit_data import fetch_deribit_tv_candles, format_deribit_option_name


@dataclass(frozen=True)
class OptionQuoteFill:
    instrument_name: str
    opt_type: str               # "call" | "put"
    strike: float
    expiry_date: dt.date
    expiry_utc: dt.datetime
    fill_utc: dt.datetime       # strictly >= decision_utc
    fill_source: str            # "60m_open" | "1d_open" | "synthetic"
    mid_price_btc: float
    mid_price_usd_per_btc: float
    spot_at_entry_usd: float
    entry_day_volume_btc: float
    settlement_spot_usd: float
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta_usd_per_day: float | None = None
    vega_usd_per_pt: float | None = None


class OptionDataProvider(Protocol):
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
    ) -> OptionQuoteFill | None: ...


def compute_greeks_safe(
    opt_type: str, mid_usd_per_btc: float, spot_usd: float, strike: float, T_years: float
) -> dict[str, float | None]:
    """Compute IV & Greeks using coindcx_greeks.py directly (single source of truth)."""
    if T_years <= 0 or spot_usd <= 0 or strike <= 0 or mid_usd_per_btc <= 0:
        return {"iv": None, "delta": None, "gamma": None, "theta_usd_per_day": None, "vega_usd_per_pt": None}
    try:
        iv = greeks_mod.implied_vol(opt_type, mid_usd_per_btc, spot_usd, strike, T_years)
        delta, gamma, theta, vega = greeks_mod.greeks(opt_type, spot_usd, strike, T_years, iv)
        return {
            "iv": float(iv),
            "delta": float(delta),
            "gamma": float(gamma),
            "theta_usd_per_day": float(theta),
            "vega_usd_per_pt": float(vega),
        }
    except (SystemExit, ValueError, ZeroDivisionError):
        return {"iv": None, "delta": None, "gamma": None, "theta_usd_per_day": None, "vega_usd_per_pt": None}


def _candidate_steps(spot_usd: float) -> list[int]:
    if spot_usd < 30_000:
        return [500, 1000, 2000]
    if spot_usd < 150_000:
        return [1000, 2000, 5000]
    return [2000, 5000]


def _generate_strikes(spot_usd: float, opt_type: str, step: int, max_moneyness_pct: float = 0.65) -> list[int]:
    """Generate candidate strikes strictly ordered nearest-the-money outward (OTM + slight ATM)."""
    base = int(round(spot_usd / step) * step)
    if opt_type == "call":
        hi = int(math.ceil(spot_usd * (1.0 + max_moneyness_pct) / step) * step)
        strikes = list(range(base, hi + step, step))
        # Also prepend one strike below base if spot is near upper half
        if base > spot_usd and (base - step) > 0:
            strikes = [base - step] + strikes
    else:
        lo = max(step, int(math.floor(spot_usd * (1.0 - max_moneyness_pct) / step) * step))
        strikes = list(range(base, lo - step, -step))
        if base < spot_usd:
            strikes = [base + step] + strikes
    # Deduplicate preserving nearest-to-spot order
    seen: set[int] = set()
    uniq = sorted({k for k in strikes if k > 0}, key=lambda k: abs(k - spot_usd))
    return [k for k in uniq if not (k in seen or seen.add(k))]


class DeribitProxyOptionProvider:
    """Disk-cached free Deribit expired-option candle lookup (labeled 'Deribit proxy')."""

    def __init__(
        self,
        delivery_prices_df: pd.DataFrame,
        rest_url: str = "https://www.deribit.com/api/v2",
        cache_dir: Path | None = None,
        sleep_sec: float = 0.12,
        session: requests.Session | None = None,
    ) -> None:
        self.rest_url = rest_url
        self.cache_dir = cache_dir or (RAW_DIR / "deribit_option_cache")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.sleep_sec = sleep_sec
        self.session = session or requests.Session()
        self.deliv_by_date: dict[dt.date, float] = {
            pd.to_datetime(d, utc=True).date(): float(px)
            for d, px in zip(delivery_prices_df["date"], delivery_prices_df["delivery_price"])
        }
        self._mem_cache: dict[str, dict[str, Any]] = {}

    def _cache_file(self, cache_key: str) -> Path:
        return self.cache_dir / f"{cache_key}.json"

    def _get_candles(
        self, instrument_name: str, start_ms: int, end_ms: int, resolution: str, cache_tag: str = "full"
    ) -> list[dict[str, Any]]:
        key = f"{instrument_name}_{resolution}_{cache_tag}"
        if key in self._mem_cache:
            return self._mem_cache[key]["rows"]
        cf = self._cache_file(key)
        if cf.exists():
            data = json.loads(cf.read_text(encoding="utf-8"))
            self._mem_cache[key] = data
            return data["rows"]

        df, err = fetch_deribit_tv_candles(
            self.rest_url, instrument_name, start_ms, end_ms, resolution=resolution, session=self.session
        )
        time.sleep(self.sleep_sec)
        rows: list[dict[str, Any]] = []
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
        cf.write_text(json.dumps(payload), encoding="utf-8")
        self._mem_cache[key] = payload
        return rows

    def _inspect_contract_entry(
        self,
        instrument_name: str,
        decision_utc: dt.datetime,
        expiry_utc: dt.datetime,
        spot_usd: float,
        min_volume_btc: float,
    ) -> tuple[dt.datetime, float, float, str] | None:
        """Return (fill_utc, fill_price_btc, entry_day_volume_btc, fill_source) strictly at >= decision_utc."""
        dec_ms = int(decision_utc.timestamp() * 1000)
        exp_ms = int(expiry_utc.timestamp() * 1000)
        if exp_ms <= dec_ms:
            return None

        # Fetch full 1D lifetime once per contract (covers any repeated signal targeting the same expiry).
        d_start_ms = min(dec_ms - 86_400_000, exp_ms - 40 * 86_400_000)
        d_rows = self._get_candles(instrument_name, d_start_ms, exp_ms + 3_600_000, "1D", cache_tag="full")
        if not d_rows:
            return None
        # Check volume in the 24h bar starting at or immediately after decision_utc (strictly entry day).
        post_d = [r for r in d_rows if r["time_ms"] >= dec_ms - 3_600_000 and r["time_ms"] < dec_ms + 86_400_000]
        entry_day_vol = float(sum(r["volume"] for r in post_d)) if post_d else 0.0
        if entry_day_vol < min_volume_btc:
            return None

        # Prefer next available 60m candle open strictly >= decision_utc within next 6h (4h for 1d options).
        max_wait_h = 4 if (expiry_utc - decision_utc).total_seconds() <= 1.5 * 86_400 else 6
        h_tag = decision_utc.strftime("%Y%m%d%H")
        h_rows = self._get_candles(
            instrument_name, dec_ms, min(exp_ms, dec_ms + max_wait_h * 3_600_000), "60", cache_tag=h_tag
        )
        valid_h = [r for r in h_rows if r["time_ms"] >= dec_ms and r["open"] > 0.0 and r["volume"] > 0.0]
        if valid_h:
            first = min(valid_h, key=lambda r: r["time_ms"])
            return (
                dt.datetime.fromtimestamp(first["time_ms"] / 1000.0, tz=dt.timezone.utc),
                float(first["open"]),
                entry_day_vol,
                "60m_open",
            )

        # Fallback: first 1D candle strictly >= decision_utc with positive open & volume.
        strict_d = [r for r in d_rows if r["time_ms"] >= dec_ms and r["open"] > 0.0 and r["volume"] > 0.0]
        if strict_d:
            first = min(strict_d, key=lambda r: r["time_ms"])
            return (
                dt.datetime.fromtimestamp(first["time_ms"] / 1000.0, tz=dt.timezone.utc),
                float(first["open"]),
                entry_day_vol,
                "1d_open",
            )
        return None

    def _estimate_affordable_index(
        self,
        strikes: list[int],
        spot_usd: float,
        opt_type: str,
        T_years: float,
        budget_inr: float,
        cost_params: CostParams,
        dvol_pct: float | None,
    ) -> int:
        """Use BS with causal DVOL ONLY as a search start hint (actual selection verifies real candles!)."""
        vol = max(0.20, min(2.00, (dvol_pct / 100.0) if dvol_pct else 0.60))
        for i, k in enumerate(strikes):
            try:
                est_usd = greeks_mod.bs(opt_type, spot_usd, float(k), T_years, vol)
                cost = compute_leg_entry_inr(est_usd, spot_usd, cost_params)["total_cost_inr"]
                if cost <= budget_inr:
                    return max(0, i - 1)
            except ValueError:
                continue
        return len(strikes) - 1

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
        """Select the nearest-the-money liquid Deribit strike fitting within budget_inr."""
        expiry_utc = dt.datetime(expiry_date.year, expiry_date.month, expiry_date.day, 8, 0, tzinfo=dt.timezone.utc)
        if expiry_utc <= decision_utc:
            return None
        settle = self.deliv_by_date.get(expiry_date)
        if settle is None:
            return None

        T_years = (expiry_utc - decision_utc).total_seconds() / (365.0 * 86_400.0)
        opt_code = "C" if opt_type == "call" else "P"

        # Find the tightest active strike grid for this expiry (stop at first grid with valid quotes).
        for step in _candidate_steps(spot_usd):
            strikes = _generate_strikes(spot_usd, opt_type, step, max_moneyness_pct=0.65)
            if not strikes:
                continue
            start_idx = self._estimate_affordable_index(
                strikes, spot_usd, opt_type, T_years, budget_inr, cost_params, dvol_pct
            )
            best_fill: OptionQuoteFill | None = None
            best_idx: int | None = None

            # 1) Walk outward from start_idx until we find the first liquid affordable contract.
            saw_any_contract = False
            for idx in range(start_idx, len(strikes)):
                k = strikes[idx]
                inst = format_deribit_option_name("BTC", expiry_date, k, opt_code)
                res = self._inspect_contract_entry(inst, decision_utc, expiry_utc, spot_usd, min_volume_btc)
                if res is None:
                    continue
                saw_any_contract = True
                fill_utc, price_btc, vol_btc, src = res
                mid_usd = price_btc * spot_usd
                entry_info = compute_leg_entry_inr(mid_usd, spot_usd, cost_params)
                if entry_info["total_cost_inr"] <= budget_inr:
                    T_fill = max(1e-6, (expiry_utc - fill_utc).total_seconds() / (365.0 * 86_400.0))
                    gk = compute_greeks_safe(opt_type, mid_usd, spot_usd, float(k), T_fill)
                    best_fill = OptionQuoteFill(
                        instrument_name=inst,
                        opt_type=opt_type,
                        strike=float(k),
                        expiry_date=expiry_date,
                        expiry_utc=expiry_utc,
                        fill_utc=fill_utc,
                        fill_source=src,
                        mid_price_btc=price_btc,
                        mid_price_usd_per_btc=mid_usd,
                        spot_at_entry_usd=spot_usd,
                        entry_day_volume_btc=vol_btc,
                        settlement_spot_usd=settle,
                        **gk,
                    )
                    best_idx = idx
                    break

            # 2) Check strictly closer strikes inward (in case BS hint slightly overshot due to skew/smile!).
            if best_idx is not None and best_idx > 0:
                consec_too_expensive = 0
                for idx in range(best_idx - 1, -1, -1):
                    k = strikes[idx]
                    inst = format_deribit_option_name("BTC", expiry_date, k, opt_code)
                    res = self._inspect_contract_entry(inst, decision_utc, expiry_utc, spot_usd, min_volume_btc)
                    if res is None:
                        continue
                    fill_utc, price_btc, vol_btc, src = res
                    mid_usd = price_btc * spot_usd
                    entry_info = compute_leg_entry_inr(mid_usd, spot_usd, cost_params)
                    if entry_info["total_cost_inr"] <= budget_inr:
                        T_fill = max(1e-6, (expiry_utc - fill_utc).total_seconds() / (365.0 * 86_400.0))
                        gk = compute_greeks_safe(opt_type, mid_usd, spot_usd, float(k), T_fill)
                        best_fill = OptionQuoteFill(
                            instrument_name=inst,
                            opt_type=opt_type,
                            strike=float(k),
                            expiry_date=expiry_date,
                            expiry_utc=expiry_utc,
                            fill_utc=fill_utc,
                            fill_source=src,
                            mid_price_btc=price_btc,
                            mid_price_usd_per_btc=mid_usd,
                            spot_at_entry_usd=spot_usd,
                            entry_day_volume_btc=vol_btc,
                            settlement_spot_usd=settle,
                            **gk,
                        )
                        consec_too_expensive = 0
                    else:
                        consec_too_expensive += 1
                        if consec_too_expensive >= 2:
                            break

            if best_fill is not None:
                return best_fill
            if saw_any_contract:
                # Active grid exists but nothing affordable within max_moneyness_pct -> skip honestly.
                return None
        return None
