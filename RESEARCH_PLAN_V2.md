# V2 Strategy Research Plan (Locked Before First V2 Backtest)

> **Data-snooping disclosure:** The `2025-04-02` → `2026-12-23` window was already evaluated once in Deliverable 3 (`REPORT.md`, commit `5f0067d`). Therefore **no V2 strategy can be certified live-ready from historical data alone**. Any strategy that passes all V2 gates below is strictly a **candidate for 3+ months of forward paper trading on real CoinDCX quotes** before risking real money.

## Hard Rules (Unchanged)
- Long-only BTC options (`call` / `put`). No selling to open, futures, leverage, or order placement.
- Capital `₹5,000`, max `₹500` total cost per trade (incl. fee + GST + spread; combined for strangles), whole `0.01 BTC` lots, `₹106/USDT`, ignore temporary fee offers.
- Never average down or size up after a loss; stop permanently on ruin.
- No look-ahead (`fill_utc >= decision_utc`, `expiry_utc > fill_utc`, early-exit signal evaluated on `60m` bar close and filled on **next** `60m` bar open minus half-spread).
- Entry fee (per order): `min(0.01% * notional, 4% * premium) * 1.18 GST`.
- Every Deribit-derived number labeled **"Deribit proxy"**.

## 12 Pre-Registered Candidate Strategies (`M = 12`)
All use contiguous Deribit `BTC-PERPETUAL` 1d (`08:00 UTC` close) and `DVOL` 1d (`00:00 UTC` close, strictly 8h earlier).

| ID | Tenor | Rule (all strictly causal) | Exit |
|---|---|---|---|
| `V1_trend_ma_1d` | `1d` | `close > SMA20 > SMA50 & ret1 > 0` → Call; mirror → Put | Expiry |
| `V2_squeeze_brk10_1d` | `1d` | 10d Donchian breakout & `RV7 < RV30` | Expiry |
| `V3_brk10_1d` | `1d` | 10d Donchian breakout (all regimes) | Expiry |
| `V4a_rsi2_rev_1d` | `1d` | `RSI(2) < 10` → Call; `RSI(2) > 90` → Put | Expiry |
| `V4b_bigmove_fade_1d` | `1d` | `ret1 < -4%` → Call; `ret1 > +4%` → Put | Expiry |
| `V4c_bigmove_follow_1d` | `1d` | `ret1 > +4%` → Call; `ret1 < -4%` → Put | Expiry |
| `V5_sunday_strangle_1d` | `1d` | Sun `08:00 UTC` Call+Put strangle (`≤ ₹500` combined) | Expiry |
| `V6_dvol_lt_rv30_strangle_1d` | `1d` | `DVOL_prior < RV30` Call+Put strangle (`≤ ₹500` combined) | Expiry |
| `V7_nr7_strangle_1d` | `1d` | NR7 (narrowest range of last 7 days) Call+Put strangle (`≤ ₹500`) | Expiry |
| `V8_brk10_trend_2d` | `2d` | 10d breakout aligned with `SMA(50)` | Expiry |
| `V9_brk10_tp150_1d` | `1d` | Same as `V3_brk10_1d` | Causal TP `+150%` (next `60m` open) else expiry |
| `V10_bigmove_follow_tp150_1d` | `1d` | Same as `V4c_bigmove_follow_1d` | Causal TP `+150%` (next `60m` open) else expiry |

## V2 Pass Gates (Multiple-Testing Adjusted, 3% Spread Benchmark, Full `2021-03-24 → 2026-12-23`)
Evaluated on **both** harsher `30%` crypto VDA tax (no loss set-off, locked gate) and student `0%` business-income slab (shown alongside):
1. **No permanent ruin** across the `₹5,000` capital-constrained full history (at `1%`, `3%`, and `5%` spreads).
2. **Sample size:** `≥ 100` orders.
3. **Bootstrap 95% LB > ₹0** (`2.5th` pct, 10,000 resamples, seed `42`).
4. **Bonferroni multiple-testing CI (`99.58%`, `α = 0.05/12`) lower bound > ₹0** (`0.208th` pct).
5. **Profitable without the 5 best trades** (`> ₹0`).
6. **Temporal consistency:** Net profit `> ₹0` in **both** chronological halves (`2021-03-24 → 2024-01-31` AND `2024-02-01 → 2026-12-23`).

*(Unconstrained-capital diagnostics across 4 walk-forward blocks, `10%` spread stress, ITM delivery fee, GST-inclusive cap, and call-vs-put split are also reported for transparency, never used to pass a failed strategy.)*
