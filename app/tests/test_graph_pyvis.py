"""app/graph.py to_pyvis_html: offline, no names, escaped, red two-way edges."""
import json
import re
from pathlib import Path

from app.graph import build_graph, findings, to_pyvis_html
from app.theme import TOKENS

SAMPLE = Path(__file__).resolve().parents[2] / "contracts" / "samples" / "counterparties.json"
CUST = "CUST-0001"


def _html(data, cited=()):
    g = build_graph(CUST, data)
    return g, to_pyvis_html(g, findings(g), list(cited))


def _sample():
    return json.loads(SAMPLE.read_text())


def _two_way_data():
    d = _sample()
    d["edges"].append({"counterparty_id": "CP-00001", "direction": "out", "txn_count": 2,
                       "total_amount": 900.0, "txn_ids": ["TXN-0000200", "TXN-0000201"]})
    return d


def test_no_names_in_html():
    data = _sample()
    _, html_text = _html(data)
    for c in data["counterparties"]:
        assert c["name"] not in html_text


def test_every_node_and_edge_present():
    data = _sample()
    g, html_text = _html(data)
    for n in g.nodes:
        assert f'"id": "{n}"' in html_text
    for u, v in g.edges:
        assert f'"from": "{u}"' in html_text and f'"to": "{v}"' in html_text
    assert "1 txns, $1,400.00" in html_text
    assert "3 txns, $6,450.00" in html_text


def test_two_way_edges_red():
    _, html_text = _html(_two_way_data())
    assert html_text.count(f'"color": "{TOKENS["red"]}"') >= 2
    _, plain = _html(_sample())
    assert f'"color": "{TOKENS["red"]}"' not in plain


def test_cited_nodes_marked():
    _, html_text = _html(_sample(), cited=["CP-00001"])
    assert "Cited in narrative" in html_text
    assert "Cited in narrative" not in _html(_sample())[1]


def test_special_characters_escaped():
    data = _sample()
    data["counterparties"][0]["country"] = "<script>alert(1)</script>"
    data["counterparties"][0]["type"] = '"><img src=x onerror=1>'
    _, html_text = _html(data)
    assert "<script>alert(1)</script>" not in html_text
    assert "<img src=x" not in html_text
    # pyvis JSON-encodes "&" as \u0026, so accept either spelling of the escaped text
    assert re.search(r"(?:&|\\u0026)lt;script(?:&|\\u0026)gt;alert\(1\)", html_text)


def test_offline_no_remote_script_or_link():
    _, html_text = _html(_sample())
    tags = re.findall(r"<(?:script|link)\b[^>]*>", html_text, re.IGNORECASE)
    for tag in tags:
        assert not re.search(r"(?:src|href)\s*=\s*[\"']?https?://", tag, re.IGNORECASE), tag
