# CoinDCX BTC Option Signal Bot

Research and signal-alert project for **long-only BTC options** on CoinDCX (`₹5,000` capital, `₹500` max premium per trade incl. fees, `0.01 BTC` whole lots). No order placement, no scraping, no paid APIs. "Nothing passes" is a valid result.

## Structure
- `coindcx_greeks.py` — standalone Black-Scholes IV/Greeks CLI (appends manual app quotes to `quotes.csv`).
- `config.yaml` — frozen parameters (capital, FX rate `₹106/USDT`, stress grid, fees, GST, spreads, taxes, holdout split).
- `PASS_CRITERIA.md` — locked pass criteria committed to git **before** the first backtest.
- `DATA_QUALITY_REPORT.md` — Deliverable 1 pipeline & data-quality report.
- `reference/macro_events.csv` — official US FOMC & BLS CPI dates (`2021–2026`).
- `src/` — data pipeline (`coindcx_data.py`, `deribit_data.py`, `macro_calendar.py`, `data_pipeline.py`) and backtest engine.
- `tests/` — pytest verification suite.

## Setup
```powershell
copy .env.example .env
python -m pytest -v
python -m src.data_pipeline
```
Never commit `.env`. Every historical backtest uses free Deribit data labeled **"Deribit proxy"**.
