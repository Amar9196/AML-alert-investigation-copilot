"""app/graph.py to_flow_html and filter_view: layout, filters, safety."""
import json
import re

from app.graph import build_graph, filter_view, findings, to_flow_html, to_pyvis_html
from app.theme import TOKENS

CUST = "CUST-0001"


def _data(ins, outs, names=True):
    """ins/outs: {cp_id: total}."""
    cps = {c: {"counterparty_id": c, "name": f"Secret Name {c}", "country": "US",
               "type": "business", "is_internal": False} for c in {*ins, *outs}}
    edges = [{"counterparty_id": c, "direction": "in", "txn_count": 1,
              "total_amount": a, "txn_ids": [f"TXN-{c}-i"]} for c, a in ins.items()]
    edges += [{"counterparty_id": c, "direction": "out", "txn_count": 1,
               "total_amount": a, "txn_ids": [f"TXN-{c}-o"]} for c, a in outs.items()]
    return {"counterparties": list(cps.values()), "edges": edges}


def _nodes(html_text):
    m = re.search(r"nodes = new vis\.DataSet\((\[.*?\])\);", html_text, re.S)
    return {n["id"]: n for n in json.loads(m.group(1))}


def _edges(html_text):
    m = re.search(r"edges = new vis\.DataSet\((\[.*?\])\);", html_text, re.S)
    return json.loads(m.group(1))


BASE = _data({"CP-00003": 100.0, "CP-00001": 500.0, "CP-00002": 500.0},
             {"CP-00010": 50.0, "CP-00011": 900.0})


def _render(data, cited=()):
    g = build_graph(CUST, data)
    return g, to_flow_html(g, findings(g), list(cited))


def test_columns_left_customer_right_sorted_by_amount():
    _, h = _render(BASE)
    n = _nodes(h)
    assert n["CP-00001"]["x"] < n[CUST]["x"] < n["CP-00010"]["x"]
    # largest on top (smaller y); ties broken by ID
    assert n["CP-00001"]["y"] < n["CP-00002"]["y"] < n["CP-00003"]["y"]
    assert n["CP-00011"]["y"] < n["CP-00010"]["y"]


def test_headers_present_and_fixed():
    _, h = _render(BASE)
    n = _nodes(h)
    labels = {v["label"] for k, v in n.items() if k.startswith("__hdr_")}
    assert labels == {"Money in", "Customer", "Money out"}


def test_two_way_in_both_columns_with_red_edges():
    data = _data({"CP-00001": 500.0}, {"CP-00001": 200.0})
    g, h = _render(data)
    n = _nodes(h)
    assert n["CP-00001|in"]["x"] < n[CUST]["x"] < n["CP-00001|out"]["x"]
    assert n["CP-00001|in"]["label"].startswith("CP-00001")
    assert n["CP-00001|out"]["label"].startswith("CP-00001")
    edges = _edges(h)
    assert len(edges) == 2
    assert all(e["color"]["color"] == TOKENS["red"] for e in edges)
    ends = {(e["from"], e["to"]) for e in edges}
    assert ends == {("CP-00001|in", CUST), (CUST, "CP-00001|out")}


def test_deterministic_and_physics_off():
    _, a = _render(BASE)
    _, b = _render(BASE)
    assert _nodes(a) == _nodes(b)
    assert re.search(r'"physics":\s*\{\s*"enabled":\s*false', a)
    assert all(v.get("physics") is False for v in _nodes(a).values())


def test_entry_point_alias():
    g = build_graph(CUST, BASE)
    assert to_pyvis_html(g, findings(g), []) == to_flow_html(g, findings(g), [])


def test_no_names_and_offline():
    _, h = _render(BASE)
    assert "Secret Name" not in h
    for tag in re.findall(r"<(?:script|link)\b[^>]*>", h, re.IGNORECASE):
        assert not re.search(r"(?:src|href)\s*=\s*[\"']?https?://", tag, re.I), tag


def _cps(g):
    return {n for n in g.nodes if n != CUST}


def test_filter_direction():
    data = _data({"CP-00001": 5.0, "CP-00002": 6.0}, {"CP-00002": 7.0, "CP-00003": 8.0})
    g = build_graph(CUST, data)
    f = findings(g)
    assert _cps(filter_view(g, f, direction="all")) == {"CP-00001", "CP-00002", "CP-00003"}
    assert _cps(filter_view(g, f, direction="in")) == {"CP-00001", "CP-00002"}
    assert _cps(filter_view(g, f, direction="out")) == {"CP-00002", "CP-00003"}
    assert _cps(filter_view(g, f, direction="two_way")) == {"CP-00002"}


def test_filter_top_n():
    g = build_graph(CUST, BASE)
    f = findings(g)
    assert _cps(filter_view(g, f, top_n=1)) == {"CP-00001", "CP-00011"}
    assert _cps(filter_view(g, f, top_n=3)) == _cps(g)
    assert _cps(filter_view(g, f, top_n=10)) == _cps(g)


def test_filter_flagged_only_and_customer_kept():
    g = build_graph(CUST, BASE)
    assert findings(g) == []
    v = filter_view(g, [], flagged_only=True)
    assert list(v.nodes) == [CUST]
    found = [{"kind": "fan_in", "counterparty_ids": ["CP-00003"]}]
    v = filter_view(g, found, flagged_only=True)
    assert _cps(v) == {"CP-00003"}
    assert CUST in filter_view(g, [], direction="two_way", top_n=0).nodes


def test_filter_does_not_change_findings():
    data = _data({"CP-00001": 5.0}, {"CP-00001": 7.0})
    g = build_graph(CUST, data)
    before = findings(g)
    filter_view(g, before, direction="in", top_n=1, flagged_only=True)
    assert findings(g) == before


def test_readable_font_sizes():
    import re as _re
    _, h = _render(BASE)
    n = _nodes(h)
    hdr = [v for k, v in n.items() if k.startswith("__hdr_")]
    assert all(28 <= v["font"]["size"] <= 32 and v["font"]["bold"] for v in hdr)
    cp = [v for k, v in n.items() if not k.startswith("__hdr_") and v.get("shape") != "star"]
    assert cp and all(v["font"]["size"] == 18 for v in cp)
    assert _re.search(r'"size": 15', h)
