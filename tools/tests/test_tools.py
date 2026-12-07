import json
from pathlib import Path

import pandas as pd
import pytest

import tools
from tools import constants as C
from tools import data as tdata

REPO = Path(__file__).resolve().parents[2]
CONFIG = {"backend": "local", "data_dir": "data/sample", "typology_dir": "typology"}

PRIMARY_SIGNAL = {
    "STRUCTURING": "sub_threshold_cash",
    "RAPID_MOVEMENT": "pass_through",
    "FAN_IN_OUT": ("fan_in", "fan_out"),
    "HIGH_RISK_GEO": "high_risk_country",
    "ROUND_TRIP": "round_amounts",
    "PROFILE_MISMATCH": "income_mismatch",
}


def call(action, **params):
    return tools.dispatch({"action": action, "params": params}, CONFIG)


@pytest.fixture(scope="module")
def alerts():
    return pd.read_parquet(REPO / "data" / "sample" / "alerts.parquet")


@pytest.fixture(scope="module")
def labels():
    # evaluation-only table; used here to know which alerts are injected
    return pd.read_parquet(REPO / "data" / "sample" / "labels.parquet").set_index("alert_id")


def assert_envelope(r, action):
    assert set(r) == {"ok", "action", "data", "error"}
    assert r["action"] == action
    if r["ok"]:
        assert r["error"] is None and r["data"] is not None
    else:
        assert r["data"] is None
        assert r["error"]["code"] in {"NOT_FOUND", "INVALID_REQUEST", "BACKEND_ERROR"}
        assert isinstance(r["error"]["message"], str)


def test_get_alert(alerts):
    r = call("get_alert", alert_id="ALT-0001")
    assert_envelope(r, "get_alert")
    assert r["ok"] and r["data"]["alert_id"] == "ALT-0001"
    assert set(r["data"]) == set(alerts.columns)
    json.dumps(r)  # JSON-serialisable


def test_get_customer(alerts):
    cid = alerts.iloc[0]["customer_id"]
    r = call("get_customer", customer_id=cid)
    assert_envelope(r, "get_customer")
    assert r["data"]["customer"]["customer_id"] == cid
    assert r["data"]["accounts"] and all(a["customer_id"] == cid for a in r["data"]["accounts"])
    json.dumps(r)


def test_get_transactions_window_lookback_and_order(alerts):
    a = alerts.iloc[0]
    r = call("get_transactions", customer_id=a.customer_id, window_start=a.window_start, window_end=a.window_end)
    assert_envelope(r, "get_transactions")
    txns = r["data"]["transactions"]
    assert txns and r["data"]["truncated"] is False
    stamps = [t["timestamp"] for t in txns]
    assert stamps == sorted(stamps, reverse=True)
    assert "customer_id" not in txns[0] and "ts" not in txns[0]
    narrow = call("get_transactions", customer_id=a.customer_id, window_start=a.window_start,
                  window_end=a.window_end, lookback_days=0)["data"]["transactions"]
    assert 0 < len(narrow) < len(txns)
    assert all(a.window_start <= t["timestamp"][:10] <= a.window_end for t in narrow)
    json.dumps(r)


def test_get_transactions_truncates(alerts, monkeypatch):
    monkeypatch.setattr(C, "MAX_TRANSACTIONS", 5)
    a = alerts.iloc[0]
    r = call("get_transactions", customer_id=a.customer_id, window_start=a.window_start, window_end=a.window_end)
    assert len(r["data"]["transactions"]) == 5 and r["data"]["truncated"] is True


def test_get_counterparties(alerts):
    a = alerts.iloc[0]
    r = call("get_counterparties", customer_id=a.customer_id, window_start=a.window_start, window_end=a.window_end)
    assert_envelope(r, "get_counterparties")
    d = r["data"]
    assert d["counterparties"] and d["edges"]
    ids = {c["counterparty_id"] for c in d["counterparties"]}
    for e in d["edges"]:
        assert e["counterparty_id"] in ids and e["direction"] in ("in", "out")
        assert e["txn_count"] == len(e["txn_ids"]) and e["total_amount"] > 0
    json.dumps(r)


def test_search_typologies():
    r = call("search_typologies", query="cash deposits just below the reporting threshold")
    assert_envelope(r, "search_typologies")
    hits = r["data"]["hits"]
    assert len(hits) == 3 and hits[0]["typology_id"] == "TYP-STRUCTURING"
    assert set(hits[0]) == {"typology_id", "title", "score", "excerpt"}
    assert hits[0]["score"] >= hits[1]["score"] >= hits[2]["score"]
    assert len(call("search_typologies", query="wire", top_k=1)["data"]["hits"]) == 1


@pytest.mark.parametrize("request_", [
    None, [], "x", {}, {"action": 5}, {"action": "nope"}, {"action": "get_alert"},
    {"action": "get_alert", "params": []}, {"action": "get_alert", "params": {"alert_id": 7}},
])
def test_dispatch_never_raises_on_garbage(request_):
    r = tools.dispatch(request_, CONFIG)
    assert r["ok"] is False and r["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize("action,params", [
    ("get_alert", {"alert_id": "ALT-0001; DROP"}),
    ("get_alert", {"alert_id": "ALT-0001", "extra": 1}),
    ("get_customer", {"customer_id": "bad"}),
    ("get_transactions", {"customer_id": "CUST-0001", "window_start": "2026-13-01", "window_end": "2026-07-01"}),
    ("get_transactions", {"customer_id": "CUST-0001", "window_start": "2026-08-01", "window_end": "2026-07-01"}),
    ("get_transactions", {"customer_id": "CUST-0001", "window_start": "2026-07-01"}),
    ("get_transactions", {"customer_id": "CUST-0001", "window_start": "2026-07-01", "window_end": "2026-07-30",
                          "lookback_days": -1}),
    ("compute_signals", {"alert_id": "ALT-0001", "lookback_days": "90"}),
    ("search_typologies", {"query": ""}),
    ("search_typologies", {"query": "x", "top_k": 0}),
])
def test_invalid_requests(action, params):
    r = call(action, **params)
    assert_envelope(r, action)
    assert r["ok"] is False and r["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize("action,params", [
    ("get_alert", {"alert_id": "ALT-9999"}),
    ("get_customer", {"customer_id": "CUST-9999"}),
    ("compute_signals", {"alert_id": "ALT-9999"}),
    ("get_transactions", {"customer_id": "CUST-9999", "window_start": "2026-07-01", "window_end": "2026-07-30"}),
    ("get_counterparties", {"customer_id": "CUST-9999", "window_start": "2026-07-01", "window_end": "2026-07-30"}),
])
def test_not_found(action, params):
    r = call(action, **params)
    assert_envelope(r, action)
    assert r["ok"] is False and r["error"]["code"] == "NOT_FOUND"
    assert "9999" not in r["error"]["message"]


def test_backend_error_is_wrapped(tmp_path):
    r = tools.dispatch({"action": "get_alert", "params": {"alert_id": "ALT-0001"}},
                       {"backend": "local", "data_dir": str(tmp_path / "missing")})
    assert r["ok"] is False and r["error"]["code"] == "BACKEND_ERROR"
    assert str(tmp_path) not in r["error"]["message"]


def test_every_signal_fires_on_its_injected_alerts(alerts, labels):
    fired_ever = set()
    for a in alerts.itertuples():
        lab = labels.loc[a.alert_id]
        r = call("compute_signals", alert_id=a.alert_id)
        assert_envelope(r, "compute_signals")
        names = {s["signal"] for s in r["data"]["signals"]}
        fired_ever |= names
        if lab.is_suspicious:
            expected = PRIMARY_SIGNAL[a.rule]
            expected = (expected,) if isinstance(expected, str) else expected
            assert names & set(expected), (a.alert_id, a.rule, names)
    assert fired_ever == set(C.SIGNAL_NAMES)


def test_false_positives_also_trip_their_rule(alerts, labels):
    benign = [a for a in alerts.itertuples() if not labels.loc[a.alert_id].is_suspicious]
    assert len(benign) == 36
    hits = 0
    for a in benign:
        names = {s["signal"] for s in call("compute_signals", alert_id=a.alert_id)["data"]["signals"]}
        expected = PRIMARY_SIGNAL[a.rule]
        expected = (expected,) if isinstance(expected, str) else expected
        hits += bool(names & set(expected))
    assert hits >= 30


def test_signal_objects_are_well_formed(alerts):
    txn_ids = set(pd.read_parquet(REPO / "data" / "sample" / "transactions.parquet")["txn_id"])
    names = set(pd.read_parquet(REPO / "data" / "sample" / "customers.parquet")["name"])
    for a in alerts.head(30).itertuples():
        for s in call("compute_signals", alert_id=a.alert_id)["data"]["signals"]:
            assert set(s) == {"signal", "severity", "value", "threshold", "description", "record_ids"}
            assert s["signal"] in C.SIGNAL_NAMES and s["severity"] in ("low", "medium", "high")
            assert s["record_ids"] and set(s["record_ids"]) <= txn_ids
            assert s["value"] >= s["threshold"]
            assert not any(n in s["description"] for n in names)
            assert s["description"].endswith(".") and "\n" not in s["description"]


def test_each_typologys_signals_rank_that_typology_first(alerts, labels):
    for a in alerts.itertuples():
        if not labels.loc[a.alert_id].is_suspicious:
            continue
        sigs = call("compute_signals", alert_id=a.alert_id)["data"]["signals"]
        query = " ".join(s["signal"] for s in sigs)
        hits = call("search_typologies", query=query, top_k=1)["data"]["hits"]
        assert hits[0]["typology_id"] == f"TYP-{a.rule}", (a.alert_id, query, hits[0]["typology_id"])


def test_responses_validate_against_schema_when_present():
    jsonschema = pytest.importorskip("jsonschema")
    path = REPO / "contracts" / "schemas" / "tool_response.json"
    if not path.exists():
        pytest.skip("contracts/schemas/tool_response.json not available")
    validator = jsonschema.Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))
    for action, params in [("get_alert", {"alert_id": "ALT-0001"}), ("get_alert", {"alert_id": "ALT-9999"}),
                           ("compute_signals", {"alert_id": "ALT-0002"})]:
        validator.validate(call(action, **params))


def test_data_cache_is_reused():
    tdata.clear_cache()
    a = tdata.load_tables(CONFIG)
    b = tdata.load_tables(CONFIG)
    assert a is b
    assert "labels" not in a
