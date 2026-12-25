"""Implied volatility and Greeks for a CoinDCX BTC option, from the price you see in the app.
Usage:
  python coindcx_greeks.py call 49500 2027-01-01 --bid 1230 --ask 1270 [--spot 49500]
Strike, bid, ask and spot are USDT per 1 BTC. Expiry is taken as 08:00 UTC (1:30 pm IST).
Spot and realised volatility come from CoinDCX's documented candle API (no key).
Standard library only. Each run is appended to quotes.csv to build your own price history.
"""
import argparse, csv, json, math, os, statistics, urllib.request
from datetime import date, datetime, timezone

CANDLES = "https://public.coindcx.com/market_data/candles/?pair=B-BTC_USDT&interval={}&limit={}"
USER_AGENT = "coindcx-btc-option-signal-bot/0.1"
INTERVAL_MS = {"1m": 60_000, "1d": 86_400_000}
LOT, FX, BUDGET = 0.01, 106.0, 500     # BTC per lot, INR per USDT (check app), INR per trade
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))

def bs(kind, S, K, T, v):              # Black-Scholes, zero interest rate
    if S <= 0 or K <= 0 or T <= 0 or v <= 0:
        raise ValueError("Need S > 0, K > 0, T > 0, v > 0.")
    d1 = (math.log(S / K) + v * v * T / 2) / (v * math.sqrt(T)); d2 = d1 - v * math.sqrt(T)
    return S * N(d1) - K * N(d2) if kind == "call" else K * N(-d2) - S * N(-d1)

def implied_vol(kind, price, S, K, T):
    lo, hi = 1e-4, 5.0
    if not bs(kind, S, K, T, lo) < price < bs(kind, S, K, T, hi):
        raise SystemExit("Price is outside the model's range: check spot, strike and quote.")
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if bs(kind, S, K, T, mid) < price else (lo, mid)
    return mid

def greeks(kind, S, K, T, v):          # theta per day, vega per 1 volatility point
    d1 = (math.log(S / K) + v * v * T / 2) / (v * math.sqrt(T))
    pdf = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    delta = N(d1) if kind == "call" else N(d1) - 1
    return delta, pdf / (S * v * math.sqrt(T)), -S * pdf * v / (2 * math.sqrt(T)) / 365, S * pdf * math.sqrt(T) / 100

def candles(interval, limit):
    req = urllib.request.Request(CANDLES.format(interval, limit), headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=15) as r:
        return sorted(json.load(r), key=lambda c: c["time"])

def _completed_candles(rows, interval, now_ms):
    step = INTERVAL_MS[interval]
    seen, out = set(), []
    for c in sorted(rows, key=lambda x: int(x["time"])):
        t = int(c["time"])
        if t in seen or (t + step) > now_ms:
            continue
        seen.add(t)
        out.append(c)
    return out

def main():
    p = argparse.ArgumentParser()
    p.add_argument("kind", choices=["call", "put"]); p.add_argument("strike", type=float); p.add_argument("expiry")
    p.add_argument("--bid", type=float, required=True); p.add_argument("--ask", type=float, required=True)
    p.add_argument("--spot", type=float)
    a = p.parse_args()
    now = datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    exp_date = date.fromisoformat(a.expiry) if len(a.expiry) == 10 else datetime.fromisoformat(a.expiry).date()
    exp_dt = datetime(exp_date.year, exp_date.month, exp_date.day, 8, 0, tzinfo=timezone.utc)
    T = (exp_dt - now).total_seconds() / (365 * 86400)
    if T <= 0 or not 0 < a.bid <= a.ask or a.strike <= 0:
        raise SystemExit("Need a future expiry, strike > 0, and 0 < bid <= ask.")
    spot, rv = a.spot, None
    try:
        if spot is None:
            raw_1m = _completed_candles(candles("1m", 5), "1m", now_ms)
            if not raw_1m or (now_ms - (int(raw_1m[-1]["time"]) + 60_000)) > 600_000:
                raise RuntimeError("CoinDCX 1m spot candle is missing or stale (>10m).")
            spot = float(raw_1m[-1]["close"])
        d_rows = _completed_candles(candles("1d", 33), "1d", now_ms)
        if len(d_rows) >= 31:
            last31 = d_rows[-31:]
            gaps = any((int(b["time"]) - int(c["time"])) != 86_400_000 for c, b in zip(last31, last31[1:]))
            stale = (now_ms - (int(last31[-1]["time"]) + 86_400_000)) > 26 * 3600 * 1000
            if not gaps and not stale:
                closes = [float(c["close"]) for c in last31]
                rv = statistics.stdev(math.log(b / c) for c, b in zip(closes, closes[1:])) * math.sqrt(365)
            else:
                print("Warning: CoinDCX 1d candles have a gap or are stale; RV set to n/a.")
    except Exception as e:
        print(f"CoinDCX candle fetch failed: {e}")
        if spot is None:
            raise SystemExit("Pass --spot.")
    if spot <= 0:
        raise SystemExit("Spot must be > 0.")
    mid = (a.bid + a.ask) / 2
    iv = implied_vol(a.kind, mid, spot, a.strike, T)
    delta, gamma, theta, vega = greeks(a.kind, spot, a.strike, T, iv)
    rs = LOT * FX
    fee_per_btc = min(0.0001 * spot, 0.04 * a.ask) * 1.18
    cost = (a.ask + fee_per_btc) * rs
    spread = (a.ask - a.bid) / a.ask
    be_gross = a.strike + (a.ask if a.kind == "call" else -a.ask)
    be_net = a.strike + ((a.ask + fee_per_btc) if a.kind == "call" else -(a.ask + fee_per_btc))
    print(f"spot {spot:,.0f} | {T*365:.2f} days left | IV {iv:.1%} | 30-day realised " + (f"{rv:.1%}" if rv else "n/a"))
    print(f"delta {delta:.2f} | gamma {gamma:.6f} | theta Rs {theta*rs:.1f}/day | vega Rs {vega*rs:.1f}/point (per lot)")
    print(f"1 lot costs Rs {cost:.0f} with fee | spread {spread:.1%} | breakeven at expiry {be_gross:,.0f} (before fees), {be_net:,.0f} (after entry fee)")
    print("Within budget" if cost <= BUDGET else f"OVER your Rs {BUDGET} limit")
    new = not os.path.exists("quotes.csv")
    with open("quotes.csv", "a", newline="") as f:
        w = csv.writer(f)
        if new: w.writerow("utc kind strike expiry bid ask spot iv delta theta vega".split())
        w.writerow([now.isoformat(), a.kind, a.strike, a.expiry, a.bid, a.ask, spot, iv, delta, theta, vega])

if __name__ == "__main__":
    main()
