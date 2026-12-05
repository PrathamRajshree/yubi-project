"""HTTP API (`/api/v1`). Reads only, except POST orders (same execution + compliance path as the
simulation) and the kill switch. No endpoint writes holdings or cash directly."""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

from portfoguard.agents.market import build_snapshot
from portfoguard.domain.types import Client, Limits, Mandate, OrderLine, Side
from portfoguard.execution.engine import IdempotencyConflict, submit_basket
from portfoguard.market.loader import generate_market, load_universe
from portfoguard.orchestrator.loop import (
    DEFAULT_COSTS,
    RunConfig,
    reap_orphaned_runs,
    run_simulation,
)
from portfoguard.orchestrator.report import client_metrics
from portfoguard.orchestrator.scenarios import SCENARIOS, SHOCK_PERIOD
from portfoguard.verify.verifier import verify_run

STATIC = Path(os.environ.get("PORTFOGUARD_STATIC", "/app/static"))


class _StrictIn(BaseModel):
    # Unknown fields are refused, not ignored: a client must not believe e.g. a "price" it
    # sent was honoured.
    model_config = ConfigDict(extra="forbid")


class LineIn(_StrictIn):
    instrument_id: str = Field(max_length=40)
    side: Side
    qty: int


class StressIn(_StrictIn):
    scenarios: list[str] = Field(max_length=6)
    seed: int = Field(42, ge=0, le=2**31)
    periods: int = Field(24, ge=SHOCK_PERIOD + 2, le=24)


class OrderIn(_StrictIn):
    client_id: str = Field(max_length=40)
    lines: list[LineIn] = Field(max_length=50)


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


def _rows(cur: Any) -> list[dict[str, Any]]:
    names = [d.name for d in cur.description]
    return [{n: _jsonable(v) for n, v in zip(names, r, strict=True)} for r in cur.fetchall()]


def _mandate(client_id: str, m: dict[str, Any]) -> Mandate:
    lim = m["limits"]
    return Mandate(
        client_id=client_id,
        version=m["version"],
        effective_period=m["effective_period"],
        risk_score=m["risk_score"],
        horizon_months=m["horizon_months"],
        allowed_classes=frozenset(m["allowed_classes"]),
        banned_sectors=frozenset(m["banned_sectors"]),
        limits=Limits(
            Decimal(lim["max_position"]),
            Decimal(lim["max_sector"]),
            {k: Decimal(v) for k, v in lim["class_caps"].items()},
            Decimal(lim["max_vol"]),
            Decimal(lim["max_turnover"]),
        ),
        target_class_weights={k: Decimal(v) for k, v in m["target_class_weights"].items()},
    )


def create_app(url: str, data_dir: Path | None = None) -> FastAPI:
    from portfoguard.cli import DATA

    data_dir = data_dir or DATA
    pool = ConnectionPool(url, min_size=1, max_size=8, open=True, kwargs={"autocommit": True})
    app = FastAPI(title="PortfoGuard", version="1")

    @contextmanager
    def db() -> Iterator[Any]:
        with pool.connection() as conn:
            yield conn

    def q(sql: str, *args: Any) -> list[dict[str, Any]]:
        with db() as conn, conn.cursor() as cur:
            cur.execute(sql, args)
            return _rows(cur)

    def run_or_404(run_id: uuid.UUID) -> dict[str, Any]:
        rows = q(
            "SELECT id, label, seed, periods, current_period, status, halted, run_hash,"
            " config, report FROM run WHERE id=%s",
            run_id,
        )
        if not rows:
            raise HTTPException(404, "run not found")
        return rows[0]

    @app.get("/health")
    def health() -> dict[str, str]:
        q("SELECT 1 AS ok")
        return {"status": "ok"}

    @app.get("/api/v1/runs")
    def runs() -> list[dict[str, Any]]:
        with db() as conn:
            reap_orphaned_runs(conn)  # a killed CLI run shows as failed, not running forever
        return q(
            "SELECT id, label, seed, periods, status, run_hash, config->>'allocator' AS"
            " allocator, config->'scenarios' AS scenarios FROM run WHERE label<>'test'"
            " ORDER BY ctid DESC LIMIT 100"
        )

    @app.get("/api/v1/runs/{run_id}")
    def run(run_id: uuid.UUID) -> dict[str, Any]:
        return run_or_404(run_id)

    @app.get("/api/v1/runs/{run_id}/summary")
    def summary(run_id: uuid.UUID) -> dict[str, Any]:
        r = run_or_404(run_id)
        aum = q(
            "SELECT period, sum(nav) AS nav, sum(bench_nav) AS bench_nav, sum(cash) AS cash"
            " FROM valuation WHERE run_id=%s GROUP BY period ORDER BY period",
            run_id,
        )
        breaches = q(
            "SELECT period, class, count(*) AS n FROM breach_event WHERE run_id=%s"
            " GROUP BY period, class ORDER BY period, class",
            run_id,
        )
        return {
            "run": {
                k: r[k] for k in ("id", "label", "seed", "periods", "status", "run_hash", "halted")
            },
            "report": r["report"],
            "aum": aum,
            "breaches_by_period": breaches,
        }

    @app.get("/api/v1/runs/{run_id}/portfolios")
    def portfolios(run_id: uuid.UUID) -> list[dict[str, Any]]:
        run_or_404(run_id)
        with db() as conn:
            metrics = client_metrics(conn, run_id, 0.06)
        base = q(
            "SELECT c.id AS client_id, c.name, c.capital, p.cash, p.version,"
            " (SELECT count(*) FROM breach_event b WHERE b.run_id=c.run_id AND"
            "  b.client_id=c.id AND b.class='PASSIVE') AS passive,"
            " (SELECT count(*) FROM breach_event b WHERE b.run_id=c.run_id AND"
            "  b.client_id=c.id AND b.class='UNCURED') AS uncured"
            " FROM client c JOIN portfolio p ON p.run_id=c.run_id AND p.client_id=c.id"
            " WHERE c.run_id=%s ORDER BY c.id",
            run_id,
        )
        return [b | metrics.get(b["client_id"], {}) for b in base]

    @app.get("/api/v1/runs/{run_id}/portfolios/{client_id}")
    def portfolio(run_id: uuid.UUID, client_id: str) -> dict[str, Any]:
        run_or_404(run_id)
        rows = q(
            "SELECT c.id AS client_id, c.name, c.capital, p.cash FROM client c JOIN"
            " portfolio p ON p.run_id=c.run_id AND p.client_id=c.id WHERE c.run_id=%s"
            " AND c.id=%s",
            run_id,
            client_id,
        )
        if not rows:
            raise HTTPException(404, "client not found")
        return rows[0] | {
            "mandates": q(
                "SELECT version, effective_period, mandate FROM mandate_version"
                " WHERE run_id=%s AND client_id=%s ORDER BY version",
                run_id,
                client_id,
            ),
            "holdings": q(
                "SELECT h.instrument_id, h.qty, i.asset_class, i.sector,"
                " i.risk_rating FROM holding h JOIN instrument i ON i.run_id=h.run_id"
                " AND i.id=h.instrument_id WHERE h.run_id=%s AND h.client_id=%s"
                " AND h.qty>0 ORDER BY h.instrument_id",
                run_id,
                client_id,
            ),
            "performance": q(
                "SELECT period, nav, cash, bench_nav FROM valuation WHERE"
                " run_id=%s AND client_id=%s ORDER BY period",
                run_id,
                client_id,
            ),
            "breaches": q(
                "SELECT period, class, rule_key, excess FROM breach_event WHERE"
                " run_id=%s AND client_id=%s ORDER BY period, class, rule_key",
                run_id,
                client_id,
            ),
            "decisions": q(
                "SELECT b.period, b.purpose, d.verdict, d.cure_mode, d.rule_results"
                " FROM basket b JOIN compliance_decision d ON d.basket_id=b.id"
                " WHERE b.run_id=%s AND b.client_id=%s ORDER BY b.period, b.purpose",
                run_id,
                client_id,
            ),
            "agent_messages": q(
                "SELECT period, day, seq, agent, kind, body FROM agent_message WHERE"
                " run_id=%s AND client_id=%s ORDER BY period, day, seq",
                run_id,
                client_id,
            ),
            "trades": q(
                "SELECT b.period, ol.instrument_id, ol.side, f.qty, f.price, f.notional,"
                " f.cost FROM fill f JOIN order_line ol ON ol.id=f.order_line_id JOIN"
                " basket b ON b.id=ol.basket_id WHERE b.run_id=%s AND b.client_id=%s"
                " ORDER BY b.period, ol.line_no",
                run_id,
                client_id,
            ),
        }

    @app.get("/api/v1/runs/{run_id}/rejections")
    def rejections(
        run_id: uuid.UUID, limit: int = Query(100, le=1000), offset: int = Query(0, ge=0)
    ) -> dict[str, Any]:
        run_or_404(run_id)
        items = q(
            "SELECT b.client_id, b.period, b.purpose, b.payload, d.rule_results FROM"
            " basket b JOIN compliance_decision d ON d.basket_id=b.id WHERE b.run_id=%s"
            " AND d.verdict='REJECT' ORDER BY b.period, b.client_id, b.purpose"
            " LIMIT %s OFFSET %s",
            run_id,
            limit,
            offset,
        )
        by_rule = q(
            "SELECT r->>'code' AS code, count(*) AS n FROM basket b JOIN"
            " compliance_decision d ON d.basket_id=b.id,"
            " jsonb_array_elements(d.rule_results) r WHERE b.run_id=%s AND"
            " d.verdict='REJECT' AND (r->>'passed')::boolean=false GROUP BY 1"
            " ORDER BY 2 DESC, 1",
            run_id,
        )
        return {"items": items, "by_rule": by_rule}

    @app.get("/api/v1/runs/{run_id}/breaches")
    def breaches(run_id: uuid.UUID, cls: str | None = None) -> list[dict[str, Any]]:
        run_or_404(run_id)
        return q(
            "SELECT client_id, period, class, rule_key, excess FROM breach_event WHERE"
            " run_id=%s AND (%s::text IS NULL OR class=%s) ORDER BY period, client_id"
            " LIMIT 2000",
            run_id,
            cls,
            cls,
        )

    @app.get("/api/v1/runs/{run_id}/audit/{client_id}")
    def audit(run_id: uuid.UUID, client_id: str) -> list[dict[str, Any]]:
        return q(
            "SELECT seq, payload, prev_hash, hash FROM audit_event WHERE run_id=%s AND"
            " client_id=%s ORDER BY seq",
            run_id,
            client_id,
        )

    def _world(r: dict[str, Any]) -> tuple[Any, Any]:
        cfg = r["config"]
        uni = load_universe(data_dir / cfg["instruments"])
        market = generate_market(uni, int(cfg["seed"]), int(r["periods"]))
        return uni, market

    @app.get("/api/v1/runs/{run_id}/verify")
    def verify(run_id: uuid.UUID) -> dict[str, Any]:
        r = run_or_404(run_id)
        if r["config"].get("prices") or r["config"].get("scenarios"):
            raise HTTPException(
                409, "re-verification needs the original price overlay; see the stored report"
            )
        uni, market = _world(r)
        clients: dict[str, Client] = {}
        for row in q(
            "SELECT client_id, version, effective_period, mandate FROM"
            " mandate_version WHERE run_id=%s ORDER BY client_id, version",
            run_id,
        ):
            m = _mandate(row["client_id"], row["mandate"])
            prev = clients.get(row["client_id"])
            mandates = (*prev.mandates, m) if prev else (m,)
            clients[row["client_id"]] = Client(row["client_id"], "", Decimal(1), mandates)
        with db() as conn:
            return verify_run(
                conn, run_id, market, clients, uni.instruments, int(r["periods"])
            ).as_dict()

    stress_lock = threading.Lock()

    @app.post("/api/v1/stress")
    def stress(body: StressIn) -> dict[str, Any]:
        """Run a scenario and its unstressed twin (same seed) through the normal engine."""
        unknown = set(body.scenarios) - set(SCENARIOS)
        if unknown or not body.scenarios:
            raise HTTPException(422, f"choose scenarios from {list(SCENARIOS)}")
        base_cfg = RunConfig(
            instruments=data_dir / "instruments.json",
            clients=data_dir / "clients.json",
            seed=body.seed,
            periods=body.periods,
            label="stress-base",
        )
        if not stress_lock.acquire(blocking=False):
            raise HTTPException(409, "a stress run is already in progress")
        try:
            base = run_simulation(base_cfg, url)
            hit = run_simulation(
                replace(base_cfg, scenarios=tuple(body.scenarios), label="stress"), url
            )
        finally:
            stress_lock.release()
        keep = ("run_id", "run_hash", "compliance", "activity", "portfolio_median")
        return {
            "base": {k: base[k] for k in keep},
            "stressed": {k: hit[k] for k in keep},
            "scenarios": body.scenarios,
            "shock_period": SHOCK_PERIOD,
        }

    @app.post("/api/v1/runs/{run_id}/halt")
    def halt(run_id: uuid.UUID) -> dict[str, bool]:
        run_or_404(run_id)
        with db() as conn:
            conn.execute("UPDATE run SET halted=true WHERE id=%s", (run_id,))
        return {"halted": True}

    @app.post("/api/v1/runs/{run_id}/resume")
    def resume(run_id: uuid.UUID) -> dict[str, bool]:
        run_or_404(run_id)
        with db() as conn:
            conn.execute("UPDATE run SET halted=false WHERE id=%s", (run_id,))
        return {"halted": False}

    @app.post("/api/v1/runs/{run_id}/orders")
    def order(
        run_id: uuid.UUID, body: OrderIn, idempotency_key: str = Header(..., max_length=80)
    ) -> dict[str, Any]:
        """Manual basket. Same kernel, same lock, same audit as the simulation."""
        r = run_or_404(run_id)
        if r["config"].get("prices") or r["config"].get("scenarios"):
            raise HTTPException(409, "manual orders are supported on generated-data runs only")
        rows = q(
            "SELECT mandate FROM mandate_version WHERE run_id=%s AND client_id=%s"
            " ORDER BY version DESC LIMIT 1",
            run_id,
            body.client_id,
        )
        if not rows:
            raise HTTPException(404, "client not found")
        uni, market = _world(r)
        period = int(r["current_period"])
        snap = build_snapshot(market, period)
        lines = [OrderLine(x.instrument_id, x.side, x.qty) for x in body.lines]
        try:
            with db() as conn:
                res = submit_basket(
                    conn,
                    run_id=run_id,
                    client_id=body.client_id,
                    period=period,
                    purpose=f"manual:{idempotency_key}",
                    lines=lines,
                    snapshot=snap,
                    mandate=_mandate(body.client_id, rows[0]["mandate"]),
                    instruments=uni.instruments,
                    costs=DEFAULT_COSTS,
                )
        except IdempotencyConflict as e:
            raise HTTPException(409, "idempotency key reused with a different payload") from e
        decision = q(
            "SELECT verdict, rule_results FROM compliance_decision WHERE basket_id=%s",
            res.basket_id,
        )
        return {
            "basket_id": str(res.basket_id),
            "approved": res.approved,
            "duplicate": res.duplicate,
            "failed_codes": list(res.failed_codes),
            "rule_results": decision[0]["rule_results"] if decision else [],
        }

    if STATIC.is_dir():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            return FileResponse(STATIC / "index.html")

    app.state.pool = pool
    return app
