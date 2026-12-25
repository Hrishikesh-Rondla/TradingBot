"""Unit tests for the Monte Carlo simulation harness."""

from __future__ import annotations

from src.run_simulation_report import simulate_capital_paths


def test_simulation_permanent_ruin_stop_enforced() -> None:
    # Always loses ₹400 on a ₹400 trade with ₹1,000 start -> exactly 2 trades executed, stops at ₹200 (never negative!).
    res = simulate_capital_paths([-400.0] * 10, [400.0] * 10, n_steps=10, n_paths=200, start_capital_inr=1000.0, seed=1)
    assert res["ruin_prob_pct"] == 100.0
    assert res["p50_median_inr"] == 200.0
    assert res["median_trades_taken"] == 2


def test_simulation_pair_events_combines_strangle_legs() -> None:
    # Pair = (+300, -150) => net +150 per Sunday, combined cost 300.
    pnls = [300.0, -150.0, 300.0, -150.0]
    costs = [150.0, 150.0, 150.0, 150.0]
    res = simulate_capital_paths(pnls, costs, n_steps=10, n_paths=100, start_capital_inr=5000.0, seed=7, pair_events=True)
    assert res["ruin_prob_pct"] == 0.0
    assert res["p50_median_inr"] == 6500.0
    assert res["avg_step_cost_inr"] == 300.0
