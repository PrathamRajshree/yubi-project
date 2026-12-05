"""I4, I5, I10 against real PostgreSQL with real threads released by a barrier."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import pytest

from helpers import COSTS, INSTRUMENTS, RunHandle, make_run, mandate, new_conn, snapshot, state_of
from portfoguard.domain.types import Limits, OrderLine, Side
from portfoguard.execution.engine import BasketResult, IdempotencyConflict, submit_basket

N = 64  # simultaneous submissions (goal: 50+)
WIDE = Limits(
    Decimal(1), Decimal(1), {"equity": Decimal(1), "bond": Decimal(1)}, Decimal(5), Decimal(5)
)


def _blast(n: int, fn: Callable[[Any, int], BasketResult]) -> list[BasketResult | Exception]:
    barrier = threading.Barrier(n)

    def one(k: int) -> BasketResult | Exception:
        c = new_conn()
        try:
            barrier.wait()
            return fn(c, k)
        except Exception as e:  # collected and asserted on by the caller
            return e
        finally:
            c.close()

    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(one, range(n)))


def _submit(
    run: RunHandle, lines: list[OrderLine], purpose: str, m: Any = None, client: str = "T1"
) -> Callable[[Any, int], BasketResult]:
    def fn(c: Any, k: int) -> BasketResult:
        return submit_basket(
            c,
            run_id=run.run_id,
            client_id=client,
            period=0,
            purpose=purpose.format(k=k),
            lines=lines,
            snapshot=snapshot(),
            mandate=m or mandate(limits=WIDE),
            instruments=INSTRUMENTS,
            costs=COSTS,
        )

    return fn


def _fills(conn: Any, run: RunHandle) -> int:
    row = conn.execute(
        "SELECT count(*) FROM fill f JOIN order_line ol ON ol.id=f.order_line_id"
        " JOIN basket b ON b.id=ol.basket_id WHERE b.run_id=%s",
        (run.run_id,),
    ).fetchone()
    return int(row[0])


@pytest.mark.parametrize("repeat", range(3))
def test_i5_same_key_50_threads_one_fill_set(conn: Any, repeat: int) -> None:
    run = make_run(conn, Decimal("100000.00"))
    lines = [OrderLine("GOV", Side.BUY, 100)]
    results = _blast(N, _submit(run, lines, "same-key"))
    errors = [repr(r) for r in results if not isinstance(r, BasketResult)]
    assert errors == []
    ok = [r for r in results if isinstance(r, BasketResult)]
    assert len({r.basket_id for r in ok}) == 1
    assert sum(not r.duplicate for r in ok) == 1  # exactly one executed, others replayed
    assert all(r.approved for r in ok)
    assert _fills(conn, run) == 1
    assert state_of(conn, run).positions == {"GOV": 100}


def test_i5_same_key_altered_payload_conflicts(conn: Any) -> None:
    run = make_run(conn, Decimal("100000.00"))
    _submit(run, [OrderLine("GOV", Side.BUY, 100)], "k")(conn, 0)
    with pytest.raises(IdempotencyConflict):
        _submit(run, [OrderLine("GOV", Side.BUY, 999)], "k")(conn, 0)
    assert _fills(conn, run) == 1


@pytest.mark.parametrize("repeat", range(3))
def test_i10_competing_buys_fit_alone_not_together(conn: Any, repeat: int) -> None:
    # Each buy costs ~1000 + fees; cash 10000 allows at most 9 of 64 distinct baskets.
    run = make_run(conn, Decimal("10000.00"))
    results = _blast(N, _submit(run, [OrderLine("GOV", Side.BUY, 100)], "buy-{k}"))
    ok = [r for r in results if isinstance(r, BasketResult)]
    assert len(ok) == N, [r for r in results if not isinstance(r, BasketResult)]
    approved = sum(r.approved for r in ok)
    assert approved == 9
    assert all("R13_CASH_NEGATIVE" in r.failed_codes for r in ok if not r.approved)
    st = state_of(conn, run)
    assert st.cash >= 0 and st.positions == {"GOV": 900}
    assert _fills(conn, run) == 9


@pytest.mark.parametrize("repeat", range(3))
def test_i4_concurrent_sells_never_oversell(conn: Any, repeat: int) -> None:
    run = make_run(conn, Decimal("1.00"), {"GOV": 500})
    results = _blast(N, _submit(run, [OrderLine("GOV", Side.SELL, 30)], "sell-{k}"))
    ok = [r for r in results if isinstance(r, BasketResult)]
    assert len(ok) == N
    assert sum(r.approved for r in ok) == 16  # 16 * 30 = 480 <= 500 < 510
    st = state_of(conn, run)
    assert st.positions == {"GOV": 20}
    assert st.cash >= 0


def test_i10_limit_respected_under_concurrency(conn: Any) -> None:
    # Position cap 30%: each buy of 10 AAA adds 10% of NAV; only 3 may ever pass together.
    lim = Limits(
        Decimal("0.30"),
        Decimal(1),
        {"equity": Decimal(1), "bond": Decimal(1)},
        Decimal(5),
        Decimal(5),
    )
    run = make_run(conn, Decimal("10000.00"))
    results = _blast(
        N, _submit(run, [OrderLine("AAA", Side.BUY, 10)], "lim-{k}", mandate(limits=lim))
    )
    ok = [r for r in results if isinstance(r, BasketResult)]
    assert len(ok) == N
    st = state_of(conn, run)
    nav = st.cash + sum(Decimal(100) * q for q in st.positions.values())
    assert Decimal(100) * st.qty("AAA") / nav <= Decimal("0.30")
    assert sum(r.approved for r in ok) == 2  # third would be 30.0x% after costs reduce NAV


def test_concurrent_distinct_portfolios_all_succeed(conn: Any) -> None:
    run = make_run(conn, Decimal("10000.00"), n_clients=N)

    def fn(c: Any, k: int) -> BasketResult:
        return submit_basket(
            c,
            run_id=run.run_id,
            client_id=f"T{k + 1}",
            period=0,
            purpose="p",
            lines=[OrderLine("GOV", Side.BUY, 100)],
            snapshot=snapshot(),
            mandate=mandate(limits=WIDE),
            instruments=INSTRUMENTS,
            costs=COSTS,
        )

    results = _blast(N, fn)
    assert all(isinstance(r, BasketResult) and r.approved for r in results)
    assert _fills(conn, run) == N


def test_schema_install_does_not_deadlock_a_running_simulation() -> None:
    """Every run used to re-execute schema.sql (DROP/CREATE TRIGGER, CREATE INDEX IF NOT
    EXISTS), taking table locks while another run held row locks: DeadlockDetected (audit).
    A second process starting up must never break a run already in flight."""
    from dataclasses import replace

    from helpers import DATA
    from portfoguard.db.conn import ensure_schema
    from portfoguard.orchestrator.loop import RunConfig, run_simulation

    cfg = RunConfig(
        instruments=DATA / "instruments.json",
        clients=DATA / "clients.json",
        periods=6,
        allocator="rogue",
        label="schema-race",
    )
    errors: list[BaseException] = []
    done = threading.Event()

    def runs() -> None:
        try:
            for seed in range(3):
                run_simulation(replace(cfg, seed=seed))
        except BaseException as e:  # asserted below
            errors.append(e)
        finally:
            done.set()

    t = threading.Thread(target=runs)
    t.start()
    installs = 0
    while not done.is_set():
        try:
            ensure_schema()
        except BaseException as e:  # asserted below
            errors.append(e)
            break
        installs += 1
    t.join()
    assert installs > 0
    assert not errors, repr(errors[0])
