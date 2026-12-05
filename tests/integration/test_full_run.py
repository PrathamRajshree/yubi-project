"""Full 50-client x 24-month runs: I9 via the verifier, I11 determinism, rogue allocator,
mutation check, stress scenarios, out-of-sample data."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from helpers import DATA
from portfoguard.agents.market import build_snapshot
from portfoguard.market.loader import generate_market, load_universe
from portfoguard.orchestrator.loop import RunConfig, run_simulation

BASE = RunConfig(instruments=DATA / "instruments.json", clients=DATA / "clients.json", seed=42)
INVARIANTS = (
    "trade_induced_breaches",
    "unsuitable_trades",
    "ledger_mismatches",
    "negative_cash",
    "oversells",
    "duplicate_fills",
    "unapproved_fills",
    "audit_chain_breaks",
)


def _assert_invariants(report: dict[str, Any]) -> None:
    c = report["compliance"]
    assert {k: c[k] for k in INVARIANTS} == dict.fromkeys(INVARIANTS, 0), c["verifier_issues"]
    assert c["verifier_clean"] is True


@pytest.fixture(scope="module")
def base_report() -> dict[str, Any]:
    return run_simulation(BASE)


def test_i9_full_run_50_clients_24_months_reconciles(base_report: dict[str, Any]) -> None:
    assert base_report["clients"] == 50 and base_report["periods"] == 24
    _assert_invariants(base_report)
    assert base_report["compliance"]["uncured_at_end"] == 0
    assert base_report["activity"]["approved"] > 0
    # Not vacuous: the book is invested, not parked in cash.
    assert base_report["portfolio_median"]["invested_ratio"] > 0.5


def test_month_end_breaches_are_measured_by_the_verifier(base_report: dict[str, Any]) -> None:
    """Strict reading of "zero breaches": no portfolio is outside its mandate after the
    month's trading. Computed by the verifier from the ledger, not by the orchestrator."""
    c = base_report["compliance"]
    assert c["month_end_checks"] == 50 * 24
    assert c["month_end_breaches"] == 0, c["verifier_issues"]
    causes = c["passive_by_cause"]
    assert sum(causes.values()) == c["passive_drift_events"]
    # Horizon ageing is known from the mandate calendar, so it is exited in advance.
    assert causes.get("SUIT:R08_HORIZON", 0) == 0, causes


def test_month_end_breaches_detect_a_disabled_rule() -> None:
    disabled = frozenset(
        {
            "R09_POSITION_LIMIT",
            "R10_SECTOR_LIMIT",
            "R06_BANNED_SECTOR",
            "R07_RISK_RATING",
            "R19_UNSUITABLE_HOLDING",
        }
    )
    report = run_simulation(replace(BASE, allocator="rogue", periods=12, disabled_rules=disabled))
    assert report["compliance"]["month_end_breaches"] > 0


def test_i11_same_seed_same_hash_shuffled_and_parallel(base_report: dict[str, Any]) -> None:
    again = run_simulation(BASE)
    shuffled = run_simulation(replace(BASE, client_order="shuffled"))
    parallel = run_simulation(replace(BASE, workers=4))
    h = base_report["run_hash"]
    assert again["run_hash"] == shuffled["run_hash"] == parallel["run_hash"] == h
    assert again["run_id"] != base_report["run_id"]  # distinct runs, identical results


def test_i11_different_seed_different_hash(base_report: dict[str, Any]) -> None:
    # Only the seed changes: a different period count would change the hash on its own.
    other = run_simulation(replace(BASE, seed=7))
    assert other["config"] == {**base_report["config"], "seed": 7}
    assert other["run_hash"] != base_report["run_hash"]
    _assert_invariants(other)


def test_rogue_allocator_full_run_cannot_breach() -> None:
    report = run_simulation(replace(BASE, allocator="rogue"))
    _assert_invariants(report)
    a = report["activity"]
    assert a["baskets"] == 50 * 24
    assert a["rejected"] > a["baskets"] // 2  # most hostile baskets are refused
    assert a["approved"] > 0  # and benign ones still execute: the kernel is not a wall


def test_mutation_disabled_rule_is_caught_by_verifier() -> None:
    """Disable the position, sector and suitability rules: the verifier must report breaches.
    Proves the zero above is a measurement, not an artefact of a blind verifier."""
    disabled = frozenset(
        {
            "R09_POSITION_LIMIT",
            "R10_SECTOR_LIMIT",
            "R06_BANNED_SECTOR",
            "R07_RISK_RATING",
            "R19_UNSUITABLE_HOLDING",
        }
    )
    report = run_simulation(replace(BASE, allocator="rogue", periods=12, disabled_rules=disabled))
    c = report["compliance"]
    assert c["trade_induced_breaches"] + c["unsuitable_trades"] > 0
    assert c["verifier_clean"] is False


def test_verifier_rechecks_volatility_ceiling(base_report: dict[str, Any]) -> None:
    c = base_report["compliance"]
    assert c["vol_ceiling_checks"] > 0
    assert c["vol_ceiling_breaches"] == 0


def test_mutation_disabled_vol_rule_is_caught_by_verifier(tmp_path: Path) -> None:
    """Only R12 disabled: the verifier's independent covariance must flag vol breaches.

    Test-only book with a *tighter* 0.1% volatility ceiling so random baskets cross it often;
    the control run with R12 enabled must stay clean on the same book.
    """
    book = json.loads((DATA / "clients.json").read_text())
    for c in book["clients"]:
        c["mandates"][0]["limits"]["max_vol"] = "0.001"
    path = tmp_path / "tight_vol.json"
    path.write_text(json.dumps(book))
    cfg = replace(BASE, clients=path, allocator="rogue", periods=12)
    mutated = run_simulation(replace(cfg, disabled_rules=frozenset({"R12_VOL_CEILING"})))
    assert mutated["compliance"]["vol_ceiling_breaches"] > 0, mutated["compliance"]
    assert mutated["compliance"]["verifier_clean"] is False
    control = run_simulation(cfg)
    _assert_invariants(control)
    assert control["compliance"]["vol_ceiling_breaches"] == 0


@pytest.mark.parametrize(
    "scenario",
    [
        "equity_crash",
        "single_name_gap",
        "halt",
        "mandate_tightening",
        "rate_shock",
        "spread_widening",
    ],
)
def test_stress_scenarios_hold_invariants(scenario: str) -> None:
    report = run_simulation(replace(BASE, scenarios=(scenario,), periods=14))
    _assert_invariants(report)


def test_combined_stress_reports_passive_drift() -> None:
    report = run_simulation(
        replace(BASE, scenarios=("equity_crash", "single_name_gap", "mandate_tightening"))
    )
    _assert_invariants(report)
    assert report["compliance"]["passive_drift_events"] > 0


def test_out_of_sample_universe_and_clients(tmp_path: Path) -> None:
    """A renamed, reshuffled universe with different parameters and a new client book."""
    from portfoguard.market.clients_gen import generate_clients

    uni = json.loads((DATA / "instruments.json").read_text())
    rng = np.random.default_rng(99)
    for ins in uni["instruments"]:
        ins["id"] = "OOS-" + ins["id"][::-1].replace("-", "")[:10].upper()
        ins["annual_drift"] = round(float(rng.uniform(-0.05, 0.2)), 4)
    uni["instruments"].reverse()
    (tmp_path / "u.json").write_text(json.dumps(uni))
    (tmp_path / "c.json").write_text(json.dumps(generate_clients(DATA / "profiles.json", 30, 5)))
    report = run_simulation(
        RunConfig(tmp_path / "u.json", tmp_path / "c.json", seed=1234, periods=12)
    )
    _assert_invariants(report)
    assert report["clients"] == 30


def test_no_look_ahead_snapshot_ignores_future_prices() -> None:
    uni = load_universe(DATA / "instruments.json")
    data = generate_market(uni, 42, 24)
    s1 = build_snapshot(data, 5)
    future = data.prices.copy()
    future[s1.day + 1 :] *= 3.0
    future[s1.day + 1 :, 0] = np.nan
    s2 = build_snapshot(replace(data, prices=future), 5)
    assert s1 == s2


def test_csv_prices_input_and_bad_rows(tmp_path: Path) -> None:
    uni = load_universe(DATA / "instruments.json")
    data = generate_market(uni, 3, 6)
    rows = ["day,instrument_id,close"]
    for t in range(data.n_days):
        for j, iid in enumerate(data.ids):
            v = f"{data.prices[t, j]:.4f}"
            if j == 1 and 300 <= t < 330:
                v = ["0", "-1", "NaN", "abc", ""][t % 5]  # malformed closes -> untradable
            rows.append(f"{t},{iid},{v}")
    (tmp_path / "p.csv").write_text("\n".join(rows))
    report = run_simulation(replace(BASE, prices=tmp_path / "p.csv", periods=6))
    _assert_invariants(report)


def test_killed_run_does_not_stay_running_forever() -> None:
    """kill -9 mid-run: the partial run must reconcile and must end up 'failed', not 'running'."""
    import os
    import signal
    import subprocess
    import sys
    import time

    from helpers import new_conn

    label = f"killme-{os.getpid()}-{time.time_ns()}"
    code = (
        "from pathlib import Path; from portfoguard.orchestrator.loop import RunConfig,"
        f" run_simulation; d=Path({str(DATA)!r}); run_simulation(RunConfig("
        f"instruments=d/'instruments.json', clients=d/'clients.json', seed=4242, label={label!r}))"
    )
    proc = subprocess.Popen([sys.executable, "-c", code])
    conn = new_conn()

    def one(sql: str, *args: Any) -> Any:
        r = conn.execute(sql, args).fetchone()
        assert r is not None
        return r[0]

    try:
        deadline = time.monotonic() + 120
        row = None
        while time.monotonic() < deadline:
            row = conn.execute(
                "SELECT id, current_period FROM run WHERE label=%s", (label,)
            ).fetchone()
            if row and int(row[1]) >= 2:
                break
            time.sleep(0.05)
        assert row and int(row[1]) >= 2, "run never got going"
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait()
        rid = row[0]
        assert one("SELECT status FROM run WHERE id=%s", rid) == "running"
        # The partial run reconciles: cash and quantities equal the ledger sums.
        bad = one(
            "SELECT count(*) FROM portfolio p WHERE run_id=%s AND p.cash <> (SELECT"
            " coalesce(sum(cash_delta),0) FROM ledger_entry l WHERE l.run_id=p.run_id"
            " AND l.client_id=p.client_id)",
            rid,
        )
        assert bad == 0
        # Any later start-up notices the dead owner and closes the run.
        run_simulation(replace(BASE, periods=1, label="after-kill"))
        assert one("SELECT status FROM run WHERE id=%s", rid) == "failed"
    finally:
        if proc.poll() is None:
            proc.kill()
        conn.close()


# ---- Phase 2: daily monitoring between monthly rebalances ----


def test_day_snapshot_reads_only_rows_up_to_its_day() -> None:
    from portfoguard.agents.market import build_day_snapshot, decision_day

    uni = load_universe(DATA / "instruments.json")
    data = generate_market(uni, 42, 24)
    day = decision_day(5) + 7
    s1 = build_day_snapshot(data, 5, day)
    assert s1.period == 5 and s1.day == day
    future = data.prices.copy()
    future[day + 1 :] *= 3.0
    assert build_day_snapshot(replace(data, prices=future), 5, day) == s1


def test_daily_monitor_cures_an_intra_month_shock() -> None:
    """The crash lands 3 days before a decision day. Monthly-only management leaves portfolios
    in breach at month end; the daily monitor cures through the normal compliance path."""
    cfg = replace(BASE, scenarios=("equity_crash",), periods=12)
    monthly = run_simulation(replace(cfg, daily_monitor=False))
    daily = run_simulation(cfg)
    _assert_invariants(monthly)
    _assert_invariants(daily)
    assert monthly["compliance"]["month_end_breaches"] > 0
    mon = daily["monitoring"]
    assert mon["detections"] > 0 and mon["cures_approved"] > 0
    assert daily["compliance"]["month_end_breaches"] < monthly["compliance"]["month_end_breaches"]
    assert mon["max_days_to_cure"] is not None and mon["max_days_to_cure"] <= 21
    assert mon["added_cost"] > 0 and mon["added_turnover"] > 0


def test_monitoring_report_in_base_run(base_report: dict[str, Any]) -> None:
    mon = base_report["monitoring"]
    assert mon["enabled"] is True
    assert mon["client_days_checked"] == 50 * 24 * 20  # 20 days after each of the 24 decisions
    assert "monitor_s" in base_report["timings"]


# ---- Phase 3: agents with typed, logged messages ----


def test_agent_exchange_is_logged_and_compliance_has_the_last_word(
    base_report: dict[str, Any],
) -> None:
    from helpers import new_conn

    ag = base_report["agents"]
    assert sum(ag["negotiations"].values()) > 0
    with new_conn() as conn:
        rid = base_report["run_id"]
        rows = conn.execute(
            "SELECT client_id, period, day, seq, agent, kind, body FROM agent_message"
            " WHERE run_id=%s ORDER BY client_id, period, day, seq",
            (rid,),
        ).fetchall()
        row = conn.execute(
            "SELECT count(*) FROM basket WHERE run_id=%s AND status='approved'"
            " AND purpose LIKE 'rebalance%%'",
            (rid,),
        ).fetchone()
        assert row is not None
        approved_rebalances = row[0]
    assert sum(1 for r in rows if r[4] == "market") == 24
    assert {r[4] for r in rows} == {"market", "risk", "allocation", "compliance"}
    approvals = [r for r in rows if r[4] == "compliance" and r[6]["approved"]]
    assert len(approvals) >= approved_rebalances
    # Every approved proposal was reviewed by risk first, in the same decision.
    by_decision: dict[tuple[str, int, int], list[Any]] = {}
    for r in rows:
        by_decision.setdefault((r[0], r[1], r[2]), []).append(r)
    for msgs in by_decision.values():
        kinds = [(m[4], m[5]) for m in msgs]
        for k, (agent, kind) in enumerate(kinds):
            if (agent, kind) == ("compliance", "verdict") and ("allocation", "proposal") in kinds:
                assert ("risk", "review") in kinds[:k]
    assert ag["negotiations"].get("approved", 0) == approved_rebalances


def test_monitor_screen_changes_speed_not_results() -> None:
    cfg = replace(BASE, scenarios=("equity_crash",), periods=12)
    fast = run_simulation(cfg)
    exact = run_simulation(replace(cfg, fast_screen=False))
    assert fast["run_hash"] == exact["run_hash"]
    assert fast["monitoring"] == exact["monitoring"]
    assert fast["config"] == exact["config"]  # a performance switch, not part of the run


# ---- Phase 4: return-gap attribution ----


def test_return_gap_attribution_reconciles_on_a_real_run() -> None:
    from portfoguard.orchestrator.attribution import attribute_run

    cfg = replace(BASE, periods=6)
    report = run_simulation(cfg)
    att = attribute_run(cfg, report["run_id"])
    assert att["clients"] == 50
    for c in att["per_client"].values():
        assert abs(sum(c["terms"].values()) - c["gap"]) < 1e-9
    total = att["median_terms"]
    assert total["costs"] <= 0
    assert set(total) == {
        "costs",
        "idle_cash",
        "implementation",
        "vol_ceiling",
        "limits_suitability",
        "residual",
    }
