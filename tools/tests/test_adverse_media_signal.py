"""Unit tests for the adverse_media signal (offline)."""
import json
from pathlib import Path

import pandas as pd
import pytest

import tools
from contracts import validate
from tools import data, media
from tools.constants import MAX_RECORD_IDS

REPO = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((REPO / "tools" / "tests" / "golden" / "signals_v1.json").read_text())
BASE = {"backend": "local", "data_dir": "data/sample", "typology_dir": "typology", "media_dir": "media"}
ON = {**BASE, "media_screening": True}
OFF = {**BASE, "media_screening": False}


def signals(alert_id, config, **params):
    r = tools.dispatch({"action": "compute_signals", "params": {"alert_id": alert_id, **params}}, config)
    assert r["ok"], r["error"]
    return r["data"]["signals"]


def media_signal(alert_id, config, **params):
    found = [s for s in signals(alert_id, config, **params) if s["signal"] == "adverse_media"]
    return found[0] if found else None


def hit(strength="strong", category="fraud", match_type="exact", disposition=None,
        article_id="MEDIA-0001", party_id="CUST-0001"):
    return {"article_id": article_id, "party_id": party_id, "party_kind": "customer",
            "match_type": match_type, "strength": strength, "category": category,
            "disposition": disposition}


@pytest.mark.parametrize("strength,category,expected", [
    ("strong", "sanctions", "high"),
    ("strong", "money_laundering", "high"),
    ("strong", "terrorism_financing", "high"),
    ("strong", "fraud", "medium"),
    ("moderate", "sanctions", "medium"),
    ("moderate", "fraud", "low"),
    ("weak", "sanctions", "low"),
    ("weak", "fraud", "low"),
])
def test_severity_table(strength, category, expected):
    assert media.hit_severity(hit(strength=strength, category=category)) == expected


def test_signal_severity_is_maximum_of_hits():
    sig = media.adverse_media_signal([hit("weak", "fraud", article_id="MEDIA-0001"),
                                      hit("strong", "sanctions", article_id="MEDIA-0002")])
    assert sig["severity"] == "high"


def test_false_positive_hits_excluded():
    sig = media.adverse_media_signal([
        hit("strong", "sanctions", disposition="false_positive", article_id="MEDIA-0001"),
        hit("weak", "fraud", disposition="true_match", article_id="MEDIA-0002")])
    assert sig["value"] == 1 and sig["severity"] == "low" and sig["record_ids"] == ["MEDIA-0002"]


def test_all_false_positive_or_empty_gives_none():
    assert media.adverse_media_signal([]) is None
    assert media.adverse_media_signal([hit(disposition="false_positive")]) is None


def test_record_ids_sorted_unique_and_capped():
    many = [hit(article_id=f"MEDIA-{i:04d}") for i in range(MAX_RECORD_IDS + 5)]
    many.append(hit(article_id="MEDIA-0000"))
    ids = media.adverse_media_signal(many)["record_ids"]
    assert ids == sorted(set(ids)) and len(ids) == MAX_RECORD_IDS
    assert all(i.startswith("MEDIA-") for i in ids)


def test_alt_0003_has_signal_with_article_ids_only_and_no_names():
    sig = media_signal("ALT-0003", ON)
    assert sig is not None
    assert sig["record_ids"] == ["MEDIA-0001", "MEDIA-0007"]
    assert isinstance(sig["value"], (int, float)) and not isinstance(sig["value"], str)
    tables = data.load_tables(BASE)
    names = {n for n in list(tables["customers"]["name"]) + list(tables["counterparties"]["name"]) if n}
    text = sig["description"] + json.dumps(sig["value"])
    assert not any(n in text for n in names)
    assert "CUST-0114" in sig["description"] and "CP-00002" in sig["description"]
    validate("Signal", sig)


def test_alert_without_hits_has_no_signal():
    alerts = pd.read_parquet(REPO / "data" / "sample" / "alerts.parquet")
    quiet = [a for a in alerts["alert_id"] if media_signal(a, ON) is None]
    assert quiet and "ALT-0003" not in quiet


def test_dispositions_remove_false_positive_and_keep_true_match():
    fp = [{"party_id": "CUST-0114", "article_id": "MEDIA-0001", "disposition": "false_positive"}]
    sig = media_signal("ALT-0003", ON, dispositions=fp)
    assert sig["record_ids"] == ["MEDIA-0007"] and sig["value"] == 1
    tm = [{"party_id": "CUST-0114", "article_id": "MEDIA-0001", "disposition": "true_match"}]
    assert media_signal("ALT-0003", ON, dispositions=tm)["record_ids"] == ["MEDIA-0001", "MEDIA-0007"]


def test_all_false_positive_dispositions_emit_no_signal():
    refs = [{"party_id": "CUST-0114", "article_id": "MEDIA-0001", "disposition": "false_positive"},
            {"party_id": "CP-00002", "article_id": "MEDIA-0007", "disposition": "false_positive"}]
    assert media_signal("ALT-0003", ON, dispositions=refs) is None


@pytest.mark.parametrize("config", [OFF, BASE], ids=["flag_false", "flag_missing"])
def test_flag_off_matches_golden_for_all_alerts(config):
    assert len(GOLDEN) == 60
    for alert_id, expected in GOLDEN.items():
        assert signals(alert_id, config) == expected, alert_id


def test_flag_off_ignores_dispositions():
    refs = [{"party_id": "CUST-0114", "article_id": "MEDIA-0001", "disposition": "true_match"}]
    assert signals("ALT-0003", OFF, dispositions=refs) == GOLDEN["ALT-0003"]
