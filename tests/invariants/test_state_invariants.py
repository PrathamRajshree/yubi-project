"""I6, I7, I8, I9: database guards, rejection atomicity, audit, reconciliation, faults."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg
import pytest

from helpers import COSTS, INSTRUMENTS, make_run, mandate, snapshot, state_of
from portfoguard.domain.canonical import det_uuid
from portfoguard.domain.types import OrderLine, Side
from portfoguard.execution import engine
from portfoguard.execution.engine import submit_basket


def _submit(conn: Any, run: Any, lines: list[OrderLine], purpose: str = "x", **kw: Any) -> Any:
    return submit_basket(
        conn,
        run_id=run.run_id,
        client_id="T1",
        period=kw.pop("period", 0),
        purpose=purpose,
        lines=lines,
        snapshot=kw.pop("snap", snapshot()),
        mandate=mandate(),
        instruments=INSTRUMENTS,
        costs=COSTS,
        **kw,
    )


def _table_state(conn: Any, run: Any) -> tuple[Any, ...]:
    def q(sql: str) -> list[Any]:
        return list(conn.execute(sql, (run.run_id,)).fetchall())

    return (
        q("SELECT client_id, cash, version FROM portfolio WHERE run_id=%s ORDER BY 1"),
        q("SELECT client_id, instrument_id, qty FROM holding WHERE run_id=%s ORDER BY 1,2"),
        q(
            "SELECT client_id, seq, cash_delta, qty_delta FROM ledger_entry WHERE run_id=%s"
            " ORDER BY 1,2"
        ),
    )


def test_i6_fill_without_approval_rejected_by_database(conn: Any) -> None:
    run = make_run(conn, Decimal("10000.00"))
    res = _submit(conn, run, [OrderLine("SIN", Side.BUY, 1)])  # banned sector: rejected
    assert not res.approved
    line_id = det_uuid(res.basket_id, 0)
    decision_id = det_uuid(res.basket_id, "decision")
    with pytest.raises(psycopg.errors.CheckViolation, match="no approving decision"):
        conn.execute(
            "INSERT INTO fill VALUES (%s,%s,%s,1,20,20,0)",
            (det_uuid("forged"), line_id, decision_id),
        )


def test_i6_history_is_append_only(conn: Any) -> None:
    run = make_run(conn, Decimal("10000.00"))
    _submit(conn, run, [OrderLine("GOV", Side.BUY, 10)])
    for sql in (
        "UPDATE ledger_entry SET cash_delta=0 WHERE run_id=%s",
        "DELETE FROM audit_event WHERE run_id=%s",
        "UPDATE fill SET qty=99 WHERE order_line_id IN (SELECT ol.id FROM order_line ol"
        " JOIN basket b ON b.id=ol.basket_id WHERE b.run_id=%s)",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
            conn.execute(sql, (run.run_id,))


def test_i6_database_rejects_negative_cash_and_qty(conn: Any) -> None:
    run = make_run(conn, Decimal("10.00"), {"GOV": 1})
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE portfolio SET cash=-0.01 WHERE run_id=%s", (run.run_id,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE holding SET qty=-1 WHERE run_id=%s", (run.run_id,))


def test_i7_rejection_changes_no_portfolio_state(conn: Any) -> None:
    run = make_run(conn, Decimal("10000.00"), {"GOV": 50})
    before = _table_state(conn, run)
    for lines in (
        [OrderLine("SIN", Side.BUY, 1)],
        [OrderLine("GOV", Side.SELL, 51)],
        [OrderLine("AAA", Side.BUY, 10_000)],
        [OrderLine("NOPE", Side.BUY, 1)],
    ):
        assert not _submit(conn, run, lines, purpose=str(lines)).approved
    stale = _submit(
        conn,
        run,
        [OrderLine("GOV", Side.BUY, 1)],
        purpose="stale",
        snap=snapshot(period=3),
        period=3,
    )
    assert "R17_STALE_SNAPSHOT" in stale.failed_codes
    assert _table_state(conn, run) == before


def test_i7_kill_switch_blocks_execution(conn: Any) -> None:
    run = make_run(conn, Decimal("10000.00"))
    conn.execute("UPDATE run SET halted=true WHERE id=%s", (run.run_id,))
    res = _submit(conn, run, [OrderLine("GOV", Side.BUY, 1)])
    assert res.failed_codes == ("R18_HALTED",)
    assert state_of(conn, run).positions == {}


@pytest.mark.parametrize("fail_at", range(1, 9))
def test_i7_i9_fault_injection_rolls_back_everything(
    conn: Any, fail_at: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raise after the n-th SQL statement inside the transaction: nothing may persist."""
    run = make_run(conn, Decimal("10000.00"), {"GOV": 50})
    before = _table_state(conn, run)
    calls = {"n": 0}
    real = type(conn).execute

    def boom(self: Any, *a: Any, **k: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == fail_at:
            raise RuntimeError(f"injected fault at statement {fail_at}")
        return real(self, *a, **k)

    monkeypatch.setattr(type(conn), "execute", boom)
    with pytest.raises(RuntimeError, match="injected"):
        _submit(conn, run, [OrderLine("GOV", Side.SELL, 10), OrderLine("AAA", Side.BUY, 5)])
    monkeypatch.undo()
    assert _table_state(conn, run) == before
    assert (
        conn.execute("SELECT count(*) FROM basket WHERE run_id=%s", (run.run_id,)).fetchone()[0]
        == 0
    )


def test_i8_every_decision_audited_and_tampering_detected(conn: Any) -> None:
    from portfoguard.domain.canonical import GENESIS, chain_hash

    run = make_run(conn, Decimal("10000.00"))
    _submit(conn, run, [OrderLine("GOV", Side.BUY, 10)], purpose="a")
    _submit(conn, run, [OrderLine("SIN", Side.BUY, 1)], purpose="b")
    rows = conn.execute(
        "SELECT seq, payload, prev_hash, hash FROM audit_event WHERE run_id=%s ORDER BY seq",
        (run.run_id,),
    ).fetchall()
    assert len(rows) == 3  # deposit + one per basket (approved and rejected)
    prev = GENESIS
    for _, payload, prev_hash, h in rows:
        assert prev_hash == prev and chain_hash(prev, payload) == h
        prev = h
    # A rewritten payload no longer matches its hash (append-only also blocks the UPDATE).
    forged = rows[1][1].replace('"BUY",10,', '"BUY",11,')
    assert forged != rows[1][1]
    assert chain_hash(rows[1][2], forged) != rows[1][3]


def test_i9_cash_and_holdings_reconcile_with_ledger(conn: Any) -> None:
    run = make_run(conn, Decimal("10000.00"))
    for k, lines in enumerate(
        (
            [OrderLine("GOV", Side.BUY, 100)],
            [OrderLine("GOV", Side.SELL, 40), OrderLine("AAA", Side.BUY, 5)],
            [OrderLine("AAA", Side.SELL, 5)],
        )
    ):
        assert _submit(conn, run, lines, purpose=str(k)).approved
    (cash,) = conn.execute(
        "SELECT sum(cash_delta) FROM ledger_entry WHERE run_id=%s", (run.run_id,)
    ).fetchone()
    st = state_of(conn, run)
    assert st.cash == cash
    qty = dict(
        conn.execute(
            "SELECT instrument_id, sum(qty_delta) FROM ledger_entry WHERE"
            " run_id=%s AND instrument_id IS NOT NULL GROUP BY 1",
            (run.run_id,),
        ).fetchall()
    )
    assert {k: v for k, v in qty.items() if v} == st.positions == {"GOV": 60}
    # Costs are the only leak: cash = deposit - buys + sells - fees, to the paisa.
    (fees,) = conn.execute(
        "SELECT sum(cost) FROM fill f JOIN order_line ol ON ol.id="
        "f.order_line_id JOIN basket b ON b.id=ol.basket_id WHERE b.run_id=%s",
        (run.run_id,),
    ).fetchone()
    assert st.cash == Decimal("10000.00") - 1000 + 400 - 500 + 500 - fees


def test_engine_has_single_state_writer() -> None:
    """Only execution/ issues writes to portfolio, holding, fill or ledger_entry (I6)."""
    import pathlib
    import re

    src = pathlib.Path(engine.__file__).resolve().parents[1]
    pat = re.compile(r"(INSERT INTO|UPDATE|DELETE FROM)\s+(portfolio|holding|fill|ledger_entry)\b")
    offenders = [
        str(p.relative_to(src))
        for p in src.rglob("*.py")
        if pat.search(p.read_text()) and p.parent.name != "execution"
    ]
    assert offenders == []
