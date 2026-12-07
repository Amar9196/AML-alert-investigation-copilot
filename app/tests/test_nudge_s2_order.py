"""No feedback events gives the plain S2 order (requirement 3.10).

Corollary of the nudge being 0 below MIN_SAMPLE (an empty event list gives zero
decisions for every rule) and of the tier being unchanged.
"""
from app.logic import override_rate_by_rule, queue_rows


def _alert(alert_id, rule, score):
    return {"alert_id": alert_id, "customer_id": "CUS-1", "rule": rule, "score": score}


def _state(status, recommendation="CLOSE", confidence=0.5, needs_review=False):
    result = {"recommendation": recommendation, "confidence": confidence, "needs_review": needs_review}
    return {"status": status, "result": result, "decision": None}


ALERTS = [
    _alert("A0", "STRUCTURING", 10),
    _alert("A1", "ROUND_TRIP", 20),
    _alert("A2", "STRUCTURING", 30),
    _alert("A3", "ROUND_TRIP", 40),
    _alert("A4", "FAN_IN_OUT", 50),
    _alert("A5", "STRUCTURING", 60),
    _alert("A6", "ROUND_TRIP", 70),
]
STATES = {
    "A0": _state("investigated", "CLOSE", 0.5),
    "A1": _state("decided", "ESCALATE", 0.9),
    "A2": _state("investigated", "ESCALATE", 0.8),
    "A3": _state("investigated", "ESCALATE", 0.8),
    "A4": _state("investigated", "CLOSE", 0.4, needs_review=True),
    "A6": _state("investigated", "ESCALATE", 0.6, needs_review=True),
}  # A5 is new

# Plain S2 order: tier, then higher confidence, higher score, alert ID.
S2_ORDER = ["A6", "A3", "A2", "A4", "A5", "A0", "A1"]


def test_no_events_keeps_s2_order():
    plain = queue_rows(ALERTS, STATES)
    rules = {a["alert_id"]: a["rule"] for a in ALERTS}
    empty = queue_rows(ALERTS, STATES, override_rows=override_rate_by_rule([], rules))

    assert [r["alert_id"] for r in plain] == S2_ORDER
    assert empty == plain
    assert queue_rows(ALERTS, STATES, override_rows=[]) == plain
    assert queue_rows(ALERTS, STATES, nudges={}) == plain
    assert all("feedback" not in r["priority_reason"] for r in empty)
