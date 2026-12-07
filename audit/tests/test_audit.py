"""Tests for the B4 audit log (audit.log) and its verify CLI (audit.verify).

Properties 24-27 are checked with example chains built in tmp_path. Payloads come from
contracts/samples. The aws path uses a fake s3_client, so nothing leaves the process,
and no test writes to the repo's audit_local/.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import subprocess
import sys
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path

import boto3
import pytest

from audit.log import AuditError, append, events_for, read_events, read_log, verify_chain
from contracts import GENESIS_HASH, SAMPLES_DIR, canonical_json, sha256_hex, validate

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 7, 15, 9, 30, tzinfo=timezone.utc)
INTACT = (True, None, "")


def sample(name: str) -> dict:
    return json.loads((SAMPLES_DIR / name).read_text(encoding="utf-8"))


def make_config(tmp_path: Path, **extra) -> dict:
    # audit_dir is nested and not created yet, so appends also check that it is made.
    return {"audit_dir": str(tmp_path / "nested" / "audit"), "backend": "local", **extra}


def aws_config(tmp_path: Path, region: str = "us-east-1") -> dict:
    return make_config(tmp_path, backend="aws", buckets={"audit": "audit-test"}, region=region)


def log_path(config: dict) -> Path:
    return Path(config["audit_dir"]) / "audit.jsonl"


def add_investigation(config, alert_id="ALT-0001", result=None, **kwargs) -> dict:
    result = result or {**sample("investigation_result.json"), "alert_id": alert_id}
    return append("INVESTIGATION", result["alert_id"], "copilot", result, config,
                  prompt_version=result["prompt_version"], model_id=result["model_id"], now=NOW, **kwargs)


def add_decision(config, investigation, decision=None, **kwargs) -> dict:
    decision = decision or {**sample("analyst_decision.json"), "alert_id": investigation["alert_id"],
                            "investigation_hash": investigation["payload_hash"]}
    return append("ANALYST_DECISION", investigation["alert_id"], "analyst:jlee", decision, config,
                  prompt_version=investigation["prompt_version"], model_id=investigation["model_id"],
                  now=NOW, **kwargs)


def three_event_chain(config) -> list[dict]:
    first = add_investigation(config, "ALT-0001")
    return [first, add_decision(config, first), add_investigation(config, "ALT-0002")]


def rehash(event: dict) -> None:
    """Recompute an edited event's own hashes, as a careful tamperer would."""
    event["payload_hash"] = sha256_hex(canonical_json(event["payload"]))
    event["hash"] = sha256_hex(canonical_json({k: v for k, v in event.items() if k != "hash"}))


class FakeS3:
    """Records put_object calls and how many lines the local log held at each call."""

    def __init__(self, log_file: Path | None = None, fail: bool = False):
        self.calls, self.lines_on_disk, self.log_file, self.fail = [], [], log_file, fail

    def put_object(self, **kwargs):
        self.calls.append(kwargs)
        if self.log_file is not None:
            self.lines_on_disk.append(self.log_file.read_bytes().count(b"\n"))
        if self.fail:
            raise ConnectionError("simulated S3 outage")
        return {"ETag": '"fake"'}


@pytest.fixture
def chain(tmp_path):
    config = make_config(tmp_path)
    three_event_chain(config)
    events = read_events(config)
    assert verify_chain(events) == INTACT
    return config, events


# Property 24: audit chain integrity


def test_three_event_chain_verifies(tmp_path):
    """Property 24: appended events run seq 1..N, link by hash and recompute, one
    canonical_json line each, in an audit_dir created on first write.

    **Validates: Requirements 12.2, 12.4, 12.5, 12.6, 12.8, 12.9, 12.15**
    """
    config = make_config(tmp_path)
    written = three_event_chain(config)
    events = read_events(config)
    assert events == written
    assert [e["seq"] for e in events] == [1, 2, 3]
    assert [e["prev_hash"] for e in events[1:]] == [e["hash"] for e in events[:-1]]
    for event in events:
        validate("AuditEvent", event)
        assert event["ts"] == "2026-07-15T09:30:00Z"
        assert event["payload_hash"] == sha256_hex(canonical_json(event["payload"]))
        assert event["hash"] == sha256_hex(canonical_json({k: v for k, v in event.items() if k != "hash"}))
    assert log_path(config).read_text(encoding="utf-8") == "".join(canonical_json(e) + "\n" for e in written)
    assert verify_chain(events) == INTACT


def test_first_prev_hash_is_genesis(tmp_path):
    """Property 24: the first event has seq 1 and the 64-zero genesis prev_hash.

    **Validates: Requirements 12.2, 12.3**
    """
    config = make_config(tmp_path)
    event = add_investigation(config)
    assert (event["seq"], event["prev_hash"]) == (1, GENESIS_HASH)
    assert GENESIS_HASH == "0" * 64
    assert read_events(config) == [event]


def test_sample_chain_verifies():
    """The two-event chain in contracts/samples verifies (read only), as does no events.

    **Validates: Requirements 12.15**
    """
    events = read_log(SAMPLES_DIR / "audit_chain.jsonl")
    assert [e["seq"] for e in events] == [1, 2]
    assert verify_chain(events) == INTACT
    assert verify_chain([]) == INTACT


# Property 25: tamper evidence


def test_edited_payload_detected(chain):
    """Property 25: an edited payload breaks its payload_hash; re-hashing the edited
    event moves the break to the next link.

    **Validates: Requirements 12.15**
    """
    _, events = chain
    events[1]["payload"]["decision"] = "CLOSE"
    assert verify_chain(events) == (False, 2, "payload_hash does not match the payload")
    rehash(events[1])
    assert verify_chain(events) == (False, 3, "prev_hash does not match the previous event's hash")


def test_edited_hash_detected(chain):
    """Property 25: an edited hash no longer recomputes.

    **Validates: Requirements 12.15**
    """
    _, events = chain
    events[1]["hash"] = "f" * 64
    assert verify_chain(events) == (False, 2, "hash does not match the event")


def test_deleted_middle_entry_detected(chain):
    """Property 25: deleting seq 2 leaves a gap at seq 2.

    **Validates: Requirements 12.15**
    """
    _, events = chain
    del events[1]
    assert verify_chain(events) == (False, 2, "seq is missing or out of order")


def test_swapped_entries_detected(chain):
    """Property 25: swapping seq 2 and 3 breaks the order at seq 2.

    **Validates: Requirements 12.15**
    """
    _, events = chain
    events[1], events[2] = events[2], events[1]
    assert verify_chain(events) == (False, 2, "seq is missing or out of order")


def test_truncated_last_line_detected(chain):
    """Property 25: a cut-off last line reads as None and verify names its seq; append
    refuses to write after a damaged last line and leaves the file as it was.

    **Validates: Requirements 12.15**
    """
    config, _ = chain
    path = log_path(config)
    intact = path.read_bytes()
    for damaged in (intact[:-1], intact[:-40]):  # final newline lost; line cut mid-way
        path.write_bytes(damaged)
        with pytest.raises(AuditError, match="damaged"):
            add_investigation(config)
        assert path.read_bytes() == damaged
    events = read_events(config)
    assert len(events) == 3 and events[2] is None
    assert verify_chain(events) == (False, 3, "line is not a valid JSON event")


# Property 26: concurrent appends form one chain


def test_two_threads_append_give_one_chain_seq_1_to_50(tmp_path):
    """Property 26: two threads appending 25 events each under the lock give one chain
    with seq exactly 1..50.

    **Validates: Requirements 12.1, 12.2**
    """
    config = make_config(tmp_path)
    start = threading.Barrier(2)
    seqs, errors = [], []

    def writer(alert_id):
        try:
            start.wait()
            for _ in range(25):
                seqs.append(add_investigation(config, alert_id)["seq"])
        except Exception as exc:  # reported by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(alert_id,)) for alert_id in ("ALT-0001", "ALT-0002")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert sorted(seqs) == list(range(1, 51))
    events = read_events(config)
    assert [e["seq"] for e in events] == list(range(1, 51))
    assert verify_chain(events) == INTACT


# Property 27: no payload content in reasons, errors or logs

LOG_LINE = re.compile(r"audit [a-zA-Z0-9 ]+ seq=\d+ event_type=(INVESTIGATION|ANALYST_DECISION) alert_id=ALT-\d{4}")


def test_reason_and_logs_carry_no_payload(tmp_path, caplog):
    """Property 27: a sentinel in the narrative, a signal description and an override
    reason never reaches a verify reason, an AuditError (or its traceback) or a log
    record; log records hold only seq, event_type and alert_id.

    **Validates: Requirements 12.16, 12.20**
    """
    secret = "SENTINEL Jane Q Customer"
    caplog.set_level(logging.DEBUG, logger="amlcp.audit")
    config = aws_config(tmp_path)
    result = sample("investigation_result.json")
    result["narrative"][0]["sentence"] = f"{secret} moved cash."
    result["signals"][0]["description"] = f"{secret} made deposits."
    first = add_investigation(config, result=result, s3_client=FakeS3())
    override = {"alert_id": "ALT-0001", "decision": "CLOSE", "agrees_with_copilot": False,
                "reason": f"{secret} has a documented cash business.", "investigation_hash": first["payload_hash"]}
    add_decision(config, first, decision=override, s3_client=FakeS3())
    with pytest.raises(AuditError) as s3_failure:  # seq 3 is written locally, then S3 fails
        add_investigation(config, result=result, s3_client=FakeS3(fail=True))
    bad = copy.deepcopy(result)
    bad["narrative"][0]["citations"] = [secret]  # jsonschema's own message would quote it
    with pytest.raises(AuditError) as invalid:
        add_investigation(config, result=bad, s3_client=FakeS3())
    assert str(invalid.value) == "invalid audit event: payload.narrative.0.citations.0 fails anyOf"

    events = read_events(config)
    assert verify_chain(events) == INTACT
    payload_edit = copy.deepcopy(events)
    payload_edit[0]["payload"]["narrative"][0]["sentence"] = f"{secret} was edited."
    hash_edit = copy.deepcopy(events)
    hash_edit[1]["hash"] = "f" * 64
    broken = [payload_edit, hash_edit, [events[0], events[2]], events[::-1], events[:2] + [None]]
    verdicts = [verify_chain(chain) for chain in broken]
    assert [ok for ok, _, _ in verdicts] == [False] * len(broken)

    texts = [reason for _, _, reason in verdicts]
    texts += ["".join(traceback.format_exception(err.value)) for err in (s3_failure, invalid)]
    texts += [record.getMessage() for record in caplog.records]
    assert [text for text in texts if "SENTINEL" in text] == []
    audit_records = [record for record in caplog.records if record.name == "amlcp.audit"]
    assert len(audit_records) >= 3
    assert all(LOG_LINE.fullmatch(record.getMessage()) for record in audit_records)


# Validation before write, reads, S3 and CLI


def test_invalid_actor_rejected_before_write(tmp_path):
    """An actor other than "copilot" or "analyst:<id>", or a payload of the wrong
    kind, fails AuditEvent validation and nothing is written.

    **Validates: Requirements 12.6, 12.7**
    """
    config = make_config(tmp_path)
    result = sample("investigation_result.json")

    def bad_append(actor, payload=result):
        return append("INVESTIGATION", "ALT-0001", actor, payload, config,
                      prompt_version="v1", model_id="mock-template", now=NOW)

    for actor in ("robot", "analyst:", "Copilot"):
        with pytest.raises(AuditError, match="actor"):
            bad_append(actor)
    assert not log_path(config).exists()

    add_investigation(config)
    before = log_path(config).read_bytes()
    with pytest.raises(AuditError, match="actor"):
        bad_append("robot")
    with pytest.raises(AuditError, match="payload"):
        bad_append("copilot", sample("analyst_decision.json"))
    assert log_path(config).read_bytes() == before


def test_read_events_empty_and_events_for(tmp_path):
    """A missing or empty log reads as no events (and reading creates nothing);
    events_for returns one alert's events in chain order.

    **Validates: Requirements 12.13, 12.14**
    """
    config = make_config(tmp_path)
    assert read_events(config) == []
    assert events_for(config, "ALT-0001") == []
    assert not Path(config["audit_dir"]).exists()
    Path(config["audit_dir"]).mkdir(parents=True)
    log_path(config).write_bytes(b"")
    assert read_events(config) == []

    first, second, third = three_event_chain(config)
    assert first["seq"] == 1
    assert events_for(config, "ALT-0001") == [first, second]
    assert events_for(config, "ALT-0002") == [third]
    assert events_for(config, "ALT-0099") == []


def test_aws_put_object_key_and_body(tmp_path, monkeypatch):
    """With backend aws, each event goes to the audit bucket at
    events/<seq:08d>-<hash>.json after its local line; without an s3_client a boto3
    client is built in config["region"]; the local backend never calls S3.

    **Validates: Requirements 12.10, 12.11**
    """
    config = aws_config(tmp_path, region="eu-west-2")
    s3 = FakeS3(log_path(config))
    first = add_investigation(config, s3_client=s3)
    second = add_decision(config, first, s3_client=s3)
    assert s3.calls == [
        {"Bucket": "audit-test", "Key": f"events/{e['seq']:08d}-{e['hash']}.json",
         "Body": canonical_json(e).encode("utf-8"), "ContentType": "application/json"}
        for e in (first, second)
    ]
    assert s3.calls[1]["Key"] == f"events/00000002-{second['hash']}.json"
    assert s3.lines_on_disk == [1, 2]

    built = []

    def fake_client(service, region_name=None):
        built.append((service, region_name))
        return s3

    monkeypatch.setattr(boto3, "client", fake_client)
    add_investigation(config)
    assert built == [("s3", "eu-west-2")]
    assert len(s3.calls) == 3

    local_s3 = FakeS3()
    add_investigation(make_config(tmp_path / "local"), s3_client=local_s3)
    assert local_s3.calls == []


def test_s3_failure_raises_auditerror_keeps_local_line(tmp_path):
    """An S3 failure raises AuditError, the local line stays and the chain continues.

    **Validates: Requirements 12.12**
    """
    config = aws_config(tmp_path)
    with pytest.raises(AuditError, match="S3 write failed"):
        add_investigation(config, s3_client=FakeS3(fail=True))
    events = read_events(config)
    assert [e["seq"] for e in events] == [1]
    assert verify_chain(events) == INTACT
    second = add_decision(config, events[0], s3_client=FakeS3())
    assert (second["seq"], second["prev_hash"]) == (2, events[0]["hash"])


def run_cli(*args, env=None):
    return subprocess.run([sys.executable, "-m", "audit.verify", *args], cwd=REPO_ROOT,
                          capture_output=True, text=True, env=env, timeout=60)


def test_cli_exit_codes(tmp_path):
    """python -m audit.verify prints OK: N events (exit 0) for an intact, missing or
    empty log and BROKEN at seq N: <reason> (exit 1) for a damaged one; without --path
    it reads audit_dir from the config named by AMLCP_CONFIG.

    **Validates: Requirements 12.17, 12.18, 12.19**
    """
    config = make_config(tmp_path)
    events = three_event_chain(config)
    tampered = copy.deepcopy(events)
    tampered[1]["payload"]["decision"] = "CLOSE"
    (tmp_path / "tampered.jsonl").write_text("".join(canonical_json(e) + "\n" for e in tampered), encoding="utf-8")
    (tmp_path / "truncated.jsonl").write_bytes(log_path(config).read_bytes()[:-40])
    (tmp_path / "sample.jsonl").write_bytes((SAMPLES_DIR / "audit_chain.jsonl").read_bytes())
    (tmp_path / "empty.jsonl").write_bytes(b"")

    cases = {
        log_path(config): (0, "OK: 3 events"),
        tmp_path / "sample.jsonl": (0, "OK: 2 events"),
        tmp_path / "missing.jsonl": (0, "OK: 0 events"),
        tmp_path / "empty.jsonl": (0, "OK: 0 events"),
        tmp_path / "tampered.jsonl": (1, "BROKEN at seq 2: payload_hash does not match the payload"),
        tmp_path / "truncated.jsonl": (1, "BROKEN at seq 3: line is not a valid JSON event"),
    }
    for path, expected in cases.items():
        done = run_cli("--path", str(path))
        assert (done.returncode, done.stdout.strip()) == expected, (path.name, done.stderr)

    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({"audit_dir": config["audit_dir"]}), encoding="utf-8")
    done = run_cli(env={**os.environ, "AMLCP_CONFIG": str(config_file)})
    assert (done.returncode, done.stdout.strip()) == (0, "OK: 3 events"), done.stderr
