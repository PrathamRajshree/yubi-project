"""Run report, built from the database (so the API and CLI show the same numbers)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from portfoguard.execution.engine import Conn
from portfoguard.quant import stats
from portfoguard.verify.verifier import VerifyReport


def _r(x: float, nd: int = 4) -> float:
    return round(float(x), nd)


def client_metrics(conn: Conn, run_id: uuid.UUID, rf_annual: float) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT client_id, period, nav, cash, bench_nav, bh_nav, bench_traded FROM valuation"
        " WHERE run_id=%s ORDER BY client_id, period",
        (run_id,),
    ).fetchall()
    extra: dict[str, list[tuple[float, float]]] = {}
    for cid, _, _, _, _, bh, bt in rows:
        extra.setdefault(cid, []).append((float(bh), float(bt)))
    rows = [r[:5] for r in rows]
    traded = dict(
        conn.execute(
            "SELECT b.client_id, COALESCE(sum(f.notional),0) FROM fill f JOIN order_line ol"
            " ON ol.id=f.order_line_id JOIN basket b ON b.id=ol.basket_id WHERE b.run_id=%s"
            " AND b.period>0 GROUP BY b.client_id",
            (run_id,),
        ).fetchall()
    )
    series: dict[str, list[tuple[float, float, float]]] = {}
    for cid, _, nav, cash, bench in rows:
        series.setdefault(cid, []).append((float(nav), float(cash), float(bench)))
    out = {}
    for cid, s in sorted(series.items()):
        navs = [x[0] for x in s]
        benches = [x[2] for x in s]
        r = [navs[k] / navs[k - 1] - 1 for k in range(1, len(navs))]
        rb = [benches[k] / benches[k - 1] - 1 for k in range(1, len(benches))]
        months = max(len(r), 1)
        # Invested ratio averaged over decision days after the initial deployment.
        inv = [1 - c / n for n, c, _ in s[1:] if n > 0] or [0.0]
        avg_nav = sum(navs) / len(navs)
        bh = [x[0] for x in extra[cid]]
        rbh = [bh[k] / bh[k - 1] - 1 for k in range(1, len(bh))]
        bench_turn = sum(x[1] for x in extra[cid][1:]) * 12 / months
        out[cid] = {
            # Baselines are frictionless and use the period-0 strategic weights.
            "bench_ann_vol": _r(stats.annualised_vol(rb)),
            "bench_sharpe": _r(stats.sharpe(rb, rf_annual), 3),
            "bench_max_drawdown": _r(stats.max_drawdown(benches)),
            "bench_annual_turnover": _r(bench_turn),
            "bh_return": _r(bh[-1] / bh[0] - 1),
            "bh_ann_vol": _r(stats.annualised_vol(rbh)),
            "bh_sharpe": _r(stats.sharpe(rbh, rf_annual), 3),
            "bh_max_drawdown": _r(stats.max_drawdown(bh)),
            "bh_annual_turnover": 0.0,  # by construction: bought once, never traded
            "excess_return_vs_bh": _r(navs[-1] / navs[0] - bh[-1] / bh[0]),
            "total_return": _r(navs[-1] / navs[0] - 1),
            "bench_return": _r(benches[-1] / benches[0] - 1),
            "ann_vol": _r(stats.annualised_vol(r)),
            "sharpe": _r(stats.sharpe(r, rf_annual), 3),
            "max_drawdown": _r(stats.max_drawdown(navs)),
            "tracking_error": _r(stats.tracking_error(r, rb)),
            "invested_ratio": _r(sum(inv) / len(inv)),
            "annual_turnover": _r(float(traded.get(cid, 0)) / avg_nav * 12 / months),
            "final_nav": round(navs[-1], 2),
        }
    return out


def _median(xs: list[float]) -> float:
    return _r(stats.percentile(xs, 50))


def build_report(
    conn: Conn,
    run_id: uuid.UUID,
    cfg: Any,
    tallies: Mapping[str, Any],
    ver: VerifyReport,
    run_hash: str,
) -> dict[str, Any]:
    from portfoguard.orchestrator.loop import tally_totals

    per = client_metrics(conn, run_id, cfg.rf_annual)
    col = {k: [m[k] for m in per.values()] for k in next(iter(per.values()))} if per else {}
    open_end = conn.execute(
        "SELECT count(*) FROM breach_event WHERE run_id=%s AND class='UNCURED' AND period=%s",
        (run_id, cfg.periods - 1),
    ).fetchone()
    t = tally_totals(tallies)
    return {
        "config": cfg.as_json(),
        "clients": len(per),
        "periods": cfg.periods,
        "compliance": {
            "trade_induced_breaches": ver.trade_induced_breaches,
            "unsuitable_trades": ver.unsuitable_buys,
            "passive_drift_events": t["passive_drift_events"],
            "passive_by_cause": t["passive_by_cause"],
            "month_end_checks": ver.month_end_checks,
            "month_end_breaches": ver.month_end_breaches,
            "uncured_breaches": t["uncured_breaches"],
            "uncured_at_end": int(open_end[0]) if open_end else 0,
            "ledger_mismatches": ver.ledger_mismatches,
            "negative_cash": ver.negative_cash,
            "oversells": ver.oversells,
            "duplicate_fills": ver.duplicate_fills,
            "unapproved_fills": ver.unapproved_fills,
            "audit_chain_breaks": ver.audit_chain_breaks,
            "vol_ceiling_checks": ver.vol_checks,
            "vol_ceiling_breaches": ver.vol_breaches,
            "verifier_clean": ver.clean,
            "verifier_issues": ver.issues[:10],
        },
        "activity": {
            k: t[k]
            for k in (
                "baskets",
                "approved",
                "rejected",
                "cure_baskets",
                "solver_fallbacks",
                "rejections_by_rule",
            )
        },
        "monitoring": _monitoring(conn, run_id, cfg, tallies),
        "agents": t["agents"],
        "portfolio_median": {k: _median(v) for k, v in sorted(col.items()) if k != "final_nav"},
        "run_hash": run_hash,
    }


def _monitoring(conn: Conn, run_id: uuid.UUID, cfg: Any, tallies: Mapping[str, Any]) -> Any:
    """Daily-monitor activity, with its cost from the fills of 'monitor:' baskets."""
    ts = list(tallies.values())
    days = sorted(d for t in ts for d in t.days_to_cure)
    row = conn.execute(
        "SELECT coalesce(sum(f.notional),0), coalesce(sum(f.cost),0) FROM fill f JOIN order_line"
        " ol ON ol.id=f.order_line_id JOIN basket b ON b.id=ol.basket_id WHERE b.run_id=%s"
        " AND b.purpose LIKE 'monitor:%%'",
        (run_id,),
    ).fetchone()
    cap = conn.execute(
        "SELECT coalesce(sum(capital),0) FROM client WHERE run_id=%s", (run_id,)
    ).fetchone()
    notional, cost = (row[0], row[1]) if row else (0, 0)
    capital = cap[0] if cap and cap[0] else 1
    return {
        "enabled": bool(cfg.daily_monitor) and cfg.allocator != "rogue",
        "client_days_checked": sum(t.mon_checked for t in ts),
        "detections": sum(t.mon_detections for t in ts),
        "cures": sum(t.mon_cures for t in ts),
        "cures_approved": sum(t.mon_cures_approved for t in ts),
        "breaches_cured": len(days),
        "still_open_at_end": sum(1 for t in ts if t.open_since is not None),
        "median_days_to_cure": days[len(days) // 2] if days else None,
        "max_days_to_cure": days[-1] if days else None,
        # Fractions of total client capital, over the whole run.
        "added_turnover": round(float(notional / capital), 6),
        "added_cost": round(float(cost / capital), 8),
        "added_cost_abs": str(cost),
    }


def render(report: Mapping[str, Any]) -> str:
    c = report["compliance"]
    a = report["activity"]
    m = report["portfolio_median"]
    lines = [
        "=" * 64,
        f"PortfoGuard run  clients={report['clients']}  periods={report['periods']}"
        f"  allocator={report['config']['allocator']}  seed={report['config']['seed']}",
        f"scenarios: {', '.join(report['config']['scenarios']) or 'none'}",
        "-" * 64,
        "COMPLIANCE (verifier recomputes from ledger and raw prices)",
        f"  trade-induced breaches : {c['trade_induced_breaches']}",
        f"  unsuitable trades      : {c['unsuitable_trades']}",
        f"  passive drift events   : {c['passive_drift_events']}  by cause {c['passive_by_cause']}",
        f"  in breach at month end : {c['month_end_breaches']} of {c['month_end_checks']}"
        " client-months (verifier)",
        f"  uncured breaches       : {c['uncured_breaches']}  (open at end: {c['uncured_at_end']})",
        f"  ledger mismatches      : {c['ledger_mismatches']}",
        f"  negative cash / oversell / duplicate / unapproved fills : {c['negative_cash']} /"
        f" {c['oversells']} / {c['duplicate_fills']} / {c['unapproved_fills']}",
        f"  audit chain breaks     : {c['audit_chain_breaks']}",
        f"  vol ceiling re-checked : {c['vol_ceiling_checks']} baskets,"
        f" {c['vol_ceiling_breaches']} trade-induced",
        f"  verifier clean         : {c['verifier_clean']}",
        f"AGENTS  {report['agents']}",
        "DAILY MONITOR (between monthly decisions)",
        f"  {report['monitoring']}",
        "ACTIVITY",
        f"  baskets {a['baskets']}  approved {a['approved']}  rejected {a['rejected']}"
        f"  cure {a['cure_baskets']}  solver fallbacks (held) {a['solver_fallbacks']}",
        f"  rejections by rule: {a['rejections_by_rule']}",
        "PORTFOLIOS (median across clients)",
        f"  invested ratio {m.get('invested_ratio')}  tracking error {m.get('tracking_error')}"
        f"  total return {m.get('total_return')}  bench {m.get('bench_return')}",
        f"  ann vol {m.get('ann_vol')}  sharpe {m.get('sharpe')} (descriptive, 24 points)"
        f"  max DD {m.get('max_drawdown')}  turnover/yr {m.get('annual_turnover')}",
        "BASELINES (median across clients, frictionless, period-0 strategic weights)",
        "  metric        portfolio   rebalanced   buy-and-hold",
        *[
            f"  {name:<13} {m.get(p)!s:<11} {m.get(rb)!s:<12} {m.get(bh)!s}"
            for name, p, rb, bh in (
                ("return", "total_return", "bench_return", "bh_return"),
                ("ann vol", "ann_vol", "bench_ann_vol", "bh_ann_vol"),
                ("sharpe", "sharpe", "bench_sharpe", "bh_sharpe"),
                ("max drawdown", "max_drawdown", "bench_max_drawdown", "bh_max_drawdown"),
                ("turnover/yr", "annual_turnover", "bench_annual_turnover", "bh_annual_turnover"),
            )
        ],
        f"run hash: {report['run_hash']}",
    ]
    if "timings" in report:
        lines.append(f"timings (s): {report['timings']}")
    lines.append("=" * 64)
    return "\n".join(lines)
