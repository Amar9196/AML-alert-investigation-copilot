"""Shared data contracts: JSON Schema, validation and hashing helpers.

The schema in contracts/schemas/contracts.schema.json is authoritative. See CONTRACTS.md.
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "contracts.schema.json"
SAMPLES_DIR = Path(__file__).resolve().parent / "samples"
GENESIS_HASH = "0" * 64


@lru_cache(maxsize=1)
def _schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def load_schema() -> dict:
    """Return the full contracts schema (a fresh copy; callers may modify it)."""
    return json.loads(json.dumps(_schema()))


@lru_cache(maxsize=None)
def _validator(name: str) -> Draft202012Validator:
    schema = _schema()
    if name not in schema["$defs"]:
        raise KeyError(f"Unknown contract: {name!r}")
    wrapper = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": f"#/$defs/{name}",
    }
    return Draft202012Validator(wrapper)


def validate(name: str, obj) -> None:
    """Validate obj against the $defs entry `name`. Raises jsonschema.ValidationError."""
    error = next(iter(sorted(_validator(name).iter_errors(obj), key=lambda e: list(map(str, e.path)))), None)
    if error is not None:
        raise error


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
