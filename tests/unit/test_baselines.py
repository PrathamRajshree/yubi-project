"""Baselines in the report: buy-and-hold never trades, both baselines start at capital."""

from __future__ import annotations

from dataclasses import replace

from helpers import DATA
from portfoguard.db.conn import connect
from portfoguard.orchestrator.loop import RunConfig, run_simulation


def test_baselines_start_at_capital_and_buy_and_hold_never_trades() -> None:
    cfg = RunConfig(DATA / "instruments.json", DATA / "clients.json", seed=5, periods=6)
    rep = run_simulation(replace(cfg, label="baselines"))
    m = rep["portfolio_median"]
    for k in ("bh_return", "bh_ann_vol", "bh_sharpe", "bh_max_drawdown", "bench_annual_turnover"):
        assert k in m
    assert m["bh_annual_turnover"] == 0.0
    with connect() as conn:
        rows = conn.execute(
            "SELECT v.nav, v.bench_nav, v.bh_nav, c.capital FROM valuation v JOIN client c ON"
            " c.run_id=v.run_id AND c.id=v.client_id WHERE v.run_id=%s AND v.period=0",
            (rep["run_id"],),
        ).fetchall()
    assert len(rows) == 50
    for nav, bench, bh, capital in rows:
        assert nav == bench == bh == capital
