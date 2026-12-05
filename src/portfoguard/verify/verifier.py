"""Independent verifier: the second line of defence.

Recomputes from the ledger and raw prices only. Deliberately shares no code with the
compliance kernel (import-linter enforces this): a bug copied into both would hide itself.
Checks: ledger reconciliation, cash/qty non-negativity after every basket, fills only under
approval, no duplicate fills, audit chain integrity, and trade-induced position, sector,
class, suitability and volatility-ceiling breaches. The volatility check uses
quant.risk_check, a separate implementation of the risk-model specification.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

import numpy as np

from portfoguard.domain.canonical import GENESIS, chain_hash
from portfoguard.domain.types import Client, Instrument
from portfoguard.market.loader import DAYS_PER_PERIOD, WARMUP_DAYS, MarketData
from portfoguard.quant.risk_check import annual_covariance, portfolio_variance

TICK = Decimal("0.0001")
# Variance tolerance: the kernel works on covariance quantised to 1e-10 in Decimal, the
# verifier in float64. 1e-8 in variance is ~0.0001 in vol at a 6% ceiling, far below any
# economically meaningful breach and far above the representation noise.
VOL_TOL = 1e-8


@dataclass
class VerifyReport:
    ledger_mismatches: int = 0
    negative_cash: int = 0
    oversells: int = 0
    unapproved_fills: int = 0
    duplicate_fills: int = 0
    trade_induced_breaches: int = 0
    unsuitable_buys: int = 0
    audit_chain_breaks: int = 0
    baskets_checked: int = 0
    vol_checks: int = 0
    vol_breaches: int = 0  # included in trade_induced_breaches
    # Strict reading of "zero breaches": client-periods whose holdings, after that month's
    # trading and at that month's marks, still violate any limit, suitability rule or the
    # volatility ceiling. Reported, not part of `clean`: a halted holding cannot be sold.
    month_end_checks: int = 0
    month_end_breaches: int = 0
    issues: list[str] = field(default_factory=list)

    def note(self, msg: str) -> None:
        if len(self.issues) < 50:
            self.issues.append(msg)

    @property
    def clean(self) -> bool:
        return not any(
            (
                self.ledger_mismatches,
                self.negative_cash,
                self.oversells,
                self.unapproved_fills,
                self.duplicate_fills,
                self.trade_induced_breaches,
                self.unsuitable_buys,
                self.audit_chain_breaks,
            )
        )

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()} | {"clean": self.clean}


def _day(period: int) -> int:
    return WARMUP_DAYS + period * DAYS_PER_PERIOD


def _marks(data: MarketData, day: int) -> dict[str, Decimal]:
    out = {}
    for j, iid in enumerate(data.ids):
        col = data.prices[: day + 1, j]
        ok = np.flatnonzero(np.isfinite(col) & (col > 0))
        if ok.size:
            out[iid] = Decimal(repr(float(col[ok[-1]]))).quantize(TICK, rounding=ROUND_HALF_EVEN)
    return out


def _cov(data: MarketData, day: int) -> tuple[list[str], Any]:
    hist = data.prices[: day + 1]
    cols = [j for j in range(len(data.ids)) if np.any(np.isfinite(hist[:, j]) & (hist[:, j] > 0))]
    return [data.ids[j] for j in cols], annual_covariance(hist[:, cols], day)


def _float_weights(
    cash: Decimal, qty: Mapping[str, int], marks: Mapping[str, Decimal]
) -> dict[str, float]:
    """Decimal -> float boundary for the variance check."""
    value = {i: marks[i] * q for i, q in qty.items() if q}
    total = cash + sum(value.values(), Decimal(0))
    if total <= 0:
        return {}
    return {i: float(v / total) for i, v in sorted(value.items())}


def _limit_excess(
    cash: Decimal,
    qty: Mapping[str, int],
    marks: Mapping[str, Decimal],
    instruments: Mapping[str, Instrument],
    client: Client,
    period: int,
) -> dict[str, Decimal]:
    m = client.mandate_at(period)
    value = {i: marks[i] * q for i, q in qty.items() if q}
    total = cash + sum(value.values(), Decimal(0))
    if total <= 0:
        return {"nav": Decimal(1)} if value else {}
    out: dict[str, Decimal] = {}
    by_sector: dict[str, Decimal] = {}
    by_class: dict[str, Decimal] = {}
    for i, v in value.items():
        w = v / total
        ins = instruments[i]
        out[f"pos:{i}"] = w - m.limits.max_position
        by_sector[ins.sector] = by_sector.get(ins.sector, Decimal(0)) + w
        by_class[ins.asset_class] = by_class.get(ins.asset_class, Decimal(0)) + w
        unsuitable = (
            ins.asset_class not in m.allowed_classes
            or ins.sector in m.banned_sectors
            or ins.risk_rating > m.risk_score
            or ins.min_horizon_months > m.horizon_months - period
        )
        out[f"suit:{i}"] = w if unsuitable else -w
    for s, w in by_sector.items():
        out[f"sec:{s}"] = w - m.limits.max_sector
    for c, w in by_class.items():
        out[f"cls:{c}"] = w - m.limits.class_caps.get(c, Decimal(0))
    return out


def _month_end(
    rep: VerifyReport,
    cid: str,
    client: Client,
    cash: Decimal,
    qty: Mapping[str, int],
    checked: int,
    upto: int,
    data: MarketData,
    instruments: Mapping[str, Instrument],
    marks_cache: dict[int, dict[str, Decimal]],
    cov_cache: dict[int, tuple[list[str], Any]],
) -> int:
    """Check the holdings as they stand at the end of months checked+1..upto. Returns upto.

    Month end is the last trading day before the next decision day, after every trade of the
    month (decision-day rebalance and any daily-monitor cures), valued at that day's prices.
    """
    for p in range(checked + 1, upto + 1):
        end = _day(p + 1) - 1
        mk = marks_cache.setdefault(end, _marks(data, end))
        bad = sorted(
            k for k, v in _limit_excess(cash, qty, mk, instruments, client, p).items() if v > 0
        )
        ids, cov = cov_cache.setdefault(end, _cov(data, end))
        cap2 = float(client.mandate_at(p).limits.max_vol) ** 2
        if portfolio_variance(_float_weights(cash, qty, mk), ids, cov) > cap2 + VOL_TOL:
            bad.append("vol")
        rep.month_end_checks += 1
        if bad:
            rep.month_end_breaches += 1
            rep.note(f"{cid} p{p}: in breach at month end {bad[:3]}")
    return max(checked, upto)


def verify_run(
    conn: Any,
    run_id: uuid.UUID,
    data: MarketData,
    clients: Mapping[str, Client],
    instruments: Mapping[str, Instrument],
    periods: int | None = None,
) -> VerifyReport:
    rep = VerifyReport()
    marks_cache: dict[int, dict[str, Decimal]] = {}
    cov_cache: dict[int, tuple[list[str], Any]] = {}

    # Fills must sit under an APPROVE decision of the same basket; at most one per line.
    rep.unapproved_fills = int(
        conn.execute(
            "SELECT count(*) FROM fill f JOIN order_line ol ON ol.id=f.order_line_id"
            " JOIN basket b ON b.id=ol.basket_id JOIN compliance_decision d ON d.id=f.decision_id"
            " WHERE b.run_id=%s AND (d.verdict<>'APPROVE' OR d.basket_id<>ol.basket_id"
            " OR f.qty<>ol.qty)",
            (run_id,),
        ).fetchone()[0]
    )
    rep.duplicate_fills = int(
        conn.execute(
            "SELECT count(*) FROM (SELECT f.order_line_id FROM fill f JOIN order_line ol"
            " ON ol.id=f.order_line_id JOIN basket b ON b.id=ol.basket_id WHERE b.run_id=%s"
            " GROUP BY f.order_line_id HAVING count(*)>1) x",
            (run_id,),
        ).fetchone()[0]
    )
    rep.duplicate_fills += int(
        conn.execute(
            "SELECT count(*) FROM (SELECT ledger.fill_id FROM ledger_entry ledger WHERE run_id=%s"
            " AND fill_id IS NOT NULL GROUP BY fill_id HAVING count(*)>1) x",
            (run_id,),
        ).fetchone()[0]
    )

    for cid in sorted(clients):
        client = clients[cid]
        rows = conn.execute(
            "SELECT l.seq, l.period, l.type, l.instrument_id, l.cash_delta, l.qty_delta,"
            " l.basket_id, b.day FROM ledger_entry l LEFT JOIN basket b ON b.id=l.basket_id"
            " WHERE l.run_id=%s AND l.client_id=%s ORDER BY l.seq",
            (run_id, cid),
        ).fetchall()
        cash = Decimal(0)
        qty: dict[str, int] = {}
        checked = -1  # last period whose month-end state has been checked

        i = 0
        while i < len(rows):
            basket = rows[i][6]
            group = [rows[i]]
            i += 1
            while basket is not None and i < len(rows) and rows[i][6] == basket:
                group.append(rows[i])
                i += 1
            if basket is None:  # deposit
                cash += group[0][4]
                continue
            period = int(group[0][1])
            # Earlier months are complete once a later month's basket appears.
            checked = _month_end(
                rep,
                cid,
                client,
                cash,
                qty,
                checked,
                period - 1,
                data,
                instruments,
                marks_cache,
                cov_cache,
            )
            # Each basket is judged at the prices of the day it was decided on.
            day = int(group[0][7]) if group[0][7] is not None else _day(period)
            marks = marks_cache.setdefault(day, _marks(data, day))
            pre = _limit_excess(cash, qty, marks, instruments, client, period)
            pre_cash, pre_qty = cash, dict(qty)
            m = client.mandate_at(period)
            for _, _, typ, iid, cd, qd, _, _ in group:
                cash += cd
                qty[iid] = qty.get(iid, 0) + int(qd)
                ins = instruments.get(iid)
                if typ == "BUY" and (
                    ins is None
                    or ins.asset_class not in m.allowed_classes
                    or ins.sector in m.banned_sectors
                    or ins.risk_rating > m.risk_score
                    or ins.min_horizon_months > m.horizon_months - period
                ):
                    rep.unsuitable_buys += 1
                    rep.note(f"{cid} p{period}: unsuitable buy {iid}")
            rep.baskets_checked += 1
            if cash < 0:
                rep.negative_cash += 1
                rep.note(f"{cid} p{period}: cash {cash}")
            for iid2, q in sorted(qty.items()):
                if q < 0:
                    rep.oversells += 1
                    rep.note(f"{cid} p{period}: {iid2} qty {q}")
            post = _limit_excess(cash, qty, marks, instruments, client, period)
            for key in sorted(set(pre) | set(post)):
                before = max(pre.get(key, Decimal(0)), Decimal(0))
                after = max(post.get(key, Decimal(0)), Decimal(0))
                if after > before:
                    rep.trade_induced_breaches += 1
                    rep.note(f"{cid} p{period}: trade-induced {key} {before:.6f}->{after:.6f}")
            # Volatility ceiling, from an independently computed covariance.
            ids, cov = cov_cache.setdefault(day, _cov(data, day))
            cap2 = float(m.limits.max_vol) ** 2
            v_pre = portfolio_variance(_float_weights(pre_cash, pre_qty, marks), ids, cov)
            v_post = portfolio_variance(_float_weights(cash, qty, marks), ids, cov)
            rep.vol_checks += 1
            if v_post > cap2 + VOL_TOL and v_post > max(v_pre, cap2) + VOL_TOL:
                rep.vol_breaches += 1
                rep.trade_induced_breaches += 1
                rep.note(
                    f"{cid} p{period}: trade-induced vol {v_pre**0.5:.5f}->{v_post**0.5:.5f}"
                    f" > {m.limits.max_vol}"
                )

        if periods is not None:
            checked = _month_end(
                rep,
                cid,
                client,
                cash,
                qty,
                checked,
                periods - 1,
                data,
                instruments,
                marks_cache,
                cov_cache,
            )
        port = conn.execute(
            "SELECT cash FROM portfolio WHERE run_id=%s AND client_id=%s", (run_id, cid)
        ).fetchone()
        if port is None or port[0] != cash:
            rep.ledger_mismatches += 1
            rep.note(f"{cid}: cash {port and port[0]} != ledger {cash}")
        held = dict(
            conn.execute(
                "SELECT instrument_id, qty FROM holding WHERE run_id=%s AND client_id=%s",
                (run_id, cid),
            ).fetchall()
        )
        for iid in sorted(set(held) | set(qty)):
            if int(held.get(iid, 0)) != qty.get(iid, 0):
                rep.ledger_mismatches += 1
                rep.note(f"{cid}: {iid} holding {held.get(iid)} != ledger {qty.get(iid)}")

        prev = GENESIS
        for seq, payload, prev_hash, h in conn.execute(
            "SELECT seq, payload, prev_hash, hash FROM audit_event WHERE run_id=%s AND"
            " client_id=%s ORDER BY seq",
            (run_id, cid),
        ).fetchall():
            if prev_hash != prev or chain_hash(prev, payload) != h:
                rep.audit_chain_breaks += 1
                rep.note(f"{cid}: audit chain broken at seq {seq}")
            prev = h
    return rep
