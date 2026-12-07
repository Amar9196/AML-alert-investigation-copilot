"""Property test for the feedback nudge formula and sign (stdlib random, fixed seed)."""
import math
import random

from app.logic import MIN_SAMPLE, NUDGE_MAX, rule_nudge, rule_nudges

ITERATIONS = 300


# Feature: media-and-feedback, Property 2: Nudge formula and sign
def test_nudge_formula_and_sign():
    """**Validates: Requirements 3.1, 3.2, 3.3, 3.4**"""
    rng = random.Random(20260501)
    seen = {"below": 0, "neg": 0, "pos": 0, "zero": 0}
    for _ in range(ITERATIONS):
        decisions = rng.randint(0, 60)
        overrides = rng.randint(0, decisions)
        nudge = rule_nudge(decisions, overrides)

        assert abs(nudge) <= NUDGE_MAX + 1e-12
        if decisions < MIN_SAMPLE:
            assert nudge == 0.0
            seen["below"] += 1
            continue
        rate = overrides / decisions
        assert math.isclose(nudge, NUDGE_MAX * (1 - 2 * rate), abs_tol=1e-12)
        if rate > 0.5:
            assert nudge < 0
            seen["neg"] += 1
        elif rate < 0.5:
            assert nudge > 0
            seen["pos"] += 1
        else:
            assert nudge == 0
            seen["zero"] += 1
    assert seen["below"] and seen["neg"] and seen["pos"]


# Feature: media-and-feedback, Property 2: Nudge formula and sign
def test_rule_nudges_maps_each_rule():
    """**Validates: Requirements 3.1, 3.4**"""
    rng = random.Random(7)
    for _ in range(ITERATIONS):
        rows = []
        for i in range(rng.randint(0, 6)):
            d = rng.randint(0, 40)
            rows.append({"rule": f"R{i}", "decisions": d, "overrides": rng.randint(0, d)})
        out = rule_nudges(rows)
        assert set(out) == {r["rule"] for r in rows}
        for r in rows:
            assert out[r["rule"]] == rule_nudge(r["decisions"], r["overrides"])
