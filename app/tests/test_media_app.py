"""Adverse media in the app: badge, queue column, Media tab, caching, logs and queue order.

Requirements 5.1, 5.2, 5.5, 5.6, 6.1, 6.2, 6.4, 6.5, 6.6, 7.1, 7.2, 7.3, 7.5, 7.6, 7.7.
Same setup as test_feedback_ui.py: a copy of data/sample without labels.parquet, and a config
with audit_dir and cache_dir in tmp_path, the mock provider and the local backend. Nothing is
written to the repo's audit_local/ or .cache/, labels are never read, nothing reaches the network.
"""
import json
import logging
import re
import shutil

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from agent import tool_client
from agent.config import CONFIG_PATH, REPO_ROOT
from app.components import MEDIA_COLUMNS
from tools import media

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
TIMEOUT = 60
CUSTOMER_HIT = "ALT-0003"       # CUST-0114 (ID match) and CP-00002
COUNTERPARTY_HIT = "ALT-0007"   # CP-00001 only
NO_HIT = "ALT-0029"
CORPUS_ERROR = "The mock media corpus could not be loaded."
NAME = "Zephyrina Quixotely-Vandermolen"
FRAGMENTS = ("zephyrina", "quixotely", "vandermolen")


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


def break_corpus(config_path, tmp_path):
    broken = tmp_path / "broken_media"
    broken.mkdir()
    (broken / media.CORPUS_FILE).write_text('{"synthetic": true, "articles": [', encoding="utf-8")
    settings = json.loads(config_path.read_text(encoding="utf-8"))
    settings["media_dir"] = str(broken)
    config_path.write_text(json.dumps(settings), encoding="utf-8")


def run(at: AppTest) -> AppTest:
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]
    return at


def start() -> AppTest:
    return run(AppTest.from_file(str(APP), default_timeout=TIMEOUT))


def open_alert(alert_id: str) -> AppTest:
    at = start()
    at.selectbox(key="alert_id").select(alert_id)
    return run(at)


def frame_with(at: AppTest, column: str) -> pd.DataFrame:
    return next(f.value for f in at.dataframe if column in f.value.columns)


def queue(at: AppTest) -> pd.DataFrame:
    return frame_with(at, "priority_reason").set_index("alert_id")


def media_frame(at: AppTest):
    return next((f.value for f in at.dataframe if "match_type" in f.value.columns), None)


def badge_texts(at: AppTest) -> list[str]:
    seen = [str(e.value) for e in list(at.markdown) + list(at.caption) + list(at.text)]
    return [t for t in seen if "Media:" in t]


@pytest.fixture
def screen_calls(monkeypatch):
    """Count the screen_media calls per alert, passing them through."""
    calls: list[str] = []
    original = tool_client._Tools.call

    def counting(self, action, params):
        if action == "screen_media":
            calls.append(params["alert_id"])
        return original(self, action, params)

    monkeypatch.setattr(tool_client._Tools, "call", counting)
    return calls


# --- badge ---------------------------------------------------------------------------------

@pytest.mark.parametrize("alert_id, text", [
    (CUSTOMER_HIT, "Media: 2 open, strongest id (strong)"),
    (COUNTERPARTY_HIT, "Media: 1 open, strongest exact (strong)"),
    (NO_HIT, "Media: none"),
])
def test_badge_text(config_path, alert_id, text):
    at = open_alert(alert_id)
    assert any(text in t for t in badge_texts(at)), badge_texts(at)


def test_badge_shows_unavailable_on_tool_error(config_path, tmp_path):
    break_corpus(config_path, tmp_path)
    at = open_alert(CUSTOMER_HIT)
    assert any("Media: unavailable" in t for t in badge_texts(at)), badge_texts(at)


# --- queue column --------------------------------------------------------------------------

def test_queue_media_column(config_path):
    at = start()
    column = queue(at)["media"]
    assert column[CUSTOMER_HIT] == "2 open, strongest id (strong)"
    assert column[COUNTERPARTY_HIT] == "1 open, strongest exact (strong)"
    assert column[NO_HIT] == "none"


def test_queue_media_column_unavailable_on_tool_error(config_path, tmp_path):
    break_corpus(config_path, tmp_path)
    at = start()
    assert set(queue(at)["media"]) == {"unavailable"}


# --- Media tab -----------------------------------------------------------------------------

def test_media_tab_rows_for_customer_and_counterparty_hits(config_path):
    frame = media_frame(open_alert(CUSTOMER_HIT))
    assert tuple(frame.columns) == MEDIA_COLUMNS
    rows = {(r["party_kind"], r["party_id"], r["article_id"]): r for _, r in frame.iterrows()}
    assert set(rows) == {("customer", "CUST-0114", "MEDIA-0001"), ("counterparty", "CP-00002", "MEDIA-0007")}
    customer = rows[("customer", "CUST-0114", "MEDIA-0001")]
    assert (customer["match_type"], customer["strength"], customer["country_check"]) == (
        "id", "strong", "not_applicable")
    assert customer["reason"]
    assert rows[("counterparty", "CP-00002", "MEDIA-0007")]["country_check"] == "same"


def test_media_tab_counterparty_only_hit(config_path):
    frame = media_frame(open_alert(COUNTERPARTY_HIT))
    assert [(r["party_kind"], r["party_id"]) for _, r in frame.iterrows()] == [("counterparty", "CP-00001")]


def test_media_tab_no_hit_and_error_states(config_path, tmp_path):
    at = open_alert(NO_HIT)
    assert "No mock media found." in [c.value for c in at.caption]
    assert media_frame(at) is None
    break_corpus(config_path, tmp_path)
    at = open_alert(NO_HIT)
    assert CORPUS_ERROR in [e.value for e in at.error]


# --- caching -------------------------------------------------------------------------------

def test_screen_media_called_at_most_once_per_alert_across_reruns(config_path, screen_calls):
    at = start()
    at.selectbox(key="alert_id").select(CUSTOMER_HIT)
    run(at)
    at.selectbox(key="alert_id").select(COUNTERPARTY_HIT)
    run(at)
    at.selectbox(key="alert_id").select(CUSTOMER_HIT)
    run(at)
    assert screen_calls
    assert len(screen_calls) == len(set(screen_calls))


def test_failed_screening_is_not_cached(config_path, tmp_path, screen_calls):
    break_corpus(config_path, tmp_path)
    at = open_alert(NO_HIT)
    first = screen_calls.count(NO_HIT)
    run(at)
    assert screen_calls.count(NO_HIT) > first


# --- logs ----------------------------------------------------------------------------------

def rename_customer(data_dir, alert_id, name):
    alerts = pd.read_parquet(data_dir / "alerts.parquet").set_index("alert_id")
    customer_id = alerts.loc[alert_id, "customer_id"]
    customers = pd.read_parquet(data_dir / "customers.parquet")
    customers.loc[customers["customer_id"] == customer_id, "name"] = name
    customers.to_parquet(data_dir / "customers.parquet", index=False)


def test_logs_hold_no_customer_name_on_hit_and_on_failure(config_path, tmp_path, data_dir, caplog):
    rename_customer(data_dir, CUSTOMER_HIT, NAME)
    caplog.set_level(logging.DEBUG)
    open_alert(CUSTOMER_HIT)
    break_corpus(config_path, tmp_path)
    open_alert(CUSTOMER_HIT)
    texts = [r.getMessage() + " " + str(r.args or "") + " " + (r.exc_text or "") for r in caplog.records]
    for text in texts:
        assert not any(f in text.lower() for f in FRAGMENTS), text
    media_lines = [r.getMessage() for r in caplog.records if r.name == "amlcp.app" and "step=media" in r.getMessage()]
    assert media_lines  # the failure run logged
    for line in media_lines:  # only the failure line exists; it names the alert and nothing else
        assert re.fullmatch(r"alert=ALT-\d{4} step=media failed", line), line


# --- queue order ---------------------------------------------------------------------------

def test_queue_order_is_the_same_with_no_hits_and_with_real_hits(config_path, monkeypatch):
    real = start()
    real_order = list(queue(real).index)
    real_reasons = list(queue(real)["priority_reason"])
    assert any(v != "none" for v in queue(real)["media"])

    original = tool_client._Tools.call

    def no_hits(self, action, params):
        if action == "screen_media":
            return {"matches": [], "summary": media.summarize([])}
        return original(self, action, params)

    monkeypatch.setattr(tool_client._Tools, "call", no_hits)
    # A different fingerprint input is not needed: the cache key includes the data dir, so use a fresh dir.
    settings = json.loads(config_path.read_text(encoding="utf-8"))
    fresh = config_path.parent / "sample2"
    shutil.copytree(settings["data_dir"], fresh)
    settings["data_dir"] = str(fresh)
    config_path.write_text(json.dumps(settings), encoding="utf-8")
    stubbed = start()
    assert set(queue(stubbed)["media"]) == {"none"}
    assert list(queue(stubbed).index) == real_order
    assert list(queue(stubbed)["priority_reason"]) == real_reasons
