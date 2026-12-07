"""Ranking and triage log lines carry no customer data.

**Validates: Requirements 7.2**

Part 1 calls the pure ranking functions (queue_rows, override_rate_by_rule,
overrides_panel_rows) on input seeded with a distinctive customer name and amount, and
asserts they emit no log record at all and leak neither value.
Part 2 drives the app through AppTest, presses "Triage all new alerts" and asserts every
record on the amlcp.app logger is a step name with counts, or an alert ID line, and that
no customer name from the data appears in any captured log text.
"""
import json
import logging
import re
import shutil

import pandas as pd
import pytest
from app.logic import override_rate_by_rule, overrides_panel_rows, queue_rows, triage
from streamlit.testing.v1 import AppTest

from agent.config import CONFIG_PATH, REPO_ROOT, load_config

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
TIMEOUT = 120
NAME = "Zephyrina Quixotely-Vandermolen"
AMOUNT = "9876543.21"
ALLOWED = (
    re.compile(r"^step=triage done=\d+ failed=\d+$"),
    re.compile(r"^alert=ALT-\d{4} step=(investigate|decision)( failed| seq=\d+)?$"),
)


def _texts(caplog) -> list[str]:
    return [r.getMessage() + " " + str(r.args or "") + " " + (r.exc_text or "") for r in caplog.records]


def test_ranking_functions_log_nothing_and_do_not_leak(caplog):
    caplog.set_level(logging.DEBUG)
    alerts = [
        {"alert_id": f"ALT-000{i}", "customer_id": f"CUST-000{i}", "rule": "STRUCTURING", "score": 0.5,
         "customer_name": NAME, "amount": AMOUNT}
        for i in range(1, 4)
    ]
    rules = {a["alert_id"]: a["rule"] for a in alerts}
    events = [
        {"event_type": "ANALYST_DECISION", "alert_id": a["alert_id"],
         "payload": {"agrees_with_copilot": False, "reason": f"{NAME} moved {AMOUNT}"}}
        for a in alerts for _ in range(2)
    ]
    states = {
        "ALT-0001": {"status": "investigated", "result": {
            "recommendation": "ESCALATE", "confidence": 0.9, "needs_review": False,
            "narrative": [{"sentence": f"{NAME} sent {AMOUNT}", "citations": ["TXN-0000001"]}]}},
    }

    rows = override_rate_by_rule(events, rules)
    panel = overrides_panel_rows(rows)
    queue = queue_rows(alerts, states, override_rows=rows)
    triage([a["alert_id"] for a in alerts], run=lambda a: (_ for _ in ()).throw(RuntimeError(f"{NAME} {AMOUNT}")),
           on_progress=lambda i, total: None)

    assert panel and queue
    texts = _texts(caplog)
    assert not any(NAME in t or AMOUNT in t for t in texts)
    assert [r for r in caplog.records if r.name.startswith("amlcp")] == []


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
    path = tmp_path / "config.json"
    path.write_text(json.dumps(settings), encoding="utf-8")
    monkeypatch.setenv("AMLCP_CONFIG", str(path))
    monkeypatch.setenv("AMLCP_TOOLS", "local")
    monkeypatch.delenv("AMLCP_BACKEND", raising=False)
    monkeypatch.delenv("AMLCP_LLM_PROVIDER", raising=False)
    return load_config(str(path))


def test_triage_and_queue_render_log_only_step_ids_and_counts(config, caplog):
    caplog.set_level(logging.DEBUG)
    customers = pd.read_parquet(config["data_dir"] + "/customers.parquet", columns=["name"])
    names = sorted({n for n in customers["name"] if isinstance(n, str) and len(n) > 3})
    assert names

    at = AppTest.from_file(str(APP), default_timeout=TIMEOUT)
    at.run(timeout=TIMEOUT)
    assert not at.exception, [e.value for e in at.exception]
    at.button(key="triage_all").click()
    at.run(timeout=TIMEOUT)
    assert not at.exception, [e.value for e in at.exception]

    app_lines = [r.getMessage() for r in caplog.records if r.name == "amlcp.app"]
    assert app_lines, "triage should log a summary line"
    assert any(line.startswith("step=triage done=") for line in app_lines)
    for line in app_lines:
        assert any(p.match(line) for p in ALLOWED), line

    joined = "\n".join(_texts(caplog))
    leaked = [n for n in names if n in joined]
    assert not leaked, "customer names reached a log record"
