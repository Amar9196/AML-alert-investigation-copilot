"""Tests for app/charts.py (pure Altair builders)."""

from __future__ import annotations

import pytest

from app.charts import (
    SEVERITY_COLOURS,
    confidence_gauge,
    severity_counts,
    severity_summary,
    typology_bars,
)
from app.theme import TOKENS


def _rows(spec: dict) -> list[dict]:
    return next(iter(spec["datasets"].values()))


def _title(spec: dict) -> str:
    t = spec["title"]
    return t if isinstance(t, str) else t["text"]


# Feature: ui-modernization, Property 9: Confidence gauge clamps its input
@pytest.mark.parametrize(
    "raw,expected",
    [(-1, 0.0), (-0.01, 0.0), (0, 0.0), (0.5, 0.5), (1, 1.0), (1.5, 1.0),
     (float("nan"), 0.0), (float("inf"), 0.0), (None, 0.0), ("<script>", 0.0)],
)
def test_p9_gauge_clamps_input(raw, expected):
    """**Validates: Requirements 8.3**"""
    rows = _rows(confidence_gauge(raw, "ESCALATE").to_dict())
    conf = next(r for r in rows if r["part"] == "confidence")
    rest = next(r for r in rows if r["part"] == "remainder")
    assert 0.0 <= conf["share"] <= 1.0
    assert conf["share"] == pytest.approx(expected)
    assert conf["share"] + rest["share"] == pytest.approx(1.0)
    assert 0.0 <= conf["value"] <= 1.0


# Feature: ui-modernization, Property 12: Severity summary counts match the signal list
@pytest.mark.parametrize(
    "signals,expected",
    [
        ([], {"high": 0, "medium": 0, "low": 0}),
        ([{"severity": "high"}] * 3, {"high": 3, "medium": 0, "low": 0}),
        ([{"severity": "low"}] * 2, {"high": 0, "medium": 0, "low": 2}),
        ([{"severity": "high"}, {"severity": "medium"}, {"severity": "low"}, {"severity": "medium"}],
         {"high": 1, "medium": 2, "low": 1}),
    ],
)
def test_p12_severity_summary_counts_match(signals, expected):
    """**Validates: Requirements 9.5**"""
    counts = severity_counts(signals)
    assert counts == expected
    assert sum(counts.values()) == len(signals)
    rows = _rows(severity_summary(signals).to_dict())
    assert {r["severity"]: r["count"] for r in rows} == expected


def test_p12_severity_summary_ignores_unknown_severity():
    counts = severity_counts([{"severity": "<b>x</b>"}, {"severity": "high"}, {}])
    assert counts == {"high": 1, "medium": 0, "low": 0}


@pytest.mark.parametrize(
    "text", ["<script>alert(1)</script>", "**bold**", "\"quote'", "&amp;", "line1\nline2", "caf\u00e9 \u2603"]
)
def test_p12_severity_summary_counts_with_hostile_text(text):
    """**Validates: Requirements 9.5**"""
    signals = [
        {"severity": "high", "description": text, "record_ids": [text]},
        {"severity": "medium", "signal": text},
        {"severity": "low", "description": text},
        {"severity": "high"},
        {"severity": text},
    ]
    counts = severity_counts(signals)
    assert counts == {"high": 2, "medium": 1, "low": 1}
    rows = _rows(severity_summary(signals).to_dict())
    assert {r["severity"]: r["count"] for r in rows} == counts
    assert sum(counts.values()) == len(signals) - 1  # only the unknown severity is dropped


def test_p12_severity_summary_uses_severity_colours():
    spec = severity_summary([{"severity": "high"}]).to_dict()
    scale = spec["encoding"]["color"]["scale"]
    assert dict(zip(scale["domain"], scale["range"])) == SEVERITY_COLOURS
    assert SEVERITY_COLOURS == {"high": TOKENS["red"], "medium": TOKENS["amber"], "low": TOKENS["blue"]}


# Unit tests: titles, tooltips, colours
def test_gauge_title_and_tooltip():
    spec = confidence_gauge(0.9, "CLOSE").to_dict()
    assert _title(spec) == "Copilot confidence"
    tips = spec["encoding"]["tooltip"]
    assert tips and tips[0]["field"] == "value"


@pytest.mark.parametrize("outcome,token", [("ESCALATE", "red"), ("CLOSE", "teal")])
def test_gauge_colour_by_outcome(outcome, token):
    scale = confidence_gauge(0.5, outcome).to_dict()["encoding"]["color"]["scale"]
    assert scale["range"][0] == TOKENS[token]


def test_typology_bars_title_tooltips_and_scale():
    typs = [{"typology_id": "TYP-STRUCTURING", "score": 0.8}, {"typology_id": "TYP-ROUND_TRIP", "score": 1.7}]
    spec = typology_bars(typs).to_dict()
    assert _title(spec) == "Typology match"
    assert {t["field"] for t in spec["encoding"]["tooltip"]} == {"typology_id", "score"}
    assert spec["encoding"]["x"]["scale"]["domain"] == [0, 1]
    assert spec["mark"]["color"] == TOKENS["violet"]
    rows = _rows(spec)
    assert [r["typology_id"] for r in rows] == ["TYP-STRUCTURING", "TYP-ROUND_TRIP"]
    assert rows[1]["score"] == 1.0


def test_typology_bars_keeps_hostile_id_as_data():
    rows = _rows(typology_bars([{"typology_id": "<script>alert(1)</script>", "score": 0.2}]).to_dict())
    assert rows[0]["typology_id"] == "<script>alert(1)</script>"


def test_typology_bars_empty():
    assert _rows(typology_bars([]).to_dict()) == []


# Task 14: fixed sizing and label settings so Streamlit's fit-autosize cannot collapse the plot
def test_typology_bars_fixed_row_step_and_wide_labels():
    from app.charts import TYPOLOGY_LABEL_LIMIT, TYPOLOGY_ROW_STEP

    spec = typology_bars([{"typology_id": "TYP-PROFILE_MISMATCH", "score": 0.5}]).to_dict()
    assert spec["height"] == {"step": TYPOLOGY_ROW_STEP}
    assert TYPOLOGY_ROW_STEP >= 30
    assert spec["encoding"]["y"]["axis"]["labelLimit"] == TYPOLOGY_LABEL_LIMIT
    assert TYPOLOGY_LABEL_LIMIT >= 200


def test_severity_summary_fixed_height_and_horizontal_labels():
    from app.charts import SEVERITY_HEIGHT

    spec = severity_summary([{"severity": "high"}]).to_dict()
    assert spec["height"] == SEVERITY_HEIGHT >= 150
    assert spec["encoding"]["x"]["axis"]["labelAngle"] == 0
