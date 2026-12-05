"""Seeded multi-factor price generator with a two-state (calm/stress) Markov regime.

r_i,t = mu_i*dt + beta_i . f_t + eps_i,t ; factor covariance switches with the regime.
Each random stream gets its own SeedSequence child, so adding a stream never shifts another.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

TRADING_DAYS = 252
DT = 1.0 / TRADING_DAYS

FloatArray = NDArray[np.float64]


@dataclass(frozen=True)
class FactorSpec:
    vol_calm: FloatArray
    vol_stress: FloatArray
    corr_calm: FloatArray
    corr_stress: FloatArray
    p_calm_to_stress: float
    p_stress_to_calm: float


@dataclass(frozen=True)
class AssetSpec:
    drift: FloatArray  # (n,)
    idio_vol: FloatArray  # (n,)
    betas: FloatArray  # (n, k)


def _chol(vol: FloatArray, corr: FloatArray) -> FloatArray:
    cov = np.outer(vol, vol) * corr * DT
    return np.asarray(np.linalg.cholesky(cov), dtype=np.float64)


def simulate_prices(
    factors: FactorSpec, assets: AssetSpec, n_days: int, seed: int, start: float = 100.0
) -> tuple[FloatArray, NDArray[np.bool_]]:
    """Return (prices[n_days, n_assets], stress_regime[n_days])."""
    regime_ss, factor_ss, idio_ss = np.random.SeedSequence(seed).spawn(3)
    rg_regime = np.random.Generator(np.random.PCG64(regime_ss))
    rg_factor = np.random.Generator(np.random.PCG64(factor_ss))
    rg_idio = np.random.Generator(np.random.PCG64(idio_ss))

    u = rg_regime.random(n_days)
    stress = np.zeros(n_days, dtype=np.bool_)
    state = False
    for t in range(n_days):
        flip = factors.p_stress_to_calm if state else factors.p_calm_to_stress
        if u[t] < flip:
            state = not state
        stress[t] = state

    k = factors.vol_calm.shape[0]
    n = assets.drift.shape[0]
    z = rg_factor.standard_normal((n_days, k))
    l_calm = _chol(factors.vol_calm, factors.corr_calm)
    l_stress = _chol(factors.vol_stress, factors.corr_stress)
    f = np.where(stress[:, None], z @ l_stress.T, z @ l_calm.T)

    eps = rg_idio.standard_normal((n_days, n)) * (assets.idio_vol * np.sqrt(DT))
    # Ito correction keeps the expected simple return near the stated drift.
    total_var = (assets.betas @ np.diag(factors.vol_calm**2) @ assets.betas.T).diagonal()
    mu = (assets.drift - 0.5 * (total_var + assets.idio_vol**2)) * DT
    log_r = mu[None, :] + f @ assets.betas.T + eps
    log_r[0, :] = 0.0
    prices = np.asarray(start * np.exp(np.cumsum(log_r, axis=0)), dtype=np.float64)
    return prices, stress
