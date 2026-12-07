import copy
import json
import re

import pytest
from jsonschema import ValidationError

from contracts import GENESIS_HASH, SAMPLES_DIR, canonical_json, load_schema, sha256_hex, validate


def read(name):
    return json.loads((SAMPLES_DIR / name).read_text(encoding="utf-8"))


def read_chain():
    lines = (SAMPLES_DIR / "audit_chain.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def verify_chain(events):
    """Return None if the chain is intact, else the seq of the first broken event."""
    prev = GENESIS_HASH
    for event in events:
        body = {k: v for k, v in event.items() if k != "hash"}
        if (
            event["prev_hash"] != prev
            or event["payload_hash"] != sha256_hex(canonical_json(event["payload"]))
            or event["hash"] != sha256_hex(canonical_json(body))
        ):
            return event["seq"]
        prev = event["hash"]
    return None


def test_schema_has_every_shape():
    names = {
        "CustomerId", "AccountId", "CounterpartyId", "TransactionId", "AlertId", "TypologyId",
        "Customer", "Account", "Counterparty", "Transaction", "Alert", "Label",
        "Signal", "TypologyHit", "CounterpartyEdge", "ToolRequest", "ToolResponse",
        "NarrativeSentence", "LLMDraft", "InvestigationResult", "AnalystDecision", "AuditEvent",
    }
    assert names <= set(load_schema()["$defs"])


def test_all_objects_forbid_extra_properties():
    def walk(node, path):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                assert node.get("additionalProperties") is False, path
            for key, value in node.items():
                walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, f"{path}/{i}")

    walk(load_schema(), "#")


SINGLE = {
    "alert.json": "Alert",
    "llm_draft.json": "LLMDraft",
    "investigation_result.json": "InvestigationResult",
    "analyst_decision.json": "AnalystDecision",
    "customer.json": "GetCustomerData",
    "transactions.json": "GetTransactionsData",
    "counterparties.json": "GetCounterpartiesData",
    "signals.json": "ComputeSignalsData",
    "typology_hits.json": "SearchTypologiesData",
    "media_screening.json": "ScreenMediaData",
    "media_disposition.json": "MediaDisposition",
}


@pytest.mark.parametrize("filename,shape", SINGLE.items())
def test_sample_validates(filename, shape):
    validate(shape, read(filename))


def test_sample_records_validate_individually():
    customer = read("customer.json")
    validate("Customer", customer["customer"])
    for account in customer["accounts"]:
        validate("Account", account)
    for txn in read("transactions.json")["transactions"]:
        validate("Transaction", txn)
    data = read("counterparties.json")
    for cp in data["counterparties"]:
        validate("Counterparty", cp)
    for edge in data["edges"]:
        validate("CounterpartyEdge", edge)
    for signal in read("signals.json")["signals"]:
        validate("Signal", signal)
    for hit in read("typology_hits.json")["hits"]:
        validate("TypologyHit", hit)
    validate("Label", {"alert_id": "ALT-0001", "is_suspicious": True, "typology": "TYP-STRUCTURING"})
    validate("Label", {"alert_id": "ALT-0002", "is_suspicious": False, "typology": None})


def test_audit_events_validate():
    for event in read_chain():
        validate("AuditEvent", event)


def test_tool_responses_validate():
    cases = {
        "get_alert": read("alert.json"),
        "get_customer": read("customer.json"),
        "get_transactions": read("transactions.json"),
        "get_counterparties": read("counterparties.json"),
        "compute_signals": read("signals.json"),
        "search_typologies": read("typology_hits.json"),
        "screen_media": read("media_screening.json"),
    }
    for action, data in cases.items():
        validate("ToolResponse", {"ok": True, "action": action, "data": data, "error": None})
    validate("ToolResponse", {"ok": False, "action": "get_alert", "data": None,
                              "error": {"code": "NOT_FOUND", "message": "Alert not found"}})


def test_tool_response_ok_rules():
    alert = read("alert.json")
    with pytest.raises(ValidationError):  # ok true needs error null
        validate("ToolResponse", {"ok": True, "action": "get_alert", "data": alert,
                                  "error": {"code": "NOT_FOUND", "message": "x"}})
    with pytest.raises(ValidationError):  # ok false needs data null
        validate("ToolResponse", {"ok": False, "action": "get_alert", "data": alert,
                                  "error": {"code": "NOT_FOUND", "message": "x"}})
    with pytest.raises(ValidationError):  # data checked per action
        validate("ToolResponse", {"ok": True, "action": "get_customer", "data": alert, "error": None})


def test_tool_request_params_checked_per_action():
    validate("ToolRequest", {"action": "get_alert", "params": {"alert_id": "ALT-0001"}})
    validate("ToolRequest", {"action": "search_typologies", "params": {"query": "cash"}})
    validate("ToolRequest", {"action": "get_transactions", "params": {
        "customer_id": "CUST-0001", "window_start": "2026-07-01", "window_end": "2026-07-14", "lookback_days": 90}})
    for bad in (
        {"action": "get_alert", "params": {"customer_id": "CUST-0001"}},
        {"action": "get_alert", "params": {"alert_id": "ALT-0001", "extra": 1}},
        {"action": "get_transactions", "params": {"customer_id": "CUST-0001"}},
        {"action": "delete_alert", "params": {}},
    ):
        with pytest.raises(ValidationError):
            validate("ToolRequest", bad)


def test_decision_override_needs_reason():
    decision = read("analyst_decision.json")
    decision["agrees_with_copilot"] = False
    del decision["reason"]
    with pytest.raises(ValidationError):
        validate("AnalystDecision", decision)
    decision["reason"] = "Deposits explained by a documented cash business."
    validate("AnalystDecision", decision)


def test_draft_limits():
    draft = read("llm_draft.json")
    draft["narrative"][0]["citations"] = []
    with pytest.raises(ValidationError):
        validate("LLMDraft", draft)
    draft = read("llm_draft.json")
    draft["narrative"] = [draft["narrative"][0]] * 16
    with pytest.raises(ValidationError):
        validate("LLMDraft", draft)


def test_extra_property_rejected():
    alert = read("alert.json")
    alert["surprise"] = 1
    with pytest.raises(ValidationError):
        validate("Alert", alert)


def test_two_decimal_float_amounts_accepted():
    txn = read("transactions.json")["transactions"][0]
    for amount in (297.02, 1106.07, 10024.8):
        validate("Transaction", {**txn, "amount": amount})


def test_unknown_shape():
    with pytest.raises(KeyError):
        validate("Nope", {})


def sample_ids():
    ids = {read("alert.json")["alert_id"]}
    customer = read("customer.json")
    ids.add(customer["customer"]["customer_id"])
    ids.update(a["account_id"] for a in customer["accounts"])
    ids.update(t["txn_id"] for t in read("transactions.json")["transactions"])
    ids.update(c["counterparty_id"] for c in read("counterparties.json")["counterparties"])
    ids.update(h["typology_id"] for h in read("typology_hits.json")["hits"])
    return ids


def test_cross_references_resolve():
    ids = sample_ids()
    result = read("investigation_result.json")
    evidence = set(result["evidence_ids"])
    assert evidence == ids
    cited = {c for s in result["narrative"] for c in s["citations"]}
    cited |= {r for s in result["signals"] for r in s["record_ids"]}
    assert cited <= evidence
    assert {t["typology_id"] for t in result["typologies"]} <= evidence
    assert read("llm_draft.json")["narrative"] == result["narrative"]
    assert result["alert_id"] == read("alert.json")["alert_id"]
    assert read("signals.json")["signals"] == result["signals"]

    alert = read("alert.json")
    customer = read("customer.json")
    assert alert["customer_id"] == customer["customer"]["customer_id"]
    accounts = {a["account_id"] for a in customer["accounts"]}
    counterparties = {c["counterparty_id"] for c in read("counterparties.json")["counterparties"]}
    txns = read("transactions.json")["transactions"]
    txn_ids = {t["txn_id"] for t in txns}
    for t in txns:
        assert t["account_id"] in accounts
        assert t["counterparty_id"] is None or t["counterparty_id"] in counterparties
    for edge in read("counterparties.json")["edges"]:
        assert edge["counterparty_id"] in counterparties
        assert set(edge["txn_ids"]) <= txn_ids
        assert edge["txn_count"] == len(edge["txn_ids"])
        by_id = {t["txn_id"]: t for t in txns}
        assert edge["total_amount"] == pytest.approx(sum(by_id[i]["amount"] for i in edge["txn_ids"]))


def test_audit_chain_links_to_samples():
    events = read_chain()
    assert [e["seq"] for e in events] == [1, 2]
    assert [e["event_type"] for e in events] == ["INVESTIGATION", "ANALYST_DECISION"]
    assert events[0]["prev_hash"] == GENESIS_HASH == "0" * 64
    assert events[1]["prev_hash"] == events[0]["hash"]
    assert events[0]["payload"] == read("investigation_result.json")
    assert events[1]["payload"] == read("analyst_decision.json")
    assert read("analyst_decision.json")["investigation_hash"] == events[0]["payload_hash"]
    assert re.fullmatch(r"[0-9a-f]{64}", events[1]["hash"])


def test_audit_chain_verifies():
    assert verify_chain(read_chain()) is None


def test_tampered_chain_fails():
    events = read_chain()
    edited = copy.deepcopy(events)
    edited[0]["payload"]["confidence"] = 0.1
    assert verify_chain(edited) == 1

    edited = copy.deepcopy(events)
    edited[1]["payload"]["decision"] = "CLOSE"
    assert verify_chain(edited) == 2

    assert verify_chain(events[1:]) == 2  # first event deleted
    assert verify_chain(list(reversed(events))) == 2  # reordered

    edited = copy.deepcopy(events)
    edited[0]["actor"] = "analyst:mallory"
    assert verify_chain(edited) == 1


def test_media_match_and_summary_validate_individually():
    data = read("media_screening.json")
    for match in data["matches"]:
        validate("MediaMatch", match)
    validate("MediaSummary", data["summary"])
    summary = data["summary"]
    assert summary["total"] == summary["open"] + summary["true_match"] + summary["false_positive"]
    assert summary["total"] == len(data["matches"])
    kinds = {m["party_kind"] for m in data["matches"]}
    assert kinds == {"customer", "counterparty"}


def test_media_id_pattern_and_record_id():
    for good in ("MEDIA-0001", "MEDIA-9999"):
        validate("MediaId", good)
        validate("RecordId", good)
    for bad in ("MEDIA-001", "MEDIA-00001", "media-0001", "MEDIA-000A", " MEDIA-0001"):
        with pytest.raises(ValidationError):
            validate("MediaId", bad)
        with pytest.raises(ValidationError):
            validate("RecordId", bad)


def test_media_article_id_is_a_valid_citation():
    draft = read("llm_draft.json")
    draft["narrative"][0]["citations"] = [*draft["narrative"][0]["citations"], "MEDIA-0001"]
    validate("LLMDraft", draft)


def test_screen_media_request_params():
    validate("ToolRequest", {"action": "screen_media", "params": {"alert_id": "ALT-0001"}})
    ref = {"party_id": "CP-00001", "article_id": "MEDIA-0006", "disposition": "false_positive"}
    validate("ToolRequest", {"action": "screen_media", "params": {
        "alert_id": "ALT-0001", "lookback_days": 90, "dispositions": [ref]}})
    for bad in (
        {"params": {}},
        {"params": {"alert_id": "ALT-0001", "extra": 1}},
        {"params": {"alert_id": "ALT-0001", "lookback_days": -1}},
        {"params": {"alert_id": "ALT-0001", "lookback_days": 366}},
        {"params": {"alert_id": "ALT-0001", "dispositions": [{**ref, "disposition": "maybe"}]}},
        {"params": {"alert_id": "ALT-0001", "dispositions": [{**ref, "reason": "x"}]}},
        {"params": {"alert_id": "ALT-0001", "dispositions": [{**ref, "article_id": "MEDIA-1"}]}},
        {"params": {"alert_id": "ALT-0001", "dispositions": [ref] * 501}},
    ):
        with pytest.raises(ValidationError):
            validate("ToolRequest", {"action": "screen_media", **bad})


def test_screen_media_response_checked_per_action():
    data = read("media_screening.json")
    with pytest.raises(ValidationError):  # wrong data shape for the action
        validate("ToolResponse", {"ok": True, "action": "screen_media", "data": read("alert.json"), "error": None})
    with pytest.raises(ValidationError):  # media data under another action
        validate("ToolResponse", {"ok": True, "action": "get_alert", "data": data, "error": None})
    validate("ToolResponse", {"ok": False, "action": "screen_media", "data": None,
                              "error": {"code": "BACKEND_ERROR", "message": "backend error (MediaCorpusError)"}})


def test_media_shapes_reject_bad_values():
    data = read("media_screening.json")
    match = data["matches"][0]
    for field, value in (
        ("match_type", "fuzzy"), ("strength", "extreme"), ("reason_code", "other"),
        ("country_check", "maybe"), ("disposition", "unsure"), ("party_kind", "account"),
        ("party_id", "ACC-00001"), ("article_id", "ALT-0001"),
    ):
        with pytest.raises(ValidationError):
            validate("MediaMatch", {**match, field: value})
    with pytest.raises(ValidationError):
        validate("MediaMatch", {**match, "surprise": 1})
    with pytest.raises(ValidationError):
        validate("MediaMatch", {k: v for k, v in match.items() if k != "reason"})
    with pytest.raises(ValidationError):
        validate("MediaSummary", {**data["summary"], "total": -1})
    with pytest.raises(ValidationError):
        validate("ScreenMediaData", {"matches": []})


def make_event(event_type, actor, payload, seq=3, prev=None):
    prev = prev or read_chain()[-1]["hash"]
    event = {
        "seq": seq, "ts": "2026-11-01T10:00:00Z", "event_type": event_type,
        "alert_id": payload["alert_id"], "actor": actor, "prompt_version": "v1",
        "model_id": "none", "payload": payload,
        "payload_hash": sha256_hex(canonical_json(payload)), "prev_hash": prev,
    }
    event["hash"] = sha256_hex(canonical_json(event))
    return event


def test_media_disposition_event_validates_and_chains():
    event = make_event("MEDIA_DISPOSITION", "analyst:jdoe", read("media_disposition.json"))
    validate("AuditEvent", event)
    assert verify_chain([*read_chain(), event]) is None


def test_media_disposition_event_rejects_copilot_actor():
    event = make_event("MEDIA_DISPOSITION", "copilot", read("media_disposition.json"))
    with pytest.raises(ValidationError):
        validate("AuditEvent", event)


@pytest.mark.parametrize("change", [
    lambda p: p.pop("reason"),
    lambda p: p.update(reason=""),
    lambda p: p.update(reason="x" * 501),
    lambda p: p.update(disposition="maybe"),
    lambda p: p.update(extra=1),
])
def test_media_disposition_payload_rejects_bad_input(change):
    payload = read("media_disposition.json")
    change(payload)
    with pytest.raises(ValidationError):
        validate("MediaDisposition", payload)
    with pytest.raises(ValidationError):
        validate("AuditEvent", make_event("MEDIA_DISPOSITION", "analyst:jdoe", payload))


def test_signals_with_media_validates():
    data = read("signals_with_media.json")
    validate("ComputeSignalsData", data)
    validate("ToolResponse", {"ok": True, "action": "compute_signals", "data": data, "error": None})
    media = [s for s in data["signals"] if s["signal"] == "adverse_media"]
    assert len(media) == 1
    assert all(re.fullmatch(r"MEDIA-\d{4}", r) for r in media[0]["record_ids"])


def test_media_citation_validates_in_draft():
    draft = read("llm_draft.json")
    draft["narrative"][0]["citations"] = ["MEDIA-0001"]
    validate("LLMDraft", draft)


def test_adverse_media_review_reason():
    result = read("investigation_result.json")
    result["review_reasons"] = ["ADVERSE_MEDIA_REVIEW"]
    result["needs_review"] = True
    validate("InvestigationResult", result)
    result["review_reasons"] = ["MEDIA_REVIEW"]
    with pytest.raises(ValidationError):
        validate("InvestigationResult", result)


def test_compute_signals_dispositions_param():
    ref = {"party_id": "CP-00001", "article_id": "MEDIA-0006", "disposition": "false_positive"}
    validate("ToolRequest", {"action": "compute_signals", "params": {
        "alert_id": "ALT-0001", "lookback_days": 90, "dispositions": [ref]}})
    validate("ToolRequest", {"action": "compute_signals", "params": {"alert_id": "ALT-0001"}})
    for bad in (
        [{**ref, "disposition": "maybe"}],
        [{**ref, "reason": "x"}],
        [{**ref, "article_id": "MEDIA-1"}],
        [ref] * 501,
    ):
        with pytest.raises(ValidationError):
            validate("ToolRequest", {"action": "compute_signals", "params": {
                "alert_id": "ALT-0001", "dispositions": bad}})
    validate("ToolRequest", {"action": "compute_signals", "params": {
        "alert_id": "ALT-0001", "dispositions": [ref] * 500}})


def test_old_samples_still_validate_unchanged():
    for filename, shape in SINGLE.items():
        validate(shape, read(filename))
    assert "adverse_media" not in {s["signal"] for s in read("signals.json")["signals"]}
    assert "ADVERSE_MEDIA_REVIEW" not in read("investigation_result.json")["review_reasons"]
