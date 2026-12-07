"""Network tab option counts: each counterparty is counted once in All, and in + out - two_way == All.

Runs the same calls show_evidence makes (get_counterparties with LOOKBACK_DAYS, build_graph,
graph findings, filter_view) over every alert in data/sample, local backend, no network.
"""
import pytest
import tools
from agent.config import REPO_ROOT, load_config
from agent.pipeline import LOOKBACK_DAYS
from app.graph import build_graph, filter_view, findings

CONFIG = {**load_config(), "backend": "local", "data_dir": str(REPO_ROOT / "data" / "sample")}
ALERT_IDS = [f"ALT-{n:04d}" for n in range(1, 61)]


def _call(action, params):
    reply = tools.dispatch({"action": action, "params": params}, CONFIG)
    assert reply["ok"], reply["error"]
    return reply["data"]


def _counts(alert_id):
    alert = _call("get_alert", {"alert_id": alert_id})
    window = {
        "customer_id": alert["customer_id"], "window_start": alert["window_start"],
        "window_end": alert["window_end"], "lookback_days": LOOKBACK_DAYS,
    }
    data = _call("get_counterparties", window)
    graph = build_graph(alert["customer_id"], data)
    found = findings(graph)
    counts = {
        d: filter_view(graph, found, direction=d).number_of_nodes() - 1
        for d in ("all", "in", "out", "two_way")
    }
    raw = {d: {e["counterparty_id"] for e in data["edges"] if e["direction"] == d} for d in ("in", "out")}
    return counts, raw


@pytest.mark.parametrize("alert_id", ALERT_IDS)
def test_counts_are_consistent(alert_id):
    counts, raw = _counts(alert_id)
    assert counts["in"] + counts["out"] - counts["two_way"] == counts["all"]
    assert counts["in"] == len(raw["in"])
    assert counts["out"] == len(raw["out"])
    assert counts["two_way"] == len(raw["in"] & raw["out"])
    assert counts["all"] == len(raw["in"] | raw["out"])


def test_alt_0003_money_out_matches_outbound_edges():
    counts, raw = _counts("ALT-0003")
    assert counts["all"] == 25 and counts["in"] == 16 and counts["out"] == 9 == len(raw["out"])
    assert counts["two_way"] == 0
