"""Append-only, hash-chained audit log (B4).

Each event is an AuditEvent (contracts/schemas/contracts.schema.json) stored as one
canonical_json line in <audit_dir>/audit.jsonl:

- seq runs 1, 2, 3, ...; the first prev_hash is GENESIS_HASH and each later
  prev_hash is the previous event's hash.
- payload_hash = sha256_hex(canonical_json(payload)) and
  hash = sha256_hex(canonical_json(event without "hash")).

`append` holds an exclusive fcntl.flock on <audit_dir>/audit.jsonl.lock while it reads
the last event, builds, validates and writes the new one, so concurrent writers form
one chain. With backend "aws" each event is also copied to the audit bucket at
events/<seq, 8 digits>-<hash>.json. A damaged last line is never skipped or repaired:
`append` refuses to write after it and `verify_chain` reports it.

Event types are INVESTIGATION, ANALYST_DECISION and MEDIA_DISPOSITION (an analyst's
verdict on one adverse-media hit; read back with audit.dispositions).

Error messages, verify reasons and the amlcp.audit logger carry no payload content:
only seq, event_type, alert_id, field paths and check names.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import ValidationError

from contracts import GENESIS_HASH, canonical_json, sha256_hex, validate

__all__ = ["AuditError", "append", "events_for", "read_events", "read_log", "verify_chain"]

logger = logging.getLogger("amlcp.audit")

LOG_NAME = "audit.jsonl"


class AuditError(RuntimeError):
    """The audit log could not be written safely. Messages never carry payload content."""


def append(event_type: str, alert_id: str, actor: str, payload: dict, config: dict, *,
           prompt_version: str, model_id: str, now: datetime | None = None, s3_client=None) -> dict:
    """Append one event to the chain and return it.

    `now` is a datetime (a naive one is taken to be UTC) and defaults to the current
    time. For backend "aws" the event is copied to S3 with `s3_client`, or with a boto3
    client in config["region"] when none is passed.

    Raises AuditError and writes nothing when the log's last line is damaged or the
    event fails the AuditEvent contract. Raises AuditError after the local write when
    the S3 copy fails; the local line stays.
    """
    audit_dir = Path(config["audit_dir"])
    audit_dir.mkdir(parents=True, exist_ok=True)
    path = audit_dir / LOG_NAME
    with open(_lock_path(path), "ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # released when the lock file is closed
        seq, prev_hash = _next_link(path)
        payload = json.loads(canonical_json(payload))  # keep exactly what is hashed and stored
        event = {
            "seq": seq,
            "ts": _timestamp(now),
            "event_type": event_type,
            "alert_id": alert_id,
            "actor": actor,
            "prompt_version": prompt_version,
            "model_id": model_id,
            "payload": payload,
            "payload_hash": sha256_hex(canonical_json(payload)),
            "prev_hash": prev_hash,
        }
        event["hash"] = sha256_hex(canonical_json(event))
        _check(event)
        with open(path, "ab") as fh:
            fh.write((canonical_json(event) + "\n").encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        logger.info("audit event written seq=%d event_type=%s alert_id=%s", seq, event_type, alert_id)
        if config.get("backend") == "aws":
            _copy_to_s3(event, config, s3_client)
        return event


def read_log(path) -> list:
    """Every event in one audit log file, in file order; [] when it is missing or empty.

    Blank lines are ignored. A line that is not valid JSON comes back as None, so
    verify_chain reports it instead of it being skipped. When the log's lock file
    exists a shared lock is held for the read, so a half-written line is never seen.
    Never creates files.
    """
    path = Path(path)
    try:
        lock = open(_lock_path(path), "rb")
    except FileNotFoundError:
        lock = None
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_SH)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return []
    finally:
        if lock is not None:
            lock.close()
    return [_parse_line(line) for line in data.split(b"\n") if line.strip()]


def read_events(config: dict) -> list:
    """Every event in <audit_dir>/audit.jsonl (see read_log); [] when the log is missing."""
    return read_log(Path(config["audit_dir"]) / LOG_NAME)


def events_for(config: dict, alert_id: str) -> list:
    """The events whose alert_id equals `alert_id`, in chain order."""
    return [e for e in read_events(config) if isinstance(e, dict) and e.get("alert_id") == alert_id]


def verify_chain(events) -> tuple[bool, int | None, str]:
    """Check events as returned by read_log / read_events.

    Returns (True, None, "") for an intact chain, including an empty one. Otherwise
    returns (False, seq, reason) for the first bad position, where seq is the position
    counted from 1. Checks: seq runs 1..N without gaps, the first prev_hash is
    GENESIS_HASH and each later one is the previous hash, and every payload_hash and
    hash recompute. `reason` names only the failing check.
    """
    prev_hash = GENESIS_HASH
    for seq, event in enumerate(events, start=1):
        if not isinstance(event, dict):
            return False, seq, "line is not a valid JSON event"
        if type(event.get("seq")) is not int or event["seq"] != seq:
            return False, seq, "seq is missing or out of order"
        if event.get("prev_hash") != prev_hash:
            if seq == 1:
                return False, seq, "prev_hash is not the genesis hash"
            return False, seq, "prev_hash does not match the previous event's hash"
        if event.get("payload_hash") != sha256_hex(canonical_json(event.get("payload"))):
            return False, seq, "payload_hash does not match the payload"
        body = {key: value for key, value in event.items() if key != "hash"}
        if event.get("hash") != sha256_hex(canonical_json(body)):
            return False, seq, "hash does not match the event"
        prev_hash = event["hash"]
    return True, None, ""


def _next_link(path: Path) -> tuple[int, str]:
    """(seq, prev_hash) for the next event, read from the last line of the log."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return 1, GENESIS_HASH
    lines = [line for line in data.split(b"\n") if line.strip()]
    if not lines:
        return 1, GENESIS_HASH
    if not data.endswith(b"\n"):
        raise AuditError("audit log is damaged: the last line is incomplete (run python -m audit.verify)")
    last = _parse_line(lines[-1])
    if not (isinstance(last, dict) and type(last.get("seq")) is int and isinstance(last.get("hash"), str)):
        raise AuditError("audit log is damaged: the last line is not a valid event (run python -m audit.verify)")
    return last["seq"] + 1, last["hash"]


def _parse_line(line: bytes):
    try:
        return json.loads(line)
    except ValueError:  # JSONDecodeError and UnicodeDecodeError
        return None


def _check(event: dict) -> None:
    """validate("AuditEvent", event), re-raised as AuditError naming only the field path
    and the failing keyword, because jsonschema messages can quote payload values."""
    try:
        validate("AuditEvent", event)
    except ValidationError as exc:
        where = ".".join(str(part) for part in exc.path) or "event"
        raise AuditError(f"invalid audit event: {where} fails {exc.validator}") from None


def _copy_to_s3(event: dict, config: dict, s3_client) -> None:
    seq, event_type, alert_id = event["seq"], event["event_type"], event["alert_id"]
    try:
        client = s3_client if s3_client is not None else _default_s3_client(config)
        client.put_object(
            Bucket=config["buckets"]["audit"],
            Key=f"events/{seq:08d}-{event['hash']}.json",
            Body=canonical_json(event).encode("utf-8"),
            ContentType="application/json",
        )
    except Exception as exc:
        logger.error("audit S3 write failed seq=%d event_type=%s alert_id=%s", seq, event_type, alert_id)
        raise AuditError(f"S3 write failed for audit seq {seq} ({type(exc).__name__}); the local line is kept") from exc
    logger.info("audit event copied to S3 seq=%d event_type=%s alert_id=%s", seq, event_type, alert_id)


def _default_s3_client(config: dict):
    import boto3  # lazy: only the aws backend needs it

    return boto3.client("s3", region_name=config["region"])


def _lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


def _timestamp(now: datetime | None) -> str:
    """`now`, or the current time, in UTC as YYYY-MM-DDTHH:MM:SSZ. A naive `now` is taken to be UTC."""
    moment = datetime.now(timezone.utc) if now is None else now
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
