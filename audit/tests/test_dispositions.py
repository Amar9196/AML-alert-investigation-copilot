"""Tests for audit.dispositions (Property 11) and the MEDIA_DISPOSITION chain and S3 copy.

**Validates: Requirements 9.7, 9.10, 10.1, 10.7**
"""
from __future__ import annotations

import json

from audit.dispositions import disposition_refs, latest_dispositions
from audit.log import append, read_events, verify_chain
from contracts import SAMPLES_DIR

SECRET = "SENTINEL-REASON-TEXT"


def sample(name: str) -> dict:
    return json.loads((SAMPLES_DIR / name).read_text(encoding="utf-8"))


def payload(party="CP-00001", article="MEDIA-0006", verdict="false_positive", reason="Different person."):
    return {**sample("media_disposition.json"), "party_id": party, "article_id": article,
            "disposition": verdict, "reason": reason}


def event(seq, body=None, actor="analyst:jdoe", event_type="MEDIA_DISPOSITION"):
    return {"seq": seq, "event_type": event_type, "actor": actor,
            "payload": payload() if body is None else body}


def config(tmp_path, **extra):
    return {"audit_dir": str(tmp_path / "audit"), "backend": "local", **extra}


def test_latest_wins():
    events = [event(1, payload(verdict="false_positive")),
              event(2, payload(verdict="true_match"), actor="analyst:ann"),
              event(3, payload(article="MEDIA-0007", verdict="false_positive"))]
    assert latest_dispositions(events) == {
        ("CP-00001", "MEDIA-0006"): {"disposition": "true_match", "actor": "analyst:ann", "seq": 2},
        ("CP-00001", "MEDIA-0007"): {"disposition": "false_positive", "actor": "analyst:jdoe", "seq": 3},
    }


def test_damaged_and_invalid_skipped():
    bad_verdict = payload(verdict="maybe")
    no_reason = {k: v for k, v in payload().items() if k != "reason"}
    events = [None, "text", 5, event(1, payload(verdict="true_match")),
              event(2, bad_verdict), event(3, no_reason), event(4, "not a dict"),
              {"seq": 5, "event_type": "MEDIA_DISPOSITION"}]
    assert latest_dispositions(events) == {
        ("CP-00001", "MEDIA-0006"): {"disposition": "true_match", "actor": "analyst:jdoe", "seq": 1}}
    assert latest_dispositions([]) == {} and latest_dispositions(None) == {}


def test_other_event_types_ignored():
    events = [event(1, sample("investigation_result.json"), "copilot", "INVESTIGATION"),
              event(2, payload(), event_type="ANALYST_DECISION")]
    assert latest_dispositions(events) == {}


def test_refs_sorted_and_reason_free():
    events = [event(1, payload(party="CP-00009", article="MEDIA-0002", verdict="true_match", reason=SECRET)),
              event(2, payload(party="CP-00001", article="MEDIA-0009", reason=SECRET)),
              event(3, payload(party="CP-00001", article="MEDIA-0003", reason=SECRET))]
    refs = disposition_refs(events)
    assert refs == [
        {"party_id": "CP-00001", "article_id": "MEDIA-0003", "disposition": "false_positive"},
        {"party_id": "CP-00001", "article_id": "MEDIA-0009", "disposition": "false_positive"},
        {"party_id": "CP-00009", "article_id": "MEDIA-0002", "disposition": "true_match"},
    ]
    assert SECRET not in json.dumps(refs)


class StubS3:
    def __init__(self):
        self.calls = []

    def put_object(self, **kwargs):
        self.calls.append(kwargs)


def test_mixed_chain_verifies_and_reads_back(tmp_path):
    cfg = config(tmp_path)
    inv = append("INVESTIGATION", "ALT-0001", "copilot", sample("investigation_result.json"), cfg,
                 prompt_version="v1", model_id="mock")
    decision = {**sample("analyst_decision.json"), "alert_id": "ALT-0001", "investigation_hash": inv["payload_hash"]}
    append("ANALYST_DECISION", "ALT-0001", "analyst:jdoe", decision, cfg, prompt_version="n/a", model_id="n/a")
    append("MEDIA_DISPOSITION", "ALT-0001", "analyst:jdoe", payload(), cfg, prompt_version="n/a", model_id="n/a")
    events = read_events(cfg)
    assert [e["event_type"] for e in events] == ["INVESTIGATION", "ANALYST_DECISION", "MEDIA_DISPOSITION"]
    assert verify_chain(events) == (True, None, "")
    assert disposition_refs(events) == [
        {"party_id": "CP-00001", "article_id": "MEDIA-0006", "disposition": "false_positive"}]


def test_s3_copy_key_shape(tmp_path):
    cfg = config(tmp_path, backend="aws", buckets={"audit": "audit-test"}, region="us-east-1")
    s3 = StubS3()
    ev = append("MEDIA_DISPOSITION", "ALT-0001", "analyst:jdoe", payload(), cfg,
                prompt_version="n/a", model_id="n/a", s3_client=s3)
    assert len(s3.calls) == 1
    call = s3.calls[0]
    assert call["Bucket"] == "audit-test"
    assert call["Key"] == f"events/00000001-{ev['hash']}.json"
    assert json.loads(call["Body"])["event_type"] == "MEDIA_DISPOSITION"
