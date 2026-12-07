"""media_for_alert sends only the dispositions that can apply to the alert.

A log with more than 500 unrelated dispositions must not make the screen_media tool reject the
request (it accepts at most 500), so media must still screen and show the alert's own verdict.
Local backend, mock provider, audit and cache in tmp_path; labels are never read; no network.
"""
import json
import shutil

import pytest
import streamlit as st

from agent import tool_client
from agent.config import CONFIG_PATH, REPO_ROOT
from app import main
from audit.dispositions import disposition_refs
from audit.log import append, read_events

SAMPLE_DIR = REPO_ROOT / "data" / "sample"
ALERT = "ALT-0003"  # CUST-0114 (ID match) and CP-00002
PARTY = "CUST-0114"
UNRELATED = 520


@pytest.fixture
def config(tmp_path, monkeypatch):
    folder = tmp_path / "sample"
    folder.mkdir()
    for table in SAMPLE_DIR.glob("*.parquet"):
        if table.name != "labels.parquet":
            shutil.copy(table, folder / table.name)
    settings = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    settings.update(
        backend="local", llm_provider="mock", data_dir=str(folder),
        audit_dir=str(tmp_path / "audit"), cache_dir=str(tmp_path / "cache"),
    )
    monkeypatch.setenv("AMLCP_TOOLS", "local")
    st.cache_data.clear()
    yield settings
    st.cache_data.clear()


def record(config, alert_id, party_id, article_id, verdict):
    payload = {
        "alert_id": alert_id, "party_id": party_id, "article_id": article_id,
        "disposition": verdict, "reason": "Checked.", "match_type": "id", "strength": "strong",
    }
    append("MEDIA_DISPOSITION", alert_id, "analyst:jdoe", payload, config, prompt_version="n/a", model_id="n/a")


def test_unrelated_dispositions_are_not_sent_and_alert_still_screens(config, monkeypatch):
    sent = []
    original = tool_client._Tools.call

    def spy(self, action, params):
        if action == "screen_media":
            sent.append(params.get("dispositions", []))
        return original(self, action, params)

    monkeypatch.setattr(tool_client._Tools, "call", spy)

    baseline = main.media_for_alert(config, ALERT, [])
    assert baseline
    hit = next(m for m in baseline if m["party_id"] == PARTY)

    for i in range(UNRELATED):  # parties that are not this alert's customer or counterparties
        record(config, "ALT-0001", f"CP-9{i:04d}", f"MEDIA-{i % 9000 + 1000}", "false_positive")
    record(config, ALERT, PARTY, hit["article_id"], "true_match")

    refs = disposition_refs(read_events(config))
    assert len(refs) > 500

    matches = main.media_for_alert(config, ALERT, refs)

    assert matches is not None
    shown = next(m for m in matches if (m["party_id"], m["article_id"]) == (PARTY, hit["article_id"]))
    assert shown["disposition"] == "true_match"
    assert sent[-1] == [{"party_id": PARTY, "article_id": hit["article_id"], "disposition": "true_match"}]


def test_relevant_refs_are_capped_at_500(config):
    refs = [{"party_id": PARTY, "article_id": f"MEDIA-{i:04d}", "disposition": "false_positive"}
            for i in range(1, 700)]
    kept = main.relevant_refs(config, ALERT, refs)
    assert len(kept) == 500
    assert kept == refs[-500:]
