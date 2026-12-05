"""API integration tests: HTTP -> FastAPI -> PostgreSQL, against a real completed run."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from helpers import DATA
from portfoguard.api.app import create_app
from portfoguard.db.conn import database_url
from portfoguard.orchestrator.loop import RunConfig, run_simulation

CFG = RunConfig(
    instruments=DATA / "instruments.json",
    clients=DATA / "clients.json",
    seed=77,
    periods=4,
    label="api-test",
)


@pytest.fixture(scope="module")
def run_report() -> dict[str, Any]:
    return run_simulation(CFG)


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    app = create_app(database_url(), DATA)
    with TestClient(app) as c:
        yield c
    app.state.pool.close()


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_summary_matches_stored_report(client: TestClient, run_report: dict[str, Any]) -> None:
    rid = run_report["run_id"]
    body = client.get(f"/api/v1/runs/{rid}/summary").json()
    assert body["run"]["run_hash"] == run_report["run_hash"]
    assert body["report"]["compliance"]["trade_induced_breaches"] == 0
    assert len(body["aum"]) == CFG.periods + 1
    assert any(r["id"] == rid for r in client.get("/api/v1/runs").json())


def test_portfolios_and_detail(client: TestClient, run_report: dict[str, Any]) -> None:
    rid = run_report["run_id"]
    ports = client.get(f"/api/v1/runs/{rid}/portfolios").json()
    assert len(ports) == 50 and {"invested_ratio", "tracking_error"} <= set(ports[0])
    detail = client.get(f"/api/v1/runs/{rid}/portfolios/C001").json()
    assert detail["client_id"] == "C001"
    assert len(detail["performance"]) == CFG.periods + 1
    assert detail["mandates"] and isinstance(detail["holdings"], list)
    assert client.get(f"/api/v1/runs/{rid}/portfolios/NOPE").status_code == 404
    assert client.get("/api/v1/runs/00000000-0000-0000-0000-000000000000").status_code == 404


def test_verify_endpoint_recomputes_clean(client: TestClient, run_report: dict[str, Any]) -> None:
    v = client.get(f"/api/v1/runs/{run_report['run_id']}/verify").json()
    assert v["clean"] is True and v["trade_induced_breaches"] == 0 and v["baskets_checked"] > 0


def test_hostile_manual_order_rejected_and_idempotent(
    client: TestClient, run_report: dict[str, Any]
) -> None:
    rid = run_report["run_id"]
    hostile: dict[str, Any] = {
        "client_id": "C001",
        "lines": [{"instrument_id": "EQ-TECH-B", "side": "BUY", "qty": 10_000_000}],
    }
    r1 = client.post(
        f"/api/v1/runs/{rid}/orders", json=hostile, headers={"Idempotency-Key": "demo-1"}
    ).json()
    assert r1["approved"] is False and r1["failed_codes"]
    r2 = client.post(
        f"/api/v1/runs/{rid}/orders", json=hostile, headers={"Idempotency-Key": "demo-1"}
    ).json()
    assert r2["duplicate"] is True and r2["basket_id"] == r1["basket_id"]
    altered = {**hostile, "lines": [{**hostile["lines"][0], "qty": 1}]}
    r3 = client.post(
        f"/api/v1/runs/{rid}/orders", json=altered, headers={"Idempotency-Key": "demo-1"}
    )
    assert r3.status_code == 409
    rej = client.get(f"/api/v1/runs/{rid}/rejections").json()
    assert any(i["purpose"] == "manual:demo-1" for i in rej["items"])
    assert client.post(f"/api/v1/runs/{rid}/orders", json=hostile).status_code == 422


def test_unknown_fields_in_order_are_rejected(
    client: TestClient, run_report: dict[str, Any]
) -> None:
    """A field the API does not define (e.g. a client-chosen price) must not be silently ignored."""
    rid = run_report["run_id"]
    line = {"instrument_id": "BD-GOV-S", "side": "BUY", "qty": 1}
    for body in (
        {"client_id": "C002", "price": 0.01, "lines": [line]},
        {"client_id": "C002", "lines": [{**line, "price": 0.01}]},
    ):
        r = client.post(f"/api/v1/runs/{rid}/orders", json=body, headers={"Idempotency-Key": "x"})
        assert r.status_code == 422, r.text
        assert r.json()["detail"][0]["type"] == "extra_forbidden"
    r = client.post("/api/v1/stress", json={"scenarios": ["halt"], "periods": 10, "bogus": 1})
    assert r.status_code == 422, r.text


def test_benign_manual_order_and_kill_switch(
    client: TestClient, run_report: dict[str, Any]
) -> None:
    rid = run_report["run_id"]
    # Manual orders trade at period `periods`, after the last rebalance, so prices may have
    # pushed a holding past its cap; R16 then (correctly) refuses any buy that cures nothing.
    # The benign order is therefore a de-risking one: sell one unit of every holding.
    held = client.get(f"/api/v1/runs/{rid}/portfolios/C002").json()["holdings"]
    assert held
    lines = [{"instrument_id": h["instrument_id"], "side": "SELL", "qty": 1} for h in held]
    ok = {"client_id": "C002", "lines": lines}
    assert client.post(f"/api/v1/runs/{rid}/halt").json() == {"halted": True}
    halted = client.post(
        f"/api/v1/runs/{rid}/orders", json=ok, headers={"Idempotency-Key": "k-halt"}
    ).json()
    assert halted["failed_codes"] == ["R18_HALTED"]
    client.post(f"/api/v1/runs/{rid}/resume")
    res = client.post(
        f"/api/v1/runs/{rid}/orders", json=ok, headers={"Idempotency-Key": "k-ok"}
    ).json()
    assert res["approved"] is True, res
    view = client.get(f"/api/v1/runs/{rid}/portfolios/C002").json()
    assert {m["agent"] for m in view["agent_messages"]} <= {"risk", "allocation", "compliance"}
    assert view["agent_messages"]
    trades = client.get(f"/api/v1/runs/{rid}/portfolios/C002").json()["trades"]
    sold = {
        t["instrument_id"] for t in trades if t["period"] == CFG.periods and t["side"] == "SELL"
    }
    assert sold == {h["instrument_id"] for h in held}


def test_breaches_and_audit_endpoints(client: TestClient, run_report: dict[str, Any]) -> None:
    rid = run_report["run_id"]
    assert isinstance(client.get(f"/api/v1/runs/{rid}/breaches?cls=PASSIVE").json(), list)
    audit = client.get(f"/api/v1/runs/{rid}/audit/C003").json()
    assert audit[0]["seq"] == 0 and audit[0]["prev_hash"] == "0" * 64


def test_stress_endpoint_compares_scenario_with_base(client: TestClient) -> None:
    r = client.post(
        "/api/v1/stress", json={"scenarios": ["equity_crash"], "seed": 11, "periods": 12}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    for side in ("base", "stressed"):
        c = body[side]["compliance"]
        assert c["verifier_clean"] is True and c["trade_induced_breaches"] == 0
    assert body["base"]["run_hash"] != body["stressed"]["run_hash"]
    assert client.post("/api/v1/stress", json={"scenarios": ["nope"]}).status_code == 422


def test_scenario_run_refuses_manual_orders(client: TestClient) -> None:
    rep = run_simulation(replace(CFG, scenarios=("halt",), periods=2, label="api-scn"))
    r = client.post(
        f"/api/v1/runs/{rep['run_id']}/orders",
        json={"client_id": "C001", "lines": []},
        headers={"Idempotency-Key": "x"},
    )
    assert r.status_code == 409
