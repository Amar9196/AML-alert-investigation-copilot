"""Screening never changes the queue (Requirement 11.1).

For every alert's customer in data/sample, queue_rows output is identical
before and after media.screen runs for that customer.
"""

import json
from pathlib import Path

import pandas as pd

from tools import media
from app.logic import queue_rows

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "sample"


def _states(alerts: list[dict]) -> dict[str, dict]:
    """Deterministic mix of states covering every queue tier."""
    kinds = [
        ("investigated", "ESCALATE", 0.9, True),
        ("investigated", "ESCALATE", 0.7, False),
        ("investigated", "CLOSE", 0.6, True),
        None,  # new
        ("investigated", "CLOSE", 0.8, False),
        ("decided", "ESCALATE", 0.5, False),
    ]
    states = {}
    for i, alert in enumerate(alerts):
        kind = kinds[i % len(kinds)]
        if kind is None:
            continue
        status, rec, conf, review = kind
        states[alert["alert_id"]] = {
            "status": status,
            "result": {"recommendation": rec, "confidence": conf, "needs_review": review},
            "decision": None,
        }
    return states


def _override_rows(alerts: list[dict]) -> list[dict]:
    rules = sorted({a["rule"] for a in alerts})
    return [
        {"rule": rule, "decisions": 6 + i, "overrides": i % 4}
        for i, rule in enumerate(rules)
    ]


def _dump(rows: list[dict]) -> str:
    return json.dumps(rows, sort_keys=True)


def test_screening_never_changes_the_queue():
    alerts = pd.read_parquet(DATA_DIR / "alerts.parquet").to_dict("records")
    customers = pd.read_parquet(DATA_DIR / "customers.parquet")
    names = dict(zip(customers["customer_id"], customers["name"]))
    assert alerts

    states = _states(alerts)
    override_rows = _override_rows(alerts)
    corpus = media.load_corpus(media.DEFAULT_CORPUS_PATH)

    for customer_id in sorted({a["customer_id"] for a in alerts}):
        before_plain = _dump(queue_rows(alerts, states))
        before_nudged = _dump(queue_rows(alerts, states, override_rows=override_rows))

        media.screen(customer_id, names[customer_id], corpus)
        media.screen(customer_id, names[customer_id])  # default corpus path

        assert _dump(queue_rows(alerts, states)) == before_plain
        assert _dump(queue_rows(alerts, states, override_rows=override_rows)) == before_nudged
