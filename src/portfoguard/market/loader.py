"""Load and validate every external input. Nothing about clients or instruments is hardcoded:
a different instruments.json / clients.json / prices CSV changes the whole run."""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from portfoguard.domain.types import Client, Instrument, Limits, Mandate
from portfoguard.quant.factor_model import AssetSpec, FactorSpec, simulate_prices

WARMUP_DAYS = 252
DAYS_PER_PERIOD = 21

Weight = Annotated[Decimal, Field(ge=0, le=1)]


class InputError(ValueError):
    """Raised for any malformed input file; message names the file and the problem."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FactorsIn(_Strict):
    names: list[str] = Field(min_length=1)
    annual_vol_calm: list[float]
    annual_vol_stress: list[float]
    corr_calm: list[list[float]]
    corr_stress: list[list[float]]
    p_calm_to_stress: float = Field(ge=0, le=1)
    p_stress_to_calm: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _shapes(self) -> FactorsIn:
        k = len(self.names)
        for name in ("annual_vol_calm", "annual_vol_stress"):
            v = getattr(self, name)
            if len(v) != k or any(x < 0 for x in v):
                raise ValueError(f"{name} must have {k} non-negative entries")
        for name in ("corr_calm", "corr_stress"):
            m = np.asarray(getattr(self, name), dtype=float)
            if m.shape != (k, k) or not np.allclose(m, m.T):
                raise ValueError(f"{name} must be a symmetric {k}x{k} matrix")
            if np.linalg.eigvalsh(m).min() <= 0:
                raise ValueError(f"{name} must be positive definite")
        return self


class InstrumentIn(_Strict):
    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Z0-9-]+$")
    name: str
    asset_class: str = Field(min_length=1)
    sector: str = Field(min_length=1)
    issuer: str = Field(min_length=1)
    risk_rating: int = Field(ge=1, le=5)
    min_horizon_months: int = Field(ge=0, le=240)
    annual_drift: float = Field(ge=-1, le=1)
    idio_vol: float = Field(ge=0, le=3)
    betas: list[float]


class UniverseIn(_Strict):
    dataset: str
    factors: FactorsIn
    instruments: list[InstrumentIn] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> UniverseIn:
        ids = [i.id for i in self.instruments]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate instrument id")
        k = len(self.factors.names)
        for i in self.instruments:
            if len(i.betas) != k:
                raise ValueError(f"{i.id}: betas must have {k} entries")
        return self


class LimitsIn(_Strict):
    max_position: Weight
    max_sector: Weight
    class_caps: dict[str, Weight]
    max_vol: Decimal = Field(gt=0, le=2)
    max_turnover: Decimal = Field(gt=0, le=4)


class MandateIn(_Strict):
    version: int = Field(ge=1)
    effective_period: int = Field(ge=0)
    risk_score: int = Field(ge=1, le=5)
    horizon_months: int = Field(ge=1, le=600)
    allowed_classes: list[str]
    banned_sectors: list[str]
    limits: LimitsIn
    target_class_weights: dict[str, Weight]

    @field_validator("target_class_weights")
    @classmethod
    def _sums_to_one(cls, v: dict[str, Decimal]) -> dict[str, Decimal]:
        if sum(v.values(), Decimal(0)) != Decimal(1):
            raise ValueError("target_class_weights must sum to exactly 1")
        return v


class ClientIn(_Strict):
    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    name: str
    capital: Decimal = Field(gt=0, le=Decimal("1e12"), decimal_places=2)
    mandates: list[MandateIn] = Field(min_length=1)

    @model_validator(mode="after")
    def _versions(self) -> ClientIn:
        periods = [m.effective_period for m in self.mandates]
        if periods != sorted(periods) or periods[0] != 0:
            raise ValueError("mandates must be sorted by effective_period and start at 0")
        if len({m.version for m in self.mandates}) != len(self.mandates):
            raise ValueError("duplicate mandate version")
        return self


class ClientsIn(_Strict):
    dataset: str
    clients: list[ClientIn] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> ClientsIn:
        ids = [c.id for c in self.clients]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate client id")
        return self


@dataclass(frozen=True)
class Universe:
    dataset: str
    instruments: dict[str, Instrument]
    ids: tuple[str, ...]  # fixed column order for every array
    factors: FactorSpec
    assets: AssetSpec
    digest: str


@dataclass(frozen=True)
class MarketData:
    ids: tuple[str, ...]
    prices: np.ndarray  # (days, n) float; NaN = no valid price that day
    digest: str

    @property
    def n_days(self) -> int:
        return int(self.prices.shape[0])


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parse(path: Path, model: type[BaseModel]) -> tuple[BaseModel, bytes]:
    try:
        raw = path.read_bytes()
        return model.model_validate(json.loads(raw)), raw
    except FileNotFoundError as e:
        raise InputError(f"{path}: file not found") from e
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise InputError(f"{path}: not valid JSON ({e})") from e
    except ValidationError as e:
        raise InputError(f"{path}: {e.error_count()} validation error(s)\n{e}") from e


def load_universe(path: Path) -> Universe:
    parsed, raw = _parse(path, UniverseIn)
    assert isinstance(parsed, UniverseIn)
    ins = sorted(parsed.instruments, key=lambda i: i.id)  # stable order regardless of file order
    f = parsed.factors
    return Universe(
        dataset=parsed.dataset,
        instruments={
            i.id: Instrument(
                i.id, i.name, i.asset_class, i.sector, i.issuer, i.risk_rating, i.min_horizon_months
            )
            for i in ins
        },
        ids=tuple(i.id for i in ins),
        factors=FactorSpec(
            np.asarray(f.annual_vol_calm),
            np.asarray(f.annual_vol_stress),
            np.asarray(f.corr_calm),
            np.asarray(f.corr_stress),
            f.p_calm_to_stress,
            f.p_stress_to_calm,
        ),
        assets=AssetSpec(
            np.asarray([i.annual_drift for i in ins]),
            np.asarray([i.idio_vol for i in ins]),
            np.asarray([i.betas for i in ins]),
        ),
        digest=_digest(raw),
    )


def load_clients(path: Path, universe: Universe) -> tuple[Client, ...]:
    parsed, _ = _parse(path, ClientsIn)
    assert isinstance(parsed, ClientsIn)
    classes = {i.asset_class for i in universe.instruments.values()}
    out = []
    for c in sorted(parsed.clients, key=lambda c: c.id):
        mandates = []
        for m in c.mandates:
            unknown = (set(m.allowed_classes) | set(m.limits.class_caps)) - classes
            if unknown:
                raise InputError(f"{path}: client {c.id} references unknown classes {unknown}")
            mandates.append(
                Mandate(
                    client_id=c.id,
                    version=m.version,
                    effective_period=m.effective_period,
                    risk_score=m.risk_score,
                    horizon_months=m.horizon_months,
                    allowed_classes=frozenset(m.allowed_classes),
                    banned_sectors=frozenset(m.banned_sectors),
                    limits=Limits(
                        m.limits.max_position,
                        m.limits.max_sector,
                        dict(m.limits.class_caps),
                        m.limits.max_vol,
                        m.limits.max_turnover,
                    ),
                    target_class_weights=dict(m.target_class_weights),
                )
            )
        out.append(Client(c.id, c.name, c.capital, tuple(mandates)))
    return tuple(out)


def required_days(periods: int) -> int:
    return WARMUP_DAYS + periods * DAYS_PER_PERIOD + 1


def generate_market(universe: Universe, seed: int, periods: int) -> MarketData:
    prices, _ = simulate_prices(universe.factors, universe.assets, required_days(periods), seed)
    digest = _digest(f"gen:{universe.digest}:{seed}:{periods}".encode())
    return MarketData(universe.ids, prices, digest)


@dataclass(frozen=True)
class PriceQuality:
    """Thresholds for external price files. A failing close becomes NaN (untradable that day,
    excluded from marks), never an error, so one bad feed cannot stop a run.

    stale_days: after this many identical consecutive closes, further repeats are stale.
    max_log_jump: |ln(close / last accepted close)| above this is implausible (0.9 is about
    x2.46 or /2.46 in one day). Defaults leave every stress scenario untouched (tested): the
    largest scenario move is the x1.6 single-name gap, |ln| = 0.47.
    """

    stale_days: int = 5
    max_log_jump: float = 0.9

    def __post_init__(self) -> None:
        if self.stale_days < 1 or not (np.isfinite(self.max_log_jump) and self.max_log_jump > 0):
            raise InputError(f"invalid price-quality thresholds {self}")


def apply_price_quality(prices: np.ndarray, q: PriceQuality) -> np.ndarray:
    """Return a copy with stale and implausible closes set to NaN.

    Each column is judged against its last *accepted* close, so a one-day spike is dropped and
    the next normal day is kept. A permanent level shift beyond the threshold keeps the
    instrument untradable: fail closed, a human must check the feed.
    """
    out = prices.copy()
    lim = q.max_log_jump
    for j in range(out.shape[1]):
        last = np.nan
        run = 0  # identical consecutive closes seen so far, including the accepted one
        for t in range(out.shape[0]):
            v = out[t, j]
            if not (np.isfinite(v) and v > 0):
                continue
            if np.isfinite(last):
                if v == last:
                    run += 1
                    if run > q.stale_days:
                        out[t, j] = np.nan
                    continue
                if abs(np.log(v / last)) > lim:
                    out[t, j] = np.nan
                    continue
            last, run = v, 1
    return out


def load_prices_csv(
    path: Path, universe: Universe, periods: int, quality: PriceQuality | None = None
) -> MarketData:
    """CSV columns: day,instrument_id,close. Missing, zero, negative or non-numeric closes
    become NaN (untradable that day), never a silent fill; so do stale and implausible closes
    (PriceQuality). A duplicate (instrument, day) row rejects the whole file."""
    n_days = required_days(periods)
    col = {iid: j for j, iid in enumerate(universe.ids)}
    prices = np.full((n_days, len(universe.ids)), np.nan)
    seen: set[tuple[int, str]] = set()
    try:
        raw = path.read_bytes()
        rows = csv.DictReader(raw.decode().splitlines())
        if rows.fieldnames is None or set(rows.fieldnames) != {"day", "instrument_id", "close"}:
            raise InputError(f"{path}: header must be day,instrument_id,close")
        for n, row in enumerate(rows, start=2):
            iid = row["instrument_id"]
            if iid not in col:
                raise InputError(f"{path}:{n}: unknown instrument {iid!r}")
            day = int(row["day"])
            if (day, iid) in seen:
                raise InputError(f"{path}:{n}: duplicate row for {iid!r} on day {day}")
            seen.add((day, iid))
            if not 0 <= day < n_days:
                continue
            try:
                close = float(row["close"])
            except ValueError:
                continue
            if np.isfinite(close) and close > 0:
                prices[day, col[iid]] = close
    except FileNotFoundError as e:
        raise InputError(f"{path}: file not found") from e
    except (ValueError, UnicodeDecodeError) as e:
        raise InputError(f"{path}: {e}") from e
    q = quality or PriceQuality()
    prices = apply_price_quality(prices, q)
    # The thresholds change which closes are usable, so they are part of the data identity.
    return MarketData(universe.ids, prices, _digest(raw + repr(q).encode()))
