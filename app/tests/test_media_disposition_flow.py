"""Media disposition flow in the app (task 6.5).

Requirements 9.1, 9.3, 9.4, 9.5, 9.6, 9.7, 9.8, 9.9, 9.10, 10.2, 10.5, 10.6, 6.3, 16.4, 16.5.
Same setup as test_media_app.py: a copy of data/sample without labels.parquet, a config with
audit_dir, cache_dir and media_dir in tmp_path, the mock provider and the local backend.
Nothing is written to the repo's audit_local/ or .cache/, labels are never read, no network.
"""
import json
import logging
import shutil

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import agent
from agent.config import CONFIG_PATH, REPO_ROOT, load_config
from audit import log as audit_log
from audit.log import AuditError, read_events, verify_chain
from tools import media

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
TIMEOUT = 60
ALERT = "ALT-0003"          # two hits: CUST-0114 / MEDIA-0001 and CP-00002 / MEDIA-0007
OTHER_ALERT = "ALT-0007"
HIT_KEY = f"media_hit_{ALERT}"
VERDICT_KEY = f"media_verdict_{ALERT}"
REASON_KEY = f"media_reason_{ALERT}"
BUTTON_KEY = f"media_record_{ALERT}"
REASON = "Quixotic-Reason-Marker checked the article against the file"
NAME = "Zephyrina Quixotely-Vandermolen"
FRAGMENTS = ("zephyrina", "quixotely", "vandermolen", "quixotic-reason-marker")
NEEDS_ID = "Enter a valid analyst ID in the sidebar before recording a disposition."
EMPTY = "Disposition not recorded: reason is empty."
CHOOSE = "Choose one of the listed hits."


@pytest.fixture
def data_dir(tmp_path):
    folder = tmp_path / "sample"
    folder.mkdir()
    for table in SAMPLE_DIR.glob("*.parquet"):
        if table.name != "labels.parquet":
            shutil.copy(table, folder / table.name)
    return folder


@pytest.fixture
def media_dir(tmp_path):
    folder = tmp_path / "media"
    folder.mkdir()
    shutil.copy(media.DEFAULT_CORPUS_PATH, folder / media.CORPUS_FILE)
    return folder


@pytest.fixture
def config_path(tmp_path, data_dir, media_dir, monkeypatch):
    settings = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    settings.update(
        backend="local", llm_provider="mock", data_dir=str(data_dir), media_dir=str(media_dir),
        audit_dir=str(tmp_path / "audit"), cache_dir=str(tmp_path / "cache"),
    )
    path = tmp_path / "config.json"
    path.write_text(json.dumps(settings), encoding="utf-8")
    monkeypatch.setenv("AMLCP_CONFIG", str(path))
    monkeypatch.setenv("AMLCP_TOOLS", "local")
    monkeypatch.delenv("AMLCP_BACKEND", raising=False)
    monkeypatch.delenv("AMLCP_LLM_PROVIDER", raising=False)
    return path


@pytest.fixture
def config(config_path):
    return load_config(str(config_path))


def run(at: AppTest) -> AppTest:
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]
    return at


def open_alert(alert_id: str = ALERT) -> AppTest:
    at = run(AppTest.from_file(str(APP), default_timeout=TIMEOUT))
    at.selectbox(key="alert_id").select(alert_id)
    return run(at)


def frame_with(at: AppTest, column: str) -> pd.DataFrame:
    return next(f.value for f in at.dataframe if column in f.value.columns)


def queue(at: AppTest) -> pd.DataFrame:
    return frame_with(at, "priority_reason").set_index("alert_id")


def media_frame(at: AppTest) -> pd.DataFrame:
    return frame_with(at, "match_type")


def badge_texts(at: AppTest) -> list[str]:
    seen = [str(e.value) for e in list(at.markdown) + list(at.caption) + list(at.text)]
    return [t for t in seen if "Media:" in t]


def messages(at: AppTest) -> list[str]:
    return [e.value for e in list(at.error) + list(at.success)]


def disposition_events(config: dict) -> list[dict]:
    return [e for e in read_events(config) if e["event_type"] == "MEDIA_DISPOSITION"]


def pick_hit(at: AppTest, key: str, index: int) -> None:
    """Select the index-th hit. The options are (party_id, article_id) tuples shown through a
    format_func, so the harness' select_index cannot be used; set the tuple itself."""
    row = media_frame(at).loc[index]
    at.selectbox(key=key).set_value((row["party_id"], row["article_id"]))


def record(at: AppTest, *, index: int = 0, verdict: str = "true_match", reason: str = REASON,
           analyst: str | None = "jdoe") -> AppTest:
    if analyst is not None:
        at.text_input(key="analyst_id").input(analyst)
    pick_hit(at, HIT_KEY, index)
    at.radio(key=VERDICT_KEY).set_value(verdict)
    # set_value, not input: input() drops text over max_chars like the browser does, and the
    # over-long case must reach the callback as if a client had sent it.
    at.text_area(key=REASON_KEY).set_value(reason)
    at.button(key=BUTTON_KEY).click()
    return run(at)


def queue_without_media(at: AppTest) -> pd.DataFrame:
    return queue(at).drop(columns="media")


# --- recording -----------------------------------------------------------------------------

@pytest.mark.parametrize("verdict, label", [("true_match", "true match"), ("false_positive", "false positive")])
def test_disposition_updates_row_badge_and_queue_on_same_rerun(config, verdict, label):
    investigated = agent.investigate(ALERT, config)
    latest_before = [e for e in read_events(config) if e["event_type"] == "INVESTIGATION"][-1]["payload"]
    at = open_alert()
    before = media_frame(at)
    assert list(before["disposition"]) == ["open", "open"]
    assert any("Media: 2 open" in t for t in badge_texts(at))
    queue_before = queue_without_media(at)
    pair = (before.loc[0, "party_id"], before.loc[0, "article_id"])
    rest = before.loc[1]

    at = record(at, verdict=verdict)  # one rerun: row, badge and queue must already be updated

    after = media_frame(at)
    assert list(after["disposition"]) == [label, "open"]
    expected = f"1 open, strongest {rest['match_type']} ({rest['strength']})"
    assert any(f"Media: {expected}" in t for t in badge_texts(at)), badge_texts(at)
    assert queue(at).loc[ALERT, "media"] == expected
    assert queue(at).loc[OTHER_ALERT, "media"] == "1 open, strongest exact (strong)"

    events = read_events(config)
    new = disposition_events(config)
    assert len(new) == 1
    event = new[0]
    assert (event["alert_id"], event["actor"]) == (ALERT, "analyst:jdoe")
    assert (event["prompt_version"], event["model_id"]) == ("n/a", "n/a")
    assert set(event["payload"]) == {
        "alert_id", "party_id", "article_id", "disposition", "reason", "match_type", "strength"}
    assert event["payload"] == {
        "alert_id": ALERT, "party_id": pair[0], "article_id": pair[1], "disposition": verdict,
        "reason": REASON, "match_type": before.loc[0, "match_type"], "strength": before.loc[0, "strength"],
    }
    assert verify_chain(events) == (True, None, "")
    assert any(f"audit event {event['seq']}" in m for m in messages(at))

    # Advisory only: the investigation, the queue order, priorities, statuses and recommendations stay.
    latest_after = [e for e in events if e["event_type"] == "INVESTIGATION"][-1]["payload"]
    assert latest_after == latest_before == investigated
    pd.testing.assert_frame_equal(queue_without_media(at), queue_before)
    assert list(queue(at).index) == list(queue_before.index)


def test_second_disposition_for_same_pair_keeps_both_events_and_later_shows(config):
    at = open_alert()
    at = record(at, verdict="true_match", reason="first look")
    assert list(media_frame(at)["disposition"]) == ["true match", "open"]
    at = record(at, verdict="false_positive", reason="second look")
    assert list(media_frame(at)["disposition"]) == ["false positive", "open"]
    events = disposition_events(config)
    assert [e["payload"]["disposition"] for e in events] == ["true_match", "false_positive"]
    assert [e["payload"]["reason"] for e in events] == ["first look", "second look"]
    assert verify_chain(read_events(config))[0]


def test_second_hit_can_be_dispositioned_and_zero_open_text_shows(config):
    at = open_alert()
    at = record(at, index=0, reason="one")
    at = record(at, index=1, verdict="false_positive", reason="two")
    assert list(media_frame(at)["disposition"]) == ["true match", "false positive"]
    assert queue(at).loc[ALERT, "media"] == "0 open, 2 reviewed"
    assert any("Media: 0 open, 2 reviewed" in t for t in badge_texts(at))


def test_disposition_for_another_alert_does_not_change_this_alert(config):
    at = open_alert(OTHER_ALERT)
    at.text_input(key="analyst_id").input("jdoe")
    pick_hit(at, f"media_hit_{OTHER_ALERT}", 0)
    at.radio(key=f"media_verdict_{OTHER_ALERT}").set_value("false_positive")
    at.text_area(key=f"media_reason_{OTHER_ALERT}").input("not the same person")
    at.button(key=f"media_record_{OTHER_ALERT}").click()
    run(at)
    assert queue(at).loc[ALERT, "media"] == "2 open, strongest id (strong)"
    assert queue(at).loc[OTHER_ALERT, "media"] == "0 open, 1 reviewed"


# --- rejected input writes nothing ---------------------------------------------------------

def test_missing_analyst_id_writes_nothing(config):
    at = record(open_alert(), analyst=None)
    assert NEEDS_ID in messages(at)
    assert disposition_events(config) == []
    assert list(media_frame(at)["disposition"]) == ["open", "open"]


@pytest.mark.parametrize("reason", ["", "   \n "])
def test_empty_reason_writes_nothing(config, reason):
    at = open_alert()
    at.text_input(key="analyst_id").input("jdoe")
    at.button(key=BUTTON_KEY).click()
    if reason:
        at.text_area(key=REASON_KEY).input(reason)
    at = run(at)
    assert EMPTY in messages(at)
    assert disposition_events(config) == []


def test_over_long_reason_never_reaches_the_audit_log_over_the_limit(config):
    # Streamlit cuts a text_area value to max_chars on the server, so the callback receives at most
    # 500 characters and the "too long" message of build_disposition is unreachable from the UI
    # (it is covered in test_media_view_disposition.py). What matters here: no stored reason is over
    # the limit. See the report.
    record(open_alert(), reason="x" * (media_max() + 1))
    stored = [e["payload"]["reason"] for e in disposition_events(config)]
    assert all(len(r) <= media_max() for r in stored)


def media_max() -> int:
    from app import media_view
    return media_view.MAX_REASON


def test_reason_of_exactly_the_maximum_length_is_accepted(config):
    at = record(open_alert(), reason="y" * media_max())
    assert len(disposition_events(config)) == 1
    assert list(media_frame(at)["disposition"]) == ["true match", "open"]


def test_unknown_pair_writes_nothing(config, media_dir):
    at = open_alert()
    # The corpus changes after the page was drawn: the rebuilt matches no longer hold the pair.
    (media_dir / media.CORPUS_FILE).write_text('{"synthetic": true, "articles": [', encoding="utf-8")
    at.text_input(key="analyst_id").input("jdoe")
    at.text_area(key=REASON_KEY).set_value(REASON)
    at.button(key=BUTTON_KEY).click()
    at.run(timeout=TIMEOUT)
    assert disposition_events(config) == []
    # The Media tab now draws the corpus error instead of the controls, so the callback's fixed
    # message "Choose one of the listed hits." has no place on this rerun and main() drops it.
    # Known gap (reported with task 6.5); the user still sees the corpus error.
    assert "The mock media corpus could not be loaded." in messages(at)
    assert CHOOSE not in messages(at)


# --- audit failure -------------------------------------------------------------------------

def test_audit_error_shows_class_and_seq_only_and_writes_nothing(config, monkeypatch, caplog):
    def failing(event_type, alert_id, actor, payload, cfg, **kwargs):
        raise AuditError("S3 write failed for audit seq 7 (ClientError); the local line is kept")

    monkeypatch.setattr(audit_log, "append", failing)
    caplog.set_level(logging.DEBUG)
    at = record(open_alert())
    shown = [m for m in messages(at) if m.startswith("Audit log error:")]
    assert shown == ["Audit log error: S3 write failed for audit seq 7 (ClientError); the local line is kept"]
    assert not any(f in m.lower() for m in messages(at) for f in FRAGMENTS)
    assert disposition_events(config) == []
    assert [r.getMessage() for r in caplog.records if "step=media_disposition" in r.getMessage()] == [
        f"alert={ALERT} step=media_disposition failed"]


# --- no investigation ----------------------------------------------------------------------

def test_recording_a_disposition_starts_no_investigation(config, monkeypatch):
    calls: list[str] = []
    original = agent.investigate

    def spy(alert_id, cfg):
        calls.append(alert_id)
        return original(alert_id, cfg)

    monkeypatch.setattr(agent, "investigate", spy)
    at = open_alert()
    record(at)
    assert calls == []
    assert [e for e in read_events(config) if e["event_type"] == "INVESTIGATION"] == []
    assert [e["event_type"] for e in read_events(config)] == ["MEDIA_DISPOSITION"]
    assert queue(at).loc[ALERT, "status"] == "new"


# --- logs ----------------------------------------------------------------------------------

def rename_customer(data_dir, alert_id, name):
    alerts = pd.read_parquet(data_dir / "alerts.parquet").set_index("alert_id")
    customer_id = alerts.loc[alert_id, "customer_id"]
    customers = pd.read_parquet(data_dir / "customers.parquet")
    customers.loc[customers["customer_id"] == customer_id, "name"] = name
    customers.to_parquet(data_dir / "customers.parquet", index=False)


def test_logs_hold_neither_reason_nor_names(config, data_dir, caplog):
    rename_customer(data_dir, ALERT, NAME)
    caplog.set_level(logging.DEBUG)
    at = record(open_alert())
    record(at, verdict="false_positive", reason=REASON + " again")
    texts = [r.getMessage() + " " + str(r.args or "") + " " + (r.exc_text or "") for r in caplog.records]
    for text in texts:
        assert not any(f in text.lower() for f in FRAGMENTS), text
    lines = [r.getMessage() for r in caplog.records if "step=media_disposition" in r.getMessage()]
    assert len(lines) == 2
    for seq, line in zip((1, 2), lines):
        assert line == f"alert={ALERT} step=media_disposition seq={seq}"
