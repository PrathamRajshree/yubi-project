"""Seeded client-book generator. Output is a plain clients.json, committed as data; the
simulation never calls this. Awkward cases (tiny capital, many bans, short horizon) are
injected deliberately so the sample book exercises edge conditions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np


def generate_clients(profiles_path: Path, n: int, seed: int) -> dict[str, Any]:
    cfg = json.loads(profiles_path.read_text())
    profiles = cfg["profiles"]
    horizons = cfg["horizons_months"]
    bannable = cfg["bannable_sectors"]
    optional = cfg["optional_classes"]
    rng = np.random.Generator(np.random.PCG64(seed))
    clients = []
    for i in range(n):
        p = profiles[int(rng.integers(len(profiles)))]
        horizon = int(horizons[int(rng.integers(len(horizons)))])
        n_bans = int(rng.integers(0, 3))
        bans = sorted(str(s) for s in rng.choice(bannable, size=n_bans, replace=False))
        allowed = sorted(c for c in p["class_caps"] if c not in optional or rng.random() < 0.7)
        capital = int(rng.integers(cfg["capital_min"], cfg["capital_max"]))
        # Deterministic awkward cases at fixed positions in the book.
        if n >= 10 and i == 3:
            capital = cfg["tiny_capital"]
        if n >= 10 and i == 7:
            bans = sorted(bannable)
        if n >= 10 and i == 11:
            horizon = 12
        targets = {k: v for k, v in p["targets"].items()}
        clients.append(
            {
                "id": f"C{i + 1:03d}",
                "name": f"Client {i + 1:03d} ({p['name']})",
                "capital": f"{capital}.00",
                "mandates": [
                    {
                        "version": 1,
                        "effective_period": 0,
                        "risk_score": p["risk_score"],
                        "horizon_months": horizon,
                        "allowed_classes": allowed,
                        "banned_sectors": bans,
                        "limits": {
                            "max_position": p["max_position"],
                            "max_sector": p["max_sector"],
                            "class_caps": p["class_caps"],
                            "max_vol": p["max_vol"],
                            "max_turnover": p["max_turnover"],
                        },
                        "target_class_weights": targets,
                    }
                ],
            }
        )
    return {"dataset": f"generated-n{n}-seed{seed}", "clients": clients}
