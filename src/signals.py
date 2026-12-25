"""Strictly causal (no look-ahead) signal generator for E1, E2, E3, and E4.

Deribit BTC-PERPETUAL 1D bar stamped `D 08:00 UTC` closes at `decision_utc = D+1 08:00 UTC`.
Deribit DVOL 1D bar stamped `D 00:00 UTC` closes at `D+1 00:00 UTC` (8 hours strictly BEFORE decision_utc).
"""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd


class LookAheadError(RuntimeError):
    """Raised if any timestamp ordering would allow future information into a decision or fill."""


def first_friday_min_dte(entry_utc: dt.datetime, min_dte_days: float = 7.0) -> dt.date:
    """Return the first Friday expiry at 08:00 UTC strictly >= min_dte_days after entry_utc."""
    min_exp_dt = entry_utc + dt.timedelta(days=min_dte_days)
    cand = min_exp_dt.date()
    while True:
        exp_dt = dt.datetime(cand.year, cand.month, cand.day, 8, 0, tzinfo=dt.timezone.utc)
        if cand.weekday() == 4 and exp_dt >= min_exp_dt:
            return cand
        cand += dt.timedelta(days=1)


def build_signal_table(
    perp_1d_df: pd.DataFrame,
    dvol_1d_df: pd.DataFrame,
    macro_df: pd.DataFrame,
    breakout_window: int = 20,
    rv_window: int = 30,
    annualization_days: int = 365,
) -> pd.DataFrame:
    """Build daily decision table aligned at 08:00 UTC bar close (strictly causal).

    Columns include:
    - bar_open_utc: D 08:00 UTC
    - decision_utc: D+1 08:00 UTC (earliest allowed fill timestamp)
    - prior_20d_high / prior_20d_low: max/min of bars [i-20 .. i-1], strictly excluding bar i
    - rv_30d: sample std (ddof=1) of log returns [i-29 .. i] * sqrt(365)
    - dvol_prior_close_pct: DVOL 1D bar stamped D 00:00 UTC (closed D+1 00:00 UTC, 8h BEFORE decision_utc)
    - e1_dir: 'call' | 'put' | None
    - e2_dir: 'call' | 'put' | None (E1 & dvol/100 < rv_30d)
    - e3_macro_events: comma-joined events occurring on decision_utc.date() + 1 day (enter day before!)
    - e4_e3_macro_events: comma-joined events occurring on decision_utc.date() (enter 08:00 UTC into +1d expiry spanning release!)
    """
    p = perp_1d_df.copy().sort_values("time_ms").drop_duplicates(subset=["time_ms"]).reset_index(drop=True)
    # Require contiguous daily bars so rolling windows are exact calendar windows.
    diffs = p["time_ms"].diff().dropna()
    if (diffs != 86_400_000).any():
        bad = int((diffs != 86_400_000).sum())
        raise ValueError(f"Signal underlying has {bad} non-1d gaps; refusing to compute rolling breakouts/RV.")

    p["bar_open_utc"] = pd.to_datetime(p["time_ms"], unit="ms", utc=True)
    p["decision_utc"] = p["bar_open_utc"] + pd.Timedelta(days=1)
    p["bar_date"] = p["bar_open_utc"].dt.date
    p["decision_date"] = p["decision_utc"].dt.date

    # Strictly causal 20-day Donchian breakout (exclude current bar i via shift(1)).
    p["prior_high"] = p["high"].shift(1).rolling(window=breakout_window, min_periods=breakout_window).max()
    p["prior_low"] = p["low"].shift(1).rolling(window=breakout_window, min_periods=breakout_window).min()

    # Strictly causal 30-day close-to-close realised volatility (ddof=1).
    p["log_return"] = np.log(p["close"] / p["close"].shift(1))
    p["rv_30d"] = (
        p["log_return"].rolling(window=rv_window, min_periods=rv_window).std(ddof=1)
        * math.sqrt(annualization_days)
    )

    # Align DVOL bar stamped `D 00:00 UTC` (closes `D+1 00:00 UTC`, 8h strictly BEFORE `decision_utc = D+1 08:00 UTC`).
    dv = dvol_1d_df.copy().sort_values("time_ms").drop_duplicates(subset=["time_ms"])
    dv["dvol_date"] = pd.to_datetime(dv["time_ms"], unit="ms", utc=True).dt.date
    dv["dvol_close_utc"] = pd.to_datetime(dv["time_ms"], unit="ms", utc=True) + pd.Timedelta(days=1)
    dv_map = dv[["dvol_date", "close", "dvol_close_utc"]].rename(
        columns={"dvol_date": "bar_date", "close": "dvol_prior_close_pct"}
    )
    out = p.merge(dv_map, on="bar_date", how="left")

    # Safety assertion: every matched DVOL bar MUST close strictly before decision_utc.
    valid_dv = out["dvol_close_utc"].notna()
    if (out.loc[valid_dv, "dvol_close_utc"] >= out.loc[valid_dv, "decision_utc"]).any():
        raise LookAheadError("DVOL bar closes at or after decision_utc — look-ahead detected!")

    # Signals E1 and E2
    e1_call = out["prior_high"].notna() & (out["close"] > out["prior_high"])
    e1_put = out["prior_low"].notna() & (out["close"] < out["prior_low"])
    out["e1_dir"] = np.where(e1_call, "call", np.where(e1_put, "put", None))

    iv_below_rv = (
        out["dvol_prior_close_pct"].notna()
        & out["rv_30d"].notna()
        & ((out["dvol_prior_close_pct"] / 100.0) < out["rv_30d"])
    )
    out["e2_iv_below_rv"] = iv_below_rv
    out["e2_dir"] = np.where(iv_below_rv & out["e1_dir"].notna(), out["e1_dir"], None)

    # Macro events lookup (official CPI & FOMC dates)
    m = macro_df.copy()
    m["event_date"] = pd.to_datetime(m["event_date"]).dt.date
    ev_by_date: dict[dt.date, str] = (
        m.groupby("event_date")["event_type"].apply(lambda s: "+".join(sorted(set(s)))).to_dict()
    )
    out["e3_macro_events"] = out["decision_date"].apply(lambda d: ev_by_date.get(d + dt.timedelta(days=1)))
    out["e4_e3_macro_events"] = out["decision_date"].apply(lambda d: ev_by_date.get(d))
    out["e3_signal"] = out["e3_macro_events"].notna()
    out["e4_e3_signal"] = out["e4_e3_macro_events"].notna()

    # Preserve clean column order
    cols = [
        "bar_open_utc",
        "decision_utc",
        "decision_date",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "prior_high",
        "prior_low",
        "log_return",
        "rv_30d",
        "dvol_prior_close_pct",
        "e2_iv_below_rv",
        "e1_dir",
        "e2_dir",
        "e3_signal",
        "e3_macro_events",
        "e4_e3_signal",
        "e4_e3_macro_events",
    ]
    return out[cols].reset_index(drop=True)
