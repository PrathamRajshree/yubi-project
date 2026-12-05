"""Canonical JSON and deterministic identifiers (no uuid4, no wall clock)."""

from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

NAMESPACE = uuid.UUID("6f1d2b1e-3c4a-5b6d-8e9f-0a1b2c3d4e5f")
GENESIS = "0" * 64


def _default(o: object) -> str:
    if isinstance(o, Decimal):
        return str(o)
    raise TypeError(f"not serialisable: {type(o).__name__}")


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_default)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def chain_hash(prev_hash: str, payload: str) -> str:
    return sha256(prev_hash + payload)


def det_uuid(*parts: object) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, ":".join(str(p) for p in parts))
