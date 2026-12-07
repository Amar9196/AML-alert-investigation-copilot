"""Property test for the Analyst overrides panel effect text."""

import random

from app.logic import MIN_SAMPLE, NUDGE_MAX, overrides_panel_rows

SEED = 20260507
RULES = ["STRUCTURING", "RAPID_MOVEMENT", "HIGH_RISK_GEO", "FAN_IN_OUT", "ROUND_TRIP", "PROFILE_MISMATCH"]


def _row(rule: str, decisions: int, overrides: int) -> dict:
    return {
        "rule": rule,
        "decisions": decisions,
        "overrides": overrides,
        "rate": overrides / decisions if decisions else None,
    }


def _expected_effect(decisions: int, overrides: int) -> str:
    if decisions < MIN_SAMPLE:
        return "none (needs 5 decisions)"
    # Compare 2 * overrides to decisions in integers to avoid float rounding.
    if 2 * overrides < decisions:
        return "rises"
    if 2 * overrides > decisions:
        return "sinks"
    return "none"


# Feature: media-and-feedback, Property 7: Overrides panel effect text matches the nudge sign
# Validates: Requirements 6.2, 6.3, 6.4
def test_effect_text_matches_nudge_sign():
    rng = random.Random(SEED)
    for _ in range(300):
        decisions = rng.randint(0, 20)
        overrides = rng.randint(0, decisions)
        row = _row(rng.choice(RULES), decisions, overrides)
        out = overrides_panel_rows([row])
        assert len(out) == 1
        assert out[0]["effect"] == _expected_effect(decisions, overrides), (decisions, overrides)
        assert {k: out[0][k] for k in row} == row


# Feature: media-and-feedback, Property 7: Overrides panel effect text matches the nudge sign
# Validates: Requirements 6.2, 6.3, 6.4
def test_effect_text_over_whole_input_range_and_multi_row_lists():
    for decisions in range(0, 21):
        for overrides in range(0, decisions + 1):
            out = overrides_panel_rows([_row("STRUCTURING", decisions, overrides)])
            assert out[0]["effect"] == _expected_effect(decisions, overrides), (decisions, overrides)

    rng = random.Random(SEED + 1)
    for _ in range(100):
        rows = []
        for rule in RULES:
            d = rng.randint(0, 20)
            rows.append(_row(rule, d, rng.randint(0, d)))
        out = overrides_panel_rows(rows)
        assert [r["rule"] for r in out] == [r["rule"] for r in rows]
        for src, dst in zip(rows, out):
            assert dst["effect"] == _expected_effect(src["decisions"], src["overrides"])
            assert set(dst) == set(src) | {"effect"}


def test_empty_input_gives_empty_output():
    assert overrides_panel_rows([]) == []
    assert NUDGE_MAX > 0
