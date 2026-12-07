"""Network tab: interactive pyvis graph, with the Graphviz chart as the fallback.

Same setup as test_feedback_ui.py: a copy of data/sample without labels.parquet, a temp config
(mock provider, local backend, audit and cache in tmp_path). Offline; labels are never read.
"""
import json
import re
import shutil

import pytest
from streamlit.testing.v1 import AppTest

import app.graph
from agent.config import CONFIG_PATH, REPO_ROOT

APP = REPO_ROOT / "app" / "main.py"
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
TIMEOUT = 60
FALLBACK_LINE = "step=network_fallback"


@pytest.fixture
def config_path(tmp_path, monkeypatch):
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
    return path


def open_alert(alert_id: str) -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=TIMEOUT)
    at.run(timeout=TIMEOUT)
    at.selectbox(key="alert_id").select(alert_id)
    at.run(timeout=TIMEOUT)
    at.button(key="investigate").click()
    at.run(timeout=TIMEOUT)
    assert not at.exception, [exc.value for exc in at.exception]
    return at


@pytest.mark.parametrize("alert_id", ["ALT-0003", "ALT-0001"])
def test_network_tab_draws_interactive_graph(config_path, alert_id, caplog):
    with caplog.at_level("DEBUG", logger="amlcp.app"):
        at = open_alert(alert_id)
    assert len(at.get("iframe")) == 1
    assert len(at.get("graphviz_chart")) == 0
    assert FALLBACK_LINE not in caplog.text


def test_network_tab_falls_back_to_graphviz(config_path, monkeypatch, caplog):
    def boom(*args, **kwargs):
        raise ImportError("pyvis missing")

    monkeypatch.setattr(app.graph, "to_pyvis_html", boom)
    with caplog.at_level("DEBUG", logger="amlcp.app"):
        at = open_alert("ALT-0003")
    assert len(at.get("graphviz_chart")) == 1
    assert len(at.get("iframe")) == 0
    assert "alert=ALT-0003 step=network_fallback" in caplog.text
    assert "pyvis missing" not in caplog.text


@pytest.fixture
def drawn(monkeypatch):
    """Record the graph handed to the drawing function on each run."""
    calls = []
    original = app.graph.to_pyvis_html

    def spy(graph, findings, cited, height="620px", media=None):
        calls.append(graph)
        return original(graph, findings, cited, height=height, media=media)

    monkeypatch.setattr(app.graph, "to_pyvis_html", spy)
    return calls


def cp_nodes(graph):
    return {n for n in graph.nodes if n != graph.graph["customer_id"]}


def test_network_controls_exist(config_path):
    at = open_alert("ALT-0003")
    labels = list(at.radio(key="net_dir_ALT-0003").options)
    assert [re.sub(r" \(\d+\)$", "", o) for o in labels] == ["All", "Money in", "Money out", "Two-way"]
    slider = at.slider(key="net_top_ALT-0003")
    assert slider.min == 1 and slider.value == min(10, slider.max)
    assert at.checkbox(key="net_flagged_ALT-0003").value is False
    assert at.selectbox(key="net_cp_ALT-0003").value == ""


def test_money_in_and_small_top_n_reduce_the_graph(config_path, drawn):
    at = open_alert("ALT-0003")
    full = drawn[-1]
    customer = full.graph["customer_id"]
    at.radio(key="net_dir_ALT-0003").set_value("Money in")
    at.slider(key="net_top_ALT-0003").set_value(1)
    at.run(timeout=TIMEOUT)
    assert not at.exception
    view = drawn[-1]
    assert all(v == customer for _, v in view.edges)  # only inbound edges
    assert len(cp_nodes(view)) <= 1 < len(cp_nodes(full))


def test_selecting_a_counterparty_shows_only_its_transactions(config_path, drawn):
    at = open_alert("ALT-0003")
    full = drawn[-1]
    cp = sorted(cp_nodes(full))[0]
    expected = set()
    for u, v, d in full.edges(data=True):
        if cp in (u, v):
            expected.update(d["txn_ids"])
    before = len(at.dataframe)
    at.selectbox(key="net_cp_ALT-0003").select(cp)
    at.run(timeout=TIMEOUT)
    assert not at.exception
    assert len(at.dataframe) == before + 1
    # the Transactions tab also has a txn_id table; the new one is the only one limited to the counterparty
    sizes = [len(df.value) for df in at.dataframe if "txn_id" in df.value.columns]
    assert len(expected) in sizes
    assert any(set(df.value["txn_id"]) == expected for df in at.dataframe if "txn_id" in df.value.columns)


def test_zero_counterparties_draws_no_slider(config_path, monkeypatch):
    real = app.graph.build_graph

    def empty(customer_id, data):
        return real(customer_id, {"counterparties": [], "edges": []})

    monkeypatch.setattr(app.graph, "build_graph", empty)
    at = open_alert("ALT-0003")
    assert len(at.slider) == 0
    assert len(at.get("iframe")) == 0
    assert any("No counterparties for this alert." in i.value for i in at.info)


def test_controls_with_fallback(config_path, monkeypatch):
    monkeypatch.setattr(app.graph, "to_pyvis_html", lambda *a, **k: (_ for _ in ()).throw(ImportError("x")))
    at = open_alert("ALT-0003")
    at.radio(key="net_dir_ALT-0003").set_value("Money in")
    at.run(timeout=TIMEOUT)
    assert not at.exception
    assert len(at.get("graphviz_chart")) == 1


def option_counts(at, alert_id):
    out = {}
    for o in at.radio(key=f"net_dir_{alert_id}").options:
        m = re.fullmatch(r"(.+) \((\d+)\)", o)
        out[m.group(1)] = int(m.group(2))
    return out


def test_option_labels_show_counts(config_path):
    c3 = option_counts(open_alert("ALT-0003"), "ALT-0003")
    assert c3["All"] == 25 and c3["Two-way"] == 0 and c3["Money in"] + c3["Money out"] >= c3["All"]
    assert option_counts(open_alert("ALT-0001"), "ALT-0001")["Two-way"] >= 1


def test_empty_view_shows_info_and_no_graph(config_path):
    at = open_alert("ALT-0003")
    at.radio(key="net_dir_ALT-0003").set_value("Two-way")
    at.run(timeout=TIMEOUT)
    assert not at.exception
    assert len(at.get("iframe")) == 0 and len(at.get("graphviz_chart")) == 0
    assert any("No two-way counterparties for this alert." in i.value for i in at.info)
    assert at.selectbox(key="net_cp_ALT-0003").value == ""  # dropdown still drawn
