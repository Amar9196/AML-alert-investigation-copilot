"""app/graph.py media marks: flow HTML, pyvis entry point and DOT."""
import json
import re

from app.graph import build_graph, filter_view, findings, to_dot, to_flow_html, to_pyvis_html

CUST = "CUST-0001"
MARKS = {
    "CP-00001": {"hits": 2, "open": 1, "strongest_match_type": "id", "strongest_strength": "strong"},
    "CP-00010": {"hits": 1, "open": 0, "strongest_match_type": None, "strongest_strength": None},
}


def _data():
    ids = ["CP-00001", "CP-00002", "CP-00010"]
    cps = [{"counterparty_id": c, "name": f"Secret Name {c}", "country": "US",
            "type": "business", "is_internal": False} for c in ids]
    edges = [{"counterparty_id": c, "direction": d, "txn_count": 1, "total_amount": 10.0 * (i + 1),
              "txn_ids": [f"TXN-{c}-{d}"]}
             for i, c in enumerate(ids) for d in ("in", "out") if not (c == "CP-00002" and d == "out")]
    return {"counterparties": cps, "edges": edges}


def _nodes(h):
    m = re.search(r"nodes = new vis\.DataSet\((\[.*?\])\);", h, re.S)
    return {n["id"]: n for n in json.loads(m.group(1))}


def _setup():
    g = build_graph(CUST, _data())
    return g, findings(g)


def test_default_output_is_unchanged_by_none_and_empty():
    g, f = _setup()
    base = to_flow_html(g, f, [])
    assert to_flow_html(g, f, [], media=None) == base
    assert to_flow_html(g, f, [], media={}) == base
    assert to_pyvis_html(g, f, []) == base
    assert to_dot(g, f, []) == to_dot(g, f, [], media={})


def test_both_display_nodes_of_two_way_counterparty_are_marked():
    g, f = _setup()
    nodes = _nodes(to_flow_html(g, f, [], media=MARKS))
    for vid in ("CP-00001|in", "CP-00001|out", "CP-00010|in", "CP-00010|out"):
        n = nodes[vid]
        assert n["borderWidth"] == 4
        assert n["shapeProperties"]["borderDashes"]
        assert "Media: " in n["title"]
    assert "Media: 2 hits, strongest id (strong)" in nodes["CP-00001|in"]["title"]
    assert "Media: 1 hit" in nodes["CP-00010|out"]["title"]
    assert "strongest" not in nodes["CP-00010|out"]["title"]
    assert "Media" not in nodes["CP-00002"]["title"]
    assert "borderDashes" not in json.dumps(nodes["CP-00002"])


def test_media_changes_nothing_but_marks_and_legend():
    g, f = _setup()
    plain = _nodes(to_flow_html(g, f, []))
    marked = _nodes(to_flow_html(g, f, [], media=MARKS))
    assert plain.keys() == marked.keys()
    assert plain["CP-00002"] == marked["CP-00002"]
    assert "media hit" in to_flow_html(g, f, [], media=MARKS)
    assert "media hit" not in to_flow_html(g, f, [])
    assert to_pyvis_html(g, f, [], media=MARKS) == to_flow_html(g, f, [], media=MARKS)


def test_marker_differs_from_cited_marker():
    g, f = _setup()
    nodes = _nodes(to_flow_html(g, f, ["CP-00001", "CP-00002"], media=MARKS))
    assert nodes["CP-00001|in"]["color"]["border"] != nodes["CP-00002"]["color"]["border"]


def test_no_names_and_tooltips_escaped():
    g, f = _setup()
    bad = {"CP-00002": {"hits": 1, "open": 1, "strongest_match_type": "<script>x</script>",
                        "strongest_strength": "\"'&"}}
    out = to_flow_html(g, f, [], media=bad)
    assert "Secret Name" not in out
    assert "<script>x</script>" not in _nodes(out)["CP-00002"]["title"]
    dot = to_dot(g, f, [], media=MARKS)
    assert "Secret Name" not in dot


def test_dot_marks_only_counterparties_in_map():
    g, f = _setup()
    dot = to_dot(g, f, [], media={**MARKS, CUST: MARKS["CP-00001"]})
    line = {n: next(l for l in dot.splitlines() if l.startswith(f'  "{n}" ')) for n in
            ("CP-00001", "CP-00002", CUST)}
    assert "style=dashed" in line["CP-00001"] and "penwidth=4" in line["CP-00001"]
    assert "Media: 2 hits, strongest id (strong)" in line["CP-00001"]
    assert "dashed" not in line["CP-00002"]
    assert "doubleoctagon" in line[CUST] and "dashed" not in line[CUST]


def test_filter_view_and_findings_unaffected():
    g, f = _setup()
    to_flow_html(g, f, [], media=MARKS)
    assert findings(g) == f
    assert set(filter_view(g, f).nodes) == set(g.nodes)
