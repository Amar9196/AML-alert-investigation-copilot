"""Tool client: one validated way to call the evidence tools, whatever serves them.

`get_tools(config)` returns a backend whose `call(action, params)` returns the
response `data` or raises `ToolError`:

- `LocalTools`, the default backend, hands each request to the
  `tools.dispatch(request, config)`, imported when a call is made. It answers for
  every alert in the data the config points at.
- `StubTools` answers only the ALT-0001 / CUST-0001 case from contracts/samples/.
  get_tools picks it when AMLCP_TOOLS=stub, or when `tools.dispatch` is not
  available, as in a checkout without the `tools` package.

Both backends share `call`. It checks the request against the ToolRequest contract
before sending it, and checks the reply against the ToolResponse contract (and that
it answers the requested action) before using it. Error messages name actions,
record IDs and schema locations only. They never quote field values, so customer
names, amounts and memo text cannot reach an exception or a log.
"""
from __future__ import annotations

import importlib
import json
import os

from jsonschema import ValidationError

from contracts import SAMPLES_DIR, validate

TOOLS_ENV = "AMLCP_TOOLS"

# The one case in contracts/samples/, keyed by the request param that names it.
STUB_IDS = {"alert_id": "ALT-0001", "customer_id": "CUST-0001"}

# action -> (sample file holding its `data` payload, request param naming the record).
# search_typologies takes a free-text query, not a record ID, so every query gets the sample hits.
STUB_ROUTES = {
    "get_alert": ("alert.json", "alert_id"),
    "get_customer": ("customer.json", "customer_id"),
    "get_transactions": ("transactions.json", "customer_id"),
    "get_counterparties": ("counterparties.json", "customer_id"),
    "compute_signals": ("signals.json", "alert_id"),
    "search_typologies": ("typology_hits.json", None),
    "screen_media": ("media_screening.json", "alert_id"),
}


class ToolError(Exception):
    """A tool call failed. `code` is NOT_FOUND, INVALID_REQUEST or BACKEND_ERROR."""

    def __init__(self, code: str, message: str):
        super().__init__(code, message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class _Tools:
    """Client half shared by the backends. Subclasses implement `_dispatch`."""

    def call(self, action: str, params: dict) -> dict:
        """Send {action, params} and return the response `data`.

        Raises ToolError with:
        - INVALID_REQUEST when the request breaks the ToolRequest contract (nothing is sent);
        - BACKEND_ERROR when the reply breaks the ToolResponse contract or answers another action;
        - the reply's own code and message when `ok` is false.
        """
        request = {"action": action, "params": params}
        _check("ToolRequest", request, "INVALID_REQUEST", f"{action} request")
        response = self._dispatch(request)
        _check("ToolResponse", response, "BACKEND_ERROR", f"{action} response")
        if response["action"] != action:
            raise ToolError("BACKEND_ERROR", f"{action} request got a {response['action']} response")
        if not response["ok"]:
            raise ToolError(response["error"]["code"], response["error"]["message"])
        return response["data"]

    def _dispatch(self, request: dict) -> dict:
        """Return the ToolResponse for a request that passed the ToolRequest check."""
        raise NotImplementedError


class StubTools(_Tools):
    """Serves the contracts/samples/ payloads for ALT-0001 / CUST-0001.

    Any other alert or customer ID gets NOT_FOUND. Window, lookback and top_k
    params are accepted and ignored. Each call reads the sample file again, so
    callers may change what they get back.
    """

    def _dispatch(self, request: dict) -> dict:
        action, params = request["action"], request["params"]
        filename, id_param = STUB_ROUTES[action]
        if id_param is not None and params[id_param] != STUB_IDS[id_param]:
            # The ID passed the ToolRequest pattern check, so it is a bare record ID.
            message = f"No sample record for {id_param} {params[id_param]}"
            return {"ok": False, "action": action, "data": None, "error": {"code": "NOT_FOUND", "message": message}}
        data = json.loads((SAMPLES_DIR / filename).read_text(encoding="utf-8"))
        return {"ok": True, "action": action, "data": data, "error": None}


class LocalTools(_Tools):
    """the in-process tools, reached through `tools.dispatch(request, config)`.

    `tools` is imported when a call is made, not when the object is built, so the
    object can be created where `tools.dispatch` is not available. Each call then
    raises ToolError BACKEND_ERROR instead of falling back to the samples.
    """

    def __init__(self, config: dict):
        self.config = config

    def _dispatch(self, request: dict) -> dict:
        dispatch = _tools_dispatch()
        if dispatch is None:
            raise ToolError("BACKEND_ERROR", "tools.dispatch is not available")
        return dispatch(request, self.config)


def get_tools(config: dict) -> StubTools | LocalTools:
    """AMLCP_TOOLS=stub|local wins; else LocalTools if tools.dispatch exists, else StubTools.

    An empty AMLCP_TOOLS counts as unset. Any other value raises ValueError rather
    than quietly picking a backend.
    """
    choice = os.environ.get(TOOLS_ENV, "")
    if choice == "stub":
        return StubTools()
    if choice == "local":
        return LocalTools(config)
    if choice:
        raise ValueError(f"{TOOLS_ENV} must be 'stub' or 'local', not {choice!r}")
    return LocalTools(config) if _tools_dispatch() is not None else StubTools()


def _check(contract: str, obj, code: str, subject: str) -> None:
    """Raise ToolError(code) if obj breaks `contract`, naming only the failing schema
    keyword and location. jsonschema's own message quotes the offending value, which
    may be a name, amount or memo, so neither it nor the ValidationError is kept."""
    try:
        validate(contract, obj)
        return
    except ValidationError as exc:
        location = "/".join(str(part) for part in exc.absolute_path) or "(root)"
        message = f"{subject} failed {contract} validation: {exc.validator} at {location}"
    # Raised outside the except block, so the ValidationError is not chained as context.
    raise ToolError(code, message)


def _tools_dispatch():
    """Return the `tools.dispatch`, or None when it is not available.

    The `tools` package merged from main provides `dispatch`, so in this repository
    it is available and get_tools defaults to LocalTools. No `tools` package, or a
    `tools` package without a callable `dispatch`, counts as not available. An
    ImportError from inside an existing `tools` package, such as a missing
    dependency, is raised, so a broken install never falls back to sample data
    unnoticed.
    """
    try:
        tools = importlib.import_module("tools")
    except ImportError as exc:
        if exc.name != "tools":
            raise
        return None
    dispatch = getattr(tools, "dispatch", None)
    return dispatch if callable(dispatch) else None
