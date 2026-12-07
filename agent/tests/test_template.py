"""Tests for agent.template.template_draft.

Properties 5, 6 and 7 from design.md are checked with example tables, because
requirements.txt is frozen and has no property-based testing library.
"""
import copy
import json

import pytest

from agent.template import template_draft
from contracts import SAMPLES_DIR, validate

RANK = {"low": 1, "medium": 2, "high": 3}


def read(name):
    return json.loads((SAMPLES_DIR / name).read_text(encoding="utf-8"))


ALERT = read("alert.json")
SIGNALS = read("signals.json")["signals"]
HITS = read("typology_hits.json")["hits"]


def make_signals(severities):
    """Contract-valid signals in the given order, each citing its own transaction."""
    signals = []
    for n, severity in enumerate(severities, start=1):
        signal = {
            "signal": "velocity_spike",
            "severity": severity,
            "value": float(n),
            "threshold": 1.0,
            "description": f"Test signal {n} has {severity} severity.",
            "record_ids": [f"TXN-{n:07d}"],
        }
        validate("Signal", signal)
        signals.append(signal)
    return signals


def make_hits(scores):
    """Contract-valid typology hits with the given scores (IDs TYP-TEST_A, TYP-TEST_B, ...)."""
    hits = []
    for n, score in enumerate(scores):
        hit = {"typology_id": f"TYP-TEST_{chr(65 + n)}", "title": f"Test typology {n}", "score": score, "excerpt": ""}
        validate("TypologyHit", hit)
        hits.append(hit)
    return hits


# (signal severities, recommendation, confidence)
SEVERITY_TABLE = [
    ([], "CLOSE", 0.8),
    (["low"], "CLOSE", 0.6),
    (["low", "low", "low"], "CLOSE", 0.6),
    (["medium"], "ESCALATE", 0.75),
    (["low", "medium"], "ESCALATE", 0.75),
    (["medium", "low", "medium"], "ESCALATE", 0.75),
    (["high"], "ESCALATE", 0.9),
    (["low", "high"], "ESCALATE", 0.9),
    (["high", "medium", "low"], "ESCALATE", 0.9),
    (["low", "medium", "high", "low"], "ESCALATE", 0.9),
]


@pytest.mark.parametrize("severities,recommendation", [(s, r) for s, r, _ in SEVERITY_TABLE])
def test_decision_table(severities, recommendation):
    """Property 5: ESCALATE exactly when the highest severity is high or medium, in any order.

    **Validates: Requirements 3.1, 3.2**
    """
    for order in (severities, severities[::-1]):
        assert template_draft(ALERT, make_signals(order), HITS)["recommendation"] == recommendation


@pytest.mark.parametrize("severities,confidence", [(s, c) for s, _, c in SEVERITY_TABLE])
def test_confidence_table(severities, confidence):
    """Property 5: confidence 0.9/0.75/0.6 by highest severity, 0.8 with no signals, in any order.

    **Validates: Requirements 3.3**
    """
    for order in (severities, severities[::-1]):
        assert template_draft(ALERT, make_signals(order), HITS)["confidence"] == confidence


# (hits, expected normalised scores in hit order)
TYPOLOGY_TABLE = [
    (HITS, [1.0, 0.28]),                                   # sample BM25 scores 7.4 and 2.1
    (make_hits([2.1, 7.4, 0.0]), [0.28, 1.0, 0.0]),        # top hit not first, a zero-score hit
    (make_hits([3]), [1.0]),                               # single integer score
    (make_hits([5.5, 5.5, 1.1]), [1.0, 1.0, 0.2]),         # tie at the top
    (make_hits([123.456, 61.728, 0.001]), [1.0, 0.5, 0.0]),  # large and tiny scores
]


@pytest.mark.parametrize("hits,expected", TYPOLOGY_TABLE)
def test_typology_scores_normalised_top_is_one(hits, expected):
    """Property 6: each score is round(hit_score / top_hit_score, 2) and the top hit is 1.0.

    **Validates: Requirements 3.4**
    """
    draft = template_draft(ALERT, SIGNALS, hits)
    scores = [hit["score"] for hit in hits]
    top = max(scores)

    assert [t["typology_id"] for t in draft["typologies"]] == [hit["typology_id"] for hit in hits]
    assert [t["score"] for t in draft["typologies"]] == expected == [round(s / top, 2) for s in scores]
    assert draft["typologies"][scores.index(top)]["score"] == 1.0
    # The typology sentence names and cites the top hit (the first one on a tie).
    top_id = hits[scores.index(top)]["typology_id"]
    assert draft["narrative"][-1]["citations"] == [top_id]
    assert top_id in draft["narrative"][-1]["sentence"]


def test_no_hits_and_zero_top_score():
    """Edge cases: no hits gives no typologies or typology sentence; a top score of 0 gives 0.0.

    **Validates: Requirements 3.4, 3.5**
    """
    draft = template_draft(ALERT, SIGNALS, [])
    assert draft["typologies"] == []
    assert len(draft["narrative"]) == 1 + len(SIGNALS)
    assert not any(c.startswith("TYP-") for s in draft["narrative"] for c in s["citations"])

    hits = make_hits([0, 0.0])
    draft = template_draft(ALERT, SIGNALS, hits)
    assert [t["score"] for t in draft["typologies"]] == [0.0, 0.0]
    assert draft["narrative"][-1]["citations"] == [hits[0]["typology_id"]]


@pytest.mark.parametrize("with_hits", [True, False])
@pytest.mark.parametrize("count", [0, 1, 2, 13, 14, 20])
def test_narrative_caps_and_alert_citations(count, with_hits):
    """Property 7: at most 13 signal sentences and 15 in total; the first cites the alert and customer.

    **Validates: Requirements 3.5**
    """
    signals = make_signals([("low", "medium", "high")[n % 3] for n in range(count)])
    hits = HITS if with_hits else []
    narrative = template_draft(ALERT, signals, hits)["narrative"]

    signal_sentences = narrative[1:-1] if with_hits else narrative[1:]
    assert len(signal_sentences) == min(count, 13)
    assert len(narrative) == 1 + min(count, 13) + int(with_hits)
    assert len(narrative) <= 15
    assert narrative[0]["citations"] == [ALERT["alert_id"], ALERT["customer_id"]]

    # Each signal sentence cites one distinct signal's record IDs, and no dropped signal
    # is more severe than a kept one.
    by_ids = {tuple(s["record_ids"]): s for s in signals}
    kept = [by_ids[tuple(sentence["citations"])] for sentence in signal_sentences]
    assert len({tuple(s["record_ids"]) for s in kept}) == len(kept)
    dropped = [s for s in signals if s not in kept]
    assert len(dropped) == max(count - 13, 0)
    if dropped:
        assert min(RANK[s["severity"]] for s in kept) >= max(RANK[s["severity"]] for s in dropped)

    if with_hits:
        assert narrative[-1]["citations"] == ["TYP-STRUCTURING"]


CASES = {
    "sample": (ALERT, SIGNALS, HITS),
    "no_signals": (ALERT, [], HITS),
    "no_hits": (ALERT, SIGNALS, []),
    "no_signals_no_hits": (ALERT, [], []),
    "low_only": (ALERT, make_signals(["low", "low"]), HITS),
    "zero_top_score": (ALERT, SIGNALS, make_hits([0, 0])),
    "over_13_signals": (ALERT, make_signals(["high", "medium", "low"] * 7), HITS),
}


@pytest.mark.parametrize("case", CASES)
def test_output_validates_as_llmdraft(case):
    """Property 7: the draft is a valid LLMDraft that cites only IDs from its inputs.

    **Validates: Requirements 3.5, 3.6**
    """
    alert, signals, hits = CASES[case]
    before = copy.deepcopy((alert, signals, hits))
    draft = template_draft(alert, signals, hits)

    validate("LLMDraft", draft)
    assert json.loads(json.dumps(draft)) == draft  # the mock provider sends it as JSON
    assert template_draft(alert, signals, hits) == draft  # deterministic
    assert (alert, signals, hits) == before  # inputs not modified

    allowed = {alert["alert_id"], alert["customer_id"]}
    allowed |= {r for s in signals for r in s["record_ids"]}
    allowed |= {h["typology_id"] for h in hits}
    assert {c for s in draft["narrative"] for c in s["citations"]} <= allowed
