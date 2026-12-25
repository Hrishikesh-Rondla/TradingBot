"""Unit tests for Deliverable 1 data pipeline validation and parsing."""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd
import pytest

from src.coindcx_data import (
    INTERVAL_MS,
    DataQualityError,
    add_return_and_vol_features,
    assert_signal_data_ok,
    validate_candles,
)
from src.config import load_config
from src.deribit_data import format_deribit_option_name, parse_deribit_option_name


def _make_daily_df(n: int = 40, end_open_utc: dt.datetime | None = None) -> pd.DataFrame:
    end_dt = end_open_utc or dt.datetime(2026, 12, 24, 0, 0, tzinfo=dt.timezone.utc)
    start_dt = end_dt - dt.timedelta(days=n - 1)
    times = [int((start_dt + dt.timedelta(days=i)).timestamp() * 1000) for i in range(n)]
    prices = [50000.0 + i * 100.0 for i in range(n)]
    return pd.DataFrame(
        {
            "time_ms": times,
            "timestamp_utc": pd.to_datetime(times, unit="ms", utc=True),
            "open": prices,
            "high": [p + 200.0 for p in prices],
            "low": [p - 200.0 for p in prices],
            "close": [p + 50.0 for p in prices],
            "volume": [1000.0] * n,
        }
    )


def test_config_loads_and_matches_hard_limits() -> None:
    cfg = load_config()
    assert cfg["capital"]["total_inr"] == 5000.0
    assert cfg["capital"]["max_premium_per_trade_inr"] == 500.0
    assert cfg["capital"]["lot_size_btc"] == 0.01
    assert cfg["fx"]["usdt_to_inr"] == 106.0
    assert cfg["strategies"]["holdout_oos_fraction"] == 0.30


def test_validate_candles_drops_incomplete_bar_and_passes_fresh() -> None:
    now = dt.datetime(2026, 12, 25, 6, 0, tzinfo=dt.timezone.utc)
    df = _make_daily_df(5, end_open_utc=dt.datetime(2026, 12, 25, 0, 0, tzinfo=dt.timezone.utc))
    clean, rep = validate_candles(df, source="test", interval="1d", max_age_hours=26.0, now_utc=now)
    assert rep.is_valid is True
    assert rep.dropped_incomplete_rows == 1
    assert len(clean) == 4
    assert_signal_data_ok(rep)


def test_validate_candles_refuses_stale_data() -> None:
    now = dt.datetime(2026, 12, 27, 6, 0, tzinfo=dt.timezone.utc)
    df = _make_daily_df(5, end_open_utc=dt.datetime(2026, 12, 24, 0, 0, tzinfo=dt.timezone.utc))
    _, rep = validate_candles(df, source="test_stale", interval="1d", max_age_hours=26.0, now_utc=now)
    assert rep.is_valid is False
    assert any("Stale data" in s for s in rep.issues)
    with pytest.raises(DataQualityError):
        assert_signal_data_ok(rep)


def test_validate_candles_refuses_missing_bar_ohlc_bad_and_dup() -> None:
    now = dt.datetime(2026, 12, 25, 6, 0, tzinfo=dt.timezone.utc)
    df = _make_daily_df(6, end_open_utc=dt.datetime(2026, 12, 24, 0, 0, tzinfo=dt.timezone.utc))
    df = df.drop(index=2).reset_index(drop=True)  # gap
    df = pd.concat([df, df.iloc[[0]]], ignore_index=True)  # dup
    df.loc[1, "high"] = df.loc[1, "low"] - 10.0  # bad OHLC
    _, rep = validate_candles(df, source="test_corrupt", interval="1d", max_age_hours=26.0, now_utc=now)
    assert rep.is_valid is False
    assert rep.missing_intervals == 1
    assert rep.duplicate_timestamps == 1
    assert rep.ohlc_violations == 1


def test_validate_candles_refuses_nan_and_non_positive() -> None:
    now = dt.datetime(2026, 12, 25, 6, 0, tzinfo=dt.timezone.utc)
    df = _make_daily_df(5, end_open_utc=dt.datetime(2026, 12, 24, 0, 0, tzinfo=dt.timezone.utc))
    df.loc[0, "close"] = np.nan
    df.loc[1, "low"] = -5.0
    _, rep = validate_candles(df, source="test_nan", interval="1d", max_age_hours=26.0, now_utc=now)
    assert rep.is_valid is False
    assert rep.nan_rows == 1
    assert rep.non_positive_prices == 1


def test_returns_and_rv30_formula() -> None:
    # Constant +1% daily multiplicative return => std of log returns is 0 => rv_30d == 0
    n = 35
    base = dt.datetime(2026, 1, 1, 0, 0, tzinfo=dt.timezone.utc)
    times = [int((base + dt.timedelta(days=i)).timestamp() * 1000) for i in range(n)]
    closes = [100.0 * (1.01**i) for i in range(n)]
    df = pd.DataFrame(
        {"time_ms": times, "timestamp_utc": pd.to_datetime(times, unit="ms", utc=True), "open": closes, "high": closes, "low": closes, "close": closes, "volume": [1.0] * n}
    )
    out = add_return_and_vol_features(df, rv_window=30, annualization_days=365)
    assert out["rv_30d"].iloc[:30].isna().all()
    assert math.isclose(out["rv_30d"].iloc[-1], 0.0, abs_tol=1e-12)
    assert math.isclose(out["log_return"].iloc[1], math.log(1.01), rel_tol=1e-12)


def test_deribit_option_name_roundtrip() -> None:
    d = dt.date(2025, 6, 6)
    name = format_deribit_option_name("BTC", d, 102000, "P")
    assert name == "BTC-6JUN25-102000-P"
    parsed = parse_deribit_option_name(name)
    assert parsed["currency"] == "BTC"
    assert parsed["expiry_date"] == d
    assert parsed["expiry_utc"] == dt.datetime(2025, 6, 6, 8, 0, tzinfo=dt.timezone.utc)
    assert parsed["strike"] == 102000.0
    assert parsed["opt_type"] == "P"
    assert INTERVAL_MS["1d"] == 86_400_000
