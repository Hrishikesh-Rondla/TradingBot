"""Documented CoinDCX public candles fetcher and data-quality validator.

Uses ONLY the documented public endpoint:
    https://public.coindcx.com/market_data/candles/

No undocumented endpoints, scraping, or order placement.
"""

from __future__ import annotations

import datetime as dt
import math
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
import requests

INTERVAL_MS: dict[str, int] = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "1d": 86_400_000,
}


class DataQualityError(RuntimeError):
    """Raised when live or historical data fails safety checks."""


@dataclass
class ValidationReport:
    source: str
    row_count: int
    start_utc: str | None
    end_utc: str | None
    latest_completed_utc: str | None
    dropped_incomplete_rows: int
    duplicate_timestamps: int
    missing_intervals: int
    ohlc_violations: int
    non_positive_prices: int
    nan_rows: int
    extreme_move_flags: list[dict[str, Any]] = field(default_factory=list)
    stale_hours_since_close: float | None = None
    is_valid: bool = False
    issues: list[str] = field(default_factory=list)


def _utc_now(now_utc: dt.datetime | None = None) -> dt.datetime:
    if now_utc is None:
        return dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=dt.timezone.utc)
    return now_utc.astimezone(dt.timezone.utc)


def fetch_coindcx_candles(
    candles_url: str,
    pair: str = "B-BTC_USDT",
    interval: str = "1d",
    start_ms: int | None = None,
    end_ms: int | None = None,
    sleep_sec: float = 0.25,
    max_pages: int = 30,
    timeout: int = 20,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Paginate CoinDCX public candles (max 1000 per call) over [start_ms, end_ms]."""
    if interval not in INTERVAL_MS:
        raise ValueError(f"Unsupported interval: {interval}")
    step_ms = INTERVAL_MS[interval]
    sess = session or requests.Session()
    now_ms = int(_utc_now().timestamp() * 1000)
    cursor_end = end_ms if end_ms is not None else now_ms
    target_start = start_ms if start_ms is not None else 0

    rows: list[dict[str, Any]] = []
    seen_times: set[int] = set()

    for _ in range(max_pages):
        params: dict[str, Any] = {
            "pair": pair,
            "interval": interval,
            "limit": 1000,
            "endTime": cursor_end,
        }
        if target_start > 0:
            params["startTime"] = target_start

        last_err: Exception | None = None
        payload: Any = None
        for attempt in range(3):
            try:
                resp = sess.get(candles_url, params=params, timeout=timeout)
                resp.raise_for_status()
                payload = resp.json()
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                time.sleep(0.5 * (2**attempt))
        if payload is None:
            raise RuntimeError(f"CoinDCX candles fetch failed after retries: {last_err}")

        if not isinstance(payload, list) or len(payload) == 0:
            break

        batch_times: list[int] = []
        new_count = 0
        for rec in payload:
            t = int(rec["time"])
            batch_times.append(t)
            if t not in seen_times:
                seen_times.add(t)
                rows.append(
                    {
                        "time_ms": t,
                        "open": float(rec["open"]),
                        "high": float(rec["high"]),
                        "low": float(rec["low"]),
                        "close": float(rec["close"]),
                        "volume": float(rec["volume"]),
                    }
                )
                new_count += 1

        earliest_in_batch = min(batch_times)
        if earliest_in_batch <= target_start or len(payload) < 1000 or new_count == 0:
            break

        # Move strictly before the earliest returned candle to avoid overlap loops.
        cursor_end = earliest_in_batch - step_ms
        if cursor_end < target_start:
            break
        time.sleep(sleep_sec)

    if not rows:
        return pd.DataFrame(
            columns=["time_ms", "timestamp_utc", "open", "high", "low", "close", "volume"]
        )

    df = pd.DataFrame(rows)
    if target_start > 0:
        df = df[df["time_ms"] >= target_start]
    if end_ms is not None:
        df = df[df["time_ms"] <= end_ms]
    df = df.sort_values("time_ms").reset_index(drop=True)
    df["timestamp_utc"] = pd.to_datetime(df["time_ms"], unit="ms", utc=True)
    return df[["time_ms", "timestamp_utc", "open", "high", "low", "close", "volume"]]


def drop_incomplete_candles(
    df: pd.DataFrame, interval: str = "1d", now_utc: dt.datetime | None = None
) -> tuple[pd.DataFrame, int]:
    """Exclude candles whose bar close time is still in the future."""
    if df.empty:
        return df.copy(), 0
    step_ms = INTERVAL_MS[interval]
    now_ms = int(_utc_now(now_utc).timestamp() * 1000)
    completed_mask = (df["time_ms"] + step_ms) <= now_ms
    dropped = int((~completed_mask).sum())
    return df.loc[completed_mask].reset_index(drop=True), dropped


def validate_candles(
    df: pd.DataFrame,
    source: str,
    interval: str = "1d",
    max_age_hours: float = 26.0,
    max_abs_move_flag: float = 0.50,
    now_utc: dt.datetime | None = None,
    require_fresh: bool = True,
    require_contiguous: bool = True,
) -> tuple[pd.DataFrame, ValidationReport]:
    """Validate OHLCV candle integrity and return completed candles + report."""
    issues: list[str] = []
    if df.empty:
        rep = ValidationReport(
            source=source,
            row_count=0,
            start_utc=None,
            end_utc=None,
            latest_completed_utc=None,
            dropped_incomplete_rows=0,
            duplicate_timestamps=0,
            missing_intervals=0,
            ohlc_violations=0,
            non_positive_prices=0,
            nan_rows=0,
            is_valid=False,
            issues=["Empty candle DataFrame"],
        )
        return df.copy(), rep

    work = df.copy()
    dups = int(work["time_ms"].duplicated().sum())
    if dups > 0:
        issues.append(f"Duplicate timestamps detected: {dups}")

    work = work.sort_values("time_ms").drop_duplicates(subset=["time_ms"]).reset_index(drop=True)
    completed, dropped_incomplete = drop_incomplete_candles(work, interval=interval, now_utc=now_utc)
    if completed.empty:
        rep = ValidationReport(
            source=source,
            row_count=0,
            start_utc=None,
            end_utc=None,
            latest_completed_utc=None,
            dropped_incomplete_rows=dropped_incomplete,
            duplicate_timestamps=dups,
            missing_intervals=0,
            ohlc_violations=0,
            non_positive_prices=0,
            nan_rows=0,
            is_valid=False,
            issues=issues + ["No completed candles remain after dropping in-progress bar"],
        )
        return completed, rep

    price_cols = ["open", "high", "low", "close", "volume"]
    nan_mask = completed[price_cols].isna().any(axis=1) | ~np.isfinite(
        completed[price_cols].to_numpy(dtype=float)
    ).all(axis=1)
    nan_rows = int(nan_mask.sum())
    if nan_rows > 0:
        issues.append(f"NaN/Inf values detected in {nan_rows} rows")

    non_pos_mask = (completed[["open", "high", "low", "close"]] <= 0).any(axis=1) | (
        completed["volume"] < 0
    )
    non_pos = int(non_pos_mask.sum())
    if non_pos > 0:
        issues.append(f"Non-positive prices or negative volume in {non_pos} rows")

    tol = 1e-8
    ohlc_bad_mask = (
        (completed["high"] + tol < completed[["open", "close"]].max(axis=1))
        | (completed["low"] - tol > completed[["open", "close"]].min(axis=1))
        | (completed["high"] + tol < completed["low"])
    )
    ohlc_bad = int(ohlc_bad_mask.sum())
    if ohlc_bad > 0:
        issues.append(f"OHLC consistency violations in {ohlc_bad} rows")

    step_ms = INTERVAL_MS[interval]
    diffs = completed["time_ms"].diff().dropna()
    missing_intervals = int(((diffs / step_ms).round() - 1).clip(lower=0).sum())
    if missing_intervals > 0 and require_contiguous:
        issues.append(f"Missing intervals detected: {missing_intervals}")

    # Extreme single-bar move sanity check (informational flag, not hard fail unless corrupt).
    ret = completed["close"].pct_change()
    extreme_flags: list[dict[str, Any]] = []
    for idx in completed.index[ret.abs() > max_abs_move_flag]:
        extreme_flags.append(
            {
                "timestamp_utc": completed.loc[idx, "timestamp_utc"].isoformat(),
                "close": float(completed.loc[idx, "close"]),
                "pct_change": float(ret.loc[idx]),
            }
        )

    now = _utc_now(now_utc)
    latest_open_ms = int(completed["time_ms"].iloc[-1])
    latest_close_dt = dt.datetime.fromtimestamp((latest_open_ms + step_ms) / 1000, tz=dt.timezone.utc)
    stale_hours = (now - latest_close_dt).total_seconds() / 3600.0
    if require_fresh and stale_hours > max_age_hours:
        issues.append(
            f"Stale data: latest completed bar closed {stale_hours:.2f}h ago (limit {max_age_hours:.2f}h)"
        )

    is_valid = len(issues) == 0
    rep = ValidationReport(
        source=source,
        row_count=len(completed),
        start_utc=completed["timestamp_utc"].iloc[0].isoformat(),
        end_utc=completed["timestamp_utc"].iloc[-1].isoformat(),
        latest_completed_utc=latest_close_dt.isoformat(),
        dropped_incomplete_rows=dropped_incomplete,
        duplicate_timestamps=dups,
        missing_intervals=missing_intervals,
        ohlc_violations=ohlc_bad,
        non_positive_prices=non_pos,
        nan_rows=nan_rows,
        extreme_move_flags=extreme_flags,
        stale_hours_since_close=round(stale_hours, 4),
        is_valid=is_valid,
        issues=issues,
    )
    return completed, rep


def add_return_and_vol_features(
    df: pd.DataFrame, rv_window: int = 30, annualization_days: int = 365
) -> pd.DataFrame:
    """Compute log returns, simple returns, and rolling annualised realised volatility.

    Uses sample std (ddof=1) of log returns * sqrt(365) because BTC trades 24/7/365.
    """
    out = df.copy().sort_values("time_ms").reset_index(drop=True)
    out["simple_return"] = out["close"].pct_change()
    out["log_return"] = np.log(out["close"] / out["close"].shift(1))
    out[f"rv_{rv_window}d"] = (
        out["log_return"].rolling(window=rv_window, min_periods=rv_window).std(ddof=1)
        * math.sqrt(annualization_days)
    )
    return out


def assert_signal_data_ok(report: ValidationReport) -> None:
    """Fail-closed gate: refuse to generate any signal on stale, missing, or inconsistent data."""
    if not report.is_valid:
        raise DataQualityError(f"Refusing signal on {report.source}: {'; '.join(report.issues)}")
