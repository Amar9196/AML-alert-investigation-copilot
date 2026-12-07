"""Analyst UI: app/main.py driven through Streamlit's AppTest, offline.

Each test writes a config file (config.json on the local backend and the mock
provider, data_dir at a copy of data/sample without labels.parquet, audit_dir and
cache_dir in tmp_path), points AMLCP_CONFIG at it and sets AMLCP_TOOLS=local. The
app then reads the tools and sample tables through LocalTools and writes
its audit log under tmp_path, never to the repo's audit_local/ or .cache/. The
labels table is not copied, so any read of it would fail. Nothing reaches the
network.

Covers Property 29 (a decision links to its investigation), Property 30 (status
follows the audit chain) and Property 31 (the cited column), with Property 28
checked through the UI.
"""
import json
import logging
import shutil

import pandas as pd
import pytest
from app.logic import alert_states, override_rate_by_rule, priority, queue_rows, triage
from streamlit.testing.v1 import AppTest

from agent.config import CONFIG_PATH, REPO_ROOT, load_config
from audit.log import read_events, verify_chain
from contracts import canonical_json, sha256_hex, validate

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
LABELS = "labels.parquet"
TIMEOUT = 30
ALERT = "ALT-0001"
OPPOSITE = {"ESCALATE": "CLOSE", "CLOSE": "ESCALATE"}
# A row's own ID is the first of these columns it has (an account row also holds its customer_id).
ID_COLUMNS = ("txn_id", "account_id", "counterparty_id", "customer_id")


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory):
    """A copy of data/sample without labels.parquet."""
    folder = tmp_path_factory.mktemp("sample_without_labels")
    for table in SAMPLE_DIR.glob("*.parquet"):
        if table.name != LABELS:
            shutil.copy(table, folder / table.name)
    return folder


@pytest.fixture
def config(tmp_path, data_dir, monkeypatch):
    """The config the app loads through AMLCP_CONFIG, as load_config returns it."""
    settings = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    settings.update(
        backend="local", llm_provider="mock", data_dir=str(data_dir),
        audit_dir=str(tmp_path / "audit"), cache_dir=str(tmp_path / "cache"),
    )
    path = tmp_path / "config.json"
    path.write_text(json.dumps(settings), encoding="utf-8")
    monkeypatch.setenv("AMLCP_CONFIG", str(path))
    monkeypatch.setenv("AMLCP_TOOLS", "local")
    monkeypatch.delenv("AMLCP_BACKEND", raising=False)
    monkeypatch.delenv("AMLCP_LLM_PROVIDER", raising=False)
    return load_config(str(path))


def run(at: AppTest) -> AppTest:
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]
    return at


def open_app() -> AppTest:
    """A new session of the app, after its first run."""
    return run(AppTest.from_file(str(APP), default_timeout=TIMEOUT))


def investigate(at: AppTest, alert_id: str = ALERT) -> AppTest:
    """Select the alert, then press Investigate."""
    at.selectbox(key="alert_id").select(alert_id)
    run(at)
    at.button(key="investigate").click()
    return run(at)


def press(at: AppTest, outcome: str) -> AppTest:
    at.button(key=f"approve_{outcome.lower()}").click()
    return run(at)


def statuses(at: AppTest) -> dict:
    """alert_id -> status, as the queue shows it."""
    queue = next(frame.value for frame in at.main.dataframe if "status" in frame.value.columns)
    return dict(zip(queue["alert_id"], queue["status"]))


def tab(at: AppTest, label: str):
    return next(item for item in at.tabs if item.label == label)


def errors(at: AppTest) -> list[str]:
    return [item.value for item in at.error]


def test_app_loads_and_lists_60_alerts(config, data_dir):
    """The queue lists every alert in the alerts table, each "new" before any audit
    event, and the sidebar shows provider, model and backend.

    **Validates: Requirements 14.1, 14.2, 14.3, 14.4, 14.7**
    """
    at = open_app()
    alert_ids = sorted(pd.read_parquet(data_dir / "alerts.parquet", columns=["alert_id"])["alert_id"])
    assert len(alert_ids) == 60
    assert statuses(at) == dict.fromkeys(alert_ids, "new")
    assert sorted(at.selectbox(key="alert_id").options) == alert_ids
    assert list(at.selectbox(key="alert_id").options) == list(statuses(at))  # priority order, same as the queue
    assert {"Provider: mock", "Model: mock-template", "Backend: local"} <= {item.value for item in at.sidebar.text}
    assert not errors(at)


def test_investigate_writes_investigation_event(config):
    """Properties 28 and 30: Investigate records one INVESTIGATION event by "copilot"
    whose payload_hash is sha256_hex(canonical_json(result)), the chain verifies, the
    alert becomes "investigated" while the others stay "new", and the view shows the
    logged result.

    **Validates: Requirements 14.4, 14.8, 14.9, 14.10, 14.12, 13.1, 13.2**
    """
    at = investigate(open_app())
    assert not errors(at)
    events = read_events(config)
    assert [(e["event_type"], e["alert_id"], e["actor"]) for e in events] == [("INVESTIGATION", ALERT, "copilot")]
    result = events[0]["payload"]
    validate("InvestigationResult", result)
    assert events[0]["payload_hash"] == sha256_hex(canonical_json(result))
    assert verify_chain(events) == (True, None, "")

    status = statuses(at)
    assert status.pop(ALERT) == "investigated"
    assert set(status.values()) == {"new"}
    metrics = {item.label: item.value for item in at.metric}
    assert metrics["Status"] == "investigated"
    assert metrics["Recommendation"] == result["recommendation"]
    assert metrics["Confidence"] == f"{result['confidence']:.2f}"
    texts = [item.value for item in tab(at, "Investigation").text]
    for item in result["narrative"]:  # each sentence is shown with its citation IDs
        assert any(item["sentence"] in text and all(c in text for c in item["citations"]) for text in texts)


def test_override_empty_reason_rejected_writes_nothing(config):
    """Property 29: approving the outcome opposite to the copilot's with an empty or
    blank reason shows an error and writes nothing.

    **Validates: Requirements 14.14**
    """
    at = open_app()
    at.text_input(key="analyst_id").input("jdoe")
    investigate(at)
    override = OPPOSITE[read_events(config)[0]["payload"]["recommendation"]]
    for reason in ("", "   "):
        at.text_area(key="override_reason").input(reason)
        press(at, override)
        assert any("needs a reason" in message for message in errors(at))
        assert len(read_events(config)) == 1


def test_approve_writes_decision_and_chain_verifies(config):
    """Property 29: approving the copilot's own recommendation is blocked without a
    valid analyst ID, then writes an ANALYST_DECISION by analyst:<id> that agrees with
    the copilot and whose investigation_hash is the investigation's payload_hash; the
    chain verifies and the Audit tab shows it.

    **Validates: Requirements 14.6, 14.13, 14.16, 14.17, 14.18**
    """
    at = investigate(open_app())
    investigation = read_events(config)[0]
    result = investigation["payload"]
    own = result["recommendation"]
    for analyst_id in ("", "J Doe"):  # unset, then not matching [a-z0-9._-]+
        at.text_input(key="analyst_id").input(analyst_id)
        press(at, own)
        assert any("valid analyst ID" in message for message in errors(at))
        assert len(read_events(config)) == 1

    at.text_input(key="analyst_id").input("jdoe")
    press(at, own)
    events = read_events(config)
    assert len(events) == 2
    decision = events[1]
    assert {key: decision[key] for key in ("event_type", "alert_id", "actor", "prompt_version", "model_id")} == {
        "event_type": "ANALYST_DECISION", "alert_id": ALERT, "actor": "analyst:jdoe",
        "prompt_version": result["prompt_version"], "model_id": result["model_id"],
    }
    assert decision["payload"] == {
        "alert_id": ALERT, "decision": own, "agrees_with_copilot": True,
        "investigation_hash": investigation["payload_hash"],
    }
    assert investigation["payload_hash"] == sha256_hex(canonical_json(result))
    assert verify_chain(events) == (True, None, "")

    audit = tab(at, "Audit")
    assert [item.value for item in audit.success] == ["Audit chain OK: 2 events"]
    shown = audit.dataframe[0].value
    assert shown["seq"].tolist() == [1, 2]
    assert shown["hash"].tolist() == [event["hash"][:12] for event in events]


def test_status_becomes_decided(config, caplog):
    """Property 30: the alert goes "investigated" then "decided" after an override with
    a reason, the status and needs_review filters select it, a new session reads the
    same status and result from the audit log, and the app's log lines hold only IDs.

    **Validates: Requirements 14.4, 14.5, 14.9, 14.15, 14.19**
    """
    caplog.set_level(logging.INFO, logger="amlcp.app")
    reason = "Deposits match the customer's documented payroll schedule."
    at = open_app()
    at.text_input(key="analyst_id").input("jdoe")
    investigate(at)
    assert statuses(at)[ALERT] == "investigated"
    result = read_events(config)[0]["payload"]
    override = OPPOSITE[result["recommendation"]]

    at.text_area(key="override_reason").input(reason)
    press(at, override)
    assert statuses(at)[ALERT] == "decided"
    decision = read_events(config)[1]["payload"]
    assert (decision["decision"], decision["agrees_with_copilot"], decision["reason"]) == (override, False, reason)

    at.selectbox(key="status_filter").select("decided")
    run(at)
    assert list(statuses(at)) == [ALERT]
    flagged = "yes" if result["needs_review"] else "no"
    at.selectbox(key="review_filter").select(flagged)
    run(at)
    assert list(statuses(at)) == [ALERT]
    at.selectbox(key="review_filter").select("no" if flagged == "yes" else "yes")
    run(at)
    assert [item.value for item in at.info] == ["No alerts match the filters."]

    fresh = open_app()
    assert statuses(fresh)[ALERT] == "decided"
    fresh.selectbox(key="alert_id").select(ALERT)  # decided alerts sort last, so the first row is another alert
    run(fresh)
    assert {item.label: item.value for item in fresh.metric}["Recommendation"] == result["recommendation"]

    # Only alert IDs and audit seq numbers vary; the reason and the evidence never reach the log.
    lines = [record.getMessage() for record in caplog.records if record.name == "amlcp.app"]
    assert lines == ["alert=ALT-0001 step=investigate", "alert=ALT-0001 step=decision seq=2"]


def test_cited_column_marks_cited_rows(config):
    """Property 31: in the customer, transactions and counterparties tabs, "cited" is
    set exactly for the rows whose ID the narrative cites.

    **Validates: Requirements 14.11**
    """
    at = investigate(open_app())
    result = read_events(config)[0]["payload"]
    cited = {record_id for item in result["narrative"] for record_id in item["citations"]}
    marked = 0
    for label in ("Customer", "Transactions", "Counterparties"):
        frames = [frame.value for frame in tab(at, label).dataframe]
        assert frames, f"the {label} tab shows no table"
        for frame in frames:
            if frame.empty:
                continue
            id_column = next(column for column in ID_COLUMNS if column in frame.columns)
            assert frame["cited"].tolist() == [row_id in cited for row_id in frame[id_column]], label
            marked += int(frame["cited"].sum())
    assert marked > 0  # at least the customer row, which the alert sentence cites


def _alert(alert_id, score=50):
    return {"alert_id": alert_id, "customer_id": "CUS-1", "rule": "R", "score": score}


def _state(status, recommendation="CLOSE", confidence=0.5, needs_review=False):
    result = {"recommendation": recommendation, "confidence": confidence, "needs_review": needs_review}
    return {"status": status, "result": result, "decision": None}


def test_queue_tier_order_with_decided_last():
    """Tiers: ESCALATE+review, ESCALATE, CLOSE+review, new, CLOSE, decided."""
    alerts = [_alert(f"A{i}") for i in range(6)]
    states = {
        "A0": _state("decided", "ESCALATE", 0.99, True),
        "A1": _state("investigated", "CLOSE"),
        "A2": _state("investigated", "CLOSE", needs_review=True),
        "A3": _state("investigated", "ESCALATE"),
        "A4": _state("investigated", "ESCALATE", needs_review=True),
    }  # A5 is new
    rows = queue_rows(alerts, states)
    assert [r["alert_id"] for r in rows] == ["A4", "A3", "A2", "A5", "A1", "A0"]
    assert [r["priority"] for r in rows] == [1, 2, 3, 4, 5, 6]
    assert rows[0]["priority_reason"] == "ESCALATE, needs review"
    assert rows[-1]["priority_reason"] == "decided"


def test_queue_tie_breaks_confidence_then_score_then_alert_id():
    alerts = [_alert("A3", 10), _alert("A2", 20), _alert("A1", 20), _alert("A4", 5)]
    states = {
        "A1": _state("investigated", "ESCALATE", 0.8),
        "A2": _state("investigated", "ESCALATE", 0.8),
        "A3": _state("investigated", "ESCALATE", 0.9),
        "A4": _state("investigated", "ESCALATE", 0.8),
    }
    rows = queue_rows(alerts, states)
    assert [r["alert_id"] for r in rows] == ["A3", "A1", "A2", "A4"]  # confidence, score, then ID
    assert priority(rows[1]) < priority(rows[2]) < priority(rows[3])


def test_triage_one_failure_others_run_and_only_id_listed():
    calls, progress = [], []

    def run_one(alert_id):
        calls.append(alert_id)
        if alert_id == "A2":
            raise RuntimeError("secret customer narrative")

    outcome = triage(["A1", "A2", "A3"], run_one, lambda i, total: progress.append((i, total)))
    assert calls == ["A1", "A2", "A3"]
    assert outcome == {"done": 2, "failed": ["A2"]}
    assert "secret" not in repr(outcome)
    assert progress == [(1, 3), (2, 3), (3, 3)]


def test_triage_empty_makes_no_progress_calls():
    progress = []
    assert triage([], lambda a: None, lambda i, t: progress.append((i, t))) == {"done": 0, "failed": []}
    assert progress == []


def _decision(alert_id, agrees, event_type="ANALYST_DECISION"):
    return {"event_type": event_type, "alert_id": alert_id, "payload": {"agrees_with_copilot": agrees}}


RULES = {"A1": "STRUCTURING", "A2": "STRUCTURING", "A3": "ROUND_TRIP", "A4": "FAN_IN_OUT"}


def test_override_rate_per_rule_and_rule_without_decisions():
    events = [_decision("A1", False), _decision("A2", True), _decision("A3", True)]
    rows = {r["rule"]: r for r in override_rate_by_rule(events, RULES)}
    assert rows["STRUCTURING"] == {"rule": "STRUCTURING", "decisions": 2, "overrides": 1, "rate": 0.5}
    assert rows["ROUND_TRIP"]["rate"] == 0.0 and rows["ROUND_TRIP"]["decisions"] == 1
    assert rows["FAN_IN_OUT"] == {"rule": "FAN_IN_OUT", "decisions": 0, "overrides": 0, "rate": None}
    assert all(set(r) == {"rule", "decisions", "overrides", "rate"} for r in rows.values())


def test_override_rate_counts_only_analyst_decisions():
    events = [
        _decision("A1", False, "INVESTIGATION"), _decision("A1", False, "OTHER"), None,
        _decision("UNKNOWN", False), _decision("A1", False),
    ]
    rows = {r["rule"]: r for r in override_rate_by_rule(events, RULES)}
    assert (rows["STRUCTURING"]["decisions"], rows["STRUCTURING"]["overrides"]) == (1, 1)


def test_override_rate_leaves_recommendations_unchanged():
    events = [
        {"event_type": "INVESTIGATION", "alert_id": "A1", "payload": {"recommendation": "CLOSE"}},
        _decision("A1", False),
    ]
    before = json.dumps(events, sort_keys=True)
    override_rate_by_rule(events, RULES)
    assert json.dumps(events, sort_keys=True) == before
    assert alert_states(events)["A1"]["result"]["recommendation"] == "CLOSE"


def test_sidebar_shows_analyst_overrides_table(config):
    at = investigate(open_app())
    press(at, OPPOSITE[read_events(config)[0]["payload"]["recommendation"]])  # no reason: nothing written
    at.text_input(key="analyst_id").input("jdoe")
    at.text_area(key="override_reason").input("Documented payroll.")
    press(at, OPPOSITE[read_events(config)[0]["payload"]["recommendation"]])
    assert "Analyst overrides" in [h.value for h in at.sidebar.header]
    table = next(f.value for f in at.sidebar.dataframe if "overrides" in f.value.columns)
    assert table["overrides"].sum() == 1 and table["decisions"].sum() == 1
    assert read_events(config)[0]["payload"]["recommendation"] in ("ESCALATE", "CLOSE")
