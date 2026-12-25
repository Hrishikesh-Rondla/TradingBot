# Deliverable 3 — Backtest Report & Verdict (**Deribit proxy**)

Generated UTC: `2026-12-25T07:33:23.337549+00:00`

> **IMPORTANT LABEL:** Every option price, fill, IV, Greek, and profit figure in this report is a **Deribit proxy** (free public Deribit historical candles & delivery prices), **not** CoinDCX options history. CoinDCX has no documented options API or historical option feed, and its `B-BTC_USDT` 1d history has 373 missing days (incl. `2025-07-17` → `2026-06-09`). Live CoinDCX-vs-Deribit spreads, pricing gaps, and INR/USDT conversion can make real results worse.

## 1. Verdict
- **Locked harsher-tax gate (`PASS_CRITERIA.md`, commit `35e437c`, 30% crypto tax, no loss set-off, OOS, ₹5,000 capital cap):** **`NOTHING PASSES`**
- **User student-slab business-income view (`0%` tax, OOS, ₹5,000 capital cap, informational — does not loosen locked criteria):** **`NOTHING PASSES`**
- Note on taxes: Options were evaluated with **0% slab-rate business income** (per your student status) **and** **30% crypto tax with no loss set-off** (locked harsher tax case). Confirm with a qualified CA whether CoinDCX BTC options are taxable as business income or Section 115BBH VDAs before trading real money.

## 2. Test Setup & Splits (**Deribit proxy**)
- Contiguous underlying: Deribit `BTC-PERPETUAL` 1d (`08:00 UTC` close, `0` gaps) + `DVOL` 1d (`00:00 UTC` close, strictly 8h before decision time) + official `delivery_prices` (`btc_usd`) + `reference/macro_events.csv` (48 FOMC + 71 CPI).
- In-sample (70%): `2021-03-24 → 2025-04-01 (1470 days)`
- **Out-of-sample holdout (30%, run once after rules/engine frozen):** `2025-04-02 → 2026-12-23 (631 days)`
- Capital: `₹5,000` start, max `₹500`/trade (incl. entry fee + 18% GST + half-spread; combined for E3), whole `0.01 BTC` lots, `₹106/USDT`, ignore temporary `₹0` fee offers, never average down or size up after a loss, stop permanently on ruin.
- Entry fee (per order): `min(0.01% * notional, 4% * premium) * 1.18 GST`.
- Liquidity filter: entry-day volume `>= 0.1 BTC`, fill at next available `60m_open` (or `1d_open` fallback) strictly `>= decision_utc`.

## 3. Out-of-Sample Results — Capital-Constrained (`₹5,000` cap, **Deribit proxy**)

| Strategy | Spread | Orders (Wins) | Skips | Ruined? | Avg \|Mny\| % | Avg DTE | Avg IV % | Entry Fees (₹) | Business 0% Net (₹) | 0% Slab Boot95 LB (₹) | 0% Slab ex-Top5 (₹) | 0% Streak | VDA 30% Net (₹) | VDA Boot95 LB (₹) | VDA ex-Top5 (₹) | VDA Streak | Ruin Prob (≤₹0 / <₹500) | Locked Gate |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `E1` | 1% | 15 (0) | 46 | YES | 10.3 | 9.33 | 44.91 | 189.52 | **-4886.19** | -369.72 | -3753.68 | 15 | -4886.19 | -369.72 | -3753.68 | 15 | 36.7% / 87.2% | FAIL |
| `E1` | 3% | 15 (0) | 46 | YES | 10.3 | 9.33 | 44.91 | 190.16 | **-4933.57** | -373.28 | -3789.78 | 15 | -4933.57 | -373.28 | -3789.78 | 15 | 42.2% / 89.9% | FAIL |
| `E1` | 5% | 15 (0) | 46 | YES | 10.3 | 9.33 | 44.91 | 190.80 | **-4980.94** | -376.84 | -3825.89 | 15 | -4980.94 | -376.84 | -3825.89 | 15 | 48.1% / 92.1% | FAIL |
| `E2` | 1% | 11 (1) | 0 | no | 10.2 | 9.24 | 49.95 | 108.73 | **-531.33** | -394.71 | -2476.00 | 9 | -1454.58 | -394.71 | -2476.00 | 9 | 0.0% / 0.5% | FAIL |
| `E2` | 3% | 11 (1) | 0 | no | 10.2 | 9.24 | 49.95 | 108.83 | **-570.70** | -398.55 | -2500.02 | 9 | -1492.64 | -398.55 | -2500.02 | 9 | 0.0% / 0.9% | FAIL |
| `E2` | 5% | 11 (1) | 0 | no | 10.2 | 9.24 | 49.95 | 108.93 | **-610.07** | -402.38 | -2524.03 | 9 | -1530.70 | -402.38 | -2524.03 | 9 | 0.0% / 1.4% | FAIL |
| `E3` | 1% | 26 (0) | 21 | YES | 12.93 | 9.96 | 47.45 | 222.66 | **-4940.12** | -205.48 | -4297.61 | 26 | -4940.12 | -205.48 | -4297.61 | 26 | 39.4% / 98.1% | FAIL |
| `E3` | 3% | 26 (0) | 21 | YES | 12.93 | 9.96 | 47.45 | 224.88 | **-4989.27** | -207.52 | -4340.37 | 26 | -4989.27 | -207.52 | -4340.37 | 26 | 48.7% / 98.9% | FAIL |
| `E3` | 5% | 26 (0) | 21 | YES | 13.27 | 9.96 | 47.84 | 218.91 | **-4856.78** | -203.21 | -4272.14 | 26 | -4856.78 | -203.21 | -4272.14 | 26 | 26.9% / 93.8% | FAIL |
| `E4_E1` | 1% | 61 (13) | 0 | no | 2.02 | 1.0 | 54.56 | 648.61 | **12737.16** | -97.77 | -6654.01 | 10 | 3636.93 | -164.35 | -9936.89 | 10 | 28.6% / 33.3% | FAIL |
| `E4_E1` | 3% | 61 (13) | 0 | no | 2.08 | 1.0 | 54.89 | 647.33 | **10870.20** | -102.27 | -6698.11 | 10 | 2325.42 | -169.01 | -9972.40 | 10 | 30.8% / 35.6% | FAIL |
| `E4_E1` | 5% | 61 (13) | 0 | no | 2.21 | 1.0 | 55.31 | 643.86 | **11736.44** | -87.3 | -5814.30 | 10 | 3205.52 | -152.73 | -9080.00 | 10 | 25.6% / 30.1% | FAIL |
| `E4_E2` | 1% | 11 (2) | 0 | no | 1.48 | 1.0 | 49.92 | 110.56 | **-509.43** | -438.67 | -2791.86 | 9 | -1489.70 | -438.67 | -2791.86 | 9 | 0.9% / 8.2% | FAIL |
| `E4_E2` | 3% | 11 (2) | 0 | no | 1.48 | 1.0 | 49.92 | 110.56 | **-554.70** | -442.93 | -2819.05 | 9 | -1532.39 | -442.93 | -2819.05 | 9 | 1.2% / 9.1% | FAIL |
| `E4_E2` | 5% | 11 (2) | 0 | no | 1.7 | 1.0 | 50.31 | 110.56 | **-144.31** | -399.43 | -2559.97 | 9 | -1119.41 | -399.43 | -2559.97 | 9 | 0.0% / 1.5% | FAIL |
| `E4_E3` | 1% | 26 (1) | 21 | YES | 2.74 | 1.0 | 46.33 | 221.69 | **-4633.86** | -200.11 | -4202.52 | 23 | -4654.66 | -200.2 | -4202.52 | 23 | 12.6% / 70.6% | FAIL |
| `E4_E3` | 3% | 26 (1) | 21 | YES | 2.74 | 1.0 | 46.33 | 223.80 | **-4682.71** | -202.1 | -4244.23 | 23 | -4702.87 | -202.18 | -4244.23 | 23 | 17.1% / 75.1% | FAIL |
| `E4_E3` | 5% | 26 (1) | 21 | YES | 2.74 | 1.0 | 46.33 | 225.90 | **-4731.56** | -204.09 | -4285.95 | 23 | -4751.07 | -204.17 | -4285.95 | 23 | 22.0% / 78.9% | FAIL |

### Out-of-Sample Gate Breakdown (3% spread benchmark, **Deribit proxy**)
| Strategy | Orders ≥ 100? | VDA 30% Boot95 LB > ₹0? | VDA 30% ex-Top5 > ₹0? | Slab 0% Boot95 LB > ₹0? | Slab 0% ex-Top5 > ₹0? | Fill Sources | Skip Reasons |
|---|---|---|---|---|---|---|---|
| `E1` | False (15) | False (-373.28) | False (-3789.78) | False (-373.28) | False (-3789.78) | `{'60m_open': 15}` | `{'stopped_after_ruin': 44, 'no_liquid_affordable_strike': 1, 'insufficient_free_cash': 1}` |
| `E2` | False (11) | False (-398.55) | False (-2500.02) | False (-398.55) | False (-2500.02) | `{'60m_open': 11}` | `{}` |
| `E3` | False (26) | False (-207.52) | False (-4340.37) | False (-207.52) | False (-4340.37) | `{'60m_open': 26}` | `{'stopped_after_ruin': 18, 'no_liquid_affordable_strangle': 2, 'insufficient_free_cash': 1}` |
| `E4_E1` | False (61) | False (-169.01) | False (-9972.4) | False (-102.27) | False (-6698.11) | `{'60m_open': 60, '1d_open': 1}` | `{}` |
| `E4_E2` | False (11) | False (-442.93) | False (-2819.05) | False (-442.93) | False (-2819.05) | `{'60m_open': 11}` | `{}` |
| `E4_E3` | False (26) | False (-202.18) | False (-4244.23) | False (-202.1) | False (-4244.23) | `{'60m_open': 26}` | `{'stopped_after_ruin': 20, 'insufficient_free_cash': 1}` |

## 4. Diagnostic — Unconstrained Capital OOS (ignores `₹5,000` ruin cap, 3% spread, **Deribit proxy**)
> Shown solely to inspect failure modes when `₹5,000` runs out early; **never** used to pass a strategy.

| Strategy | Orders (Wins) | Skips | Total Cost (₹) | Business 0% Net (₹) | 0% Avg/Order (₹) | 0% Boot95 LB (₹) | 0% ex-Top5 (₹) | VDA 30% Net (₹) | VDA Boot95 LB (₹) | Longest Streak |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `E1` | 60 (9) | 1 | 22570.65 | 25365.28 | 422.75 | -63.36 | -9316.02 | 12116.76 | -147.24 | 21 |
| `E2` | 11 (1) | 0 | 4094.75 | -570.70 | -51.88 | -398.55 | -2500.02 | -1492.64 | -398.55 | 9 |
| `E3` | 64 (2) | 2 | 12315.59 | 10346.77 | 161.67 | -197.81 | -11730.34 | 3656.14 | -197.81 | 27 |
| `E4_E1` | 61 (13) | 0 | 22725.97 | 10870.20 | 178.2 | -102.27 | -6698.11 | 2325.42 | -169.01 | 10 |
| `E4_E2` | 11 (2) | 0 | 4706.12 | -554.70 | -50.43 | -442.93 | -2819.05 | -1532.39 | -442.93 | 9 |
| `E4_E3` | 68 (6) | 0 | 11560.69 | -6446.04 | -94.79 | -151.16 | -10433.86 | -7662.55 | -156.06 | 25 |

## 5. In-Sample Reference (`2021-03-24` → `2025-04-01`, 3% spread, `₹5,000` cap, **Deribit proxy**)

| Strategy | Orders (Wins) | Skips | Ruined? | Avg \|Mny\| % | Business 0% Net (₹) | 0% Boot95 LB (₹) | 0% ex-Top5 (₹) | VDA 30% Net (₹) | VDA Boot95 LB (₹) | Longest Streak |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|
| `E1` | 15 (0) | 128 | YES | 26.57 | -4888.81 | -374.44 | -3791.85 | -4888.81 | -374.44 | 15 |
| `E2` | 15 (1) | 1 | YES | 10.56 | -4607.35 | -424.71 | -4325.77 | -4903.87 | -424.71 | 7 |
| `E3` | 28 (1) | 65 | YES | 25.66 | -4923.42 | -199.04 | -4561.96 | -4955.37 | -199.13 | 22 |
| `E4_E1` | 15 (1) | 128 | YES | 3.11 | -4732.83 | -413.48 | -4169.85 | -4917.20 | -413.48 | 8 |
| `E4_E2` | 16 (2) | 0 | no | 1.37 | -2571.04 | -326.07 | -3774.08 | -3059.68 | -326.84 | 10 |
| `E4_E3` | 76 (10) | 41 | YES | 3.69 | -2409.11 | -126.66 | -9883.57 | -4952.72 | -134.89 | 24 |

## 6. Sensitivity Checks (OOS, 3% spread, `₹5,000` cap, **Deribit proxy**)

| Strategy | Base Business 0% (₹) | GST-Incl 4% Cap (₹) | +ITM Delivery Fee (₹) | Base VDA 30% (₹) | VDA 31.2% incl. Cess (₹) | E3 Event-Level VDA 30% (₹) |
|---|---:|---:|---:|---:|---:|---:|
| `E1` | -4933.57 | -4920.63 | -4933.57 | -4933.57 | -4933.57 | n/a |
| `E2` | -570.70 | -569.14 | -580.49 | -1492.64 | -1529.51 | n/a |
| `E3` | -4989.27 | -4954.97 | -4989.27 | -4989.27 | -4989.27 | -4989.27 |
| `E4_E1` | 10870.20 | 10893.49 | 10684.38 | 2325.42 | 1983.63 | n/a |
| `E4_E2` | -554.70 | -553.43 | -575.53 | -1532.39 | -1571.50 | n/a |
| `E4_E3` | -4682.71 | -4648.70 | -4698.48 | -4702.87 | -4703.67 | -4682.71 |

### FX Rate-Cut Stress (Ending Wallet Revalued from `₹106/USDT`, OOS 3% spread, Business 0% view)
| Strategy | End INR @ ₹106 | @ ₹100 (-5.7%) | @ ₹95 (-10.4%) | @ ₹90 (-15.1%) | @ ₹85 (-19.8%) |
|---|---:|---:|---:|---:|---:|
| `E1` | ₹66.43 | ₹62.67 | ₹59.54 | ₹56.40 | ₹53.27 |
| `E2` | ₹4429.30 | ₹4178.58 | ₹3969.66 | ₹3760.73 | ₹3551.80 |
| `E3` | ₹10.73 | ₹10.12 | ₹9.62 | ₹9.11 | ₹8.60 |
| `E4_E1` | ₹15870.20 | ₹14971.89 | ₹14223.29 | ₹13474.70 | ₹12726.10 |
| `E4_E2` | ₹4445.30 | ₹4193.68 | ₹3984.00 | ₹3774.31 | ₹3564.63 |
| `E4_E3` | ₹317.29 | ₹299.33 | ₹284.36 | ₹269.40 | ₹254.43 |

## 7. Failures, Structural Bottlenecks & Limitations
1. **Proxy limitation (`Deribit proxy`):** Deribit options are inverse BTC-margined; CoinDCX options are USDT-margined / INR-converted with CoinDCX's own spreads, liquidity, and strike availability. Live paper-trading quotes have not yet measured the real price gap.
2. **Small-budget deep-OTM constraint:** `₹500` total cost on a `0.01 BTC` lot at `₹106/USDT` caps the option price at `~$450/BTC` (gross `$471.70/BTC`; `$235.85/BTC` per leg for E3). On `≥7d` options this forces deep-OTM lottery tickets (`~15%–35%` OTM) with low win rates, high wing IV skew, and entry fees hitting the `4%` premium cap (`4.72%` with GST).
3. **Sample-size constraint on E2:** `DVOL < 30d RV` is rare on breakout days (only `16` signals across `4` years in-sample!), making `100` out-of-sample trades structurally unattainable over a ~1.7-year holdout.
4. **DVOL vs wing IV mismatch:** `DVOL` measures ~30-day ATM implied vol, not the deep-OTM wing IV actually traded under the `₹500` budget (Deliverable 1 sample showed wing IV up to ~20 vol points above ATM IV).
5. **Candle OHLC vs live bid/ask:** Deribit historical `get_tradingview_chart_data` records executed trade OHLCV in BTC without historical bid/ask quotes; fills assume traded open + half-spread (`1%/3%/5%`) with `volume >= 0.1 BTC` entry-day filter. Real CoinDCX spreads on deep-OTM strikes can exceed 5% (the live test quote in `coindcx_greeks.py` was `11.1%`!).
6. **No AI event check backtested:** Per hard rules, the AI event check (`ALLOW`/`BLOCK`/`UNSURE`) was NOT backtested.
7. **No next-step deliverable triggered unless something passes:** Deliverable 4 (alerts & 3-month paper-trade log) is **only** built if a strategy passes.

## 8. Commands Run
```powershell
python -m pytest -v
python -m src.run_backtest_report
```
