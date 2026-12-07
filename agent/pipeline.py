"""Investigation pipeline: one alert in, one validated InvestigationResult out.

`investigate(alert_id, config)`:

1. Gathers evidence through the tool client, in this order: get_alert,
   get_customer, get_transactions, get_counterparties, compute_signals,
   search_typologies.
2. Builds the name-free evidence pack, the citable record IDs and the messages.
3. Asks the model for an LLMDraft and validates it. A draft with errors gets one
   retry with the errors appended. When the retry fails too, or the provider
   cannot be created or raises, the deterministic template draft is used. The
   mock provider replies with the template draft as JSON, so its draft takes the
   same parse and validate path as a real model's.
4. Applies the recall rule, adds LOW_CONFIDENCE below the configured threshold,
   sets needs_review, and checks the result against the InvestigationResult
   contract.
5. Appends the result to the audit log (audit.log.append) as an INVESTIGATION
   event by "copilot", then returns it unchanged, so the event's payload_hash is
   sha256_hex(canonical_json(result)).

Model problems never raise. Missing evidence does: AlertNotFound for an unknown
alert and InvestigationError for any other tool failure, so no alert is closed on
evidence that could not be read. A failed audit write raises AuditError, so no
result is returned that the audit log does not hold.

Log lines go to the `amlcp.agent` logger as key=value pairs that hold only alert
IDs, step names, counts, timings and the provider name. Customer data, narrative
and prompt text, and exception messages are never logged.
"""
from __future__ import annotations

import copy
import json
import logging
import time
from datetime import datetime, timezone

from jsonschema import ValidationError

from audit import log as audit_log
from audit.dispositions import disposition_refs
from contracts import validate

from .llm import MockProvider, get_provider
from .prompt import build_evidence_pack, build_messages, build_retry_message
from .template import template_draft
from .tool_client import ToolError, get_tools
from .validator import DraftParseError, apply_recall_rule, parse_draft, validate_draft

logger = logging.getLogger("amlcp.agent")

LOOKBACK_DAYS = 90
TYPOLOGY_TOP_K = 3
MAX_ATTEMPTS = 2  # the first draft and one retry
DEFAULT_MAX_TOKENS = 4096  # the reply budget when the provider section sets no max_tokens
MOCK_MODEL_ID = "mock-template"
# Logged and reported in place of an alert ID that is not well formed, so text
# passed as an ID (a pasted customer name, say) never reaches a log or an error.
INVALID_ID = "<invalid>"

LOW_CONFIDENCE = "LOW_CONFIDENCE"
VALIDATION_FALLBACK = "VALIDATION_FALLBACK"
PROVIDER_ERROR = "PROVIDER_ERROR"
ADVERSE_MEDIA_REVIEW = "ADVERSE_MEDIA_REVIEW"
MEDIA_REVIEW_SEVERITIES = frozenset({"medium", "high"})
MAX_DISPOSITION_REFS = 500  # the tools reject more
# RECALL_RULE_OVERRIDE comes from agent.validator.apply_recall_rule.


class InvestigationError(Exception):
    """No result: the evidence for the alert could not be gathered.

    Raised for any ToolError after get_alert and for a get_alert failure other
    than NOT_FOUND. The ToolError is the __cause__. The message names only the
    action, the error code and the alert ID.
    """


class AlertNotFound(InvestigationError):
    """get_alert answered NOT_FOUND: no alert has the requested ID."""


def investigate(alert_id: str, config: dict, *, tools=None, llm=None, now=None) -> dict:
    """Investigate one alert and return a schema-valid InvestigationResult.

    Keyword args are test seams and default to get_tools(config), the configured
    provider, and the current UTC time. `llm` needs generate(system, user,
    max_tokens=..., json_mode=...); every draft request asks for JSON mode and the
    provider section's max_tokens (4096 when it sets none). `now` is a datetime; a
    naive one is taken to be UTC.

    provider is config["llm_provider"]. model_id is "mock-template" for mock,
    config["model_id"] for anthropic and the provider section's model_id
    otherwise. review_reasons keep the order they were added in: the fallback
    reason, then RECALL_RULE_OVERRIDE, then LOW_CONFIDENCE, then ADVERSE_MEDIA_REVIEW.

    When config["media_screening"] is on, the analyst's media dispositions are read from
    the audit log, reduced to the refs for the alert's customer and counterparties (at most
    500) and passed to compute_signals as `dispositions` (not passed when there are none).
    An adverse_media signal of severity medium or high adds ADVERSE_MEDIA_REVIEW. The signal
    is advisory: it never changes the recommendation. Article IDs reach evidence_ids, names
    never reach the messages or the logs.

    validation.errors lists every validation error found across both attempts,
    without repeats, so a draft that passed on the retry still shows why it was
    retried. After a provider failure the last entry names the exception type;
    the exception message is dropped because it may quote the prompt.

    The result is appended to the audit log in config["audit_dir"] as an
    INVESTIGATION event (actor "copilot", prompt_version and model_id from the
    result) and returned unchanged.

    Raises AlertNotFound when get_alert answers NOT_FOUND and InvestigationError
    for any other tool failure. A missing config key or a bad prompt_version is a
    configuration error and raises too. AuditError from the audit write
    propagates. Model problems never raise.
    """
    started = time.perf_counter()
    log_id = _log_id(alert_id)
    provider = config.get("llm_provider", "mock")  # the default agent.llm.get_provider uses
    prompt_version = config["prompt_version"]
    threshold = config["confidence_threshold"]

    alert, customer_data, txns, cp_data, signals, hits = _gather(
        get_tools(config) if tools is None else tools, alert_id, log_id, config
    )
    pack, evidence_ids = build_evidence_pack(alert, customer_data, txns, cp_data, signals, hits)
    system, user = build_messages(pack, evidence_ids, prompt_version)
    logger.info(
        "alert=%s step=evidence_pack transactions=%d evidence_ids=%d",
        log_id, len(pack["transactions"]), len(evidence_ids),
    )

    draft, retries, errors, fallback_reason = _model_draft(
        lambda: _model(llm, config, alert, signals, hits),
        system, user, evidence_ids, [hit["typology_id"] for hit in hits], log_id, provider, _max_tokens(config),
    )
    review_reasons = []
    if fallback_reason is not None:
        review_reasons.append(fallback_reason)
        draft = template_draft(alert, signals, hits)
        logger.warning("alert=%s step=fallback provider=%s retries=%d", log_id, provider, retries)

    draft, override = apply_recall_rule(draft, signals)
    if override is not None:
        review_reasons.append(override)
    if draft["confidence"] < threshold:
        review_reasons.append(LOW_CONFIDENCE)
    if any(s.get("signal") == "adverse_media" and s.get("severity") in MEDIA_REVIEW_SEVERITIES for s in signals):
        review_reasons.append(ADVERSE_MEDIA_REVIEW)
    review_reasons = list(dict.fromkeys(review_reasons))

    result = {
        "alert_id": alert_id,
        "recommendation": draft["recommendation"],
        "confidence": draft["confidence"],
        "needs_review": bool(review_reasons),
        "review_reasons": review_reasons,
        "typologies": draft["typologies"],
        # A copy, so a caller editing the result cannot change data a tools backend may cache.
        "signals": copy.deepcopy(signals),
        "narrative": draft["narrative"],
        "evidence_ids": evidence_ids,
        "provider": provider,
        "model_id": _model_id(config),
        "prompt_version": prompt_version,
        "validation": {
            "passed": fallback_reason is None,
            "retries": retries,
            "fallback": fallback_reason is not None,
            "errors": errors,
        },
        "created_at": _timestamp(now),
    }
    validate("InvestigationResult", result)  # a failure here is a bug, not a model problem, so it raises
    # Not caught: an AuditError means the result could not be recorded, which is not a model problem.
    audit_log.append(
        "INVESTIGATION", alert_id, "copilot", result, config,
        prompt_version=result["prompt_version"], model_id=result["model_id"],
    )
    logger.info(
        "alert=%s step=done provider=%s retries=%d review_reasons=%d ms=%.1f",
        log_id, provider, retries, len(review_reasons), _ms(started),
    )
    return result


def _gather(tools, alert_id: str, log_id: str, config: dict | None = None) -> tuple:
    """(alert, customer_data, txns, cp_data, signals, hits) from the six tools, called in order."""
    alert = _call(tools, "get_alert", {"alert_id": alert_id}, log_id)
    customer = {"customer_id": alert["customer_id"]}
    # The alert window goes to the tools unchanged; they accept a date or a timestamp.
    window = {
        **customer,
        "window_start": alert["window_start"],
        "window_end": alert["window_end"],
        "lookback_days": LOOKBACK_DAYS,
    }
    customer_data = _call(tools, "get_customer", customer, log_id, "accounts")
    txns = _call(tools, "get_transactions", dict(window), log_id, "transactions")
    cp_data = _call(tools, "get_counterparties", dict(window), log_id, "counterparties", "edges")
    signals_params = {"alert_id": alert_id, "lookback_days": LOOKBACK_DAYS}
    if config and config.get("media_screening"):
        refs = _relevant_refs(
            disposition_refs(audit_log.read_events(config)),
            alert["customer_id"],
            [cp["counterparty_id"] for cp in cp_data["counterparties"]],
        )
        logger.info("alert=%s step=media dispositions=%d", log_id, len(refs))
        if refs:
            signals_params["dispositions"] = refs
    signals = _call(tools, "compute_signals", signals_params, log_id, "signals")["signals"]
    # The rule and the signal names that fired. The rule keeps the query non-empty
    # when no signal fired, as search_typologies requires.
    query = " ".join(dict.fromkeys([alert["rule"], *(signal["signal"] for signal in signals)]))
    hits = _call(tools, "search_typologies", {"query": query, "top_k": TYPOLOGY_TOP_K}, log_id, "hits")["hits"]
    return alert, customer_data, txns, cp_data, signals, hits


def _relevant_refs(refs: list[dict], customer_id: str, counterparty_ids: list[str]) -> list[dict]:
    """The refs whose party is the customer or one of the alert's counterparties, at most 500."""
    parties = {customer_id, *counterparty_ids}
    return [r for r in refs if r["party_id"] in parties][-MAX_DISPOSITION_REFS:]


def _call(tools, action: str, params: dict, log_id: str, *counted: str) -> dict:
    """tools.call(action, params), logged with its timing and the length of each
    `counted` list in the reply. A ToolError becomes AlertNotFound (NOT_FOUND from
    get_alert) or InvestigationError (anything else)."""
    started = time.perf_counter()
    try:
        data = tools.call(action, params)
    except ToolError as exc:
        logger.warning("alert=%s step=%s failed ms=%.1f", log_id, action, _ms(started))
        if action == "get_alert" and exc.code == "NOT_FOUND":
            raise AlertNotFound(f"Alert {log_id} was not found") from exc
        raise InvestigationError(f"{action} failed with {exc.code} for alert {log_id}") from exc
    counts = "".join(f" {key}={len(data[key])}" for key in counted)
    logger.info("alert=%s step=%s%s ms=%.1f", log_id, action, counts, _ms(started))
    return data


def _model(llm, config: dict, alert: dict, signals: list[dict], hits: list[dict]):
    """The provider to draft with: `llm` when given; for mock, a MockProvider that
    replies with the template draft as JSON; otherwise get_provider(config)."""
    if llm is not None:
        return llm
    if config.get("llm_provider", "mock") == "mock":
        reply = json.dumps(template_draft(alert, signals, hits))
        return MockProvider(responder=lambda system, user: reply)
    return get_provider(config)


def _model_draft(make_model, system: str, user: str, evidence_ids: list[str], typology_ids: list[str],
                 log_id: str, provider: str, max_tokens: int) -> tuple[dict | None, int, list[str], str | None]:
    """Draft with the model, retrying once with the validation errors. Every
    request asks for JSON mode with `max_tokens`.

    Returns (draft, retries, errors, fallback_reason). draft is None when the
    template must be used instead. fallback_reason is then VALIDATION_FALLBACK
    (the retry failed validation too) or PROVIDER_ERROR (creating or calling the
    provider raised), and None when the model's draft passed.
    """
    try:
        model = make_model()
    except Exception as exc:  # any provider problem, such as a missing API key, ends in the fallback
        logger.warning("alert=%s step=provider_setup provider=%s failed", log_id, provider)
        return None, 0, [_provider_error(exc, "setup")], PROVIDER_ERROR

    errors: list[str] = []
    prompt = user
    for attempt in range(1, MAX_ATTEMPTS + 1):
        started = time.perf_counter()
        try:
            reply = model.generate(system, prompt, max_tokens=max_tokens, json_mode=True)
        except Exception as exc:  # network, quota, timeout, a bad reply body: all end in the fallback
            logger.warning(
                "alert=%s step=draft provider=%s attempt=%d failed ms=%.1f", log_id, provider, attempt, _ms(started)
            )
            return None, attempt - 1, [*errors, _provider_error(exc, f"attempt {attempt}")], PROVIDER_ERROR
        logger.info("alert=%s step=draft provider=%s attempt=%d ms=%.1f", log_id, provider, attempt, _ms(started))
        draft, found = _check(reply, evidence_ids, typology_ids)
        logger.info("alert=%s step=validate attempt=%d errors=%d", log_id, attempt, len(found))
        errors = list(dict.fromkeys([*errors, *found]))
        if not found:
            return draft, attempt - 1, errors, None
        prompt = build_retry_message(user, found)
    return None, MAX_ATTEMPTS - 1, errors, VALIDATION_FALLBACK


def _check(reply, evidence_ids: list[str], typology_ids: list[str]) -> tuple[dict | None, list[str]]:
    """(draft, errors) for a model reply. A reply with no JSON object gives (None, [PARSE_ERROR])."""
    try:
        draft = parse_draft(reply)
    except DraftParseError as exc:
        return None, [str(exc)]
    return draft, validate_draft(draft, evidence_ids, typology_ids)


def _provider_error(exc: Exception, stage: str) -> str:
    # Only the exception type: its message may quote the prompt or an API error body.
    return f"provider: {type(exc).__name__} raised during {stage}"


def _model_id(config: dict) -> str:
    """The model behind config["llm_provider"], read the way agent.llm.get_provider reads it.
    An unknown provider has no model, so "" (its provider fails and the template is used)."""
    provider = config.get("llm_provider", "mock")
    if provider == "mock":
        return MOCK_MODEL_ID
    if provider == "anthropic":
        return config.get("model_id", "")
    section = config.get("providers", {}).get(provider) or {}
    return section.get("model_id", "")


def _max_tokens(config: dict) -> int:
    """The provider section's max_tokens, or DEFAULT_MAX_TOKENS when it sets none
    (mock and anthropic have no section)."""
    section = config.get("providers", {}).get(config.get("llm_provider", "mock")) or {}
    return section.get("max_tokens") or DEFAULT_MAX_TOKENS


def _timestamp(now: datetime | None) -> str:
    """`now`, or the current time, in UTC as YYYY-MM-DDTHH:MM:SSZ. A naive `now` is taken to be UTC."""
    moment = datetime.now(timezone.utc) if now is None else now
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _log_id(alert_id) -> str:
    """alert_id when it is a well-formed alert ID, else INVALID_ID."""
    try:
        validate("AlertId", alert_id)
    except ValidationError:
        return INVALID_ID
    return alert_id


def _ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000
