"""Deribit public API proxy data fetcher (FREE, public endpoints only).

Used strictly for historical backtest proxy analysis and basis/skew inspection.
Every result derived from this module must be labeled: "Deribit proxy".
"""

from __future__ import annotations

import datetime as dt
import re
import time
from typing import Any

import pandas as pd
import requests

OPTION_NAME_RE = re.compile(
    r"^(?P<currency>[A-Z]+)-(?P<day>\d{1,2})(?P<month>[A-Z]{3})(?P<year>\d{2})-(?P<strike>\d+)-(?P<opt_type>[CP])$"
)

MONTH_MAP = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}
INV_MONTH_MAP = {v: k for k, v in MONTH_MAP.items()}


def parse_deribit_option_name(name: str) -> dict[str, Any]:
    """Parse Deribit option name like 'BTC-27JUN25-102000-P'."""
    m = OPTION_NAME_RE.match(name.strip().upper())
    if not m:
        raise ValueError(f"Invalid Deribit option instrument name: {name}")
    day = int(m.group("day"))
    month = MONTH_MAP[m.group("month")]
    year = 2000 + int(m.group("year"))
    # Deribit options expire at 08:00 UTC on expiry date.
    expiry_utc = dt.datetime(year, month, day, 8, 0, tzinfo=dt.timezone.utc)
    return {
        "currency": m.group("currency"),
        "expiry_date": expiry_utc.date(),
        "expiry_utc": expiry_utc,
        "strike": float(m.group("strike")),
        "opt_type": m.group("opt_type"),
    }


def format_deribit_option_name(
    currency: str, expiry_date: dt.date, strike: int | float, opt_type: str
) -> str:
    """Format Deribit option instrument name (no leading zero on day)."""
    opt = opt_type.upper()
    if opt not in ("C", "P"):
        raise ValueError(f"opt_type must be 'C' or 'P', got {opt_type}")
    strike_i = int(round(float(strike)))
    mon = INV_MONTH_MAP[expiry_date.month]
    yr = expiry_date.year % 100
    return f"{currency.upper()}-{expiry_date.day}{mon}{yr:02d}-{strike_i}-{opt}"


def _deribit_get(
    url: str,
    params: dict[str, Any],
    timeout: int = 20,
    session: requests.Session | None = None,
    sleep_on_retry: float = 0.75,
) -> dict[str, Any]:
    sess = session or requests.Session()
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            r = sess.get(url, params=params, timeout=timeout)
            # Deribit returns HTTP 400 with JSON-RPC error for unknown instruments; return payload directly.
            payload = r.json()
            if r.status_code == 429 or (
                isinstance(payload, dict)
                and isinstance(payload.get("error"), dict)
                and payload["error"].get("code") == 10028
            ):
                time.sleep(sleep_on_retry * (2**attempt))
                continue
            return payload
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(sleep_on_retry * (2**attempt))
    raise RuntimeError(f"Deribit GET failed for {url}: {last_err}")


def fetch_deribit_tv_candles(
    rest_url: str,
    instrument_name: str,
    start_ms: int,
    end_ms: int,
    resolution: str = "1D",
    session: requests.Session | None = None,
) -> tuple[pd.DataFrame, dict[str, Any] | None]:
    """Fetch OHLCV candles from public/get_tradingview_chart_data (works on expired options too!)."""
    payload = _deribit_get(
        f"{rest_url}/public/get_tradingview_chart_data",
        params={
            "instrument_name": instrument_name,
            "start_timestamp": int(start_ms),
            "end_timestamp": int(end_ms),
            "resolution": resolution,
        },
        session=session,
    )
    if payload.get("error"):
        return pd.DataFrame(), payload["error"]
    res = payload.get("result") or {}
    ticks = res.get("ticks") or []
    if not ticks:
        return pd.DataFrame(), None
    df = pd.DataFrame(
        {
            "time_ms": [int(t) for t in ticks],
            "open": res.get("open", []),
            "high": res.get("high", []),
            "low": res.get("low", []),
            "close": res.get("close", []),
            "volume": res.get("volume", []),
        }
    )
    df["timestamp_utc"] = pd.to_datetime(df["time_ms"], unit="ms", utc=True)
    df["instrument_name"] = instrument_name
    return df, None


def fetch_deribit_dvol_history(
    rest_url: str,
    currency: str = "BTC",
    start_ms: int = 1_577_836_800_000,  # 2020-01-01 UTC
    end_ms: int | None = None,
    resolution: str = "1D",
    sleep_sec: float = 0.2,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Paginate Deribit DVOL index (1000-row API cap per call) backward to earliest available date."""
    cursor_end = end_ms if end_ms is not None else int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    rows: dict[int, list[float]] = {}
    for _ in range(15):
        payload = _deribit_get(
            f"{rest_url}/public/get_volatility_index_data",
            params={
                "currency": currency,
                "start_timestamp": int(start_ms),
                "end_timestamp": int(cursor_end),
                "resolution": resolution,
            },
            session=session,
        )
        if payload.get("error"):
            raise RuntimeError(f"Deribit DVOL error: {payload['error']}")
        data = (payload.get("result") or {}).get("data") or []
        if not data:
            break
        new_added = 0
        for row in data:
            ts = int(row[0])
            if ts not in rows:
                rows[ts] = [float(row[1]), float(row[2]), float(row[3]), float(row[4])]
                new_added += 1
        earliest_ts = min(int(r[0]) for r in data)
        if earliest_ts <= start_ms or len(data) < 1000 or new_added == 0:
            break
        cursor_end = earliest_ts - 1
        time.sleep(sleep_sec)

    if not rows:
        return pd.DataFrame(columns=["time_ms", "timestamp_utc", "open", "high", "low", "close"])
    records = [
        {
            "time_ms": ts,
            "open": vals[0],
            "high": vals[1],
            "low": vals[2],
            "close": vals[3],
        }
        for ts, vals in sorted(rows.items())
    ]
    df = pd.DataFrame(records)
    df["timestamp_utc"] = pd.to_datetime(df["time_ms"], unit="ms", utc=True)
    return df[["time_ms", "timestamp_utc", "open", "high", "low", "close"]]


def fetch_deribit_delivery_prices(
    rest_url: str,
    index_name: str = "btc_usd",
    sleep_sec: float = 0.2,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Fetch full settlement/delivery price history from public/get_delivery_prices."""
    offset = 0
    page_size = 100  # Deribit caps get_delivery_prices count at 100 per call.
    all_rows: list[dict[str, Any]] = []
    for _ in range(50):
        payload = _deribit_get(
            f"{rest_url}/public/get_delivery_prices",
            params={"index_name": index_name, "count": page_size, "offset": offset},
            session=session,
        )
        if payload.get("error"):
            raise RuntimeError(f"Deribit delivery_prices error: {payload['error']}")
        res = payload.get("result") or {}
        batch = res.get("data") or []
        total = int(res.get("records_total", 0))
        if not batch:
            break
        all_rows.extend(batch)
        offset += len(batch)
        if offset >= total:
            break
        time.sleep(sleep_sec)

    df = pd.DataFrame(all_rows)
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"], utc=True)
    df["delivery_price"] = df["delivery_price"].astype(float)
    df = df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    return df


def fetch_history_option_trades_window(
    history_url: str,
    currency: str,
    start_ms: int,
    end_ms: int,
    max_pages: int = 20,
    page_count: int = 1000,
    sleep_sec: float = 0.2,
    session: requests.Session | None = None,
) -> pd.DataFrame:
    """Fetch option trades from history.deribit.com over [start_ms, end_ms]."""
    cursor_start = int(start_ms)
    seen_ids: set[str] = set()
    trades: list[dict[str, Any]] = []

    for _ in range(max_pages):
        payload = _deribit_get(
            f"{history_url}/public/get_last_trades_by_currency_and_time",
            params={
                "currency": currency,
                "kind": "option",
                "start_timestamp": cursor_start,
                "end_timestamp": int(end_ms),
                "count": page_count,
                "sorting": "asc",
            },
            session=session,
        )
        if payload.get("error"):
            raise RuntimeError(f"Deribit history trades error: {payload['error']}")
        res = payload.get("result") or {}
        batch = res.get("trades") or []
        if not batch:
            break
        for t in batch:
            tid = str(t.get("trade_id", ""))
            if tid and tid not in seen_ids:
                seen_ids.add(tid)
                trades.append(t)
        if not res.get("has_more") or len(batch) < page_count:
            break
        next_ts = max(int(t["timestamp"]) for t in batch)
        if next_ts <= cursor_start:
            cursor_start += 1
        else:
            cursor_start = next_ts + 1
        if cursor_start >= end_ms:
            break
        time.sleep(sleep_sec)

    if not trades:
        return pd.DataFrame()
    df = pd.DataFrame(trades)
    df["timestamp_utc"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    return df
