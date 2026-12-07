"""Nudging reorders alerts inside a tier and changes nothing else observable about a row."""
import random

from app import logic

RULES = ["STRUCTURING", "RAPID_MOVEMENT", "HIGH_RISK_GEO", "FAN_IN_OUT", "ROUND_TRIP", "PROFILE_MISMATCH"]
ITERATIONS = 200


def _scenario(rng):
    alerts, states = [], {}
    for i in range(rng.randint(1, 30)):
        alert_id = f"ALT-{i + 1:04d}"
        alerts.append({
            "alert_id": alert_id,
            "customer_id": f"CUST-{rng.randint(1, 50):04d}",
            "rule": rng.choice(RULES),
            "score": round(rng.random(), 2),
        })
        status = rng.choice(["new", "investigated", "decided"])
        if status != "new":
            states[alert_id] = {
                "status": status,
                "result": {
                    "recommendation": rng.choice(["ESCALATE", "CLOSE"]),
                    "confidence": round(rng.random(), 2),
                    "needs_review": rng.choice([True, False]),
                },
                "decision": {} if status == "decided" else None,
            }
    # nudges for every rule (including rules of tiers 3 and 5 rows), within +/- NUDGE_MAX
    nudges = {r: rng.uniform(-logic.NUDGE_MAX, logic.NUDGE_MAX) for r in RULES if rng.random() < 0.8}
    return alerts, states, nudges


def test_nudging_keeps_tier_id_set_and_displayed_fields():
    # Feature: media-and-feedback, Property 3: Nudging never changes tier, alert-ID set or displayed result fields
    # Validates: Requirements 3.6, 3.7, 4.1, 4.4
    rng = random.Random(20260301)
    for _ in range(ITERATIONS):
        alerts, states, nudges = _scenario(rng)
        base = {r["alert_id"]: r for r in logic.queue_rows(alerts, states, nudges={})}
        nudged = logic.queue_rows(alerts, states, nudges=nudges)

        assert {r["alert_id"] for r in nudged} == {a["alert_id"] for a in alerts}
        assert len(nudged) == len(alerts)
        assert [r["priority"] for r in nudged] == list(range(1, len(alerts) + 1))

        for row in nudged:
            assert logic._tier(row) == logic._tier(base[row["alert_id"]])
            state = states.get(row["alert_id"])
            if state:
                result = state["result"]
                assert row["recommendation"] == result["recommendation"]
                assert row["confidence"] == result["confidence"]
                assert row["needs_review"] == ("yes" if result["needs_review"] else "no")
            else:
                assert (row["recommendation"], row["confidence"], row["needs_review"]) == ("", 0.0, "")
            for field in ("customer_id", "rule", "score", "status"):
                assert row[field] == base[row["alert_id"]][field]

        # the tier sequence is the same non-decreasing sequence: nudging never moves a row across tiers
        assert [logic._tier(r) for r in nudged] == sorted(logic._tier(r) for r in nudged)
