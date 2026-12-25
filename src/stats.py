"""Statistical pass-criteria evaluation, bootstrap CI, outlier test, and ruin simulation."""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np


def bootstrap_mean_ci(
    pnls: Sequence[float],
    n_resamples: int = 10_000,
    seed: int = 42,
    alpha: float = 0.05,
) -> dict[str, float | None]:
    """Non-parametric bootstrap CI of mean profit per trade."""
    arr = np.asarray(pnls, dtype=float)
    n = len(arr)
    if n == 0:
        return {
            "mean": None,
            "ci95_low": None,
            "ci95_high": None,
            "one_sided_95_low": None,
        }
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(n_resamples, n))
    boot_means = arr[idx].mean(axis=1)
    return {
        "mean": float(arr.mean()),
        "ci95_low": float(np.percentile(boot_means, 100.0 * (alpha / 2.0))),
        "ci95_high": float(np.percentile(boot_means, 100.0 * (1.0 - alpha / 2.0))),
        "one_sided_95_low": float(np.percentile(boot_means, 100.0 * alpha)),
    }


def profit_without_top_k(pnls: Sequence[float], k: int = 5) -> float:
    """Total profit after removing the k highest trades (strictly negative/0 if <= k trades)."""
    arr = sorted((float(x) for x in pnls))
    if len(arr) <= k:
        return 0.0
    return float(sum(arr[:-k]))


def longest_losing_streak(pnls: Sequence[float]) -> int:
    """Longest consecutive streak of trades with after-tax profit <= 0."""
    best = 0
    curr = 0
    for x in pnls:
        if float(x) <= 0.0:
            curr += 1
            if curr > best:
                best = curr
        else:
            curr = 0
    return best


def simulate_ruin_probability(
    pnls: Sequence[float],
    start_capital_inr: float = 5000.0,
    min_operating_capital_inr: float = 500.0,
    n_paths: int = 10_000,
    horizon_trades: int | None = None,
    seed: int = 42,
) -> dict[str, float]:
    """Monte Carlo bootstrap-with-replacement estimate of losing all ₹5,000 capital.

    Reports both:
    - prob_hit_zero: equity <= 0
    - prob_below_min_trade: equity < min_operating_capital_inr (cannot fund another ₹500 trade)
    """
    arr = np.asarray(pnls, dtype=float)
    if len(arr) == 0:
        return {"prob_hit_zero": 0.0, "prob_below_min_trade": 0.0, "horizon_trades": 0}
    h = int(horizon_trades) if horizon_trades is not None else len(arr)
    rng = np.random.default_rng(seed)
    draws = arr[rng.integers(0, len(arr), size=(n_paths, h))]
    equity_paths = start_capital_inr + np.cumsum(draws, axis=1)
    min_eq = equity_paths.min(axis=1)
    return {
        "horizon_trades": h,
        "prob_hit_zero": float((min_eq <= 0.0).mean()),
        "prob_below_min_trade": float((min_eq < min_operating_capital_inr).mean()),
    }


def evaluate_pass_criteria(
    after_tax_pnls_inr: Sequence[float],
    start_capital_inr: float = 5000.0,
    min_trades: int = 100,
    bootstrap_resamples: int = 10_000,
    bootstrap_seed: int = 42,
    ruin_sim_paths: int = 10_000,
    ruin_sim_seed: int = 42,
    ruin_horizon_trades: int | None = None,
) -> dict[str, Any]:
    """Evaluate all locked PASS_CRITERIA.md checks on out-of-sample after-tax per-trade PnLs."""
    pnls = [float(x) for x in after_tax_pnls_inr]
    n_trades = len(pnls)
    total_profit = float(sum(pnls))
    win_rate = float(sum(1 for x in pnls if x > 0.0) / n_trades) if n_trades else None
    boot = bootstrap_mean_ci(pnls, n_resamples=bootstrap_resamples, seed=bootstrap_seed)
    without_top5 = profit_without_top_k(pnls, k=5)
    streak = longest_losing_streak(pnls)
    ruin = simulate_ruin_probability(
        pnls,
        start_capital_inr=start_capital_inr,
        n_paths=ruin_sim_paths,
        horizon_trades=ruin_horizon_trades,
        seed=ruin_sim_seed,
    )

    c_trades = n_trades >= min_trades
    c_boot = (boot["ci95_low"] is not None) and (boot["ci95_low"] > 0.0)
    c_top5 = (n_trades > 5) and (without_top5 > 0.0)
    passed = bool(c_trades and c_boot and c_top5)

    return {
        "n_trades": n_trades,
        "total_profit_inr": round(total_profit, 2),
        "avg_profit_inr": round(boot["mean"], 2) if boot["mean"] is not None else None,
        "win_rate_pct": round(win_rate * 100.0, 2) if win_rate is not None else None,
        "bootstrap_ci95_low_inr": round(boot["ci95_low"], 2) if boot["ci95_low"] is not None else None,
        "bootstrap_ci95_high_inr": round(boot["ci95_high"], 2) if boot["ci95_high"] is not None else None,
        "bootstrap_one_sided_95_low_inr": round(boot["one_sided_95_low"], 2) if boot["one_sided_95_low"] is not None else None,
        "profit_without_top5_inr": round(without_top5, 2),
        "longest_losing_streak": int(streak),
        "ruin_sim": ruin,
        "checks": {
            "min_100_trades": bool(c_trades),
            "bootstrap_95_lb_gt_0": bool(c_boot),
            "profitable_without_top5": bool(c_top5),
        },
        "PASSED": passed,
    }
