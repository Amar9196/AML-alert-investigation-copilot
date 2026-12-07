"""Counterparty network graph: pure functions, no Streamlit.

build_graph turns the get_counterparties reply into a directed graph, findings
flags fan-in, fan-out and two-way flows, and to_dot renders Graphviz DOT text.
DOT labels hold IDs, type and country only, never customer or counterparty names.
"""
import html
import json
import re

import networkx as nx

from app.theme import TOKENS
from tools.constants import FAN_IN_COUNT, FAN_OUT_COUNT

TWO_WAY_COLOR = "#d62728"
CITED_COLOR = "#1f77b4"
MEDIA_COLOR = "#E040FB"


def build_graph(customer_id, counterparties_data):
    """Directed graph: counterparty -> customer for "in", customer -> counterparty for "out"."""
    g = nx.DiGraph(customer_id=customer_id)
    g.add_node(customer_id, type="customer", country="", is_internal=True)
    info = {c["counterparty_id"]: c for c in counterparties_data.get("counterparties", [])}
    for cp in info.values():
        g.add_node(
            cp["counterparty_id"],
            type=cp.get("type", ""),
            country=cp.get("country", ""),
            is_internal=bool(cp.get("is_internal", False)),
        )
    for e in counterparties_data.get("edges", []):
        cp_id = e["counterparty_id"]
        if cp_id not in g:
            g.add_node(cp_id, type="", country="", is_internal=False)
        src, dst = (cp_id, customer_id) if e["direction"] == "in" else (customer_id, cp_id)
        if g.has_edge(src, dst):
            d = g[src][dst]
            d["txn_count"] += e.get("txn_count", 0)
            d["total_amount"] += e.get("total_amount", 0.0)
            d["txn_ids"] = d["txn_ids"] + list(e.get("txn_ids", []))
        else:
            g.add_edge(
                src,
                dst,
                txn_count=e.get("txn_count", 0),
                total_amount=e.get("total_amount", 0.0),
                txn_ids=list(e.get("txn_ids", [])),
            )
    return g


def findings(graph):
    """Fan-in, fan-out and two-way findings, each {"kind", "counterparty_ids"}."""
    cust = graph.graph["customer_id"]
    inbound = sorted(n for n in graph.predecessors(cust) if n != cust)
    outbound = sorted(n for n in graph.successors(cust) if n != cust)
    out = []
    if len(inbound) >= FAN_IN_COUNT:
        out.append({"kind": "fan_in", "counterparty_ids": inbound})
    if len(outbound) >= FAN_OUT_COUNT:
        out.append({"kind": "fan_out", "counterparty_ids": outbound})
    both = sorted(set(inbound) & set(outbound))
    if both:
        out.append({"kind": "two_way", "counterparty_ids": both})
    return out


def _esc(text):
    """Escape a value for use inside a double-quoted DOT string."""
    return (
        str(text)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )


def _media_line(mark):
    """Tooltip text from counts and fixed words only: "Media: N hits, strongest id (strong)"."""
    hits = int(mark.get("hits", 0) or 0)
    word = "hit" if hits == 1 else "hits"
    mt = mark.get("strongest_match_type")
    st = mark.get("strongest_strength")
    tail = f", strongest {mt} ({st})" if mt and st else ""
    return f"Media: {hits} {word}{tail}"


def to_dot(graph, findings, cited, media=None):
    """DOT text. Labels: IDs, type and country; edges "N txns, $total".

    media is the party_marks map; counterparties in it get a dashed magenta border.
    """
    cust = graph.graph["customer_id"]
    media = media or {}
    cited = set(cited or [])
    two_way = {
        i for f in findings if f["kind"] == "two_way" for i in f["counterparty_ids"]
    }
    lines = ["digraph G {", "  rankdir=LR;", "  node [shape=box, fontsize=10];"]
    for n, d in graph.nodes(data=True):
        label = f"{_esc(n)}\\n{_esc(d.get('type', ''))}"
        if d.get("country"):
            label += f" {_esc(d['country'])}"
        attrs = [f'label="{label}"']
        if n == cust:
            attrs += ["shape=doubleoctagon", "style=filled", 'fillcolor="#ffd966"']
        elif n in media:
            attrs += [f'color="{MEDIA_COLOR}"', "style=dashed", "penwidth=4"]
            attrs[0] = f'label="{label}\\n{_esc(_media_line(media[n]))}"'
        elif n in cited:
            attrs += [f'color="{CITED_COLOR}"', "penwidth=3"]
        lines.append(f'  "{_esc(n)}" [{", ".join(attrs)}];')
    for u, v, d in graph.edges(data=True):
        cp = v if u == cust else u
        label = f"{d.get('txn_count', 0)} txns, ${d.get('total_amount', 0):,.2f}"
        attrs = [f'label="{_esc(label)}"']
        if cp in two_way:
            attrs += [f'color="{TWO_WAY_COLOR}"', f'fontcolor="{TWO_WAY_COLOR}"']
        lines.append(f'  "{_esc(u)}" -> "{_esc(v)}" [{", ".join(attrs)}];')
    lines.append("}")
    return "\n".join(lines)


# ---------------------------------------------------------------- pyvis (interactive)

_REMOTE_TAG = re.compile(
    r"<link\b[^>]*\bhref\s*=\s*[\"']https?://[^>]*>"
    r"|<script\b[^>]*\bsrc\s*=\s*[\"']https?://[^>]*>\s*</script\s*>",
    re.IGNORECASE,
)
_NODE_COLORS = {
    "individual": TOKENS["teal"],
    "business": TOKENS["violet"],
    "": TOKENS["text_muted"],
}
_INTERNAL_COLOR = TOKENS["blue"]
_IN_COLOR = TOKENS["teal"]
_OUT_COLOR = TOKENS["amber"]
_TWO_WAY_PYVIS = TOKENS["red"]
_CITED_BORDER = "#FFFFFF"


def _e(value):
    return html.escape(str(value), quote=True)


def _edge_width(amount, max_amount):
    if max_amount <= 0:
        return 1.5
    return round(1.5 + 8.5 * (max(amount, 0.0) / max_amount), 2)


def _legend_html(media=False):
    t = TOKENS
    items = [
        (_NODE_COLORS["individual"], "Individual"),
        (_NODE_COLORS["business"], "Business"),
        (_INTERNAL_COLOR, "Internal"),
        ("#FBBF24", "Customer (centre)"),
        (_IN_COLOR, "Inbound flow"),
        (_OUT_COLOR, "Outbound flow"),
        (_TWO_WAY_PYVIS, "Two-way flow"),
        (_CITED_BORDER, "White border: cited"),
    ]
    if media:
        items.append((MEDIA_COLOR, "Dashed magenta border: media hit"))
    rows = "".join(
        f'<div style="margin:2px 0"><span style="display:inline-block;width:10px;'
        f'height:10px;border-radius:50%;background:{c};margin-right:6px"></span>{_e(label)}</div>'
        for c, label in items
    )
    return (
        f'<div style="position:absolute;bottom:10px;left:10px;z-index:10;'
        f'background:{t["surface"]};color:{t["text"]};border:1px solid {t["border"]};'
        f'border-radius:8px;padding:8px 12px;font:12px system-ui,sans-serif">{rows}</div>'
    )


_X_IN, _X_CUST, _X_OUT = -640, 0, 640
_ROW_GAP = 130
_HDR_PREFIX = "__hdr_"


def _flagged_ids(findings):
    return {i for f in findings for i in f["counterparty_ids"]}


def filter_view(graph, findings, direction="all", top_n=None, flagged_only=False):
    """Subgraph for display. The customer node is always kept.

    direction: "all", "in", "out" or "two_way". top_n keeps the N largest
    counterparties by total amount on each side. flagged_only keeps only
    counterparties named in a finding. Findings are never recomputed here.
    """
    cust = graph.graph["customer_id"]
    two_way = {i for f in findings if f["kind"] == "two_way" for i in f["counterparty_ids"]}
    flagged = _flagged_ids(findings)
    keep_edges = []
    for u, v, d in graph.edges(data=True):
        inbound = v == cust
        cp = u if inbound else v
        if direction == "in" and not inbound:
            continue
        if direction == "out" and inbound:
            continue
        if direction == "two_way" and cp not in two_way:
            continue
        if flagged_only and cp not in flagged:
            continue
        keep_edges.append((u, v, d, inbound, cp))
    if top_n is not None:
        n = max(int(top_n), 0)
        kept = []
        for side in (True, False):
            side_edges = sorted(
                (e for e in keep_edges if e[3] == side),
                key=lambda e: (-float(e[2].get("total_amount", 0) or 0), str(e[4])),
            )
            kept.extend(side_edges[:n])
        keep_edges = kept
    out = nx.DiGraph(**graph.graph)
    out.add_node(cust, **graph.nodes[cust])
    for u, v, d, _, cp in keep_edges:
        if cp not in out:
            out.add_node(cp, **graph.nodes[cp])
        out.add_edge(u, v, **d)
    return out


def _column(items):
    """Sort (cp, total) largest first, ties by ID."""
    return [cp for cp, _ in sorted(items, key=lambda x: (-x[1], str(x[0])))]


def _ys(count):
    return [round((i - (count - 1) / 2) * _ROW_GAP, 1) for i in range(count)]


def to_flow_html(graph, findings, cited, height="620px", media=None):
    """Self-contained left-to-right money-flow HTML (vis-network inlined, no remote URLs).

    Inbound counterparties sit in the left column, the customer in the middle,
    outbound counterparties on the right, each column sorted by total amount.
    Positions are computed here (physics off), so output is deterministic.
    A two-way counterparty appears in both columns as "<id>|in" and "<id>|out".
    Labels and tooltips hold IDs, type, country, internal flag, txn counts and
    totals only; every value placed in a tooltip is HTML-escaped.
    media is the party_marks map: counterparties in it get a dashed magenta border,
    border width 4 and a tooltip line with counts. Nodes and edges are unchanged.
    """
    from pyvis.network import Network

    t = TOKENS
    cust = graph.graph["customer_id"]
    cited = set(cited or [])
    media = media or {}
    two_way = {i for f in findings if f["kind"] == "two_way" for i in f["counterparty_ids"]}
    net = Network(
        height=height,
        width="100%",
        directed=True,
        bgcolor=t["bg"],
        font_color=t["text"],
        neighborhood_highlight=True,
        cdn_resources="in_line",
    )

    in_amt, out_amt = {}, {}
    for u, v, d in graph.edges(data=True):
        amt = float(d.get("total_amount", 0) or 0)
        if v == cust:
            in_amt[u] = amt
        else:
            out_amt[v] = amt
    left = _column(in_amt.items())
    right = _column(out_amt.items())
    pos = {}
    for ids, x, suffix in ((left, _X_IN, "in"), (right, _X_OUT, "out")):
        for cp, y in zip(ids, _ys(len(ids))):
            pos[(cp, suffix)] = (x, y)

    def view_id(cp, suffix):
        return f"{cp}|{suffix}" if cp in two_way else str(cp)

    font = {"color": t["text"], "size": 18, "strokeWidth": 4, "strokeColor": t["bg"],
            "face": "system-ui, sans-serif"}
    hdr_font = {"color": t["text_muted"], "size": 30, "bold": True, "face": "system-ui, sans-serif"}
    top = min([y for _, y in pos.values()] + [0]) - _ROW_GAP
    for name, x in (("Money in", _X_IN), ("Customer", _X_CUST), ("Money out", _X_OUT)):
        net.add_node(
            _HDR_PREFIX + name.lower().replace(" ", "_"),
            label=name,
            shape="text",
            x=x,
            y=top,
            physics=False,
            fixed=True,
            chosen=False,
            font={"color": t["text_muted"], "size": 30, "bold": True,
                  "face": "system-ui, sans-serif"},
        )
    net.add_node(
        str(cust),
        label=_e(cust),
        title=_e(f"{cust}\ncustomer under investigation").replace("\n", "<br>"),
        shape="star",
        size=48,
        color={"background": t["amber"], "border": t["crimson"],
               "highlight": {"background": t["amber"], "border": "#FFFFFF"},
               "hover": {"background": t["amber"], "border": "#FFFFFF"}},
        borderWidth=3,
        x=_X_CUST,
        y=0,
        physics=False,
        font=font,
    )
    for (cp, suffix), (x, y) in pos.items():
        d = graph.nodes[cp]
        internal = bool(d.get("is_internal"))
        fill = _INTERNAL_COLOR if internal else _NODE_COLORS.get(d.get("type", ""), t["text_muted"])
        is_cited = cp in cited
        mark = media.get(cp)
        title = "<br>".join(
            [
                f"ID: {_e(cp)}",
                f"Type: {_e(d.get('type') or 'unknown')}",
                f"Country: {_e(d.get('country') or 'n/a')}",
                f"Internal: {'yes' if internal else 'no'}",
                f"Column: {'money in' if suffix == 'in' else 'money out'}",
                *(["Cited in narrative"] if is_cited else []),
                *([_e(_media_line(mark))] if mark else []),
            ]
        )
        label = _e(cp) + (f"\n{_e(d['country'])}" if d.get("country") else "")
        net.add_node(
            view_id(cp, suffix),
            label=label,
            title=title,
            shape="dot" if d.get("type") != "business" else "square",
            size=30 if is_cited else 24,
            color={"background": fill,
                   "border": MEDIA_COLOR if mark else (_CITED_BORDER if is_cited else t["border"]),
                   "highlight": {"background": fill, "border": "#FFFFFF"},
                   "hover": {"background": fill, "border": "#FFFFFF"}},
            borderWidth=4 if mark else (5 if is_cited else 1),
            **({"shapeProperties": {"borderDashes": [6, 4]}} if mark else {}),
            x=x,
            y=y,
            physics=False,
            font={**font, "size": 18},
        )

    # pyvis replaces a per-node font with its font_color, so set the fonts on the node dicts.
    for node in net.nodes:
        if node["id"].startswith(_HDR_PREFIX):
            node["font"] = hdr_font
        elif node["id"] == str(cust):
            node["font"] = {**font, "size": 20, "bold": True}
        else:
            node["font"] = {**font, "size": 18}

    max_amount = max(
        (float(d.get("total_amount", 0) or 0) for _, _, d in graph.edges(data=True)),
        default=0.0,
    )
    for u, v, d in graph.edges(data=True):
        inbound = v == cust
        cp = u if inbound else v
        count = d.get("txn_count", 0)
        total = float(d.get("total_amount", 0) or 0)
        if cp in two_way:
            color, flow = _TWO_WAY_PYVIS, "two-way"
        elif inbound:
            color, flow = _IN_COLOR, "inbound"
        else:
            color, flow = _OUT_COLOR, "outbound"
        suffix = "in" if inbound else "out"
        src = view_id(u, suffix) if inbound else str(u)
        dst = str(v) if inbound else view_id(v, suffix)
        net.add_edge(
            src,
            dst,
            label=f"{count} txns, ${total:,.2f}",
            title="<br>".join(
                [f"{_e(u)} &rarr; {_e(v)}", f"Flow: {flow}",
                 f"Txns: {_e(count)}", f"Total: ${total:,.2f}"]
            ),
            color={"color": color, "highlight": "#FFFFFF", "hover": "#FFFFFF"},
            width=_edge_width(total, max_amount),
            arrows="to",
            font={"color": t["text"], "size": 15, "strokeWidth": 5,
                  "strokeColor": t["bg"], "align": "horizontal"},
        )
    net.set_options(
        json.dumps(
            {
                "physics": {"enabled": False},
                "layout": {"improvedLayout": False},
                "interaction": {"hover": True, "tooltipDelay": 100,
                                "navigationButtons": False, "zoomView": True,
                                "dragView": True, "dragNodes": True},
                "edges": {"smooth": {"type": "cubicBezier", "forceDirection": "horizontal",
                                     "roundness": 0.5}},
                "nodes": {"font": {"face": "system-ui, sans-serif"}},
            }
        )
    )
    out = net.generate_html()
    out = _REMOTE_TAG.sub("", out)
    # Column headers are labels only: clicking one must not dim the graph.
    out = out.replace(
        "function neighbourhoodHighlight(params) {",
        "function neighbourhoodHighlight(params) {"
        f" if (params.nodes && params.nodes.length && String(params.nodes[0]).indexOf('{_HDR_PREFIX}') === 0)"
        " { params = {nodes: []}; }",
        1,
    )
    out = out.replace(
        "network = new vis.Network(container, data, options);",
        "network = new vis.Network(container, data, options);"
        ' network.once("afterDrawing", function () { network.fit({animation: false});'
        " var s = Math.min(network.getScale() * 0.9, 1.2);"
        " network.moveTo({position: network.getViewPosition(), scale: s, animation: false}); });",
        1,
    )
    return out.replace("<body>", "<body>" + _legend_html(bool(media)), 1)


def to_pyvis_html(graph, findings, cited, height="620px", media=None):
    """Entry point used by the Network tab: the left-to-right flow layout."""
    return to_flow_html(graph, findings, cited, height=height, media=media)
