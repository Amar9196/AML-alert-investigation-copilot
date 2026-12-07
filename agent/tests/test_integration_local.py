"""Local integration: investigate() over the tools and sample data.

Property 17 from design.md: for every alert ID in data/sample/alerts.parquet,
investigate with the mock provider and LocalTools returns a result that meets the
InvestigationResult contract, cites only its own evidence_ids, and recommends
ESCALATE whenever a signal has high severity.

Property 28 over the same run: each result was appended to the audit log as an
INVESTIGATION event whose payload_hash is sha256_hex(canonical_json(result)), and
the chain verifies. The audit log lives in a temporary folder, never in the
repo's audit_local/.

Every test is skipped when tools.dispatch is not available. Alert IDs come from
the alert_id column of alerts.parquet. The tools read a copy of the sample tables
that leaves labels.parquet out, so if the agent or the tools tried to read the
labels, the run would fail. Failure messages name only alert IDs, exception
types, schema locations, sentence positions and audit seq numbers, never field
values, so no customer data reaches the test output. Nothing reaches the network.
"""
import shutil

import pandas as pd
import pytest
from jsonschema import ValidationError

from agent import InvestigationError, investigate
from agent.config import REPO_ROOT, load_config
from agent.tool_client import LocalTools, _tools_dispatch
from audit.log import read_events, verify_chain
from contracts import canonical_json, sha256_hex, validate

SAMPLE_DIR = REPO_ROOT / "data" / "sample"
LABELS = "labels.parquet"

# The check get_tools uses to choose LocalTools. A `tools` package that fails to
# import raises here, so a broken install is a collection error, not a quiet skip.
pytestmark = pytest.mark.skipif(_tools_dispatch() is None, reason="tools.dispatch is not available")


@pytest.fixture(scope="module")
def config(tmp_path_factory):
    """config.json on the local backend and the mock provider, with data_dir set
    to a copy of data/sample that has no labels.parquet and audit_dir set to an
    empty temporary folder."""
    data_dir = tmp_path_factory.mktemp("sample_without_labels")
    for table in SAMPLE_DIR.glob("*.parquet"):
        if table.name != LABELS:
            shutil.copy(table, data_dir / table.name)
    audit_dir = tmp_path_factory.mktemp("audit")
    return {
        **load_config(), "backend": "local", "llm_provider": "mock",
        "data_dir": str(data_dir), "audit_dir": str(audit_dir),
    }


@pytest.fixture(scope="module")
def outcomes(config):
    """alert ID -> its InvestigationResult, or a string naming the failure."""
    tools = LocalTools(config)

    alert_ids = pd.read_parquet(SAMPLE_DIR / "alerts.parquet", columns=["alert_id"])["alert_id"].tolist()
    assert alert_ids, "alerts.parquet holds no alert IDs"
    found = {}
    for alert_id in alert_ids:
        try:
            found[alert_id] = investigate(alert_id, config, tools=tools)
        except InvestigationError as exc:  # its message names only the action, error code and alert ID
            found[alert_id] = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # any other message may quote evidence, so only the type is kept
            found[alert_id] = type(exc).__name__
    return found


def results(outcomes):
    """(alert ID, result) for every alert that produced a result."""
    return [(alert_id, outcome) for alert_id, outcome in outcomes.items() if isinstance(outcome, dict)]


def test_every_result_validates_as_investigation_result(outcomes):
    """Property 17: every alert in alerts.parquet yields a result, with no
    exception, and every result meets the InvestigationResult contract.

    **Validates: Requirements 8.2, 8.5**
    """
    problems = []
    for alert_id, outcome in outcomes.items():
        if isinstance(outcome, str):
            problems.append(f"{alert_id}: {outcome}")
            continue
        try:
            validate("InvestigationResult", outcome)
        except ValidationError as exc:  # its message quotes the bad value, so only keyword and location
            location = "/".join(str(part) for part in exc.absolute_path) or "(root)"
            problems.append(f"{alert_id}: {exc.validator} at {location}")
    assert not problems


def test_every_citation_is_in_evidence_ids(outcomes):
    """Property 17: every narrative citation is one of the result's evidence_ids.

    **Validates: Requirements 8.3**
    """
    problems = [
        f"{alert_id}: sentence {position} cites an ID outside evidence_ids"
        for alert_id, result in results(outcomes)
        for position, item in enumerate(result["narrative"], start=1)
        if not set(item["citations"]) <= set(result["evidence_ids"])
    ]
    assert not problems


def test_high_severity_signal_is_escalated(outcomes):
    """Property 17: a result with any high-severity signal recommends ESCALATE.

    **Validates: Requirements 8.4**
    """
    high = [
        (alert_id, result)
        for alert_id, result in results(outcomes)
        if any(signal["severity"] == "high" for signal in result["signals"])
    ]
    assert high, "no sample alert has a high-severity signal, so the rule went unchecked"
    assert [alert_id for alert_id, result in high if result["recommendation"] != "ESCALATE"] == []


def test_every_result_is_an_audit_event(config, outcomes):
    """Property 28: the run left one INVESTIGATION event by "copilot" per result,
    in run order, each with payload_hash sha256_hex(canonical_json(result)), and
    the whole chain verifies.

    **Validates: Requirements 13.1, 13.2**
    """
    events = read_events(config)
    ok, bad_seq, reason = verify_chain(events)
    assert ok, f"audit chain broken at seq {bad_seq}: {reason}"
    done = results(outcomes)
    assert [event["alert_id"] for event in events] == [alert_id for alert_id, _ in done]
    mismatched = [
        alert_id
        for event, (alert_id, result) in zip(events, done)
        if (event["event_type"], event["actor"], event["payload_hash"])
        != ("INVESTIGATION", "copilot", sha256_hex(canonical_json(result)))
    ]
    assert not mismatched
