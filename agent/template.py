"""Deterministic template draft.

`template_draft` turns an alert, its signals and its typology hits into an
LLMDraft without calling a model. The mock provider serves it as JSON, and the
pipeline falls back to it when the model fails, so its output is always a valid
LLMDraft.

Every citation comes from the alert, a signal's `record_ids` or a typology hit,
all of which are in the evidence pack, so the draft passes `validate_draft`
unchanged. Sentences use record IDs, the alert rule and window, signal
descriptions (name-free by contract) and typology titles, so they never contain
a customer or counterparty name.
"""
from __future__ import annotations

from agent.validator import ADVISORY_SIGNALS

SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3}
ESCALATE_SEVERITIES = ("high", "medium")
CONFIDENCE_BY_SEVERITY = {"high": 0.9, "medium": 0.75, "low": 0.6}
NO_SIGNAL_CONFIDENCE = 0.8
# 1 alert sentence + 13 signal sentences + 1 typology sentence = 15, the LLMDraft maximum.
MAX_SIGNAL_SENTENCES = 13


def template_draft(alert: dict, signals: list[dict], hits: list[dict]) -> dict:
    """Deterministic LLMDraft. ESCALATE if any signal is high/medium else CLOSE.
    Confidence 0.9/0.75/0.6 by top severity, 0.8 when no signals.
    Typology score = round(hit_score / top_hit_score, 2).
    Narrative: 1 alert sentence + <=13 signal sentences + 1 typology sentence (<=15).

    Signals are ranked by severity, high first; the sort is stable, so equal
    severities keep their input order. The 13 most severe get a sentence each.
    Typologies keep the hit order. With no hits there are no typologies and no
    typology sentence. If the top hit score is 0, every typology score is 0.0.
    The inputs are not modified.
    """
    ranked = sorted(signals, key=lambda signal: SEVERITY_RANK[signal["severity"]], reverse=True)
    # Advisory signals (adverse_media) get a sentence but do not set the recommendation or confidence.
    deciding = [signal for signal in ranked if signal["signal"] not in ADVISORY_SIGNALS]
    top_severity = deciding[0]["severity"] if deciding else None

    narrative = [_alert_sentence(alert, len(ranked))]
    narrative += [_signal_sentence(signal) for signal in ranked[:MAX_SIGNAL_SENTENCES]]
    if hits:
        narrative.append(_typology_sentence(max(hits, key=lambda hit: hit["score"])))

    return {
        "recommendation": "ESCALATE" if top_severity in ESCALATE_SEVERITIES else "CLOSE",
        "confidence": CONFIDENCE_BY_SEVERITY[top_severity] if deciding else NO_SIGNAL_CONFIDENCE,
        "typologies": _typology_scores(hits),
        "narrative": narrative,
    }


def _typology_scores(hits: list[dict]) -> list[dict]:
    top_score = max((hit["score"] for hit in hits), default=0)
    return [
        {
            "typology_id": hit["typology_id"],
            # BM25 scores are unbounded; dividing by the top score maps them to 0-1.
            # When every hit scored 0 there is nothing to normalise against, so report 0.0.
            "score": round(hit["score"] / top_score, 2) if top_score > 0 else 0.0,
        }
        for hit in hits
    ]


def _alert_sentence(alert: dict, signal_count: int) -> dict:
    if signal_count == 0:
        found = "no risk signals were found"
    elif signal_count == 1:
        found = "1 risk signal was found"
    else:
        found = f"{signal_count} risk signals were found"
    return {
        "sentence": (
            f"Alert {alert['alert_id']} for customer {alert['customer_id']} was raised by the "
            f"{alert['rule']} rule for {alert['window_start']} to {alert['window_end']}, and {found}."
        ),
        "citations": [alert["alert_id"], alert["customer_id"]],
    }


def _signal_sentence(signal: dict) -> dict:
    return {
        "sentence": f"Signal {signal['signal']} ({signal['severity']} severity): {signal['description']}",
        # A new list, de-duplicated with the order kept, so the draft never aliases the input.
        "citations": list(dict.fromkeys(signal["record_ids"])),
    }


def _typology_sentence(hit: dict) -> dict:
    return {
        "sentence": f"The closest typology match is {hit['title']} ({hit['typology_id']}).",
        "citations": [hit["typology_id"]],
    }
