"""Requirement 6.6: after a decision, the Analyst overrides panel and the queue update on the same rerun.

Same setup as test_ui.py: a copy of data/sample without labels.parquet, and a config with
audit_dir and cache_dir in tmp_path, the mock provider and the local backend. Nothing is
written to the repo's audit_local/ or .cache/, labels are never read, and nothing reaches
the network.
"""
import json
import shutil

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from agent import investigate
from agent.config import CONFIG_PATH, REPO_ROOT, load_config
from app.logic import build_decision
from audit.log import append, read_events

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
TIMEOUT = 60
ALERT = "ALT-0006"


@pytest.fixture
def data_dir(tmp_path):
    folder = tmp_path / "sample"
    folder.mkdir()
    for table in SAMPLE_DIR.glob("*.parquet"):
        if table.name != "labels.parquet":
            shutil.copy(table, folder / table.name)
    return folder


@pytest.fixture
def config_path(tmp_path, data_dir, monkeypatch):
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
    return path


def run(at: AppTest) -> AppTest:
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]
    return at


def frame_with(at: AppTest, column: str) -> pd.DataFrame:
    return next(f.value for f in at.dataframe if column in f.value.columns)


def panel(at: AppTest) -> pd.DataFrame:
    return frame_with(at, "effect").set_index("rule")


def queue(at: AppTest) -> pd.DataFrame:
    return frame_with(at, "priority_reason").set_index("alert_id")


def rule_of(config: dict, alert_id: str) -> str:
    alerts = pd.read_parquet(f"{config['data_dir']}/alerts.parquet")
    return alerts.set_index("alert_id").loc[alert_id, "rule"]


def test_decision_updates_panel_and_queue_on_same_rerun(config_path):
    config = load_config(str(config_path))
    rule = rule_of(config, ALERT)

    at = run(AppTest.from_file(str(APP), default_timeout=TIMEOUT))
    at.selectbox(key="alert_id").select(ALERT)
    run(at)
    at.button(key="investigate").click()
    run(at)
    assert panel(at).loc[rule, "decisions"] == 0
    assert queue(at).loc[ALERT, "priority_reason"] != "decided"

    at.text_input(key="analyst_id").input("jdoe")
    at.button(key="approve_escalate").click()
    run(at)  # one rerun: both the sidebar panel and the queue must already show the decision

    row = panel(at).loc[rule]
    assert row["decisions"] == 1 and row["overrides"] == 0
    assert row["effect"] == "none (needs 5 decisions)"
    assert queue(at).loc[ALERT, "priority_reason"] == "decided"
    assert queue(at).loc[ALERT, "status"] == "decided"


def test_nudge_shows_in_panel_and_queue_reason_after_fifth_decision(config_path):
    config = load_config(str(config_path))
    alerts = pd.read_parquet(f"{config['data_dir']}/alerts.parquet").sort_values("alert_id")
    by_rule = alerts.groupby("rule")["alert_id"].apply(list)
    rule = next(r for r, ids in by_rule.items() if len(ids) >= 6)
    ids = by_rule[rule][:6]

    # Four overrides recorded straight in the audit log; two more alerts only investigated.
    for alert_id in ids:
        investigate(alert_id, config)
    for alert_id in ids[:4]:
        result = next(
            e["payload"] for e in read_events(config)
            if e["event_type"] == "INVESTIGATION" and e["alert_id"] == alert_id
        )
        other = "CLOSE" if result["recommendation"] == "ESCALATE" else "ESCALATE"
        append(
            "ANALYST_DECISION", alert_id, "analyst:seed",
            build_decision(result, other, "seeded override"), config,
            prompt_version=result["prompt_version"], model_id=result["model_id"],
        )

    at = run(AppTest.from_file(str(APP), default_timeout=TIMEOUT))
    assert panel(at).loc[rule, "effect"] == "none (needs 5 decisions)"
    assert "feedback" not in queue(at).loc[ids[5], "priority_reason"]

    # The fifth decision, an agreement, is made in the UI: 4 of 5 overrides, so the rule sinks.
    at.selectbox(key="alert_id").select(ids[4])
    run(at)
    result_rec = next(
        e["payload"]["recommendation"] for e in reversed(read_events(config))
        if e["event_type"] == "INVESTIGATION" and e["alert_id"] == ids[4]
    )
    at.text_input(key="analyst_id").input("jdoe")
    at.button(key=f"approve_{result_rec.lower()}").click()
    run(at)

    row = panel(at).loc[rule]
    assert (row["decisions"], row["overrides"]) == (5, 4)
    assert row["effect"] == "sinks"
    reason = queue(at).loc[ids[5], "priority_reason"]
    assert f"feedback: {rule} down (4/5 overrides)" in reason
    assert queue(at).loc[ids[4], "priority_reason"] == "decided"
