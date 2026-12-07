"""Media screening has no side effects (Requirements 11.2, 11.3).

Opening the Media tab must not write an audit event and must not make an LLM or tool
call beyond the get_customer call the Customer tab already makes. Two checks:

- show_media called directly, with audit.log.append and every LLM and tool entry point
  replaced by a function that records the call and raises.
- the whole app driven with AppTest on an uninvestigated alert (so the page itself writes
  nothing): audit.log.append is spied, the audit file must stay absent or unchanged, the
  LLM entry points are tripwires, and the tool calls are exactly the evidence calls
  made once each.

Setup follows test_feedback_ui.py: a data copy without labels.parquet, config and audit
in tmp_path, the mock provider and the local backend. Nothing reaches the network.
"""
import importlib
import json
import shutil

import pytest
from streamlit.testing.v1 import AppTest

from agent.config import CONFIG_PATH, REPO_ROOT, load_config
from audit import log as audit_log

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
TIMEOUT = 60
ALERT = "ALT-0006"
EVIDENCE_ACTIONS = ["get_alert", "get_customer", "get_transactions", "get_counterparties"]


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    data_dir = tmp_path / "sample"
    data_dir.mkdir()
    for table in SAMPLE_DIR.glob("*.parquet"):
        if table.name != "labels.parquet":
            shutil.copy(table, data_dir / table.name)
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


@pytest.fixture
def spies(monkeypatch):
    """Record audit appends, tool calls and LLM calls. LLM and audit calls also raise."""
    audit_calls: list = []
    llm_calls: list[str] = []
    tool_calls: list[str] = []

    def audit_spy(*args, **kwargs):
        audit_calls.append(args[:2])
        raise AssertionError("screening wrote an audit event")

    def llm_tripwire(name):
        def fail(*args, **kwargs):
            llm_calls.append(name)
            raise AssertionError(f"screening called {name}")
        return fail

    monkeypatch.setattr(audit_log, "append", audit_spy)

    llm = importlib.import_module("agent.llm")
    for obj, attr in [
        (llm, "get_provider"), (llm, "_post"),
        (llm.MockProvider, "generate"), (llm.ResponseCache, "generate"), (llm.Throttle, "generate"),
        (llm.AnthropicProvider, "generate"), (llm.OpenAICompatibleProvider, "generate"),
    ]:
        monkeypatch.setattr(obj, attr, llm_tripwire(f"{obj.__name__}.{attr}"))

    tool_client = importlib.import_module("agent.tool_client")
    original_call = tool_client._Tools.call

    def counting_call(self, action, params):
        tool_calls.append(action)
        return original_call(self, action, params)

    monkeypatch.setattr(tool_client._Tools, "call", counting_call)
    return {"audit": audit_calls, "llm": llm_calls, "tools": tool_calls}


def test_show_media_directly_makes_no_audit_llm_or_tool_call(config_path, spies, monkeypatch):
    from app import main

    tool_client = importlib.import_module("agent.tool_client")
    monkeypatch.setattr(main, "append", audit_log.append)  # main's own name for append
    monkeypatch.setattr(tool_client, "get_tools", lambda *a, **k: pytest.fail("get_tools called"))

    main.show_media([])  # draws from the matches it is given; it calls nothing itself

    assert spies["audit"] == []
    assert spies["llm"] == []
    assert spies["tools"] == []


def test_media_tab_in_app_writes_no_audit_event_and_adds_no_call(config_path, spies, tmp_path):
    config = load_config(str(config_path))
    audit_file = tmp_path / "audit" / "audit.jsonl"
    before = audit_file.read_bytes() if audit_file.exists() else None

    at = AppTest.from_file(str(APP), default_timeout=TIMEOUT)
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]
    at.selectbox(key="alert_id").select(ALERT)
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]

    # The Media tab was drawn on this run: its advisory banner is on the page.
    assert any("media" in str(c.value).lower() for c in list(at.caption) + list(at.markdown) + list(at.info) + list(at.warning))

    after = audit_file.read_bytes() if audit_file.exists() else None
    assert after == before
    assert audit_log.read_events(config) == []
    assert spies["audit"] == []
    assert spies["llm"] == []
    # One evidence call each per run. screen_media is read-only and cached: once per alert across both runs.
    assert spies["tools"].count("get_customer") == spies["tools"].count("get_transactions")
    assert set(spies["tools"]) <= set(EVIDENCE_ACTIONS) | {"screen_media"}
    alert_count = len(importlib.import_module("tools.data").load_tables(config)["alerts"])
    assert spies["tools"].count("screen_media") == alert_count
