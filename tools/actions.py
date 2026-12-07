"""Tool actions. Each takes validated params and a config and returns the `data` part of the response.

Raise NotFound for missing records; dispatch() turns that into a NOT_FOUND response.
"""
from __future__ import annotations

import pandas as pd

from tools import constants as C
from tools import data, media, signals, typology_search


class NotFound(Exception):
    pass


def _alert_row(tables, alert_id: str) -> dict:
    df = tables["alerts"]
    rows = df[df["alert_id"] == alert_id]
    if rows.empty:
        raise NotFound("alert not found")
    return data.clean_records(rows)[0]


def _customer_row(tables, customer_id: str) -> dict:
    df = tables["customers"]
    rows = df[df["customer_id"] == customer_id]
    if rows.empty:
        raise NotFound("customer not found")
    return data.clean_records(rows)[0]


def _window_txns(tables, customer_id: str, window_start: str, window_end: str, lookback_days: int) -> pd.DataFrame:
    _customer_row(tables, customer_id)
    start = pd.Timestamp(window_start, tz="UTC") - pd.Timedelta(days=lookback_days)
    end = pd.Timestamp(window_end, tz="UTC") + pd.Timedelta(days=1)
    t = tables["transactions"]
    d = t[(t["customer_id"] == customer_id) & (t["ts"] >= start) & (t["ts"] < end)]
    return d.sort_values(["ts", "txn_id"], ascending=False)


def _public(df: pd.DataFrame) -> list[dict]:
    return data.clean_records(df.drop(columns=["ts", "customer_id"]))


def get_alert(params: dict, config: dict) -> dict:
    return _alert_row(data.load_tables(config), params["alert_id"])


def get_customer(params: dict, config: dict) -> dict:
    tables = data.load_tables(config)
    customer = _customer_row(tables, params["customer_id"])
    acc = tables["accounts"]
    accounts = data.clean_records(acc[acc["customer_id"] == params["customer_id"]].sort_values("account_id"))
    return {"customer": customer, "accounts": accounts}


def get_transactions(params: dict, config: dict) -> dict:
    tables = data.load_tables(config)
    d = _window_txns(tables, params["customer_id"], params["window_start"], params["window_end"], params["lookback_days"])
    truncated = len(d) > C.MAX_TRANSACTIONS
    return {"transactions": _public(d.head(C.MAX_TRANSACTIONS)), "truncated": truncated}


def get_counterparties(params: dict, config: dict) -> dict:
    tables = data.load_tables(config)
    d = _window_txns(tables, params["customer_id"], params["window_start"], params["window_end"], params["lookback_days"])
    d = d[d["counterparty_id"].notna()]
    edges = []
    for (cp, direction), g in d.groupby(["counterparty_id", "direction"], sort=True):
        edges.append({
            "counterparty_id": cp,
            "direction": direction,
            "txn_count": int(len(g)),
            "total_amount": round(float(g["amount"].sum()), 2),
            "txn_ids": g.sort_values("ts")["txn_id"].tolist(),
        })
    cps = tables["counterparties"]
    ids = sorted(d["counterparty_id"].unique())
    return {"counterparties": data.clean_records(cps[cps["counterparty_id"].isin(ids)].sort_values("counterparty_id")),
            "edges": edges}


def compute_signals(params: dict, config: dict) -> dict:
    tables = data.load_tables(config)
    alert = _alert_row(tables, params["alert_id"])
    customer = _customer_row(tables, alert["customer_id"])
    ctx = signals.Context(customer, tables["transactions"], alert["window_start"], alert["window_end"],
                          params["lookback_days"])
    result = signals.compute_all(ctx)
    if config.get("media_screening"):
        matches = _screen_alert(tables, alert, customer, params["lookback_days"],
                                params.get("dispositions") or [], config)
        extra = media.adverse_media_signal(matches)
        if extra is not None:
            result = [*result, extra]
    return {"signals": result}


def screen_media(params: dict, config: dict) -> dict:
    """Screen the alert's customer and its non-internal counterparties against the media corpus."""
    tables = data.load_tables(config)
    alert = _alert_row(tables, params["alert_id"])
    customer = _customer_row(tables, alert["customer_id"])
    matches = _screen_alert(tables, alert, customer, params["lookback_days"],
                            params.get("dispositions") or [], config)
    return {"matches": matches, "summary": media.summarize(matches)}


def _screen_alert(tables, alert: dict, customer: dict, lookback_days: int, dispositions: list,
                  config: dict) -> list[dict]:
    parties = [{"kind": "customer", "id": customer["customer_id"], "name": customer.get("name") or "",
                "country": customer.get("country")}]
    d = _window_txns(tables, customer["customer_id"], alert["window_start"], alert["window_end"],
                     lookback_days)
    ids = sorted(d["counterparty_id"].dropna().unique())
    cps = tables["counterparties"]
    cps = cps[cps["counterparty_id"].isin(ids) & (cps["is_internal"] == False)]  # noqa: E712
    for row in data.clean_records(cps.sort_values("counterparty_id")):
        parties.append({"kind": "counterparty", "id": row["counterparty_id"],
                        "name": row.get("name") or "", "country": row.get("country")})
    corpus = media.load_corpus(data.media_directory(config) / media.CORPUS_FILE)
    matches = media.screen_parties(parties, corpus)
    return media.apply_dispositions(matches, dispositions)


def search_typologies(params: dict, config: dict) -> dict:
    directory = data.typology_directory(config)
    return {"hits": typology_search.search(directory, params["query"], params["top_k"])}
