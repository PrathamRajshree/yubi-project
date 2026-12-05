"""Test fixtures that build a minimal, real run in PostgreSQL."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from portfoguard.db.conn import connect, database_url
from portfoguard.domain.canonical import canonical
from portfoguard.domain.types import (
    CostModel,
    Instrument,
    Limits,
    Mandate,
    PortfolioState,
    Snapshot,
)
from portfoguard.execution.engine import Conn, deposit

DATA = Path(__file__).resolve().parents[1] / "data"
COSTS = CostModel(Decimal("3"), Decimal("5"), Decimal("0"))

INSTRUMENTS = {
    "AAA": Instrument("AAA", "Alpha", "equity", "tech", "Alpha", 3, 12),
    "BBB": Instrument("BBB", "Beta", "equity", "energy", "Beta", 4, 36),
    "GOV": Instrument("GOV", "Gov", "bond", "sovereign", "Gov", 1, 0),
    "SIN": Instrument("SIN", "Sin", "equity", "tobacco", "Sin", 2, 0),
}
MARKS = {
    "AAA": Decimal("100.0000"),
    "BBB": Decimal("50.0000"),
    "GOV": Decimal("10.0000"),
    "SIN": Decimal("20.0000"),
}


def mandate(**over: object) -> Mandate:
    limits = Limits(
        max_position=Decimal("0.30"),
        max_sector=Decimal("0.40"),
        class_caps={"equity": Decimal("0.60"), "bond": Decimal("1.00")},
        max_vol=Decimal("0.50"),
        max_turnover=Decimal("2.0"),
    )
    base: dict[str, object] = dict(
        client_id="T1",
        version=1,
        effective_period=0,
        risk_score=4,
        horizon_months=60,
        allowed_classes=frozenset({"equity", "bond"}),
        banned_sectors=frozenset({"tobacco"}),
        limits=limits,
        target_class_weights={"equity": Decimal("0.5"), "bond": Decimal("0.5")},
    )
    base.update(over)
    return Mandate(**base)  # type: ignore[arg-type]


def snapshot(
    period: int = 0, marks: dict[str, Decimal] | None = None, tradable: set[str] | None = None
) -> Snapshot:
    m = marks or MARKS
    ids = tuple(sorted(m))
    # Diagonal covariance: 20% vol each; volatility tests set limits around this.
    cov = tuple(tuple(Decimal("0.04") if a == b else Decimal(0) for b in ids) for a in ids)
    return Snapshot(period, 252 + 21 * period, m, frozenset(tradable or set(m)), ids, cov)


@dataclass
class RunHandle:
    run_id: uuid.UUID
    client_id: str


def make_run(
    conn: Conn,
    cash: Decimal,
    positions: dict[str, int] | None = None,
    period: int = 0,
    n_clients: int = 1,
) -> RunHandle:
    """A run with one or more funded portfolios. Initial positions are written as ledger BUY
    entries at zero cost so reconciliation (I9) holds from the start."""
    rid = uuid.uuid4()  # test isolation only; the simulation path uses deterministic ids
    with conn.transaction():
        conn.execute(
            "INSERT INTO run (id, label, seed, config, periods, status, current_period)"
            " VALUES (%s,'test',0,%s,24,'created',%s)",
            (rid, canonical({}), period),
        )
        for i in INSTRUMENTS.values():
            conn.execute(
                "INSERT INTO instrument VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    rid,
                    i.id,
                    i.name,
                    i.asset_class,
                    i.sector,
                    i.issuer,
                    i.risk_rating,
                    i.min_horizon_months,
                ),
            )
        for k in range(n_clients):
            cid = f"T{k + 1}"
            conn.execute("INSERT INTO client VALUES (%s,%s,%s,%s)", (rid, cid, cid, cash))
            deposit(conn, rid, cid, cash)
            for seq, (iid, q) in enumerate(sorted((positions or {}).items()), start=1):
                conn.execute("INSERT INTO holding VALUES (%s,%s,%s,%s)", (rid, cid, iid, q))
                conn.execute(
                    "INSERT INTO ledger_entry (run_id, client_id, seq, period, type,"
                    " instrument_id, cash_delta, qty_delta) VALUES (%s,%s,%s,-1,'BUY',%s,0,%s)",
                    (rid, cid, seq, iid, q),
                )
    return RunHandle(rid, "T1")


def state_of(conn: Conn, run: RunHandle, client_id: str | None = None) -> PortfolioState:
    from portfoguard.execution.engine import load_state

    return load_state(conn, run.run_id, client_id or run.client_id)


def new_conn() -> Conn:
    return connect(database_url())
