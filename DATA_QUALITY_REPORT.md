# Deliverable 1 — Data Pipeline & Data-Quality Report

Generated UTC: `2026-12-25T06:51:22.432320+00:00`

> **Proxy label:** Every Deribit-derived historical dataset and statistic in this report is a **Deribit proxy**, not CoinDCX options history.

## 1. CoinDCX Official API Check (`docs.coindcx.com`)
- HTTP status: `200`, page bytes: `1119593`
- Official option endpoints found: **`0`** (`[]`)
- Official futures endpoints found: `24` (out of scope — long options only)
- Conclusion: No official CoinDCX options API endpoints were found on `docs.coindcx.com`. Live BTC candles use `https://public.coindcx.com/market_data/candles/` only.

## 2. Missing File Blocker
- `coindcx_greeks.py` present in project folder: **`False`**
- Action required before Deliverable 2: place `coindcx_greeks.py` in `C:\TradingBot\` so its Black-Scholes math can be reviewed, its interface preserved, and tests run against live data.

## 3. Dataset Inventory & Validation Results

| Dataset | Rows | Start (UTC) | End (UTC) | Dropped In-Progress | Dups | Missing Bars | OHLC Bad | NaN/Non-Pos | Stale (h since close) | Valid |
|---|---:|---|---|---:|---:|---:|---:|---:|---:|---|
| CoinDCX `B-BTC_USDT` 1d | 2907 | 2018-01-01 | 2026-12-24 | 1 | 0 | 373 | 0 | 0/0 | 6.8562 | False |
| CoinDCX `B-BTC_USDT` 1h (recent) | 999 | 2026-11-13T15:00 | 2026-12-25T05:00 | 1 | 0 | 0 | 0 | 0/0 | 0.8562 | True |
| Deribit `BTC-PERPETUAL` 1d (Deribit proxy) | 2916 | 2018-12-30 | 2026-12-23 | 1 | 0 | 0 | 0 | 0/0 | 22.8562 | True |

- CoinDCX 1d validation issues: `['Missing intervals detected: 373']`
- CoinDCX 1d gap count: `16` gaps (largest: `2025-07-17` → `2026-06-09`, **326 missing days**; also confirmed empty on `1h` and `market_data/candlesticks`)
- CoinDCX 1d extreme moves (>50%): `0` → `[]`
- CoinDCX 1h validation issues: `[]`
- Deribit `BTC-PERPETUAL` 1d validation issues: `[]`
- Deribit DVOL 1d (Deribit proxy): `2103` rows, `2021-03-24` → `2026-12-25`, missing calendar days: `0`, NaN rows: `0`
- Deribit `delivery_prices` (`btc_usd`, Deribit proxy): `2709` rows, `2016-03-18` → `2026-12-24`, NaN rows: `0`

### CoinDCX `B-BTC_USDT` 1d Upstream Missing-Day Gaps

| Last Bar Before Gap | First Bar After Gap | Missing Days |
|---|---|---:|
| 2020-04-24 | 2020-04-30 | 5 |
| 2021-05-15 | 2021-05-18 | 2 |
| 2022-04-13 | 2022-04-18 | 4 |
| 2022-04-20 | 2022-04-25 | 4 |
| 2022-05-28 | 2022-06-01 | 3 |
| 2022-09-30 | 2022-10-03 | 2 |
| 2022-10-03 | 2022-10-10 | 6 |
| 2022-10-10 | 2022-10-15 | 4 |
| 2022-10-16 | 2022-10-18 | 1 |
| 2022-10-18 | 2022-10-24 | 5 |
| 2022-10-24 | 2022-10-26 | 1 |
| 2023-01-13 | 2023-01-17 | 3 |
| 2023-11-18 | 2023-11-24 | 5 |
| 2023-11-25 | 2023-11-27 | 1 |
| 2024-04-14 | 2024-04-16 | 1 |
| 2025-07-17 | 2026-06-09 | 326 |

> **Impact:** Historical backtests (Deribit proxy) MUST use contiguous **Deribit** daily candles (`BTC-PERPETUAL`, 0 missing days) for signals, RV, and the 70/30 split — never the gapped CoinDCX 1d series. Live checks use CoinDCX recent candles and refuse to signal if any gap appears in the lookback window.

## 4. Proposed Train / Untouched 30% Holdout Split (Contiguous Deribit proxy window)
- Window covered by contiguous Deribit `BTC-PERPETUAL` + DVOL + expired options (`2021-03-24` onward): `2101` daily bars (`2021-03-24` → `2026-12-23`)
- First 70% (in-sample / development): `2021-03-24` → `2025-04-01` (`1470` days)
- **Last 30% (untouched holdout until rules frozen):** `2025-04-02` → `2026-12-23` (`631` days)
- Gapped CoinDCX 1d reference (not recommended for backtest splits): `2018-01-01` → `2023-09-05` / `2023-09-06` → `2026-12-24` (`873` rows)

## 5. Cross-Source Comparison & Volatility Regime (Deribit proxy)
- CoinDCX 1d bar closes at next 00:00 UTC vs Deribit perp 1d bar anchored at 08:00 UTC (8h offset).
- CoinDCX vs Deribit `BTC-PERPETUAL` close diff (2543 days): median `0.0058%`, p5–p95 `[-2.5083, 2.5728]%`
- CoinDCX vs Deribit `delivery_price` diff (2252 days): median `0.1083%`
- CoinDCX same-hour (`08:00 UTC` bar close vs `08:00 UTC` Deribit delivery price, last ~40 days): `{'overlap_days': 41, 'median_pct': 0.108, 'min_pct': -0.6278, 'max_pct': 0.5537}`
- DVOL vs CoinDCX 30-day realised vol (`2021-03-24` → `2026-12-24`, `1734` days):
  - Median DVOL: `57.45%` | Median 30d RV (`sqrt(365)`): `52.11%` | Median (DVOL − RV30): `7.95%`
  - Days with DVOL < 30d RV (E2 filter active, proxy): **`25.78%`**

## 6. Deribit Expired Option Proxy Coverage (`public/get_tradingview_chart_data`)

| Sample Date | Bucket | Expiry | Spot ($) | Instrument Found | 1D Ticks | 60m Ticks | Vol (BTC) |
|---|---|---|---:|---|---:|---:|---:|
| 2021-06-15 | weekly_7plus | 2021-06-25 | 40144.04 | `BTC-25JUN21-40000-C` | 12 | 250 | 3231.9 |
| 2021-06-15 | daily_1d | 2021-06-16 | 40144.04 | `BTC-16JUN21-40000-C` | 3 | 34 | 170.0 |
| 2021-12-15 | weekly_7plus | 2021-12-24 | 48864.98 | `BTC-24DEC21-48000-C` | 11 | 226 | 914.5 |
| 2021-12-15 | daily_1d | 2021-12-16 | 48864.98 | `BTC-16DEC21-48000-C` | 3 | 34 | 483.3 |
| 2022-06-15 | weekly_7plus | 2022-06-24 | 22583.72 | `BTC-24JUN22-23000-C` | 11 | 226 | 3193.8 |
| 2022-06-15 | daily_1d | 2022-06-16 | 22583.72 | `BTC-16JUN22-23000-C` | 3 | 34 | 417.5 |
| 2022-12-15 | weekly_7plus | 2022-12-23 | 17356.34 | `BTC-23DEC22-17000-C` | 10 | 202 | 2482.6 |
| 2022-12-15 | daily_1d | 2022-12-16 | 17356.34 | `BTC-16DEC22-17000-C` | 3 | 34 | 812.7 |
| 2023-06-15 | weekly_7plus | 2023-06-23 | 25598.49 | `BTC-23JUN23-26000-C` | 10 | 202 | 1434.3 |
| 2023-06-15 | daily_1d | 2023-06-16 | 25598.49 | `BTC-16JUN23-26000-C` | 3 | 34 | 571.2 |
| 2023-12-15 | weekly_7plus | 2023-12-22 | 41940.3 | `BTC-22DEC23-42000-C` | 9 | 178 | 713.5 |
| 2023-12-15 | daily_1d | 2023-12-16 | 41940.3 | `BTC-16DEC23-42000-C` | 3 | 34 | 64.7 |
| 2024-06-15 | weekly_7plus | 2024-06-28 | 66228.25 | `BTC-28JUN24-66000-C` | 15 | 322 | 3210.1 |
| 2024-06-15 | daily_1d | 2024-06-16 | 66228.25 | `BTC-16JUN24-66000-C` | 3 | 34 | 98.3 |
| 2024-12-15 | weekly_7plus | 2024-12-27 | 104463.99 | `BTC-27DEC24-104000-C` | 14 | 298 | 1604.1 |
| 2024-12-15 | daily_1d | 2024-12-16 | 104463.99 | `BTC-16DEC24-104000-C` | 3 | 34 | 64.4 |
| 2025-06-15 | weekly_7plus | 2025-06-27 | 105594.01 | `BTC-27JUN25-106000-C` | 11 | 220 | 4608.0 |
| 2025-06-15 | daily_1d | 2025-06-16 | 105594.01 | `BTC-16JUN25-106000-C` | 3 | 34 | 161.2 |
| 2026-06-15 | weekly_7plus | 2026-06-26 | 66328.74 | `BTC-26JUN26-66000-C` | 13 | 274 | 2608.2 |
| 2026-06-15 | daily_1d | 2026-06-16 | 66328.74 | `BTC-16JUN26-66000-C` | 3 | 34 | 274.5 |
| 2026-12-15 | weekly_7plus | 2026-12-25 | 44306.35 | `BTC-25DEC26-44000-C` | 11 | 247 | 679.6 |
| 2026-12-15 | daily_1d | 2026-12-16 | 44306.35 | `BTC-16DEC26-44000-C` | 3 | 28 | 106.4 |

> Note: `history.deribit.com` public tick-level trades (`get_last_trades_by_currency_and_time`) retain a rolling ~2-year window (earliest trade observed `2024-11-22`). `public/get_tradingview_chart_data` reaches back at least to 2020 for expired contracts (OHLCV in BTC, no IV/bid-ask).

## 7. Budget Feasibility & Skew Probe (₹500 / 0.01 BTC at ₹106/USDT — Deribit proxy trades)
- Max gross premium budget (before fees & GST): **₹500 = `4.717` USDT** → **`$471.7`/BTC** for 1 leg (E1/E2/E4), **`$235.85`/BTC** per leg for E3 (two legs combined ≤ ₹500).
- Sampled trades from `history.deribit.com` (6 × 6-hour windows across Dec 2024 – Oct 2026): `23794` trades.

| Sample Day | Trades | Med Index ($) | DVOL (%) | ≥7d Trades | ≥7d ≤₹500 | ≥7d ≤₹500 Med \|Mny\| (%) | ≥7d ≤₹500 Med IV | ≥7d ATM Med IV | E3 ≤₹250/leg | E3 Med \|Mny\| (%) | 1d Trades | 1d ≤₹500 | 1d ≤₹500 Med \|Mny\| (%) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2024-12-10 | 3161 | 97435.85 | 59.18 | 1123 | 181 | 28.45 | 74.76 | 54.8 | 85 | 37.95 | 1189 | 903 | 4.63 |
| 2025-03-18 | 3025 | 82631.48 | 52.0 | 1264 | 310 | 26.78 | 62.26 | 51.11 | 210 | 26.93 | 654 | 491 | 2.29 |
| 2025-06-17 | 3921 | 105863.53 | 41.62 | 1921 | 414 | 14.99 | 47.16 | 38.95 | 213 | 23.09 | 794 | 536 | 2.67 |
| 2025-10-14 | 8429 | 111135.0 | 45.01 | 5229 | 595 | 29.59 | 60.48 | 45.57 | 315 | 37.42 | 1597 | 846 | 4.87 |
| 2026-03-17 | 3700 | 73980.55 | 51.42 | 2153 | 464 | 27.17 | 51.31 | 50.07 | 232 | 32.18 | 781 | 665 | 3.21 |
| 2026-10-13 | 1558 | 83407.8 | 38.23 | 671 | 297 | 23.06 | 41.11 | 33.47 | 199 | 23.06 | 401 | 390 | 1.56 |

## 8. Key Data-Quality Limitations & Decisions Needed Before Deliverable 2
1. **Missing `coindcx_greeks.py`:** Add the file to `C:\TradingBot\` so we can review its Black-Scholes math, keep its interface, and test it on live CoinDCX spot + manual quotes.
2. **Option history proxy limitation:** Deribit's free historical candles have **no historical bid/ask quotes or historical IV** before `2024-11-22`; only OHLCV trades in BTC are available back to 2020. For E2 (`IV < 30d RV`), DVOL is a 30-day ATM-like IV index, whereas the ₹500 budget forces deep-OTM wings whose actual IV differs sharply (see Section 7). We can test DVOL directly AND/OR compare against the 2-year tick-trade IV archive.
3. **CoinDCX vs Deribit gap:** CoinDCX options are **USDT-margined / INR-converted** with CoinDCX's own orderbook and fee rules; Deribit options are **inverse BTC-margined** with Deribit's liquidity and spreads. Live paper-trading quotes must measure the real price gap later.
4. **Cost verification in CoinDCX app:** Confirm whether `0.01% notional capped at 4% of premium + 18% GST` applies unchanged, and whether CoinDCX also charges an ITM expiry/delivery settlement fee (search results cited `0.0127%` of notional capped at `12.5%` of premium).
5. **Freeze strategy rules & tax assumptions:** Confirm E1/E2 breakout definition (prior 20d high/low vs close), exit rule, tax slab rate (and 4% cess), and spread convention (full vs half spread) before the first backtest commit.
6. **US CPI & FOMC historical dates:** Need a verified free source (`bls.gov` & `federalreserve.gov`) for E3 before Deliverable 2.
