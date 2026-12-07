"""Requirements 10.2, 10.5, 10.6: the Media tab in its three states, driven through AppTest.

Same setup as test_feedback_ui.py: a copy of data/sample without labels.parquet, and a config
with audit_dir and cache_dir in tmp_path, the mock provider and the local backend. Nothing is
written to the repo's audit_local/ or .cache/, labels are never read, and nothing reaches the
network.
"""
import json
import shutil

import pytest
from streamlit.testing.v1 import AppTest

from tools import media
from app.components import MEDIA_COLUMNS, MEDIA_DISCLAIMER
from agent.config import CONFIG_PATH, REPO_ROOT

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
TIMEOUT = 60
MATCH_ALERT = "ALT-0003"  # CUST-0114 "Eric Pope", matched by ID to MEDIA-0001
DECOY_ALERT = "ALT-0029"  # CUST-0100 "Tony Vazquez", only a decoy article shares a token
CORPUS_ERROR = "The mock media corpus could not be loaded."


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


def open_alert(alert_id: str) -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=TIMEOUT)
    at.run(timeout=TIMEOUT)
    at.selectbox(key="alert_id").select(alert_id)
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]
    return at


def captions(at: AppTest) -> list[str]:
    return [c.value for c in at.caption]


def media_frame(at: AppTest):
    return next((f.value for f in at.dataframe if "match_type" in f.value.columns), None)


def test_matches_found_show_banner_and_rows(config_path):
    at = open_alert(MATCH_ALERT)

    assert MEDIA_DISCLAIMER in captions(at)
    assert "No mock media found." not in captions(at)
    assert CORPUS_ERROR not in [e.value for e in at.error]
    frame = media_frame(at)
    assert frame is not None and len(frame) >= 1
    assert tuple(frame.columns) == MEDIA_COLUMNS
    row = frame.iloc[0]
    assert row["article_id"] == "MEDIA-0001" and row["match_type"] == "id"


def test_no_matches_show_note_and_banner(config_path):
    at = open_alert(DECOY_ALERT)

    assert MEDIA_DISCLAIMER in captions(at)
    assert "No mock media found." in captions(at)
    assert media_frame(at) is None
    assert CORPUS_ERROR not in [e.value for e in at.error]


def test_corrupted_corpus_shows_fixed_error_and_other_tabs_draw(config_path, tmp_path, monkeypatch):
    broken_dir = tmp_path / "broken_media"
    broken_dir.mkdir()
    (broken_dir / media.CORPUS_FILE).write_text('{"synthetic": true, "articles": [', encoding="utf-8")  # malformed JSON
    settings = json.loads(config_path.read_text(encoding="utf-8"))
    settings["media_dir"] = str(broken_dir)  # the screen_media tool reads the corpus from media_dir
    config_path.write_text(json.dumps(settings), encoding="utf-8")

    at = open_alert(MATCH_ALERT)

    assert [e.value for e in at.error] == [CORPUS_ERROR]
    assert MEDIA_DISCLAIMER in captions(at)
    assert media_frame(at) is None
    # The other tabs still draw: the transactions table and the customer tab's content are present.
    assert any("amount" in f.value.columns for f in at.dataframe)
    assert len(at.tabs) == 7
