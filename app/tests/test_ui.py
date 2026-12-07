"""UI modernization checks: hero, KPI strip, banner, audit timeline and untrusted text.

Same setup as test_app.py, copied rather than imported: a copy of data/sample without
labels.parquet, and a config with audit_dir and cache_dir in tmp_path, the mock provider
and the local backend. Nothing is written to the repo's audit_local/ or .cache/, labels
are never read, and nothing reaches the network.
"""
import html
import json
import shutil

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from agent.config import CONFIG_PATH, REPO_ROOT
from agent import template as template_module  # noqa: F401  (documents where the draft comes from)

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
TIMEOUT = 30
ALERT = "ALT-0006"
TAGLINE = "Cited, explainable AML triage with a human in the loop"
HOSTILE_MEMO = "<script>alert(1)</script> **bold**"
HOSTILE_SENTENCE = "Extra note <script>alert(1)</script> and **bold** text."


@pytest.fixture
def data_dir(tmp_path):
    """A per-test copy of data/sample without labels.parquet."""
    folder = tmp_path / "sample"
    folder.mkdir()
    for table in SAMPLE_DIR.glob("*.parquet"):
        if table.name != "labels.parquet":
            shutil.copy(table, folder / table.name)
    return folder


@pytest.fixture
def config(tmp_path, data_dir, monkeypatch):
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
    return settings


def run(at: AppTest) -> AppTest:
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]
    return at


def open_app() -> AppTest:
    return run(AppTest.from_file(str(APP), default_timeout=TIMEOUT))


def investigate(at: AppTest, alert_id: str = ALERT) -> AppTest:
    at.selectbox(key="alert_id").select(alert_id)
    run(at)
    at.button(key="investigate").click()
    return run(at)


def tab(at: AppTest, label: str):
    return next(item for item in at.tabs if item.label == label)


def rich_values(at: AppTest) -> list[str]:
    """Values of every markdown and HTML element, wherever it sits."""
    return [item.value for item in at.markdown] + [item.value for item in at.get("html")]


def test_hero_and_kpi_strip_render_on_load(config):
    at = open_app()
    values = rich_values(at)
    assert any(TAGLINE in value for value in values)
    kpi = next(value for value in values if "Total alerts" in value)
    assert "Total alerts" in kpi and ">60<" in kpi.replace(" ", "")
    for label in ("New", "Investigated", "Decided", "Needs review"):
        assert label in kpi
    # Before any audit event: 60 new, none investigated or decided.
    assert ">0<" in kpi.replace(" ", "")


def test_recommendation_banner_after_investigate(config):
    at = investigate(open_app())
    metrics = {item.label: item.value for item in at.metric}
    assert metrics["Recommendation"] == "ESCALATE"
    assert float(metrics["Confidence"]) > 0
    banner = next(v for v in rich_values(at) if "Copilot recommendation" in v)
    assert "ESCALATE" in banner


def test_audit_timeline_after_investigate_and_decision(config):
    at = investigate(open_app())
    at.text_input(key="analyst_id").input("jdoe")
    at.button(key="approve_escalate").click()
    run(at)
    audit = tab(at, "Audit")
    assert [item.value for item in audit.success] == ["Audit chain OK: 2 events"]
    # safe() writes "_" as an entity so markdown cannot read it; a browser shows it as "_".
    timeline = html.unescape(" ".join(item.value for item in audit.markdown))
    assert "INVESTIGATION" in timeline and "ANALYST_DECISION" in timeline
    assert "#1" in timeline and "#2" in timeline


def _assert_not_raw(at: AppTest) -> None:
    for value in rich_values(at):
        assert "<script" not in value
        assert "**bold**" not in value


def test_untrusted_memo_is_shown_literally(config, data_dir):
    tables = {name: pd.read_parquet(data_dir / f"{name}.parquet") for name in ("alerts", "accounts", "transactions")}
    alert = tables["alerts"].set_index("alert_id").loc[ALERT]
    accounts = tables["accounts"]
    own = accounts.loc[accounts["customer_id"] == alert["customer_id"], "account_id"]
    txns = tables["transactions"]
    inside = txns[
        txns["account_id"].isin(own)
        & (txns["timestamp"] >= alert["window_start"])
        & (txns["timestamp"] <= alert["window_end"] + "~")
    ]
    assert not inside.empty
    target = inside.sort_values("timestamp").iloc[-1]["txn_id"]
    txns.loc[txns["txn_id"] == target, "memo"] = HOSTILE_MEMO
    txns.to_parquet(data_dir / "transactions.parquet", index=False)

    at = investigate(open_app())
    frames = [frame.value for frame in tab(at, "Transactions").dataframe]
    shown = [memo for frame in frames if "memo" in frame.columns for memo in frame["memo"]]
    assert HOSTILE_MEMO in shown
    _assert_not_raw(at)


def test_untrusted_narrative_is_shown_literally(config, monkeypatch):
    """AppTest.from_file runs the script in this process, so patching the name the
    pipeline imported (agent.pipeline.template_draft) changes what the mock provider
    serves. The extra text is appended to the alert sentence, whose citations stay valid."""
    import agent.pipeline as pipeline

    original = pipeline.template_draft

    def hostile(alert, signals, hits):
        draft = original(alert, signals, hits)
        draft["narrative"][0]["sentence"] += " " + HOSTILE_SENTENCE
        return draft

    monkeypatch.setattr(pipeline, "template_draft", hostile)
    at = investigate(open_app())

    lines = [item.value for item in tab(at, "Investigation").text]
    assert any(HOSTILE_SENTENCE in line for line in lines)
    _assert_not_raw(at)


def test_page_title_appears_once_in_hero(config):
    at = open_app()
    assert len(at.title) == 0
    title = "AML alert investigation copilot"
    assert sum(value.count(title) for value in rich_values(at)) == 1
