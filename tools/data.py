"""Table loading for the tools. Tables are read once and cached in memory.

backend "local": read parquet files from config["data_dir"].
backend "aws":   first download s3://<curated>/data/ into <cache_dir>/data, then read from there.
The labels table is never loaded here (evaluation only).
"""
from __future__ import annotations

import threading
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
TABLES = ("customers", "accounts", "counterparties", "transactions", "alerts")

_lock = threading.Lock()
_cache: dict[str, dict[str, pd.DataFrame]] = {}


def resolve_path(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else REPO_ROOT / p


def _download_prefix(config: dict, prefix: str, dest: Path, suffix: str) -> None:
    import boto3  # imported lazily so local use needs no AWS setup

    dest.mkdir(parents=True, exist_ok=True)
    bucket = config["buckets"]["curated"]
    s3 = boto3.client("s3", region_name=config.get("region"))
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            name = key.rsplit("/", 1)[-1]
            if not name.endswith(suffix) or name.startswith("labels"):
                continue
            s3.download_file(bucket, key, str(dest / name))


def data_directory(config: dict) -> Path:
    if config.get("backend", "local") == "aws":
        cache = resolve_path(config.get("cache_dir", ".cache")) / "data"
        if not all((cache / f"{t}.parquet").exists() for t in TABLES):
            _download_prefix(config, "data/", cache, ".parquet")
        return cache
    return resolve_path(config.get("data_dir", "data/sample"))


def typology_directory(config: dict) -> Path:
    if config.get("backend", "local") == "aws":
        cache = resolve_path(config.get("cache_dir", ".cache")) / "typology"
        if not list(cache.glob("TYP-*.md")):
            _download_prefix(config, "typology/", cache, ".md")
        return cache
    return resolve_path(config.get("typology_dir", "typology"))


def media_directory(config: dict) -> Path:
    if config.get("backend", "local") == "aws":
        cache = resolve_path(config.get("cache_dir", ".cache")) / "media"
        if not (cache / "media_corpus.json").exists():
            _download_prefix(config, "media/", cache, ".json")
        return cache
    return resolve_path(config.get("media_dir", "media"))


def _prepare(tables: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    txns = tables["transactions"].copy()
    txns["ts"] = pd.to_datetime(txns["timestamp"], utc=True)
    acc = tables["accounts"][["account_id", "customer_id"]]
    txns = txns.merge(acc, on="account_id", how="left")
    tables["transactions"] = txns
    return tables


def load_tables(config: dict) -> dict[str, pd.DataFrame]:
    directory = data_directory(config)
    key = str(directory)
    with _lock:
        if key not in _cache:
            loaded = {t: pd.read_parquet(directory / f"{t}.parquet") for t in TABLES}
            _cache[key] = _prepare(loaded)
        return _cache[key]


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def clean_records(df: pd.DataFrame) -> list[dict]:
    """DataFrame -> list of JSON-friendly dicts (NaN/NaT become None, numpy types become Python)."""
    out = []
    for rec in df.to_dict("records"):
        row = {}
        for k, v in rec.items():
            if v is None or (not isinstance(v, (list, dict)) and pd.isna(v)):
                row[k] = None
            elif hasattr(v, "item"):
                row[k] = v.item()
            else:
                row[k] = v
        out.append(row)
    return out
