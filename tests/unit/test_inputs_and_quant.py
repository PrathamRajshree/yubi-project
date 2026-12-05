"""Input validation, money rounding, quant helpers."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from helpers import DATA
from portfoguard.domain.money import floor_units, money, price_from_float
from portfoguard.market.loader import InputError, load_clients, load_universe
from portfoguard.quant import stats
from portfoguard.quant.factor_model import simulate_prices


def test_money_rounding_is_half_even() -> None:
    assert money(Decimal("0.125")) == Decimal("0.12")
    assert money(Decimal("0.135")) == Decimal("0.14")
    assert price_from_float(0.1 + 0.2) == Decimal("0.3000")
    assert floor_units(Decimal("999.99"), Decimal("10")) == 99
    with pytest.raises(ValueError):
        floor_units(Decimal(1), Decimal(0))


def test_generator_is_seed_deterministic() -> None:
    uni = load_universe(DATA / "instruments.json")
    a, sa = simulate_prices(uni.factors, uni.assets, 500, 11)
    b, sb = simulate_prices(uni.factors, uni.assets, 500, 11)
    c, _ = simulate_prices(uni.factors, uni.assets, 500, 12)
    assert np.array_equal(a, b) and np.array_equal(sa, sb)
    assert not np.array_equal(a, c)
    assert np.isfinite(a).all() and (a > 0).all()


def test_covariance_is_psd_and_metrics_match_hand_calcs() -> None:
    uni = load_universe(DATA / "instruments.json")
    p, _ = simulate_prices(uni.factors, uni.assets, 400, 5)
    cov = stats.shrunk_covariance(p)
    assert np.allclose(cov, cov.T) and np.linalg.eigvalsh(cov).min() > 0
    assert stats.max_drawdown([100, 120, 90, 130]) == pytest.approx(-0.25)
    assert stats.tracking_error([0.01, 0.02], [0.01, 0.02]) == 0
    r = [0.01, -0.01, 0.02, 0.0]
    assert stats.annualised_vol(r) == pytest.approx(np.std(r, ddof=1) * 12**0.5)


def _write(tmp: Path, name: str, obj: object) -> Path:
    p = tmp / name
    p.write_text(json.dumps(obj))
    return p


def test_malformed_inputs_rejected_with_message(tmp_path: Path) -> None:
    uni = json.loads((DATA / "instruments.json").read_text())
    bad = json.loads(json.dumps(uni))
    bad["instruments"][0]["risk_rating"] = 9
    with pytest.raises(InputError, match="validation error"):
        load_universe(_write(tmp_path, "u.json", bad))
    dup = json.loads(json.dumps(uni))
    dup["instruments"].append(dup["instruments"][0])
    with pytest.raises(InputError, match="duplicate instrument"):
        load_universe(_write(tmp_path, "d.json", dup))
    (tmp_path / "x.json").write_text("{not json")
    with pytest.raises(InputError, match="not valid JSON"):
        load_universe(tmp_path / "x.json")
    with pytest.raises(InputError, match="not found"):
        load_universe(tmp_path / "missing.json")

    good = load_universe(DATA / "instruments.json")
    book = json.loads((DATA / "clients.json").read_text())
    cases: list[tuple[str, str, object, str]] = [
        ("target_class_weights", "cash", "0.99", "sum to"),
        ("", "capital", "-5.00", "validation error"),
        ("allowed_classes", "", "crypto", "unknown classes"),
        ("limits", "max_position", "1.5", "validation error"),
    ]
    for section, key, value, msg in cases:
        b = json.loads(json.dumps(book))
        client = b["clients"][0]
        if not section:
            client[key] = value
        elif not key:
            client["mandates"][0][section].append(value)
        else:
            client["mandates"][0][section][key] = value
        with pytest.raises(InputError, match=msg):
            load_clients(_write(tmp_path, "c.json", b), good)


def test_sample_book_has_awkward_clients() -> None:
    uni = load_universe(DATA / "instruments.json")
    clients = load_clients(DATA / "clients.json", uni)
    assert len(clients) == 50
    assert min(c.capital for c in clients) <= Decimal(50_000)
    assert any(c.mandates[0].horizon_months <= 12 for c in clients)
    assert max(len(c.mandates[0].banned_sectors) for c in clients) >= 4
