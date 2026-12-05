"""The only code path that changes portfolio state.

One basket = one transaction:
  1. insert basket (idempotency key; ON CONFLICT DO NOTHING)
  2. SELECT ... FOR UPDATE the portfolio row (the single lock: no lock-order deadlocks)
  3. kill switch, stale-snapshot check
  4. compliance on the locked state (checking before the lock would be a TOCTOU bug)
  5. reject: decision + audit only.  approve: fills, ledger, holdings, cash, version, audit.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import psycopg

from portfoguard.compliance.kernel import POLICY_HASH, Kernel, evaluate
from portfoguard.domain.basket import apply_fills, plan_fills
from portfoguard.domain.canonical import GENESIS, canonical, chain_hash, det_uuid, sha256
from portfoguard.domain.types import (
    CostModel,
    Decision,
    Instrument,
    Mandate,
    OrderLine,
    PortfolioState,
    RuleResult,
    Snapshot,
)

Conn = psycopg.Connection[Any]


class IdempotencyConflict(Exception):
    """Same idempotency key, different payload: the caller must not retry blindly."""


@dataclass(frozen=True)
class BasketResult:
    basket_id: uuid.UUID
    approved: bool
    duplicate: bool
    failed_codes: tuple[str, ...]
    cure_mode: bool = False


def _line_json(line: OrderLine) -> dict[str, Any]:
    side = getattr(line.side, "value", str(line.side))
    return {"instrument_id": str(line.instrument_id), "side": side, "qty": repr(line.qty)}


def payload_of(client_id: str, period: int, purpose: str, lines: Sequence[OrderLine]) -> str:
    return canonical(
        {
            "client_id": client_id,
            "period": period,
            "purpose": purpose,
            "lines": [_line_json(x) for x in lines],
        }
    )


def load_state(conn: Conn, run_id: uuid.UUID, client_id: str) -> PortfolioState:
    row = conn.execute(
        "SELECT cash FROM portfolio WHERE run_id=%s AND client_id=%s", (run_id, client_id)
    ).fetchone()
    if row is None:
        raise LookupError(f"no portfolio {client_id}")
    pos = conn.execute(
        "SELECT instrument_id, qty FROM holding WHERE run_id=%s AND client_id=%s AND qty>0"
        " ORDER BY instrument_id",
        (run_id, client_id),
    ).fetchall()
    return PortfolioState(cash=row[0], positions={str(i): int(q) for i, q in pos})


def append_audit(conn: Conn, run_id: uuid.UUID, client_id: str, event: Mapping[str, Any]) -> str:
    """Hash-chained per client. Callers hold the portfolio lock, so seq allocation is safe.
    Payloads exclude run_id and row ids so equal runs produce equal chains (I11)."""
    last = conn.execute(
        "SELECT seq, hash FROM audit_event WHERE run_id=%s AND client_id=%s"
        " ORDER BY seq DESC LIMIT 1",
        (run_id, client_id),
    ).fetchone()
    seq, prev = (0, GENESIS) if last is None else (int(last[0]) + 1, str(last[1]))
    payload = canonical(event)
    h = chain_hash(prev, payload)
    conn.execute(
        "INSERT INTO audit_event (run_id, client_id, seq, payload, prev_hash, hash)"
        " VALUES (%s,%s,%s,%s,%s,%s)",
        (run_id, client_id, seq, payload, prev, h),
    )
    return h


def _existing(conn: Conn, run_id: uuid.UUID, idem_key: str, payload_hash: str) -> BasketResult:
    row = conn.execute(
        "SELECT b.id, b.payload_hash, b.status, d.rule_results, d.cure_mode FROM basket b"
        " LEFT JOIN compliance_decision d ON d.basket_id=b.id"
        " WHERE b.run_id=%s AND b.idem_key=%s",
        (run_id, idem_key),
    ).fetchone()
    if row is None:
        raise RuntimeError("conflicting basket vanished")
    if row[1] != payload_hash:
        raise IdempotencyConflict(idem_key)
    failed = tuple(r["code"] for r in (row[3] or []) if not r["passed"])
    return BasketResult(row[0], row[2] == "approved", True, failed, bool(row[4]))


def submit_basket(
    conn: Conn,
    *,
    run_id: uuid.UUID,
    client_id: str,
    period: int,
    purpose: str,
    lines: Sequence[OrderLine],
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    costs: CostModel,
    kernel: Kernel = evaluate,
    disabled_rules: frozenset[str] = frozenset(),
) -> BasketResult:
    idem_key = f"{client_id}:{period}:{purpose}"
    payload = payload_of(client_id, period, purpose, lines)
    payload_hash = sha256(payload)
    basket_id = det_uuid(run_id, idem_key)
    with conn.transaction():
        inserted = conn.execute(
            "INSERT INTO basket (id, run_id, client_id, period, day, purpose, idem_key,"
            " payload_hash, payload, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending')"
            # Untargeted: the id is derived from the key, so a racing duplicate can trip
            # basket_pkey before (run_id, idem_key). See AI_LOG.md.
            " ON CONFLICT DO NOTHING RETURNING id",
            (
                basket_id,
                run_id,
                client_id,
                period,
                snapshot.day,
                purpose,
                idem_key,
                payload_hash,
                payload,
            ),
        ).fetchone()
        if inserted is None:
            return _existing(conn, run_id, idem_key, payload_hash)

        locked = conn.execute(
            "SELECT p.halted, r.halted, r.current_period FROM portfolio p JOIN run r"
            " ON r.id=p.run_id WHERE p.run_id=%s AND p.client_id=%s FOR UPDATE OF p",
            (run_id, client_id),
        ).fetchone()
        if locked is None:
            raise LookupError(f"no portfolio {client_id}")
        pre = load_state(conn, run_id, client_id)

        gate: list[RuleResult] = []
        if locked[0] or locked[1]:
            gate.append(RuleResult("R18_HALTED", False, "kill switch"))
        if snapshot.period != period or int(locked[2]) != period:
            gate.append(
                RuleResult(
                    "R17_STALE_SNAPSHOT",
                    False,
                    f"snapshot {snapshot.period}, run {locked[2]}, basket {period}",
                )
            )
        decision = (
            Decision(False, False, tuple(gate))
            if gate
            else kernel(pre, lines, snapshot, mandate, instruments, period, costs, disabled_rules)
        )

        line_ids = [det_uuid(basket_id, n) for n in range(len(lines))]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO order_line (id, basket_id, line_no, instrument_id, side, qty)"
                " VALUES (%s,%s,%s,%s,%s,%s)",
                [
                    (
                        line_ids[n],
                        basket_id,
                        n,
                        str(x.instrument_id),
                        getattr(x.side, "value", str(x.side)),
                        x.qty if type(x.qty) is int and abs(x.qty) < 2**62 else 0,
                    )
                    for n, x in enumerate(lines)
                ],
            )
        decision_id = det_uuid(basket_id, "decision")
        results_json = [
            {"code": r.code, "passed": r.passed, "detail": r.detail} for r in decision.results
        ]
        conn.execute(
            "INSERT INTO compliance_decision (id, basket_id, verdict, cure_mode, rule_results,"
            " policy_hash) VALUES (%s,%s,%s,%s,%s,%s)",
            (
                decision_id,
                basket_id,
                "APPROVE" if decision.approved else "REJECT",
                decision.cure_mode,
                canonical(results_json),
                POLICY_HASH,
            ),
        )

        event: dict[str, Any] = {
            "type": "basket",
            "period": period,
            "purpose": purpose,
            "payload_hash": payload_hash,
            "approved": decision.approved,
            "failed": list(decision.failed_codes),
        }
        if decision.approved:
            plans = plan_fills(lines, snapshot, costs)
            post = apply_fills(pre, plans)
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), -1) FROM ledger_entry WHERE run_id=%s AND client_id=%s",
                (run_id, client_id),
            ).fetchone()
            seq = int(seq_row[0]) if seq_row else -1
            fills = []
            for p in plans:
                fill_id = det_uuid(line_ids[p.line_no], "fill")
                conn.execute(
                    "INSERT INTO fill (id, order_line_id, decision_id, qty, price, notional, cost)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (fill_id, line_ids[p.line_no], decision_id, p.qty, p.price, p.notional, p.cost),
                )
                seq += 1
                conn.execute(
                    "INSERT INTO ledger_entry (run_id, client_id, seq, period, type,"
                    " instrument_id, cash_delta, qty_delta, fill_id, basket_id)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        run_id,
                        client_id,
                        seq,
                        period,
                        p.side.value,
                        p.instrument_id,
                        p.cash_delta,
                        p.qty_delta,
                        fill_id,
                        basket_id,
                    ),
                )
                if p.qty_delta > 0:
                    conn.execute(
                        "INSERT INTO holding (run_id, client_id, instrument_id, qty)"
                        " VALUES (%s,%s,%s,%s) ON CONFLICT (run_id, client_id, instrument_id)"
                        " DO UPDATE SET qty = holding.qty + EXCLUDED.qty",
                        (run_id, client_id, p.instrument_id, p.qty_delta),
                    )
                else:
                    # Not an upsert: PostgreSQL checks CHECK(qty >= 0) on the proposed
                    # insert row (negative) before resolving ON CONFLICT. See AI_LOG.md.
                    cur_upd = conn.execute(
                        "UPDATE holding SET qty = qty + %s WHERE run_id=%s AND client_id=%s"
                        " AND instrument_id=%s",
                        (p.qty_delta, run_id, client_id, p.instrument_id),
                    )
                    if cur_upd.rowcount != 1:
                        raise RuntimeError(f"sell of unheld {p.instrument_id}")
                fills.append([p.instrument_id, p.side.value, p.qty, p.price, p.cost])
            conn.execute(
                "UPDATE portfolio SET cash=%s, version=version+1 WHERE run_id=%s AND client_id=%s",
                (post.cash, run_id, client_id),
            )
            event["fills"] = fills
            event["cash_after"] = post.cash
        conn.execute(
            "UPDATE basket SET status=%s WHERE id=%s",
            ("approved" if decision.approved else "rejected", basket_id),
        )
        append_audit(conn, run_id, client_id, event)
    return BasketResult(
        basket_id, decision.approved, False, decision.failed_codes, decision.cure_mode
    )


def deposit(conn: Conn, run_id: uuid.UUID, client_id: str, amount: Decimal) -> None:
    """Initial funding: the ledger's first entry, so cash always equals the sum of deltas."""
    conn.execute(
        "INSERT INTO portfolio (run_id, client_id, cash) VALUES (%s,%s,%s)",
        (run_id, client_id, amount),
    )
    conn.execute(
        "INSERT INTO ledger_entry (run_id, client_id, seq, period, type, cash_delta, qty_delta)"
        " VALUES (%s,%s,0,-1,'DEPOSIT',%s,0)",
        (run_id, client_id, amount),
    )
    append_audit(conn, run_id, client_id, {"type": "deposit", "amount": amount})
