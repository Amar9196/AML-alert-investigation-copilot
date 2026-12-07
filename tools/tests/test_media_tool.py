"""Unit tests for the screen_media tool action and its stub route (offline)."""
import json
import shutil

import pytest

from agent.tool_client import StubTools, ToolError
from contracts import validate
from tools import data, dispatch

BASE = {"backend": "local", "data_dir": "data/sample", "media_dir": "media"}


def call(params, config=None):
    return dispatch({"action": "screen_media", "params": params}, config or BASE)


def pairs(resp):
    return {(m["party_kind"], m["party_id"], m["article_id"]) for m in resp["data"]["matches"]}


def names():
    """Customer and counterparty names of the sample data, for leak checks."""
    t = data.load_tables(BASE)
    return {n for n in list(t["customers"]["name"]) + list(t["counterparties"]["name"]) if n}


def test_customer_hit_and_counterparty_hit_for_alt_0003():
    r = call({"alert_id": "ALT-0003"})
    assert r["ok"] and r["error"] is None
    assert pairs(r) == {("customer", "CUST-0114", "MEDIA-0001"), ("counterparty", "CP-00002", "MEDIA-0007")}
    validate("ToolResponse", r)
    keys = {"article_id", "party_kind", "party_id", "match_type", "strength", "reason_code", "reason",
            "country_check", "source", "published", "category", "headline", "disposition"}
    assert all(set(m) == keys and m["disposition"] is None for m in r["data"]["matches"])
    assert r["data"]["summary"] == {"total": 2, "open": 2, "true_match": 0, "false_positive": 0,
                                    "strongest_match_type": "id", "strongest_strength": "strong"}


def test_counterparty_only_hit():
    r = call({"alert_id": "ALT-0007"})
    assert pairs(r) == {("counterparty", "CP-00001", "MEDIA-0006")}
    validate("ToolResponse", r)


def test_alert_without_hits_has_empty_summary():
    r = call({"alert_id": "ALT-0001"})
    assert r["ok"] and r["data"]["matches"] == []
    s = r["data"]["summary"]
    assert s["total"] == 0 and s["strongest_match_type"] is None and s["strongest_strength"] is None
    validate("ToolResponse", r)


def test_internal_counterparties_are_skipped(monkeypatch):
    real = data.load_tables(BASE)
    patched = dict(real)
    cps = real["counterparties"].copy()
    cps.loc[cps["counterparty_id"] == "CP-00002", "is_internal"] = True
    patched["counterparties"] = cps
    monkeypatch.setattr(data, "load_tables", lambda config: patched)
    r = call({"alert_id": "ALT-0003"})
    assert r["ok"]
    assert pairs(r) == {("customer", "CUST-0114", "MEDIA-0001")}


def test_dispositions_are_applied_and_summarized():
    refs = [{"party_id": "CP-00002", "article_id": "MEDIA-0007", "disposition": "false_positive"},
            {"party_id": "CUST-0114", "article_id": "MEDIA-0001", "disposition": "true_match"},
            {"party_id": "CP-00099", "article_id": "MEDIA-0001", "disposition": "true_match"}]
    r = call({"alert_id": "ALT-0003", "dispositions": refs})
    got = {m["party_id"]: m["disposition"] for m in r["data"]["matches"]}
    assert got == {"CUST-0114": "true_match", "CP-00002": "false_positive"}
    s = r["data"]["summary"]
    assert (s["total"], s["open"], s["true_match"], s["false_positive"]) == (2, 0, 1, 1)
    assert s["strongest_match_type"] is None


def test_lookback_param_accepted():
    assert call({"alert_id": "ALT-0003", "lookback_days": 0})["ok"]


def test_not_found_message_has_no_names():
    r = call({"alert_id": "ALT-9999"})
    assert not r["ok"] and r["error"]["code"] == "NOT_FOUND" and r["data"] is None
    assert not any(n in r["error"]["message"] for n in names())
    validate("ToolResponse", r)


@pytest.mark.parametrize("params", [
    {},
    {"alert_id": "bad"},
    {"alert_id": "ALT-0003", "extra": 1},
    {"alert_id": "ALT-0003", "lookback_days": "90"},
    {"alert_id": "ALT-0003", "lookback_days": 366},
    {"alert_id": "ALT-0003", "dispositions": "x"},
    {"alert_id": "ALT-0003", "dispositions": [{"party_id": "CP-00001"}]},
    {"alert_id": "ALT-0003", "dispositions": [{"party_id": "CP-00001", "article_id": "MEDIA-1", "disposition": "true_match"}]},
    {"alert_id": "ALT-0003", "dispositions": [{"party_id": "CP-00001", "article_id": "MEDIA-0001", "disposition": "maybe"}]},
    {"alert_id": "ALT-0003", "dispositions": [{"party_id": "CP-00001", "article_id": "MEDIA-0001",
                                               "disposition": "true_match", "reason": "x"}]},
    {"alert_id": "ALT-0003", "dispositions": [{"party_id": "CP-00001", "article_id": "MEDIA-0001",
                                               "disposition": "true_match"}] * 501},
])
def test_invalid_requests(params):
    r = call(params)
    assert not r["ok"] and r["error"]["code"] == "INVALID_REQUEST" and r["data"] is None
    assert not any(n in r["error"]["message"] for n in names())
    validate("ToolResponse", r)


def test_corrupt_corpus_gives_backend_error_with_type_only(tmp_path):
    secret = "Zebulon Quartermain"
    bad = {"synthetic": True, "disclaimer": "fictional", "articles": [
        {"article_id": "MEDIA-12", "headline": secret, "subject_names": [secret]}]}
    (tmp_path / "media_corpus.json").write_text(json.dumps(bad), encoding="utf-8")
    r = call({"alert_id": "ALT-0003"}, {**BASE, "media_dir": str(tmp_path)})
    assert not r["ok"] and r["error"]["code"] == "BACKEND_ERROR"
    assert r["error"]["message"] == "backend error (MediaCorpusError)"
    assert secret not in json.dumps(r)
    validate("ToolResponse", r)


def test_unreadable_corpus_gives_backend_error(tmp_path):
    (tmp_path / "media_corpus.json").write_text("{not json", encoding="utf-8")
    r = call({"alert_id": "ALT-0003"}, {**BASE, "media_dir": str(tmp_path)})
    assert not r["ok"] and r["error"]["code"] == "BACKEND_ERROR"
    assert r["error"]["message"].startswith("backend error (")


def test_missing_corpus_gives_backend_error(tmp_path):
    r = call({"alert_id": "ALT-0003"}, {**BASE, "media_dir": str(tmp_path / "nope")})
    assert not r["ok"] and r["error"]["code"] == "BACKEND_ERROR"


def test_corpus_copy_in_tmp_path_works(tmp_path):
    shutil.copy("media/media_corpus.json", tmp_path / "media_corpus.json")
    r = call({"alert_id": "ALT-0007"}, {**BASE, "media_dir": str(tmp_path)})
    assert r["ok"] and len(r["data"]["matches"]) == 1


# ---- stub route (agent/tool_client.py) ----------------------------------

def test_stub_answers_alt_0001_from_sample():
    data_ = StubTools().call("screen_media", {"alert_id": "ALT-0001"})
    validate("ScreenMediaData", data_)
    assert data_["matches"] and data_["summary"]["total"] == len(data_["matches"])


def test_stub_accepts_optional_params():
    out = StubTools().call("screen_media", {"alert_id": "ALT-0001", "lookback_days": 30, "dispositions": []})
    assert out["matches"]


def test_stub_not_found_for_other_alerts():
    with pytest.raises(ToolError) as e:
        StubTools().call("screen_media", {"alert_id": "ALT-0002"})
    assert e.value.code == "NOT_FOUND"
