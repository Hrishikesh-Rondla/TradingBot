# Plausible Trades & Monte Carlo Simulation Report

Generated UTC: `2026-12-25T09:50:18.818731+00:00`

> **Honest Disclaimer:** All historical trade distributions are **Deribit proxy** (`2021–2026` cached public Deribit candles & official delivery prices), NOT CoinDCX options history. Monte Carlo simulations are **scenario stress tests, NOT profit guarantees**. Locked research verdict remains **`NOTHING PASSES`** (`REPORT.md` & `RESEARCH_V2_REPORT.md`). Real CoinDCX spreads/markups can exceed Deribit.

## 1. Live Market Anchor (Fetched Right Now)
- **CoinDCX `B-BTC_USDT` live spot (latest completed 1m):** **`$50,415.40`** (`2026-12-25T09:50:00+00:00`, valid=`True`)
- **CoinDCX live 30-day realised volatility (`sqrt(365)`):** **`89.75%`** (valid=`True`)
- **Deribit live DVOL (30d IV index, proxy):** **`61.32%`** (`2026-12-25T00:00:00+00:00`)
- **Fixed constraints:** Capital `₹5,000` | Max cost `₹500`/trade (`₹250`/leg for strangle) | Lot `0.01 BTC` | FX `₹106/USDT` | Fee `min(0.01%*notional, 4%*premium)*1.18 GST` | Permanent stop on ruin.

## 2. Plausible Affordable Trades You Can Actually See Today (Black-Scholes, `3%` spread, `₹500` budget)
> Computed using `coindcx_greeks.py` (`r=0`) at live spot **`$50,415.40`** across Low (`45%`), Mid/DVOL (`61%`), and High/RV (`90%`) IV regimes.

| Type | DTE | IV | Nearest Affordable Strike | OTM % | Ask ($/BTC) | Fee+GST (₹) | Fee % Prem | Total Cost (₹) | Delta | Theta (₹/d) | Vega (₹/pt) | BE Move % | 2× Move % | 5× Move % | 10× Move % |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| call | 1d | 45.0% | $50,500 | +0.17% | $439.5 | ₹6.3 | 1.35% | ₹472.2 | +0.476 | ₹-251 | ₹11.1 | +1.05% | +1.94% | +4.59% | +9.00% |
| put | 1d | 45.0% | $50,000 | -0.82% | $297.3 | ₹6.3 | 2.00% | ₹321.4 | -0.358 | ₹-235 | ₹10.4 | -1.43% | -2.03% | -3.83% | -6.84% |
| call | 1d | 61.3% | $51,000 | +1.16% | $404.4 | ₹6.3 | 1.47% | ₹434.9 | +0.366 | ₹-323 | ₹10.5 | +1.97% | +2.79% | +5.23% | +9.30% |
| put | 1d | 61.3% | $50,000 | -0.82% | $463.2 | ₹6.3 | 1.28% | ₹497.4 | -0.392 | ₹-330 | ₹10.7 | -1.75% | -2.69% | -5.48% | -10.13% |
| call | 1d | 89.8% | $52,000 | +3.14% | $373.8 | ₹6.3 | 1.59% | ₹402.5 | +0.263 | ₹-409 | ₹9.1 | +3.90% | +4.65% | +6.91% | +10.68% |
| put | 1d | 89.8% | $49,000 | -2.81% | $395.7 | ₹6.3 | 1.50% | ₹425.7 | -0.264 | ₹-411 | ₹9.2 | -3.60% | -4.40% | -6.79% | -10.77% |
| call | 2d | 45.0% | $51,000 | +1.16% | $427.8 | ₹6.3 | 1.39% | ₹459.8 | +0.371 | ₹-168 | ₹14.9 | +2.02% | +2.88% | +5.46% | +9.76% |
| put | 2d | 45.0% | $49,500 | -1.82% | $308.7 | ₹6.3 | 1.93% | ₹333.5 | -0.285 | ₹-151 | ₹13.4 | -2.44% | -3.06% | -4.94% | -8.06% |
| call | 2d | 61.3% | $52,000 | +3.14% | $347.5 | ₹6.3 | 1.71% | ₹374.7 | +0.255 | ₹-195 | ₹12.7 | +3.84% | +4.55% | +6.65% | +10.15% |
| put | 2d | 61.3% | $49,000 | -2.81% | $369.3 | ₹6.3 | 1.61% | ₹397.8 | -0.258 | ₹-196 | ₹12.8 | -3.55% | -4.30% | -6.53% | -10.25% |
| call | 2d | 89.8% | $53,000 | +5.13% | $455.1 | ₹6.3 | 1.31% | ₹488.7 | +0.236 | ₹-273 | ₹12.2 | +6.04% | +6.96% | +9.70% | +14.27% |
| put | 2d | 89.8% | $48,000 | -4.79% | $443.3 | ₹6.3 | 1.34% | ₹476.2 | -0.220 | ₹-263 | ₹11.7 | -5.68% | -6.57% | -9.25% | -13.70% |
| call | 7d | 45.0% | $53,000 | +5.13% | $391.4 | ₹6.3 | 1.52% | ₹421.1 | +0.220 | ₹-70 | ₹21.9 | +5.91% | +6.70% | +9.07% | +13.01% |
| put | 7d | 45.0% | $48,000 | -4.79% | $382.0 | ₹6.3 | 1.56% | ₹411.2 | -0.206 | ₹-68 | ₹21.1 | -5.56% | -6.33% | -8.64% | -12.49% |
| call | 7d | 61.3% | $55,000 | +9.09% | $360.3 | ₹6.3 | 1.65% | ₹388.2 | +0.163 | ₹-80 | ₹18.2 | +9.82% | +10.55% | +12.73% | +16.36% |
| put | 7d | 61.3% | $46,000 | -8.76% | $296.5 | ₹6.3 | 2.01% | ₹320.6 | -0.131 | ₹-69 | ₹15.7 | -9.36% | -9.96% | -11.76% | -14.76% |
| call | 7d | 89.8% | $58,000 | +15.04% | $442.6 | ₹6.3 | 1.34% | ₹475.4 | +0.143 | ₹-107 | ₹16.7 | +15.93% | +16.82% | +19.49% | +23.94% |
| put | 7d | 89.8% | $44,000 | -12.73% | $411.2 | ₹6.3 | 1.45% | ₹442.2 | -0.124 | ₹-97 | ₹15.1 | -13.55% | -14.38% | -16.86% | -21.00% |
| call | 14d | 45.0% | $55,000 | +9.09% | $401.6 | ₹6.3 | 1.48% | ₹432.0 | +0.173 | ₹-43 | ₹26.8 | +9.90% | +10.71% | +13.14% | +17.18% |
| put | 14d | 45.0% | $46,000 | -8.76% | $332.2 | ₹6.3 | 1.79% | ₹358.4 | -0.139 | ₹-37 | ₹23.2 | -9.43% | -10.10% | -12.11% | -15.47% |
| call | 14d | 61.3% | $58,000 | +15.04% | $395.1 | ₹6.3 | 1.51% | ₹425.1 | +0.134 | ₹-50 | ₹22.6 | +15.84% | +16.64% | +19.02% | +23.00% |
| put | 14d | 61.3% | $44,000 | -12.73% | $368.2 | ₹6.3 | 1.62% | ₹396.6 | -0.116 | ₹-45 | ₹20.5 | -13.47% | -14.21% | -16.44% | -20.15% |
| call | 14d | 89.8% | $64,000 | +26.95% | $406.8 | ₹6.3 | 1.46% | ₹437.5 | +0.102 | ₹-60 | ₹18.7 | +27.76% | +28.58% | +31.04% | +35.13% |
| put | 14d | 89.8% | $40,000 | -20.66% | $351.2 | ₹6.3 | 1.69% | ₹378.5 | -0.080 | ₹-50 | ₹15.6 | -21.37% | -22.08% | -24.20% | -27.74% |
| call (strangle leg ≤₹250) | 1d | 61.3% | $52,000 | +3.14% | $148.7 | ₹6.3 | 4.00% | ₹163.9 | +0.172 | ₹-218 | ₹7.1 | +3.45% | +3.76% | +4.68% | +6.21% |
| put (strangle leg ≤₹250) | 1d | 61.3% | $49,000 | -2.81% | $166.4 | ₹6.3 | 3.57% | ₹182.7 | -0.183 | ₹-228 | ₹7.4 | -3.15% | -3.49% | -4.52% | -6.23% |

### Expiry P&L Table for a Typical 1-Day Call at Current DVOL (`3%` spread, 1 lot = `0.01 BTC`)
- Strike: **`$51,000`** (`+1.16%` OTM) | Cost: **`₹434.94`** | Breakeven: **`$51,410`** (`+1.97%`).

| BTC Move at Expiry | Expiry Spot ($) | Gross Payoff (₹) | Net P&L — 0% Slab (₹) | Net P&L — 30% VDA (₹) |
|---:|---:|---:|---:|---:|
| -15% | $42,853 | ₹0 | ₹-435 | ₹-435 |
| -10% | $45,374 | ₹0 | ₹-435 | ₹-435 |
| -7% | $46,886 | ₹0 | ₹-435 | ₹-435 |
| -5% | $47,895 | ₹0 | ₹-435 | ₹-435 |
| -3% | $48,903 | ₹0 | ₹-435 | ₹-435 |
| -2% | $49,407 | ₹0 | ₹-435 | ₹-435 |
| +0% | $50,415 | ₹0 | ₹-435 | ₹-435 |
| +2% | $51,424 | ₹449 | ₹+14 | ₹+10 |
| +3% | $51,928 | ₹984 | ₹+549 | ₹+384 |
| +5% | $52,936 | ₹2,052 | ₹+1,617 | ₹+1,132 |
| +7% | $53,944 | ₹3,121 | ₹+2,686 | ₹+1,880 |
| +10% | $55,457 | ₹4,724 | ₹+4,289 | ₹+3,003 |
| +15% | $57,978 | ₹7,396 | ₹+6,961 | ₹+4,873 |

## 3. How Often Does BTC Actually Move That Much? (`2021–2026`, `2,101` contiguous Deribit bars)

| Abs Move ≥ | 1d (All Days) | 1d (Sun→Mon) | 2d (All Days) | 7d (All Days) |
|---:|---:|---:|---:|---:|
| 1% | 58.59% | 64.0% | 70.71% | 85.06% |
| 2% | 36.03% | 37.0% | 49.71% | 70.12% |
| 3% | 20.94% | 22.33% | 34.33% | 57.37% |
| 4% | 13.14% | 12.33% | 23.95% | 48.69% |
| 5% | 8.09% | 7.33% | 16.95% | 40.24% |
| 7% | 3.28% | 4.0% | 8.29% | 27.68% |
| 10% | 0.76% | 1.33% | 2.95% | 15.94% |
| 15% | 0.05% | 0.0% | 0.62% | 6.11% |
| 20% | 0.0% | 0.0% | 0.05% | 2.86% |

## 4. Monte Carlo 1-Year Simulations (`10,000` paths, `₹5,000` start, permanent ruin stop, **Deribit proxy**)
> Event-paired sampling preserves call+put correlation inside strangles. Every path stops permanently if equity drops below the next trade's cost.

| Scenario Estimation | Steps (~1 yr) | Pool Size | Avg Cost / Step | Avg P&L / Step | Ruin % | Lose >50% | Profit >₹5k | Double ≥₹10k | p05 (Bad) | p25 | **p50 (Median)** | p75 | p95 (Lucky) | Med Max DD | p95 Streak |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| V5 Sunday Strangle — Optimistic (0% mkp, 3% sp, 0% tax) | 52 | 299 | ₹298 | ₹+113.5 | **5.5%** | 7.9% | 83.5% | 53.2% | ₹337 | ₹6,611 | **₹10,491** | ₹14,636 | ₹21,339 | ₹-2,971 | 14 |
| V5 Sunday Strangle — Moderate (+10% mkp, 5% sp, 0% tax) | 52 | 288 | ₹323 | ₹+66.8 | **13.6%** | 18.8% | 68.7% | 36.4% | ₹139 | ₹3,902 | **₹7,892** | ₹11,933 | ₹18,553 | ₹-3,673 | 14 |
| V5 Sunday Strangle — Harsh (+15% mkp, 10% sp, 0% tax) | 52 | 275 | ₹338 | ₹+41.5 | **19.9%** | 26.8% | 59.1% | 28.5% | ₹106 | ₹2,067 | **₹6,394** | ₹10,696 | ₹17,200 | ₹-4,185 | 15 |
| V5 Sunday Strangle — Harsher 30% VDA tax (0% mkp, 3% sp) | 52 | 299 | ₹298 | ₹+10.1 | **17.3%** | 27.9% | 51.7% | 14.7% | ₹112 | ₹2,057 | **₹5,173** | ₹8,233 | ₹13,004 | ₹-3,684 | 14 |
| V5 Sunday Strangle — Ex-2025 Outlier Year (0% tax) | 52 | 247 | ₹292 | ₹+33.2 | **11.8%** | 20.8% | 60.0% | 22.2% | ₹148 | ₹3,163 | **₹6,160** | ₹9,574 | ₹15,240 | ₹-3,353 | 15 |
| V5 Sunday Strangle — 2026 Losing Regime Only (0% tax) | 52 | 51 | ₹315 | ₹-76.5 | **52.1%** | 70.7% | 10.6% | 0.4% | ₹39 | ₹171 | **₹377** | ₹2,947 | ₹6,426 | ₹-4,820 | 15 |
| V7 NR7 Strangle 1d (0% mkp, 3% sp, 0% tax) | 55 | 315 | ₹288 | ₹+67.7 | **12.6%** | 18.0% | 70.2% | 36.9% | ₹133 | ₹4,115 | **₹7,982** | ₹12,123 | ₹19,104 | ₹-3,553 | 16 |
| V8 Breakout 2d Trend (0% mkp, 3% sp, 0% tax) | 44 | 253 | ₹366 | ₹+154.4 | **21.7%** | 24.4% | 69.1% | 50.9% | ₹96 | ₹2,839 | **₹10,248** | ₹17,198 | ₹27,566 | ₹-4,637 | 17 |
| V3 Breakout 1d (0% mkp, 3% sp, 0% tax) | 51 | 293 | ₹335 | ₹+52.0 | **29.2%** | 34.5% | 55.5% | 32.5% | ₹67 | ₹329 | **₹6,249** | ₹11,828 | ₹20,357 | ₹-4,769 | 17 |
| V6 DVOL<RV30 Strangle 1d (0% mkp, 3% sp, 0% tax) | 80 | 458 | ₹319 | ₹-40.1 | **61.2%** | 67.3% | 24.0% | 9.3% | ₹31 | ₹148 | **₹293** | ₹4,728 | ₹12,479 | ₹-5,188 | 19 |
| Fair-Coin Baseline (0% gross edge, ~6.3% cost drag) | 52 | 500 | ₹350 | ₹-22.0 | **41.2%** | 47.0% | 32.5% | 14.0% | ₹28 | ₹164 | **₹3,156** | ₹6,656 | ₹11,906 | ₹-4,904 | 17 |

## 5. Monte Carlo 3-Year Stress Horizon (`156` Sundays / `~3` yrs, **Deribit proxy**)

| Scenario Estimation | Ruin % | Profit >₹5k | Double ≥₹10k | p05 | **p50 (Median)** | p95 | Med Max DD | p95 Streak |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| V5 Sunday Strangle — Optimistic (0% mkp, 3% sp, 0% tax) | **8.8%** | 90.2% | 84.9% | ₹192 | **₹21,909** | ₹40,431 | ₹-4,655 | 17 |
| V5 Sunday Strangle — Moderate (+10% mkp, 5% sp, 0% tax) | **24.2%** | 72.4% | 61.9% | ₹83 | **₹13,899** | ₹32,403 | ₹-5,492 | 17 |
| V5 Sunday Strangle — Harsh (+15% mkp, 10% sp, 0% tax) | **38.1%** | 56.9% | 45.3% | ₹62 | **₹8,118** | ₹28,187 | ₹-6,031 | 18 |
| V5 Sunday Strangle — Harsher 30% VDA tax (0% mkp, 3% sp) | **41.6%** | 48.1% | 28.7% | ₹51 | **₹4,435** | ₹19,145 | ₹-5,510 | 17 |
| V5 Sunday Strangle — Ex-2025 Outlier Year (0% tax) | **29.1%** | 62.9% | 44.6% | ₹70 | **₹8,698** | ₹24,352 | ₹-5,240 | 17 |
| V5 Sunday Strangle — 2026 Losing Regime Only (0% tax) | **95.5%** | 1.3% | 0.1% | ₹21 | **₹187** | ₹443 | ₹-5,312 | 16 |

## 6. Three Representative 1-Year Equity Paths (`V5_sunday_strangle_1d`, 52 Sundays, `+10%` markup, `5%` spread, `0%` tax)
> Realistic conservative-middle case showing what a **bad (p10)**, **typical (p50)**, and **great (p90)** year actually feel like on `₹5,000`.

| Path | Final INR | Trades Taken | Ruined? | Max DD (₹) | Worst Streak | Checkpoints (Wk 0 → Wk 52, INR) |
|---|---:|---:|---|---:|---:|---|
| `p10_bad` | **₹268** | 27 | YES (W28) | ₹-4,732 | 7 | W0:₹5000 → W9:₹3175 → W17:₹2120 → W26:₹606 → W35:₹268 → W43:₹268 → W52:₹268 |
| `p50_median` | **₹7,892** | 52 | no | ₹-2,810 | 9 | W0:₹5000 → W9:₹8126 → W17:₹8978 → W26:₹9947 → W35:₹8182 → W43:₹8499 → W52:₹7892 |
| `p90_good` | **₹16,179** | 52 | no | ₹-2,412 | 6 | W0:₹5000 → W9:₹6374 → W17:₹4723 → W26:₹11264 → W35:₹15230 → W43:₹13906 → W52:₹16179 |

### FX Rate-Cut Stress on Median 1-Year Simulated Wallet (`V5` Base 0% vs Moderate `+10%` Markup)
| Scenario | End @ ₹106 | @ ₹100 (-5.7%) | @ ₹95 (-10.4%) | @ ₹90 (-15.1%) | @ ₹85 (-19.8%) |
|---|---:|---:|---:|---:|---:|
| V5 Optimistic (p50 1yr) | ₹10,491 | ₹9,897 | ₹9,402 | ₹8,907 | ₹8,413 |
| V5 Moderate +10% (p50 1yr) | ₹7,892 | ₹7,445 | ₹7,073 | ₹6,701 | ₹6,328 |

## 7. Real Historical Example Trades (`V5_sunday_strangle_1d`, 3% spread, `0%` tax, **Deribit proxy**)
> Five real cached trades spanning the full outcome spectrum (typical wipeout → tiny win → moderate win → jackpot → 2026 loser).

| Bucket | Date | Contract | Spot ($) | Strike ($) | Settle ($) | Cost (₹) | Payoff (₹) | Net P&L (₹) |
|---|---|---|---:|---:|---:|---:|---:|---:|
| Typical OTM expiry loser | 2024-02-18 | `BTC-19FEB24-51000-P` | $51,692 | $51,000 | $52,417 | ₹134.0 | ₹0 | **₹-134** |
| Small ITM win (p25) | 2022-11-27 | `BTC-28NOV22-16500-P` | $16,558 | $16,500 | $16,200 | ₹109.0 | ₹318 | **₹+209** |
| Moderate win (p75) | 2025-11-02 | `BTC-3NOV25-109000-P` | $110,918 | $109,000 | $107,539 | ₹224.9 | ₹1,548 | **₹+1,323** |
| Tail jackpot (best) | 2024-08-04 | `BTC-5AUG24-59000-P` | $60,331 | $59,000 | $52,726 | ₹202.3 | ₹6,651 | **₹+6,449** |
| 2026 OTM loser | 2026-06-21 | `BTC-22JUN26-63000-P` | $64,144 | $63,000 | $64,196 | ₹122.9 | ₹0 | **₹-123** |

## 8. Key Takeaways & Paper-Trading Reality Checks
1. **Base reality of `₹500` on `0.01 BTC`:** Even with zero edge (fair coin minus fees+spread), expected loss is steady and ruin accumulates over time. Cheap `≥7d` options force `~8%–16%` OTM strikes needing huge moves (`BE ~+9% to +17%`).
2. **Only 1-day/2-day trades buy meaningful delta (`0.15–0.38`):** At current live spot (`$50,415`), a 1-day option under `₹500` sits `~2%–4%` OTM, needing roughly a `~2.5%–5%` move in 24h just to break even.
3. **`V5` Sunday strangle depends heavily on execution & tax:** Under `0%` tax + `0%` markup it looks attractive in simulation — **but** stripping out `2025` (or sampling `2026` alone, or adding `+15%` markup + `10%` spread, or applying `30%` VDA tax) sharply raises ruin risk and drives median equity down.
4. **Do NOT put real money in yet:** Record real Sunday `08:00 UTC` (1:30 pm IST) CoinDCX vs Deribit quotes in `quotes.csv` via `coindcx_greeks.py` for **3+ months** first. If live CoinDCX premiums average `≥ +15%` above Deribit or spreads average `≥ 10%`, stop immediately.

## 9. Command Run
```powershell
python -m src.run_simulation_report
```
