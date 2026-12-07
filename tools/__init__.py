"""In-process tools for the AML copilot.

    from tools import dispatch
    dispatch({"action": "get_alert", "params": {"alert_id": "ALT-0001"}}, config)

dispatch() validates the request, never raises, and always returns the response envelope:
    {"ok": bool, "action": str, "data": object | None, "error": None | {"code": str, "message": str}}
Error messages never contain customer data.
"""
from __future__ import annotations

import re
from datetime import date

from tools import actions

_ID_PATTERNS = {
    "alert_id": re.compile(r"^ALT-\d{4,}$"),
    "customer_id": re.compile(r"^CUST-\d{4,}$"),
}
_WINDOW = ("window_start", "window_end")

# action -> (required params, optional params with defaults, handler)
_SPEC = {
    "get_alert": (("alert_id",), {}, actions.get_alert),
    "get_customer": (("customer_id",), {}, actions.get_customer),
    "get_transactions": (("customer_id",) + _WINDOW, {"lookback_days": 90}, actions.get_transactions),
    "get_counterparties": (("customer_id",) + _WINDOW, {"lookback_days": 90}, actions.get_counterparties),
    "compute_signals": (("alert_id",), {"lookback_days": 90, "dispositions": []}, actions.compute_signals),
    "search_typologies": (("query",), {"top_k": 3}, actions.search_typologies),
    "screen_media": (("alert_id",), {"lookback_days": 90, "dispositions": []}, actions.screen_media),
}

_PARTY_ID = re.compile(r"^(CUST-\d{4,}|CP-\d{5,})$")
_ARTICLE_ID = re.compile(r"^MEDIA-\d{4}$")
_VERDICTS = ("true_match", "false_positive")
_MAX_DISPOSITIONS = 500


def _dispositions(value) -> list:
    if not isinstance(value, list) or len(value) > _MAX_DISPOSITIONS:
        raise _Invalid(f"dispositions must be a list of at most {_MAX_DISPOSITIONS} items")
    for item in value:
        if (not isinstance(item, dict) or set(item) != {"party_id", "article_id", "disposition"}
                or not isinstance(item["party_id"], str) or not _PARTY_ID.match(item["party_id"])
                or not isinstance(item["article_id"], str) or not _ARTICLE_ID.match(item["article_id"])
                or item["disposition"] not in _VERDICTS):
            raise _Invalid("dispositions has an invalid item")
    return value


class _Invalid(Exception):
    pass


def _response(action, data=None, code=None, message=None) -> dict:
    ok = code is None
    return {"ok": ok, "action": action if isinstance(action, str) else "", "data": data if ok else None,
            "error": None if ok else {"code": code, "message": message}}


def _int(params: dict, name: str, lo: int, hi: int) -> int:
    v = params[name]
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise _Invalid(f"{name} must be an integer between {lo} and {hi}")
    return v


def _validate(action: str, params: dict) -> dict:
    required, optional, _ = _SPEC[action]
    allowed = set(required) | set(optional)
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise _Invalid(f"unknown parameter(s): {', '.join(unknown)}")
    missing = [p for p in required if p not in params]
    if missing:
        raise _Invalid(f"missing parameter(s): {', '.join(missing)}")
    out = {**optional, **params}
    for name in required:
        if not isinstance(out[name], str) or not out[name].strip():
            raise _Invalid(f"{name} must be a non-empty string")
    for name, pattern in _ID_PATTERNS.items():
        if name in out and not pattern.match(out[name]):
            raise _Invalid(f"{name} has an invalid format")
    for name in _WINDOW:
        if name in out:
            try:
                date.fromisoformat(out[name])
            except ValueError:
                raise _Invalid(f"{name} must be a date in YYYY-MM-DD format") from None
    if "window_start" in out and out["window_start"] > out["window_end"]:
        raise _Invalid("window_start must not be after window_end")
    if "lookback_days" in out:
        out["lookback_days"] = _int(out, "lookback_days", 0, 365)
    if "dispositions" in out:
        out["dispositions"] = _dispositions(out["dispositions"])
    if "top_k" in out:
        out["top_k"] = _int(out, "top_k", 1, 6)
    if "query" in out and len(out["query"]) > 2000:
        raise _Invalid("query is too long")
    return out


def dispatch(request: dict, config: dict) -> dict:
    action = None
    try:
        if not isinstance(request, dict):
            return _response(None, code="INVALID_REQUEST", message="request must be an object")
        action = request.get("action")
        if not isinstance(action, str) or action not in _SPEC:
            return _response(action, code="INVALID_REQUEST", message="unknown or missing action")
        params = request.get("params", {})
        if not isinstance(params, dict):
            return _response(action, code="INVALID_REQUEST", message="params must be an object")
        clean = _validate(action, params)
        return _response(action, data=_SPEC[action][2](clean, config or {}))
    except _Invalid as exc:
        return _response(action, code="INVALID_REQUEST", message=str(exc))
    except actions.NotFound as exc:
        return _response(action, code="NOT_FOUND", message=str(exc))
    except Exception as exc:  # noqa: BLE001 - dispatch must never raise
        return _response(action, code="BACKEND_ERROR", message=f"backend error ({type(exc).__name__})")


__all__ = ["dispatch"]
