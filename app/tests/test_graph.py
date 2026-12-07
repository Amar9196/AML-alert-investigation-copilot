"""app/graph.py: build_graph, findings and to_dot, pure and offline."""
import json
from pathlib import Path

from app.graph import build_graph, findings, to_dot
from tools.constants import FAN_IN_COUNT, FAN_OUT_COUNT

SAMPLE = Path(__file__).resolve().parents[2] / "contracts" / "samples" / "counterparties.json"


def _data(ins=0, outs=0, both=0):
    cps, edges = [], []

    def add(i, direction):
        cid = f"CP-{i:05d}"
        if not any(c["counterparty_id"] == cid for c in cps):
            cps.append({"counterparty_id": cid, "name": f"Name {i}", "country": "US",
                        "type": "business", "is_internal": False})
        edges.append({"counterparty_id": cid, "direction": direction, "txn_count": 2,
                      "total_amount": 100.0, "txn_ids": [f"T{i}a", f"T{i}b"]})

    for i in range(ins):
        add(i, "in")
    for i in range(1000, 1000 + outs):
        add(i, "out")
    for i in range(2000, 2000 + both):
        add(i, "in")
        add(i, "out")
    return {"counterparties": cps, "edges": edges}


def _kinds(g):
    return {f["kind"]: f["counterparty_ids"] for f in findings(g)}


def test_sample_counts_and_directions():
    data = json.loads(SAMPLE.read_text())
    g = build_graph("CUST-1", data)
    assert g.number_of_nodes() == 3
    assert g.number_of_edges() == 2
    assert g.has_edge("CP-00001", "CUST-1")
    assert g.has_edge("CUST-1", "CP-00002")
    assert g["CP-00001"]["CUST-1"]["txn_count"] == 3
    assert g["CP-00001"]["CUST-1"]["total_amount"] == 6450.0
    assert g.nodes["CP-00002"]["type"] == "individual"
    assert findings(g) == []


def test_fan_in_threshold():
    assert "fan_in" not in _kinds(build_graph("C", _data(ins=FAN_IN_COUNT - 1)))
    got = _kinds(build_graph("C", _data(ins=FAN_IN_COUNT)))
    assert len(got["fan_in"]) == FAN_IN_COUNT


def test_fan_out_threshold():
    assert "fan_out" not in _kinds(build_graph("C", _data(outs=FAN_OUT_COUNT - 1)))
    got = _kinds(build_graph("C", _data(outs=FAN_OUT_COUNT)))
    assert len(got["fan_out"]) == FAN_OUT_COUNT


def test_two_way_detected():
    got = _kinds(build_graph("C", _data(ins=1, outs=1, both=2)))
    assert got["two_way"] == ["CP-02000", "CP-02001"]
    assert "two_way" not in _kinds(build_graph("C", _data(ins=3, outs=3)))


def test_dot_has_no_names_and_marks_things():
    data = json.loads(SAMPLE.read_text())
    dot = to_dot(build_graph("CUST-1", data), [], ["CP-00001"])
    for c in data["counterparties"]:
        assert c["name"] not in dot
    assert "CP-00001" in dot and "3 txns, $6,450.00" in dot
    assert "doubleoctagon" in dot
    assert "penwidth=3" in dot


def test_dot_colours_two_way_edges():
    g = build_graph("C", _data(both=1, ins=1))
    dot = to_dot(g, findings(g), [])
    assert dot.count("#d62728") == 4  # two edges, color and fontcolor each


def test_dot_escapes_labels():
    data = {"counterparties": [{"counterparty_id": 'CP"1\\\n', "country": 'U"S',
                                "type": "bus\niness", "is_internal": False}],
            "edges": [{"counterparty_id": 'CP"1\\\n', "direction": "in", "txn_count": 1,
                       "total_amount": 5.0, "txn_ids": []}]}
    dot = to_dot(build_graph("C", data), [], [])
    assert 'CP\\"1\\\\ ' in dot
    assert 'U\\"S' in dot
    assert "bus iness" in dot
    assert 'CP"1' not in dot
