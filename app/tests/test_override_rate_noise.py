"""Property test: override_rate_by_rule ignores noise (standard-library random, fixed seed)."""
import copy
import random

from app.logic import override_rate_by_rule

RULE_NAMES = ["STRUCTURING", "RAPID_MOVEMENT", "HIGH_RISK_GEO", "FAN_IN_OUT", "ROUND_TRIP", "PROFILE_MISMATCH"]
ITERATIONS = 200


def _decision(rng, alert_id, agrees, extras):
    payload = {"agrees_with_copilot": agrees}
    if extras:
        if rng.random() < 0.7:
            payload["reason"] = "r-" + str(rng.randint(0, 999))
        if rng.random() < 0.7:
            payload["actor"] = "analyst:a" + str(rng.randint(0, 9))
        if rng.random() < 0.5:
            payload["final_decision"] = rng.choice(["ESCALATE", "CLOSE"])
    event = {"event_type": "ANALYST_DECISION", "alert_id": alert_id, "payload": payload}
    if extras and rng.random() < 0.5:
        event["seq"] = rng.randint(0, 10**6)
    return event


def _noise(rng, in_scope_ids):
    kind = rng.choice(["none", "other_type", "out_of_scope", "non_dict", "no_payload"])
    if kind == "none":
        return None
    if kind == "other_type":
        return {
            "event_type": rng.choice(["INVESTIGATION", "OTHER"]),
            "alert_id": rng.choice(in_scope_ids),
            "payload": {"agrees_with_copilot": rng.choice([True, False])},
        }
    if kind == "out_of_scope":
        return _decision(rng, "ALT-X%04d" % rng.randint(0, 9999), rng.choice([True, False]), True)
    if kind == "non_dict":
        return rng.choice(["garbage", 42, ["x"], 3.5])
    return {"event_type": "ANALYST_DECISION", "alert_id": rng.choice(in_scope_ids), "payload": None}


def test_override_rate_noise_tolerance():
    # Feature: media-and-feedback, Property 1: Override rate is noise-tolerant and privacy-preserving
    # Validates: Requirements 2.1, 2.2, 2.4, 2.5
    rng = random.Random(20260101)
    for _ in range(ITERATIONS):
        rule_count = rng.randint(1, len(RULE_NAMES))
        names = rng.sample(RULE_NAMES, rule_count)
        rules = {"ALT-%04d" % i: rng.choice(names) for i in range(1, rng.randint(1, 15) + 1)}
        ids = list(rules)

        valid = [_decision(rng, rng.choice(ids), rng.choice([True, False]), False) for _ in range(rng.randint(0, 30))]

        mixed = []
        for event in valid:
            for _ in range(rng.randint(0, 2)):
                noise = _noise(rng, ids)
                mixed.append(noise)
            # same decision, now carrying extra fields that must not matter
            decorated = copy.deepcopy(event)
            decorated["payload"].update({"reason": "x", "actor": "analyst:z"})
            mixed.append(decorated)
        for _ in range(rng.randint(0, 10)):
            mixed.append(_noise(rng, ids))
        order = list(range(len(mixed)))
        # keep relative order of decisions irrelevant to counts; shuffle fully
        rng.shuffle(order)
        mixed = [mixed[i] for i in order]
        snapshot = copy.deepcopy(mixed)

        clean = override_rate_by_rule(valid, rules)
        noisy = override_rate_by_rule(mixed, rules)

        assert noisy == clean
        assert mixed == snapshot
        assert [row["rule"] for row in noisy] == sorted(set(rules.values()))
        for row in noisy:
            if row["decisions"] == 0:
                assert row["rate"] is None
            else:
                assert row["rate"] == row["overrides"] / row["decisions"]
