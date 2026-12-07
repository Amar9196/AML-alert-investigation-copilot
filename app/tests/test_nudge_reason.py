"""Property test for the priority reason text.

Feature: media-and-feedback, Property 6: Priority reason reflects the nudge exactly when present
Validates: Requirements 5.1, 5.2, 5.3
"""
import random
import re

from app.logic import MIN_SAMPLE, NUDGED_TIERS, _priority_reason, _tier, queue_rows, rule_nudge

RULES = ["STRUCTURING", "RAPID_MOVEMENT", "HIGH_RISK_GEO", "FAN_IN_OUT", "ROUND_TRIP", "PROFILE_MISMATCH"]
ID_PATTERN = re.compile(r"CUST-|ACC-|TXN-|CP-|ALT-|\d{4,}")
ITERATIONS = 200


def _random_row(rng: random.Random, rule: str) -> dict:
    status = rng.choice(["new", "investigated", "decided"])
    if status == "new":
        return {"status": status, "rule": rule, "recommendation": "", "needs_review": ""}
    return {
        "status": status,
        "rule": rule,
        "recommendation": rng.choice(["ESCALATE", "CLOSE"]),
        "needs_review": rng.choice(["yes", "no"]),
    }


def test_reason_without_nudge_is_the_unnudged_text():
    # Feature: media-and-feedback, Property 6: Priority reason reflects the nudge exactly when present
    rng = random.Random(6001)
    for _ in range(ITERATIONS):
        row = _random_row(rng, rng.choice(RULES))
        base = _priority_reason(row)
        counts = (rng.randint(0, 50), rng.randint(0, 50))
        assert _priority_reason(row, 0.0, counts) == base
        assert _priority_reason(row, 0.0) == base
        assert "feedback" not in base


def test_reason_with_nudge_names_rule_counts_and_direction_only():
    # Feature: media-and-feedback, Property 6: Priority reason reflects the nudge exactly when present
    rng = random.Random(6002)
    for _ in range(ITERATIONS):
        rule = rng.choice(RULES)
        row = _random_row(rng, rule)
        decisions = rng.randint(MIN_SAMPLE, 60)
        overrides = rng.randint(0, decisions)
        nudge = rule_nudge(decisions, overrides)
        if nudge == 0 or _tier(row) not in NUDGED_TIERS:
            continue
        base = _priority_reason(row)
        text = _priority_reason(row, nudge, (overrides, decisions))
        assert text.startswith(base)
        assert rule in text
        assert f"{overrides}/{decisions}" in text
        assert (" up" in text) == (nudge > 0)
        assert (" down" in text) == (nudge < 0)
        for other in RULES:
            if other != rule:
                assert other not in text
        assert not ID_PATTERN.search(text.replace(f"{overrides}/{decisions}", ""))


def test_queue_rows_reason_reflects_rule_feedback():
    # Feature: media-and-feedback, Property 6: Priority reason reflects the nudge exactly when present
    rng = random.Random(6003)
    checked_nudged = 0
    for _ in range(ITERATIONS):
        override_rows = []
        for rule in RULES:
            decisions = rng.randint(0, 20)
            override_rows.append({"rule": rule, "decisions": decisions, "overrides": rng.randint(0, decisions), "rate": 0.0})
        alerts, states = [], {}
        for i in range(rng.randint(1, 12)):
            alert_id = f"ALT-{i + 1:04d}"
            alerts.append({"alert_id": alert_id, "customer_id": f"CUST-{i + 1:04d}", "rule": rng.choice(RULES), "score": rng.random()})
            kind = rng.choice(["new", "investigated", "decided"])
            if kind != "new":
                states[alert_id] = {
                    "status": kind,
                    "result": {
                        "recommendation": rng.choice(["ESCALATE", "CLOSE"]),
                        "confidence": rng.random(),
                        "needs_review": rng.choice([True, False]),
                    },
                    "decision": None,
                }
        plain = {r["alert_id"]: r["priority_reason"] for r in queue_rows(alerts, states)}
        counts = {r["rule"]: (r["overrides"], r["decisions"]) for r in override_rows}
        for r in queue_rows(alerts, states, override_rows=override_rows):
            rule = r["rule"]
            overrides, decisions = counts[rule]
            nudge = rule_nudge(decisions, overrides)
            nudged = nudge != 0 and _tier(r) in NUDGED_TIERS
            if not nudged:
                assert r["priority_reason"] == plain[r["alert_id"]]
                continue
            checked_nudged += 1
            text = r["priority_reason"]
            assert text.startswith(plain[r["alert_id"]])
            assert rule in text and f"{overrides}/{decisions}" in text
            assert (" up" in text) if nudge > 0 else (" down" in text)
            assert all(other not in text for other in RULES if other != rule)
            assert not ID_PATTERN.search(text.replace(f"{overrides}/{decisions}", ""))
    assert checked_nudged > 0
