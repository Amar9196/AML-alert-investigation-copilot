"""Draft parsing, validation and the recall rule.

`parse_draft` turns the model's reply into a dict, `validate_draft` lists every
problem with it, and `apply_recall_rule` stops a draft from closing an alert that
has a high-severity signal.

Error strings go back to the model in the retry prompt and into the audited
InvestigationResult, so they name only field paths such as `narrative[2].citations`
and record IDs. They never quote sentence text or any other value from the draft.
jsonschema messages can quote the failing value, so each schema error is rebuilt
from the rule that failed.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

from jsonschema import Draft202012Validator

from contracts import load_schema

RECALL_RULE_OVERRIDE = "RECALL_RULE_OVERRIDE"
PARSE_ERROR = "draft: the response is not a JSON object"

# Signals that inform the analyst but never decide the recommendation.
ADVISORY_SIGNALS = frozenset({"adverse_media"})

# An opening ``` fence and its optional language tag, such as ```json.
_OPENING_FENCE = re.compile(r"^```[\w+.-]*")


class DraftParseError(ValueError):
    """The model reply holds no JSON object. The message is PARSE_ERROR; it never quotes the reply."""


def parse_draft(text: str) -> dict:
    """Strip ``` fences then json.loads; on failure, slice first '{' to last '}'.
    Raise a ValueError-like parse error if still not JSON.

    JSON that is not an object (a list, string, number or null) counts as a failure,
    so `[{...}]` still yields the object through the slice. NaN and Infinity are
    refused because they are not JSON. A failure raises DraftParseError with the
    message PARSE_ERROR, which the pipeline reports as a validation error.
    """
    if isinstance(text, str):
        draft = _load_object(_strip_fences(text))
        if draft is None:
            start, end = text.find("{"), text.rfind("}")
            if 0 <= start < end:
                draft = _load_object(text[start : end + 1])
        if draft is not None:
            return draft
    raise DraftParseError(PARSE_ERROR)


def validate_draft(draft: dict, evidence_ids: list[str], typology_ids: list[str]) -> list[str]:
    """Return error strings (empty = valid): LLMDraft schema, no empty/uncited
    sentence, every citation in evidence_ids, every typology_id among hits.
    Error strings name record IDs and sentence positions only — never sentence text.

    Every schema error is listed, not only the first, so one retry can fix them all.
    A sentence of only whitespace counts as empty. A citation or typology_id is named
    only when it is a well-formed ID; a malformed one gets a schema error that gives
    its position. Repeated errors are listed once. The draft is not modified.
    """
    errors = [_describe(error) for error in _contract("LLMDraft").iter_errors(draft)]
    if isinstance(draft, dict):
        errors += _narrative_errors(draft.get("narrative"), set(evidence_ids))
        errors += _typology_errors(draft.get("typologies"), set(typology_ids))
    return list(dict.fromkeys(errors))


def apply_recall_rule(draft: dict, signals: list[dict]) -> tuple[dict, str | None]:
    """If any signal severity is high and draft recommends CLOSE, set ESCALATE and
    return (draft, 'RECALL_RULE_OVERRIDE'); otherwise (draft, None).

    Advisory signals (ADVISORY_SIGNALS, such as adverse_media) never trigger the rule.
    The override returns a new dict and leaves the input as it was, so callers must
    use the returned draft. Without an override the same draft object comes back.
    """
    if draft.get("recommendation") == "CLOSE" and any(
        s.get("severity") == "high" and s.get("signal") not in ADVISORY_SIGNALS for s in signals
    ):
        return {**draft, "recommendation": "ESCALATE"}, RECALL_RULE_OVERRIDE
    return draft, None


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = _OPENING_FENCE.sub("", text, count=1)
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def _reject_constant(name: str):
    # json.loads accepts NaN and Infinity, which are not JSON. A NaN confidence would
    # also pass the schema's 0-1 range and the pipeline's low-confidence check.
    raise ValueError(f"{name} is not allowed")


def _load_object(candidate: str) -> dict | None:
    try:
        value = json.loads(candidate, parse_constant=_reject_constant)
    except (ValueError, RecursionError):  # RecursionError: very deeply nested input
        return None
    return value if isinstance(value, dict) else None


@lru_cache(maxsize=None)
def _contract(name: str) -> Draft202012Validator:
    # The wrapper contracts.validate uses. contracts.validate stops at the first error,
    # and the retry prompt should carry all of them.
    schema = load_schema()
    wrapper = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{name}"}
    return Draft202012Validator(wrapper)


def _describe(error) -> str:
    """`<field>: <problem>` for a schema error, built from the failed rule and never
    from the draft's value. It covers the rules LLMDraft uses."""
    rule, expected = error.validator, error.validator_value  # both come from the schema
    if rule == "required":
        missing = [name for name in expected if name not in error.instance]
        problem = f"missing required {_plural(len(missing), 'field')} {', '.join(missing)}"
    elif rule == "additionalProperties":
        problem = "has fields other than " + ", ".join(error.schema.get("properties", {}))
    elif rule == "type":
        problem = f"must be of type {expected}"
    elif rule == "enum":
        problem = "must be one of " + ", ".join(map(str, expected))
    elif rule == "minItems":
        problem = f"must have at least {expected} {_plural(expected, 'item')}"
    elif rule == "maxItems":
        problem = f"must have at most {expected} {_plural(expected, 'item')}"
    elif rule == "minLength":
        problem = "must not be empty"
    elif rule == "minimum":
        problem = f"must be at least {expected}"
    elif rule == "maximum":
        problem = f"must be at most {expected}"
    elif rule == "pattern":
        problem = f"must match {expected}"
    elif rule == "anyOf":
        problem = "is not a record ID"  # in LLMDraft only RecordId uses anyOf
    else:
        problem = f"fails the {rule} rule"
    return f"{_field(error.absolute_path)}: {problem}"


def _field(path) -> str:
    """A path such as `narrative[2].citations`, or `draft` for the whole draft."""
    field = ""
    for part in path:
        field += f"[{part}]" if isinstance(part, int) else (f".{part}" if field else part)
    return field or "draft"


def _plural(count, noun: str) -> str:
    return noun if count == 1 else noun + "s"


def _narrative_errors(narrative, evidence: set) -> list[str]:
    """Blank sentences and well-formed citations that are not in the evidence.
    The schema check reports everything else that is wrong with the narrative."""
    if not isinstance(narrative, list):
        return []
    errors = []
    for i, item in enumerate(narrative):
        if not isinstance(item, dict):
            continue
        sentence = item.get("sentence")
        if isinstance(sentence, str) and not sentence.strip():
            errors.append(f"narrative[{i}].sentence: must not be empty")
        citations = item.get("citations")
        for j, citation in enumerate(citations if isinstance(citations, list) else []):
            if _unknown_id("RecordId", citation, evidence):
                errors.append(f"narrative[{i}].citations[{j}]: {citation} is not in the evidence")
    return errors


def _typology_errors(typologies, hits: set) -> list[str]:
    """Well-formed typology IDs that are not among the typology hits."""
    if not isinstance(typologies, list):
        return []
    errors = []
    for k, item in enumerate(typologies):
        typology_id = item.get("typology_id") if isinstance(item, dict) else None
        if _unknown_id("TypologyId", typology_id, hits):
            errors.append(f"typologies[{k}].typology_id: {typology_id} is not among the typology hits")
    return errors


def _unknown_id(contract: str, value, known: set) -> bool:
    # Only a well-formed ID may appear in an error string, so a malformed value is
    # left to the schema check, which reports it by position.
    return _contract(contract).is_valid(value) and value not in known
