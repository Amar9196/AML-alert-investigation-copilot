"""Ranking makes no LLM or tool call (Requirement 7.3).

queue_rows, override_rate_by_rule and overrides_panel_rows are pure functions of the
rows and events passed in. Every LLM and tool entry point is replaced here by a function
that records the call and raises, so a call from ranking fails the test.
"""
import importlib

import pytest

from app.logic import override_rate_by_rule, overrides_panel_rows, queue_rows

RULES = {f"ALT-{i:04d}": rule for i, rule in enumerate(
    ["STRUCTURING", "STRUCTURING", "RAPID_MOVEMENT", "HIGH_RISK_GEO", "ROUND_TRIP", "FAN_IN_OUT"], start=1)}


@pytest.fixture
def calls(monkeypatch):
    """Patch the LLM and tool entry points; the returned list collects any call made."""
    made: list[str] = []

    def tripwire(name):
        def fail(*args, **kwargs):
            made.append(name)
            raise AssertionError(f"ranking called {name}")
        return fail

    llm = importlib.import_module("agent.llm")
    tool_client = importlib.import_module("agent.tool_client")
    for obj, attr in [
        (llm, "get_provider"), (llm, "_post"),
        (llm.MockProvider, "generate"), (llm.ResponseCache, "generate"), (llm.Throttle, "generate"),
        (llm.AnthropicProvider, "generate"), (llm.OpenAICompatibleProvider, "generate"),
        (tool_client, "get_tools"), (tool_client, "_tools_dispatch"),
        (tool_client._Tools, "_dispatch"), (tool_client.StubTools, "_dispatch"),
        (tool_client.LocalTools, "_dispatch"),
    ]:
        monkeypatch.setattr(obj, attr, tripwire(f"{obj.__name__}.{attr}"))
    try:
        tools = importlib.import_module("tools")
        monkeypatch.setattr(tools, "dispatch", tripwire("tools.dispatch"), raising=False)
    except ImportError:
        pass
    return made


def _events():
    out = []
    for i in range(1, 7):
        out.append({"event_type": "ANALYST_DECISION", "alert_id": "ALT-0001" if i % 2 else "ALT-0002",
                    "payload": {"agrees_with_copilot": i % 3 == 0}})
    out.append({"event_type": "INVESTIGATION", "alert_id": "ALT-0001", "payload": {}})
    out.append(None)
    return out


def _alerts():
    return [{"alert_id": a, "customer_id": f"CUST-{a[-4:]}", "rule": r, "score": 0.5}
            for a, r in RULES.items()]


def _states():
    return {
        "ALT-0001": {"status": "investigated", "result": {"recommendation": "ESCALATE", "confidence": 0.8, "needs_review": True}},
        "ALT-0002": {"status": "investigated", "result": {"recommendation": "ESCALATE", "confidence": 0.8, "needs_review": False}},
        "ALT-0003": {"status": "investigated", "result": {"recommendation": "CLOSE", "confidence": 0.6, "needs_review": False}},
        "ALT-0004": {"status": "decided", "result": {"recommendation": "CLOSE", "confidence": 0.9, "needs_review": False}},
    }


def test_ranking_functions_make_no_llm_or_tool_call(calls):
    rows = override_rate_by_rule(_events(), RULES)
    ranked = queue_rows(_alerts(), _states(), override_rows=rows)
    panel = overrides_panel_rows(rows)

    assert calls == []
    assert len(ranked) == len(RULES)
    assert [r["priority"] for r in ranked] == list(range(1, len(RULES) + 1))
    assert {r["rule"] for r in panel} == set(RULES.values())
    assert all("effect" in r for r in panel)


def test_tripwires_are_active(calls):
    """Guard against a vacuous pass: calling a patched entry point does fail and record."""
    from agent import llm
    with pytest.raises(AssertionError):
        llm.get_provider({})
    assert calls == ["agent.llm.get_provider"]
