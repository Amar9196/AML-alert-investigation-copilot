"""Read side of the MEDIA_DISPOSITION audit events.

Both functions take the events as returned by audit.log.read_events. They skip
anything that is not a valid MEDIA_DISPOSITION event: non-dicts (damaged lines),
other event types and payloads that fail the MediaDisposition contract. They never
log, and disposition_refs never returns reason text.
"""
from __future__ import annotations

from jsonschema import ValidationError

from contracts import validate

__all__ = ["disposition_refs", "latest_dispositions"]


def latest_dispositions(events) -> dict[tuple[str, str], dict]:
    """(party_id, article_id) -> {"disposition", "actor", "seq"} of the latest valid event."""
    latest: dict[tuple[str, str], dict] = {}
    for event in events or []:
        payload = _valid_payload(event)
        if payload is None:
            continue
        seq = event.get("seq")
        key = (payload["party_id"], payload["article_id"])
        known = latest.get(key)
        if known is not None and isinstance(seq, int) and isinstance(known["seq"], int) and seq < known["seq"]:
            continue
        latest[key] = {"disposition": payload["disposition"], "actor": event.get("actor"), "seq": seq}
    return latest


def disposition_refs(events) -> list[dict]:
    """[{"party_id", "article_id", "disposition"}] for the latest verdicts, sorted by IDs."""
    return [
        {"party_id": party_id, "article_id": article_id, "disposition": info["disposition"]}
        for (party_id, article_id), info in sorted(latest_dispositions(events).items())
    ]


def _valid_payload(event) -> dict | None:
    if not isinstance(event, dict) or event.get("event_type") != "MEDIA_DISPOSITION":
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    try:
        validate("MediaDisposition", payload)
    except ValidationError:
        return None
    return payload
