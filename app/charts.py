"""Altair chart builders for the analyst workspace.

Pure functions: plain data in, chart objects out, no Streamlit session needed.
Every value (typology IDs, labels) goes into chart data, never into HTML.
"""

from __future__ import annotations

import math

import altair as alt
import pandas as pd

from app.theme import TOKENS

SEVERITIES: tuple[str, ...] = ("high", "medium", "low")
SEVERITY_COLOURS: dict[str, str] = {
    "high": TOKENS["red"],
    "medium": TOKENS["amber"],
    "low": TOKENS["blue"],
}
TYPOLOGY_ROW_STEP = 36
TYPOLOGY_LABEL_LIMIT = 260
SEVERITY_HEIGHT = 160
_OUTCOME_COLOURS = {"ESCALATE": TOKENS["red"], "CLOSE": TOKENS["teal"]}


def clamp_unit(value: object) -> float:
    """Clamp to 0..1. None, non-numeric and non-finite values become 0.0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    v = float(value)
    if not math.isfinite(v):
        return 0.0
    return min(1.0, max(0.0, v))


def _style(chart: alt.Chart | alt.LayerChart) -> alt.Chart | alt.LayerChart:
    return (
        chart.configure(background="transparent")
        .configure_view(strokeWidth=0)
        .configure_axis(labelColor=TOKENS["text_muted"], titleColor=TOKENS["text_muted"],
                        gridColor=TOKENS["border"], domainColor=TOKENS["border"])
        .configure_title(color=TOKENS["text"], anchor="start")
    )


def confidence_gauge(confidence: object, outcome: object) -> alt.Chart:
    """Radial arc for confidence, red for ESCALATE and teal otherwise-known CLOSE."""
    value = clamp_unit(confidence)
    colour = _OUTCOME_COLOURS.get(outcome, TOKENS["text_muted"]) if isinstance(outcome, str) else TOKENS["text_muted"]
    data = pd.DataFrame(
        {
            "part": ["confidence", "remainder"],
            "share": [value, 1.0 - value],
            "value": [round(value, 2), round(value, 2)],
        }
    )
    chart = (
        alt.Chart(data, title="Copilot confidence")
        .mark_arc(innerRadius=42, outerRadius=64)
        .encode(
            theta=alt.Theta("share:Q", stack=True),
            color=alt.Color(
                "part:N",
                scale=alt.Scale(domain=["confidence", "remainder"], range=[colour, TOKENS["muted_tint"]]),
                legend=None,
            ),
            order=alt.Order("part:N", sort="descending"),
            tooltip=[alt.Tooltip("value:Q", title="Confidence", format=".2f")],
        )
        .properties(width=140, height=140)
    )
    return _style(chart)


def typology_bars(typologies: list[dict]) -> alt.Chart:
    """Horizontal bars of typology_id vs score on a 0..1 scale."""
    rows = [
        {"typology_id": str(t.get("typology_id", "")), "score": clamp_unit(t.get("score"))}
        for t in (typologies or [])
        if isinstance(t, dict)
    ]
    data = pd.DataFrame(rows, columns=["typology_id", "score"])
    chart = (
        alt.Chart(data, title="Typology match")
        .mark_bar(color=TOKENS["violet"])
        .encode(
            x=alt.X("score:Q", scale=alt.Scale(domain=[0, 1]), title="Score"),
            y=alt.Y("typology_id:N", sort="-x", title=None, axis=alt.Axis(labelLimit=TYPOLOGY_LABEL_LIMIT)),
            tooltip=[
                alt.Tooltip("typology_id:N", title="Typology"),
                alt.Tooltip("score:Q", title="Score", format=".2f"),
            ],
        )
        .properties(height=alt.Step(TYPOLOGY_ROW_STEP))
    )
    return _style(chart)


def severity_counts(signals: list[dict]) -> dict[str, int]:
    """Pure count of signals per severity. Unknown or missing severities are not counted."""
    counts = {s: 0 for s in SEVERITIES}
    for sig in signals or []:
        sev = sig.get("severity") if isinstance(sig, dict) else None
        if isinstance(sev, str) and sev in counts:
            counts[sev] += 1
    return counts


def severity_summary(signals: list[dict]) -> alt.Chart:
    """Small bar chart of signal counts by severity."""
    counts = severity_counts(signals)
    data = pd.DataFrame({"severity": list(SEVERITIES), "count": [counts[s] for s in SEVERITIES]})
    chart = (
        alt.Chart(data, title="Signals by severity")
        .mark_bar()
        .encode(
            x=alt.X("severity:N", sort=list(SEVERITIES), title=None, axis=alt.Axis(labelAngle=0)),
            y=alt.Y("count:Q", title="Signals", axis=alt.Axis(tickMinStep=1)),
            color=alt.Color(
                "severity:N",
                scale=alt.Scale(domain=list(SEVERITIES), range=[SEVERITY_COLOURS[s] for s in SEVERITIES]),
                legend=None,
            ),
            tooltip=[alt.Tooltip("severity:N", title="Severity"), alt.Tooltip("count:Q", title="Signals")],
        )
        .properties(height=SEVERITY_HEIGHT)
    )
    return _style(chart)
