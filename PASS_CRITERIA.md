# Locked Pass Criteria (Frozen Before First Backtest)

These criteria are committed to git **before the first backtest** and **must never be loosened**.

## Evaluation Set
- **Contiguous proxy underlying:** Deribit `BTC-PERPETUAL` 1d (`2021-03-24` → `2026-12-23`, 2,101 bars, 0 gaps). CoinDCX 1d is NOT used for historical backtests due to 373 upstream missing days (incl. 2025-07-17 → 2026-06-09).
- **In-sample (70%):** `2021-03-24` → `2025-04-01` (1,470 days).
- **Out-of-sample holdout (30%, untouched until rules/engine reviewed):** `2025-04-02` → `2026-12-23` (631 days).
- Every historical backtest result using Deribit data must be labeled **"Deribit proxy"**.
- All results are evaluated **after costs** (entry fee, 18% GST, spread; ignoring temporary fee offers) and under the **harsher tax case** (30% crypto tax with no loss set-off).
- Also report: slab-rate business income tax view (`30%` placeholder + `31.2%` cess sensitivity), spread sensitivity (`1%`, `3%`, `5%`), FX rate-cut stress scenarios (`₹100, ₹95, ₹90, ₹85` per USDT), GST-inclusive 4% cap sensitivity, ITM delivery fee sensitivity, longest losing streak, and chance of losing all `₹5,000`.

## Frozen Strategy Rules (No Look-Ahead)
- **Capital & Risk:** Start `₹5,000`. Max `₹500` total cost per trade (incl. entry fee + GST + spread; combined for E3). Whole `0.01 BTC` lots only. Long calls/puts only. Never average down or size up after a loss. Stop permanently when capital cannot fund a trade / hits `₹0`; add nothing.
- **Strike Selection:** Nearest-the-money liquid strike (`volume >= 0.1 BTC` in entry day bar and traded fill price `> 0`) whose total entry cost fits within the `₹500` limit. Skip if none is liquid.
- **Fill Timing:** Strictly next available hourly bar (`08:00–09:00 UTC` candle open immediately after `08:00 UTC` signal bar close; fallback to next daily bar open only if hourly missing, flagged). Never fill at the signal bar's close.
- **Exit Rule:** Hold to expiry, cash-settled at Deribit official `delivery_price` (`btc_usd` at `08:00 UTC` expiry date).
- **E1 (20-day breakout, ≥7d expiry):** Daily `BTC-PERPETUAL` close strictly above prior 20 completed days' `max(high)` → buy Call; strictly below prior 20 completed days' `min(low)` → buy Put. Expiry = first Friday with DTE ≥ 7.0 days from entry.
- **E2 (E1 + IV < 30d RV, ≥7d expiry):** E1 signal AND prior completed `DVOL` daily close (`/100`, strictly completed before `08:00 UTC` signal close) `<` 30-day close-to-close realised volatility (`sqrt(365)`, `ddof=1`).
- **E3 (CPI/FOMC strangle, ≥7d expiry):** On `event_date - 1` calendar day (official `reference/macro_events.csv`), buy both a Call and a Put (two separate orders) with combined entry cost ≤ `₹500`. Expiry = first Friday with DTE ≥ 7.0 days from entry.
- **E4 (1-day options on same signals):**
  - E4-E1 & E4-E2: same signal as E1/E2, using expiry `signal_date + 1 day` (`08:00 UTC`, 1.0d).
  - E4-E3: entered on `event_date` at `08:00 UTC` into expiry `event_date + 1 day` (`08:00 UTC`, 1.0d — spans both CPI 12:30/13:30 UTC and FOMC 18:00/19:00 UTC releases).
- **Primary Cost Model (3% spread benchmark; 1% and 5% also required):**
  - Entry fill price = `trade_price * (1 + spread / 2)`. Cash settlement at expiry has no exit bid/ask spread.
  - Entry fee = `min(0.0001 * notional_usd, 0.04 * entry_premium_usd) * 1.18`. (Matches prompt + `coindcx_greeks.py` verbatim; GST-inclusive 4% cap and ITM delivery fee `0.0127%` capped at `12.5%` reported as sensitivities.)
- **Harsher Tax Model (Primary Pass Gate):** `30%` flat crypto tax per winning trade (`max(0, trade_net_pnl) * 0.30`); zero loss set-off. (`31.2%` with 4% cess also reported.)

## Pass Requirements (ALL must hold out-of-sample, after costs at each reported spread, harsher tax case)
1. **Sample size:** at least **100 trades**.
2. **Statistical edge:** non-parametric bootstrap (10,000 resamples, fixed seed `42`) **95% two-sided CI lower bound (`2.5th percentile`)** of average profit per trade **strictly above ₹0** (also report one-sided `5th percentile`).
3. **Outlier robustness:** total after-tax net profit **> ₹0 without the 5 best trades**.

## Paper-Trading & AI Gate
- "Nothing passes" is a valid and final verdict.
- Only if an idea passes: build alerts and a paper-trade log, measure live CoinDCX-vs-Deribit quote gaps, apply that gap to the backtest, and paper trade for at least **3 months** before real money.
- The AI event check (`ALLOW` / `BLOCK` / `UNSURE`) is **never backtested**; log at least **50** paper candidates and keep it only if it beats the rules alone.
