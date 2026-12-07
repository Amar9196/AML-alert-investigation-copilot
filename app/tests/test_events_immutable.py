"""Property 5: audit events are never mutated by the feedback logic.

Standard-library random with a fixed seed; no network, no AWS.
"""
import json
import random

from app.logic import alert_states, override_rate_by_rule, queue_rows

# Feature: media-and-feedback, Property 5: Events are never mutated
# Validates: Requirements 4.2

ITERATIONS = 150
RULES = ["STRUCTURING", "RAPID_MOVEMENT", "HIGH_RISK_GEO", "FAN_IN_OUT", "ROUND_TRIP", "PROFILE_MISMATCH"]
ALERT_IDS = [f"ALT-{i:04d}" for i in range(1, 13)]


def _scalar(rng):
    return rng.choice([None, True, False, 0, 3, -1.5, "", "x", "ALT-0001", "ANALYST_DECISION", [1, "a"], {"k": [None]}])


def _valid_event(rng):
    alert_id = rng.choice(ALERT_IDS)
    if rng.random() < 0.5:
        return {
            "event_type": "INVESTIGATION",
            "alert_id": alert_id,
            "payload": {
                "recommendation": rng.choice(["ESCALATE", "CLOSE"]),
                "confidence": rng.choice([0, 0.3, 0.8, 1, "bad", None]),
                "needs_review": rng.choice([True, False]),
                "noise": _scalar(rng),
            },
            "extra": _scalar(rng),
        }
    return {
        "event_type": "ANALYST_DECISION",
        "alert_id": alert_id,
        "actor": "analyst:a1",
        "payload": {"agrees_with_copilot": rng.choice([True, False, None, "no"]), "reason": _scalar(rng)},
        "extra": _scalar(rng),
    }


def _damaged_event(rng):
    kind = rng.randrange(7)
    if kind == 0:
        return None
    if kind == 1:
        return _scalar(rng)
    if kind == 2:
        return {}
    if kind == 3:
        event = _valid_event(rng)
        event.pop(rng.choice(list(event)))
        return event
    if kind == 4:
        event = _valid_event(rng)
        event["payload"] = _scalar(rng)
        return event
    if kind == 5:
        event = _valid_event(rng)
        # Hashable only: list/dict alert_ids make alert_states raise TypeError (reported separately).
        event["alert_id"] = rng.choice([None, True, 0, 3, "", "x", "ALT-0001"])
        return event
    return {"event_type": rng.choice(["ANALYST_DECISION", "INVESTIGATION", "OTHER", 5]), "payload": _scalar(rng)}


def _events(rng):
    return [
        _damaged_event(rng) if rng.random() < 0.3 else _valid_event(rng)
        for _ in range(rng.randrange(0, 40))
    ]


def _alerts(rng):
    ids = rng.sample(ALERT_IDS, rng.randrange(0, len(ALERT_IDS) + 1))
    return [
        {"alert_id": a, "customer_id": "CUST-0001", "rule": rng.choice(RULES), "score": round(rng.random(), 2)}
        for a in ids
    ]


def test_events_are_never_mutated():
    rng = random.Random(20260501)
    for _ in range(ITERATIONS):
        events = _events(rng)
        alerts = _alerts(rng)
        rules = {a["alert_id"]: a["rule"] for a in alerts}
        before = json.dumps(events, sort_keys=True)

        override_rows = override_rate_by_rule(events, rules)
        assert json.dumps(events, sort_keys=True) == before

        states = alert_states(events)
        assert json.dumps(events, sort_keys=True) == before

        queue_rows(alerts, states, override_rows=override_rows)
        assert json.dumps(events, sort_keys=True) == before

        queue_rows(alerts, states)
        assert json.dumps(events, sort_keys=True) == before
