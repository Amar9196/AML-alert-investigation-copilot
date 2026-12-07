"""Agent unit tests for adverse media screening (task 10.4).

Complements the pipeline tests of task 10.3 in test_pipeline.py. Real local tools
(tools.dispatch over data/sample and media/) serve ALT-0003, whose customer and
counterparty match articles MEDIA-0001 and MEDIA-0007. Every config uses the mock
provider, an audit folder and a cache folder under tmp_path, and no network.
"""
import copy
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone

import pytest

from agent import investigate
from agent import pipeline
from agent.config import load_config
from agent.llm import MockProvider, ResponseCache
from agent.prompt import PROMPTS_DIR, build_evidence_pack, build_messages
from agent.template import template_draft
from agent.tool_client import LocalTools
from agent.validator import validate_draft
from audit.log import append, events_for, read_events, verify_chain
from contracts import SAMPLES_DIR, validate

REPO = Path(__file__).resolve().parents[2]
GOLDEN = json.loads((Path(__file__).parent / "golden" / "messages_v1.json").read_text("utf-8"))
NOW = datetime(2026, 7, 15, 9, 30, tzinfo=timezone.utc)
ALERT_ID = "ALT-0003"
REASON_MARKER = "ZZ-reason-marker-must-not-travel"
SAMPLE_MEDIA_SIGNAL = json.loads((SAMPLES_DIR / "signals_with_media.json").read_text("utf-8"))["signals"][-1]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("AMLCP_TOOLS", "AMLCP_BACKEND", "AMLCP_LLM_PROVIDER", "AMLCP_LLM_CACHE",
                 "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def config(tmp_path):
    return {
        **load_config(), "llm_provider": "mock", "backend": "local", "media_screening": True, "prompt_version": "v2",
        "audit_dir": str(tmp_path / "audit"), "cache_dir": str(tmp_path / "cache"),
    }


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def gather(config, alert_id=ALERT_ID):
    return pipeline._gather(LocalTools(config), alert_id, alert_id, config)


def messages_for(config, alert_id=ALERT_ID, version=None):
    alert, customer_data, txns, cp_data, signals, hits = gather(config, alert_id)
    pack, evidence_ids = build_evidence_pack(alert, customer_data, txns, cp_data, signals, hits)
    return build_messages(pack, evidence_ids, version or config["prompt_version"])


def party_names(config, alert_id=ALERT_ID):
    alert, customer_data, _, cp_data, _, _ = gather(config, alert_id)
    names = {customer_data["customer"]["name"], *(a.get("name") for a in customer_data["accounts"])}
    names |= {cp["name"] for cp in cp_data["counterparties"]}
    return {n for n in names if n}


class Capture:
    """MockProvider responder that records the messages and replies with the template draft."""

    def __init__(self):
        self.prompts = []

    def provider(self):
        def responder(system, user):
            self.prompts.append((system, user))
            return json.dumps(DRAFT_HOLDER["draft"])
        return MockProvider(responder=responder)


DRAFT_HOLDER = {}


class ParamTools(LocalTools):
    def __init__(self, config):
        super().__init__(config)
        self.signal_params = []

    def call(self, action, params):
        if action == "compute_signals":
            self.signal_params.append(copy.deepcopy(params))
        return super().call(action, params)


def record_disposition(config, party_id, article_id, verdict="false_positive"):
    payload = {
        "alert_id": ALERT_ID, "party_id": party_id, "article_id": article_id, "disposition": verdict,
        "reason": REASON_MARKER, "match_type": "exact", "strength": "strong",
    }
    validate("MediaDisposition", payload)
    append("MEDIA_DISPOSITION", ALERT_ID, "analyst:jlee", payload, config, prompt_version="n/a", model_id="n/a")


# ------------------------------------------------------------- citations

def test_media_id_cited_only_when_in_evidence(config):
    alert, customer_data, txns, cp_data, signals, hits = gather(config)
    pack, evidence_ids = build_evidence_pack(alert, customer_data, txns, cp_data, signals, hits)
    assert {"MEDIA-0001", "MEDIA-0007"} <= set(evidence_ids)
    typologies = [h["typology_id"] for h in hits]
    sentence = {"sentence": "Articles were matched.", "citations": ["MEDIA-0001"]}
    draft = {"recommendation": "ESCALATE", "confidence": 0.8, "typologies": [], "narrative": [sentence]}
    assert validate_draft(draft, evidence_ids, typologies) == []
    outside = copy.deepcopy(draft)
    outside["narrative"][0]["citations"] = ["MEDIA-0099"]
    assert validate_draft(outside, evidence_ids, typologies) == [
        "narrative[0].citations[0]: MEDIA-0099 is not in the evidence"
    ]
    # Without the media signal the same article ID is not citable.
    no_media = [s for s in signals if s["signal"] != "adverse_media"]
    _, ids_without = build_evidence_pack(alert, customer_data, txns, cp_data, no_media, hits)
    assert "MEDIA-0001" not in ids_without
    assert validate_draft(draft, ids_without, typologies) == [
        "narrative[0].citations[0]: MEDIA-0001 is not in the evidence"
    ]


def test_invented_media_id_in_free_text_is_not_citable(config):
    alert, customer_data, txns, cp_data, signals, hits = gather(config)
    txns = copy.deepcopy(txns)
    txns["transactions"][0]["memo"] = "see MEDIA-0042"
    _, evidence_ids = build_evidence_pack(alert, customer_data, txns, cp_data, signals, hits)
    assert "MEDIA-0042" not in evidence_ids


# ------------------------------------------------------------- template

def test_template_media_sentence_cites_articles_and_holds_no_names(config):
    alert, _, _, _, signals, hits = gather(config)
    media = next(s for s in signals if s["signal"] == "adverse_media")
    draft = template_draft(alert, signals, hits)
    sentences = [n for n in draft["narrative"] if n["sentence"].startswith("Signal adverse_media")]
    assert len(sentences) == 1
    assert sentences[0]["citations"] == media["record_ids"] == ["MEDIA-0001", "MEDIA-0007"]
    assert sentences[0]["sentence"] == f"Signal adverse_media ({media['severity']} severity): {media['description']}"
    text = json.dumps(draft)
    assert not any(name in text for name in party_names(config))


def test_template_media_signal_alone_does_not_decide(config):
    alert, _, _, _, signals, hits = gather(config)
    media = next(s for s in signals if s["signal"] == "adverse_media")
    draft = template_draft(alert, [{**media, "severity": "high"}], hits)
    assert (draft["recommendation"], draft["confidence"]) == ("CLOSE", 0.8)
    assert any(n["citations"] == media["record_ids"] for n in draft["narrative"])


# ------------------------------------------------------------- prompts

def test_v1_prompt_is_the_file_and_unchanged():
    path = PROMPTS_DIR / "v1.md"
    pack = {"alert": {"alert_id": "ALT-0001"}}
    system, _ = build_messages(pack, ["ALT-0001"], "v1")
    assert system == path.read_text(encoding="utf-8").strip()
    assert sha(system) == next(iter({v["system_sha256"] for v in GOLDEN.values()}))
    assert "MEDIA-" not in system and "adverse_media" not in system


def test_v2_prompt_loads_with_required_statements():
    system, _ = build_messages({"alert": {"alert_id": "ALT-0001"}}, ["ALT-0001"], "v2")
    assert system == (PROMPTS_DIR / "v2.md").read_text(encoding="utf-8").strip()
    v1 = (PROMPTS_DIR / "v1.md").read_text(encoding="utf-8").strip()
    assert system != v1
    for statement in (
        "adverse_media",
        "advisory",
        "MEDIA-xxxx",
        "Never write, quote or guess a party name",
        "You have not been given article text",
        "Never recommend ESCALATE or CLOSE because of a media hit alone",
        "not proof",
        "do not say that the media is clean",
        "Recommend ESCALATE whenever any signal other than adverse_media has severity high",
    ):
        assert statement in system, statement


def test_media_off_v1_messages_match_golden_for_every_alert(config):
    config = {**config, "media_screening": False, "prompt_version": "v1"}
    tools = LocalTools(config)
    for alert_id, expected in GOLDEN.items():
        alert, customer_data, txns, cp_data, signals, hits = pipeline._gather(tools, alert_id, alert_id, config)
        pack, evidence_ids = build_evidence_pack(alert, customer_data, txns, cp_data, signals, hits)
        system, user = build_messages(pack, evidence_ids, "v1")
        assert (sha(system), sha(user)) == (expected["system_sha256"], expected["user_sha256"]), alert_id


# ------------------------------------------------------------- privacy

def test_no_name_or_article_text_reaches_messages_with_media_on(config):
    corpus = json.loads((REPO / config["media_dir"] / "media_corpus.json").read_text("utf-8"))
    cited = {a["article_id"]: a for a in corpus["articles"] if a["article_id"] in ("MEDIA-0001", "MEDIA-0007")}
    record_disposition(config, "CP-00002", "MEDIA-0007")
    capture = Capture()
    alert, _, _, _, signals, hits = gather(config)
    DRAFT_HOLDER["draft"] = template_draft(alert, signals, hits)
    result = investigate(ALERT_ID, config, tools=LocalTools(config), llm=capture.provider(), now=NOW)
    assert capture.prompts and {"MEDIA-0001"} <= set(result["evidence_ids"])
    names = party_names(config)
    assert names
    for system, user in capture.prompts:
        for text in (system, user):
            assert not any(name in text for name in names)
            assert REASON_MARKER not in text
            for article in cited.values():
                assert article["headline"] not in text and article["summary"] not in text
                assert not any(subject in text for subject in article["subject_names"])
    assert not any(name in json.dumps(result) for name in names)


def test_compute_signals_gets_disposition_triples_only(config):
    record_disposition(config, "CP-00002", "MEDIA-0007")
    record_disposition(config, "CUST-0114", "MEDIA-0001", "true_match")
    tools = ParamTools(config)
    investigate(ALERT_ID, config, tools=tools, now=NOW)
    (params,) = tools.signal_params
    assert set(params) == {"alert_id", "lookback_days", "dispositions"}
    assert params["dispositions"] == [
        {"party_id": "CP-00002", "article_id": "MEDIA-0007", "disposition": "false_positive"},
        {"party_id": "CUST-0114", "article_id": "MEDIA-0001", "disposition": "true_match"},
    ]
    assert all(set(ref) == {"party_id", "article_id", "disposition"} for ref in params["dispositions"])
    assert REASON_MARKER not in json.dumps(params)


# ------------------------------------------------------------- recommendation and review

def test_high_media_signal_with_close_draft_stays_close_and_needs_review(config):
    class Tools(LocalTools):
        def call(self, action, params):
            data = super().call(action, params)
            if action == "compute_signals":
                media = next(s for s in data["signals"] if s["signal"] == "adverse_media")
                data["signals"] = [{**media, "severity": "high"}]
            return data

    tools = Tools(config)
    alert, _, _, _, signals, hits = pipeline._gather(tools, ALERT_ID, ALERT_ID, config)
    draft = template_draft(alert, signals, hits)
    assert draft["recommendation"] == "CLOSE"
    DRAFT_HOLDER["draft"] = draft
    result = investigate(ALERT_ID, config, tools=tools, llm=Capture().provider(), now=NOW)
    assert result["recommendation"] == "CLOSE"
    assert "ADVERSE_MEDIA_REVIEW" in result["review_reasons"]
    assert "RECALL_RULE_OVERRIDE" not in result["review_reasons"]
    assert result["needs_review"] is True


def test_low_media_signal_gets_no_review_reason(config):
    class Tools(LocalTools):
        def call(self, action, params):
            data = super().call(action, params)
            if action == "compute_signals":
                media = next(s for s in data["signals"] if s["signal"] == "adverse_media")
                data["signals"] = [{**media, "severity": "low"}]
            return data

    result = investigate(ALERT_ID, config, tools=Tools(config), now=NOW)
    assert "ADVERSE_MEDIA_REVIEW" not in result["review_reasons"]


# ------------------------------------------------------------- audit

def test_investigation_event_for_alt_0003_validates_and_later_disposition_changes_nothing(config):
    result = investigate(ALERT_ID, config, tools=LocalTools(config), now=NOW)
    validate("InvestigationResult", result)
    assert "ADVERSE_MEDIA_REVIEW" in result["review_reasons"] or result["signals"]
    events = read_events(config)
    assert verify_chain(events) == (True, None, "")
    stored = copy.deepcopy(events[0]["payload"])
    assert (events[0]["event_type"], events[0]["alert_id"]) == ("INVESTIGATION", ALERT_ID)
    assert stored == result
    validate("AuditEvent", events[0])

    record_disposition(config, "CP-00002", "MEDIA-0007")
    events = events_for(config, ALERT_ID)
    assert [e["event_type"] for e in events] == ["INVESTIGATION", "MEDIA_DISPOSITION"]
    assert verify_chain(read_events(config)) == (True, None, "")
    assert events[0]["payload"] == stored == result


# ------------------------------------------------------------- cache and mock provider

def test_cache_misses_for_v2_messages_and_hits_for_v1_messages(config, tmp_path):
    v1_config = {**config, "media_screening": False, "prompt_version": "v1"}
    system_v1, user_v1 = messages_for(v1_config)
    system_v2, user_v2 = messages_for(config)
    assert (system_v1, user_v1) != (system_v2, user_v2)
    assert sha(system_v1) == GOLDEN[ALERT_ID]["system_sha256"] and sha(user_v1) == GOLDEN[ALERT_ID]["user_sha256"]

    calls = []

    class Fake:
        model_id = "fake-model"

        def generate(self, system, user, max_tokens=1024, json_mode=False):
            calls.append((system, user))
            return "reply"

    def provider():
        return ResponseCache(Fake(), "fake", tmp_path / "shared-cache")

    provider().generate(system_v1, user_v1, max_tokens=4096)  # warms the cache with the v1 messages
    assert len(calls) == 1
    provider().generate(system_v1, user_v1, max_tokens=4096)  # same v1 messages, new provider object
    assert len(calls) == 1
    provider().generate(system_v2, user_v2, max_tokens=4096)  # v2 messages are a miss
    assert len(calls) == 2
    provider().generate(system_v2, user_v2, max_tokens=4096)
    assert len(calls) == 2


@pytest.mark.parametrize("version,media", [("v1", False), ("v2", True)])
def test_mock_provider_serves_the_template_for_both_versions(config, version, media):
    config = {**config, "prompt_version": version, "media_screening": media}
    result = investigate(ALERT_ID, config, tools=LocalTools(config), now=NOW)
    alert, _, _, _, signals, hits = gather(config)
    expected = template_draft(alert, signals, hits)
    assert {k: result[k] for k in expected} == expected
    assert result["prompt_version"] == version
    assert result["validation"] == {"passed": True, "retries": 0, "fallback": False, "errors": []}
    assert ("adverse_media" in {s["signal"] for s in result["signals"]}) is media
