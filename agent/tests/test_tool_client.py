"""Tests for agent.tool_client.

Properties 2-4 (tool client projection, stub isolation, tool selection rule) are
checked with example tables. Tests that need the `tools` package put a
stand-in module in sys.modules, so nothing under tools/ is read or written. Every
test starts with AMLCP_TOOLS cleared, so the caller's shell cannot leak in.
"""
import json
import sys
import traceback
import types

import pytest

from agent.tool_client import LocalTools, StubTools, ToolError, get_tools
from contracts import SAMPLES_DIR

CONFIG = {"backend": "local", "data_dir": "/srv/app/data/sample"}

SAMPLE_FILES = {
    "get_alert": "alert.json",
    "get_customer": "customer.json",
    "get_transactions": "transactions.json",
    "get_counterparties": "counterparties.json",
    "compute_signals": "signals.json",
    "search_typologies": "typology_hits.json",
}
WINDOW = {"window_start": "2026-07-01", "window_end": "2026-07-14"}
# One valid request per action for the ALT-0001 / CUST-0001 sample case.
SAMPLE_REQUESTS = {
    "get_alert": {"alert_id": "ALT-0001"},
    "get_customer": {"customer_id": "CUST-0001"},
    "get_transactions": {"customer_id": "CUST-0001", **WINDOW, "lookback_days": 90},
    "get_counterparties": {"customer_id": "CUST-0001", **WINDOW},
    "compute_signals": {"alert_id": "ALT-0001", "lookback_days": 90},
    "search_typologies": {"query": "STRUCTURING sub_threshold_cash income_mismatch", "top_k": 3},
}


def read(name):
    return json.loads((SAMPLES_DIR / name).read_text(encoding="utf-8"))


def ok_response(action, data):
    return {"ok": True, "action": action, "data": data, "error": None}


def error_response(action, code, message):
    return {"ok": False, "action": action, "data": None, "error": {"code": code, "message": message}}


class FakeDispatch:
    """Stands in for tools.dispatch: records (request, config) and answers with reply(request)."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def __call__(self, request, config):
        self.calls.append((request, config))
        return self.reply(request)


def tools_module(**attrs):
    module = types.ModuleType("tools")
    for name, value in attrs.items():
        setattr(module, name, value)
    return module


def install_tools(monkeypatch, module):
    """Make `import tools` return `module` for this test. None makes the import fail."""
    monkeypatch.setitem(sys.modules, "tools", module)


def install_dispatch(monkeypatch, reply):
    dispatch = FakeDispatch(reply)
    install_tools(monkeypatch, tools_module(dispatch=dispatch))
    return dispatch


@pytest.fixture(autouse=True)
def clear_tools_env(monkeypatch):
    monkeypatch.delenv("AMLCP_TOOLS", raising=False)


# --- call: projection and contract checks ------------------------------------


@pytest.mark.parametrize("action", SAMPLE_FILES)
def test_call_returns_data_on_ok(monkeypatch, action):
    """Property 2: an ok response gives back exactly its `data` payload.

    **Validates: Requirements 2.1**
    """
    data = read(SAMPLE_FILES[action])
    install_dispatch(monkeypatch, lambda request: ok_response(action, data))
    assert LocalTools(CONFIG).call(action, SAMPLE_REQUESTS[action]) == data


@pytest.mark.parametrize(
    "action,code,message",
    [
        ("get_alert", "NOT_FOUND", "Alert not found"),
        ("get_customer", "NOT_FOUND", "Customer not found"),
        ("get_transactions", "INVALID_REQUEST", "window_end is before window_start"),
        ("compute_signals", "BACKEND_ERROR", "Signal computation failed"),
        ("search_typologies", "BACKEND_ERROR", ""),
    ],
)
def test_call_raises_toolerror_on_not_ok(monkeypatch, action, code, message):
    """Property 2: a not-ok response raises ToolError with its code and message.

    **Validates: Requirements 2.2**
    """
    install_dispatch(monkeypatch, lambda request: error_response(action, code, message))
    with pytest.raises(ToolError) as caught:
        LocalTools(CONFIG).call(action, SAMPLE_REQUESTS[action])
    assert (caught.value.code, caught.value.message) == (code, message)


SAMPLE_NAME = read("customer.json")["customer"]["name"]
SENTINEL_NAME = "Sentinel Q. Customer"
SENTINEL_MEMO = "memo-sentinel " * 11  # 154 characters, over the 140 limit
SENTINEL_AMOUNT = -4321.98


def bad_responses():
    """Malformed replies by case: (requested action, reply). The last cases hold
    values that jsonschema's own error message would quote."""
    alert = read("alert.json")
    customer = read("customer.json")
    renamed = read("customer.json")
    renamed["customer"]["segment"] = SENTINEL_NAME
    long_memo = read("transactions.json")
    long_memo["transactions"][0]["memo"] = SENTINEL_MEMO
    negative = read("transactions.json")
    negative["transactions"][0]["amount"] = SENTINEL_AMOUNT
    return {
        "not-an-object": ("get_alert", None),
        "missing-error-key": ("get_alert", {"ok": True, "action": "get_alert", "data": alert}),
        "ok-with-error": ("get_alert", {**ok_response("get_alert", alert), "error": {"code": "NOT_FOUND", "message": "x"}}),
        "not-ok-with-data": ("get_alert", {**error_response("get_alert", "NOT_FOUND", "x"), "data": alert}),
        "data-of-another-shape": ("get_customer", ok_response("get_customer", alert)),
        "reply-to-another-action": ("get_customer", ok_response("get_alert", alert)),
        "data-not-an-object": ("get_customer", ok_response("get_customer", [customer])),
        "name-in-enum-field": ("get_customer", ok_response("get_customer", renamed)),
        "memo-too-long": ("get_transactions", ok_response("get_transactions", long_memo)),
        "negative-amount": ("get_transactions", ok_response("get_transactions", negative)),
    }


BAD_RESPONSES = bad_responses()


@pytest.mark.parametrize("case", BAD_RESPONSES)
def test_response_is_schema_validated(monkeypatch, case):
    """Every reply is checked against the ToolResponse contract and must answer the
    requested action. A bad one raises BACKEND_ERROR, and neither the message nor
    the traceback quotes a field value, so names, amounts and memos stay out.

    **Validates: Requirements 2.3**
    """
    action, response = BAD_RESPONSES[case]
    install_dispatch(monkeypatch, lambda request: response)
    with pytest.raises(ToolError) as caught:
        LocalTools(CONFIG).call(action, SAMPLE_REQUESTS[action])
    assert caught.value.code == "BACKEND_ERROR"
    shown = "".join(traceback.format_exception(caught.value))
    for value in (SAMPLE_NAME, SENTINEL_NAME, "memo-sentinel", "4321.98"):
        assert value not in shown, value


BAD_REQUESTS = {
    "unknown-action": ("delete_alert", {"alert_id": "ALT-0001"}),
    "missing-param": ("get_alert", {}),
    "malformed-id": ("get_alert", {"alert_id": "alt-1"}),
    "unexpected-param": ("get_alert", {"alert_id": "ALT-0001", "extra": 1}),
    "missing-window": ("get_transactions", {"customer_id": "CUST-0001"}),
    "empty-query": ("search_typologies", {"query": ""}),
    "params-not-an-object": ("get_customer", None),
}


@pytest.mark.parametrize("case", BAD_REQUESTS)
def test_request_is_schema_validated(monkeypatch, case):
    """A request that breaks the ToolRequest contract raises INVALID_REQUEST from
    both backends before anything is dispatched, so a pipeline bug shows up on the
    stub the same way it would on the tools."""
    action, params = BAD_REQUESTS[case]
    dispatch = install_dispatch(monkeypatch, lambda request: None)
    for backend in (StubTools(), LocalTools(CONFIG)):
        with pytest.raises(ToolError) as caught:
            backend.call(action, params)
        assert caught.value.code == "INVALID_REQUEST"
    assert dispatch.calls == []


# --- StubTools ----------------------------------------------------------------


@pytest.mark.parametrize("action", SAMPLE_FILES)
def test_stub_returns_sample_payloads(action):
    """StubTools answers the ALT-0001 / CUST-0001 case with the sample `data`
    payloads, as a fresh object on every call.

    **Validates: Requirements 2.4**
    """
    stub = StubTools()
    expected = read(SAMPLE_FILES[action])
    first = stub.call(action, SAMPLE_REQUESTS[action])
    assert first == expected
    first.clear()  # a caller changing its copy must not change the next answer
    assert stub.call(action, SAMPLE_REQUESTS[action]) == expected


@pytest.mark.parametrize(
    "action,params",
    [
        ("get_alert", {"alert_id": "ALT-0002"}),
        ("get_alert", {"alert_id": "ALT-9999"}),
        ("compute_signals", {"alert_id": "ALT-0010"}),
        ("get_customer", {"customer_id": "CUST-0002"}),
        ("get_transactions", {"customer_id": "CUST-0200", **WINDOW}),
        ("get_counterparties", {"customer_id": "CUST-1000", **WINDOW, "lookback_days": 0}),
    ],
)
def test_stub_unknown_id_not_found(action, params):
    """Property 3: any alert or customer other than ALT-0001 / CUST-0001 is NOT_FOUND.

    **Validates: Requirements 2.5**
    """
    with pytest.raises(ToolError) as caught:
        StubTools().call(action, params)
    assert caught.value.code == "NOT_FOUND"


# --- LocalTools ---------------------------------------------------------------


def test_local_dispatches_via_tools(monkeypatch):
    """LocalTools passes {action, params} and its config to tools.dispatch, which is
    looked up when the call is made, not when LocalTools is built.

    **Validates: Requirements 2.6**
    """
    install_tools(monkeypatch, None)  # `import tools` fails while LocalTools is built
    local = LocalTools(CONFIG)
    alert = {**read("alert.json"), "alert_id": "ALT-0042"}
    dispatch = install_dispatch(monkeypatch, lambda request: ok_response("get_alert", alert))
    params = {"alert_id": "ALT-0042"}
    assert local.call("get_alert", params) == alert
    assert dispatch.calls == [({"action": "get_alert", "params": params}, CONFIG)]
    assert dispatch.calls[0][1] is CONFIG


# --- get_tools ----------------------------------------------------------------


def test_get_tools_env_stub(monkeypatch):
    """Property 4: AMLCP_TOOLS=stub selects StubTools even when tools.dispatch
    exists, and the stub never calls it.

    **Validates: Requirements 2.7**
    """
    dispatch = install_dispatch(monkeypatch, lambda request: None)
    monkeypatch.setenv("AMLCP_TOOLS", "stub")
    backend = get_tools(CONFIG)
    assert type(backend) is StubTools
    assert backend.call("get_alert", SAMPLE_REQUESTS["get_alert"]) == read("alert.json")
    assert dispatch.calls == []


def test_get_tools_env_local(monkeypatch):
    """Property 4: AMLCP_TOOLS=local selects LocalTools even without tools.dispatch.
    Its calls then fail with BACKEND_ERROR instead of falling back to the samples.

    **Validates: Requirements 2.8**
    """
    install_tools(monkeypatch, tools_module())  # like today's tools/: no dispatch
    monkeypatch.setenv("AMLCP_TOOLS", "local")
    backend = get_tools(CONFIG)
    assert type(backend) is LocalTools
    assert backend.config is CONFIG
    with pytest.raises(ToolError) as caught:
        backend.call("get_alert", SAMPLE_REQUESTS["get_alert"])
    assert caught.value.code == "BACKEND_ERROR"


# States of the `tools` package in which there is no callable tools.dispatch.
NO_DISPATCH = {
    "package-missing": lambda: None,  # None in sys.modules makes `import tools` fail
    "no-dispatch-attribute": tools_module,  # today's tools/: a namespace package with only .gitkeep
    "dispatch-is-a-module": lambda: tools_module(dispatch=types.ModuleType("tools.dispatch")),
}


@pytest.mark.parametrize("env_value", [None, ""], ids=["env-unset", "env-empty"])
@pytest.mark.parametrize("state", NO_DISPATCH)
def test_get_tools_defaults_to_stub_without_dispatch(monkeypatch, state, env_value):
    """Property 4: with AMLCP_TOOLS unset or empty and no callable tools.dispatch,
    get_tools selects StubTools.

    **Validates: Requirements 2.9**
    """
    if env_value is not None:
        monkeypatch.setenv("AMLCP_TOOLS", env_value)
    install_tools(monkeypatch, NO_DISPATCH[state]())
    assert type(get_tools(CONFIG)) is StubTools


@pytest.mark.parametrize("env_value", [None, ""], ids=["env-unset", "env-empty"])
def test_get_tools_defaults_to_local_with_dispatch(monkeypatch, env_value):
    """Property 4: with AMLCP_TOOLS unset or empty and a callable tools.dispatch,
    get_tools selects LocalTools with the given config.

    **Validates: Requirements 2.9**
    """
    if env_value is not None:
        monkeypatch.setenv("AMLCP_TOOLS", env_value)
    install_dispatch(monkeypatch, lambda request: None)
    backend = get_tools(CONFIG)
    assert type(backend) is LocalTools
    assert backend.config is CONFIG


@pytest.mark.parametrize("env_value", ["aws", "Stub", "LOCAL", "lambda"])
def test_get_tools_rejects_unknown_env_value(monkeypatch, env_value):
    """An AMLCP_TOOLS value other than stub or local is a configuration error, not
    a quiet choice of backend."""
    monkeypatch.setenv("AMLCP_TOOLS", env_value)
    with pytest.raises(ValueError, match="AMLCP_TOOLS"):
        get_tools(CONFIG)


def test_get_tools_broken_tools_package_raises(monkeypatch, tmp_path):
    """A `tools` package that exists but fails to import (here, a missing
    dependency) raises instead of quietly selecting the sample data."""
    package = tmp_path / "tools"
    package.mkdir()
    (package / "__init__.py").write_text("import amlcp_missing_dependency\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "tools", raising=False)
    with pytest.raises(ModuleNotFoundError) as caught:
        get_tools(CONFIG)
    assert caught.value.name == "amlcp_missing_dependency"
