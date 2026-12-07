# Feature: media-and-feedback, Property 4: Deterministic, ties broken by alert ID
"""queue_rows is deterministic, and rows tied on tier, adjusted confidence and score
sort by ascending alert ID. Validates: Requirements 3.8, 3.9."""
import copy
import random

from app.logic import queue_rows

ITERATIONS = 150
RULES = ["STRUCTURING", "RAPID_MOVEMENT", "HIGH_RISK_GEO", "FAN_IN_OUT", "ROUND_TRIP", "PROFILE_MISMATCH"]


def _state(rng, confidence):
    kind = rng.choice(["new", "ESCALATE", "CLOSE", "decided"])
    if kind == "new":
        return None
    result = {
        "recommendation": "CLOSE" if kind == "CLOSE" else "ESCALATE",
        "confidence": confidence,
        "needs_review": rng.random() < 0.5,
    }
    return {"status": "decided" if kind == "decided" else "investigated", "result": result, "decision": None}


def _make(rng, alert_id, rule, score, confidence):
    alert = {"alert_id": alert_id, "customer_id": "CUST-0001", "rule": rule, "score": score}
    return alert, _state(rng, confidence)


def _nudges(rng):
    return {rule: rng.uniform(-0.05, 0.05) for rule in RULES if rng.random() < 0.8}


def test_queue_rows_is_deterministic():
    rng = random.Random(20260101)
    for _ in range(ITERATIONS):
        alerts, states = [], {}
        for n in rng.sample(range(1, 200), rng.randint(0, 25)):
            alert_id = f"ALT-{n:04d}"
            alert, state = _make(rng, alert_id, rng.choice(RULES), round(rng.random(), 2), round(rng.random(), 2))
            alerts.append(alert)
            if state:
                states[alert_id] = state
        nudges = _nudges(rng)
        args = (alerts, states)
        before = copy.deepcopy((alerts, states, nudges))
        first = queue_rows(*args, nudges=nudges)
        second = queue_rows(*args, nudges=nudges)
        assert first == second
        assert [r["alert_id"] for r in first] == [r["alert_id"] for r in second]
        assert (alerts, states, nudges) == before


def test_equal_adjusted_confidence_and_score_sort_by_alert_id():
    rng = random.Random(20260102)
    for _ in range(ITERATIONS):
        # One shared rule, confidence, score and state kind, so tier, nudge, adjusted
        # confidence and score are equal by construction.
        rule, score, confidence = rng.choice(RULES), round(rng.random(), 2), round(rng.random(), 2)
        state = _state(rng, confidence)
        ids = [f"ALT-{n:04d}" for n in rng.sample(range(1, 500), rng.randint(2, 12))]
        alerts = [{"alert_id": i, "customer_id": "CUST-0001", "rule": rule, "score": score} for i in ids]
        states = {i: copy.deepcopy(state) for i in ids} if state else {}
        nudges = {rule: rng.uniform(-0.05, 0.05)}
        rng.shuffle(alerts)
        out = queue_rows(alerts, states, nudges=nudges)
        assert [r["alert_id"] for r in out] == sorted(ids)


def test_tie_break_among_other_rows():
    rng = random.Random(20260103)
    for _ in range(ITERATIONS):
        rule, score, confidence = rng.choice(RULES), round(rng.random(), 2), round(rng.random(), 2)
        state = _state(rng, confidence)
        tied = [f"ALT-{n:04d}" for n in rng.sample(range(1, 100), rng.randint(2, 6))]
        alerts = [{"alert_id": i, "customer_id": "CUST-0001", "rule": rule, "score": score} for i in tied]
        states = {i: copy.deepcopy(state) for i in tied} if state else {}
        for n in rng.sample(range(100, 200), rng.randint(0, 10)):
            alert_id = f"ALT-{n:04d}"
            alert, other = _make(rng, alert_id, rng.choice(RULES), round(rng.random(), 2), round(rng.random(), 2))
            alerts.append(alert)
            if other:
                states[alert_id] = other
        rng.shuffle(alerts)
        out = queue_rows(alerts, states, nudges=_nudges(rng))
        order = [r["alert_id"] for r in out if r["alert_id"] in set(tied)]
        assert order == sorted(tied)
