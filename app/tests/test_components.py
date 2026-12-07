"""Tests for app.components. Pure helpers only; no Streamlit session."""

import pytest
from app.components import evidence_column_config, evidence_counts, kpi_counts, queue_column_config

# --- Task 4: KPI counts, evidence summary, column configs --------------------------


def _row(status, needs_review):
    return {"alert_id": "ALT-0001", "status": status, "needs_review": needs_review}


KPI_CASES = {
    "empty": ([], (0, 0, 0, 0, 0)),
    "all_new": ([_row("new", "")] * 3, (3, 3, 0, 0, 0)),
    "mixed": (
        [_row("new", ""), _row("investigated", "yes"), _row("investigated", "no"), _row("decided", "yes")],
        (4, 1, 2, 1, 2),
    ),
    "review_false": ([_row("investigated", "no")] * 2, (2, 0, 2, 0, 0)),
    "review_missing": ([{"status": "decided"}, {"status": "new"}], (2, 1, 0, 1, 0)),
    "hostile_text": ([_row("<script>alert(1)</script>", "**bold**"), _row("new", "")], (2, 1, 0, 0, 0)),
}


@pytest.mark.parametrize("name", KPI_CASES)
def test_p8_kpi_counts_match_rows(name):
    """Feature: ui-modernization, Property 8: KPI counts are consistent with the queue."""
    rows, (total, new, inv, dec, review) = KPI_CASES[name]
    counts = kpi_counts(rows)
    assert counts == {"total": total, "new": new, "investigated": inv, "decided": dec, "needs_review": review}
    assert counts["total"] == len(rows)


def test_p8_kpi_counts_status_sum_equals_total_for_valid_statuses():
    rows = [_row(s, r) for s in ("new", "investigated", "decided") for r in ("yes", "no", "")]
    counts = kpi_counts(rows)
    assert counts["new"] + counts["investigated"] + counts["decided"] == counts["total"] == 9
    assert counts["needs_review"] == 3


EVIDENCE_CASES = {
    "empty": ([], set(), (0, 0)),
    "none_cited": ([{"txn_id": "TXN-1"}, {"txn_id": "TXN-2"}], set(), (2, 0)),
    "some_cited": ([{"txn_id": "TXN-1"}, {"txn_id": "TXN-2"}], {"TXN-2"}, (2, 1)),
    "cited_not_in_rows": ([{"txn_id": "TXN-1"}], {"TXN-9", "CP-1"}, (1, 0)),
    "all_cited_extra": ([{"txn_id": "TXN-1"}], {"TXN-1", "TXN-9"}, (1, 1)),
    "hostile_ids": ([{"txn_id": "<b>&amp;\n"}, {"txn_id": "x"}], {"<b>&amp;\n"}, (2, 1)),
    "duplicate_ids_count_per_row": ([{"txn_id": "TXN-1"}, {"txn_id": "TXN-1"}, {"txn_id": "TXN-2"}], {"TXN-1"}, (3, 2)),
}


@pytest.mark.parametrize("name", EVIDENCE_CASES)
def test_p13_evidence_summary_counts_match(name):
    """Feature: ui-modernization, Property 13: Evidence summary counts match the rows and the cited set."""
    rows, cited, (n_rows, n_cited) = EVIDENCE_CASES[name]
    assert evidence_counts(rows, "txn_id", cited) == {"rows": n_rows, "cited": n_cited}


def test_p13_evidence_summary_counts_row_without_id_key():
    assert evidence_counts([{"other": 1}], "txn_id", {"TXN-1"}) == {"rows": 1, "cited": 0}


def test_queue_column_config_keeps_column_names_and_score_progress():
    config = queue_column_config()
    assert set(config) == {
        "priority", "priority_reason", "alert_id", "customer_id", "rule", "score", "status",
        "recommendation", "needs_review", "media",
    }
    assert config["score"]["type_config"]["type"] == "progress"
    assert config["score"]["type_config"]["min_value"] == 0
    assert config["score"]["type_config"]["max_value"] == 1
    assert config["status"]["type_config"]["type"] == "text"


def test_evidence_column_config_shows_cited_as_check_and_keeps_name():
    config = evidence_column_config()
    assert list(config) == ["cited"]
    assert config["cited"]["type_config"]["type"] == "checkbox"
    assert config["cited"]["label"] == "Cited"


# --- Task 5: signal, narrative, audit timeline and fixed-content components ----------

from app import components  # noqa: E402
from app.components import (  # noqa: E402
    audit_timeline_rows,
    narrative_card_rows,
    signal_card_data,
    signal_card_html,
)
from app.theme import Html  # noqa: E402

HOSTILE = ["<script>alert(1)</script>", "**bold**", "\"quote'", "&amp;", "line1\nline2", "caf\u00e9 \u2603"]


def _signal(description="d", record_ids=("TXN-1",), name="sub_threshold_cash"):
    return {"signal": name, "severity": "high", "value": 7, "threshold": 3,
            "description": description, "record_ids": list(record_ids)}


def test_p10_signal_card_data_one_per_signal_in_order_with_all_ids():
    """Feature: ui-modernization, Property 10: Signal cards show every signal's data."""
    signals = [_signal("a", ["TXN-1", "TXN-2"], "s1"), _signal("b", ["CUST-1"], "s2"), _signal("c", [], "s3")]
    data = signal_card_data(signals)
    assert [d["signal"] for d in data] == ["s1", "s2", "s3"]
    assert [d["record_ids"] for d in data] == [["TXN-1", "TXN-2"], ["CUST-1"], []]
    assert [d["description"] for d in data] == ["a", "b", "c"]
    assert (data[0]["severity"], data[0]["value"], data[0]["threshold"]) == ("high", 7, 3)


@pytest.mark.parametrize("hostile", HOSTILE)
def test_p10_signal_card_data_hostile_text_is_escaped_in_html(hostile):
    data = signal_card_data([_signal(hostile, [hostile])])
    assert data[0]["description"] == hostile and data[0]["record_ids"] == [hostile]  # raw in data
    html_out = signal_card_html(data[0])
    assert isinstance(html_out, Html) and "\n" not in html_out
    assert "<script>" not in html_out and "**bold**" not in html_out
    assert html_out.count("amlcp-chip") == 1  # one chip per record ID


def test_p10_signal_card_data_skips_non_dict_items():
    assert signal_card_data([None, "x", _signal()]) == signal_card_data([_signal()])
    assert signal_card_data(None) == []


@pytest.mark.parametrize("hostile", HOSTILE)
def test_p11_narrative_cards_keep_order_text_and_citations(hostile):
    """Feature: ui-modernization, Property 11: Narrative cards preserve order, text and citations."""
    narrative = [
        {"sentence": "first", "citations": ["ALT-0001", "CUST-0001"]},
        {"sentence": hostile, "citations": [hostile, "TXN-1"]},
        {"sentence": "third", "citations": []},
    ]
    rows = narrative_card_rows(narrative)
    assert [r["position"] for r in rows] == [1, 2, 3]
    assert rows[0]["line"] == "1. first [ALT-0001, CUST-0001]"
    assert rows[1]["sentence"] == hostile  # literal in the prepared data
    assert hostile in rows[1]["line"] and "TXN-1" in rows[1]["line"]
    assert rows[2]["line"] == "3. third []"


def test_p11_narrative_cards_draw_text_lines_and_escaped_chips(monkeypatch):
    texts, snippets = [], []
    monkeypatch.setattr(components.st, "text", texts.append)
    monkeypatch.setattr(components, "render_html", snippets.append)
    monkeypatch.setattr(components.st, "container", lambda **kw: __import__("contextlib").nullcontext())
    components.narrative_cards([
        {"sentence": "<script>x</script> **bold**", "citations": ["<b>", "TXN-1"]},
        {"sentence": "no cites", "citations": []},
    ])
    assert texts == ["1. <script>x</script> **bold** [<b>, TXN-1]", "2. no cites []"]
    assert len(snippets) == 1 and snippets[0].count("amlcp-chip") == 2
    assert "<script>" not in snippets[0] and "<b>" not in snippets[0]


@pytest.mark.parametrize("hostile", HOSTILE)
def test_p11_hostile_sentences_reach_screen_only_via_st_text_or_escaped_html(hostile, monkeypatch):
    """Feature: ui-modernization, Property 11: one st.text line per item, in order; chips escaped."""
    import contextlib

    from app import theme

    calls, markdowns = [], []
    monkeypatch.setattr(components.st, "text", lambda t: calls.append(("text", t)))
    monkeypatch.setattr(components, "render_html", lambda h: calls.append(("html", h)))
    monkeypatch.setattr(components.st, "markdown", markdowns.append)
    monkeypatch.setattr(components.st, "container", lambda **kw: contextlib.nullcontext())
    components.narrative_cards([
        {"sentence": hostile, "citations": [hostile, "TXN-1"]},
        {"sentence": "second", "citations": ["ALT-0001"]},
    ])
    assert markdowns == []  # never raw markdown
    texts = [v for k, v in calls if k == "text"]
    chips = [v for k, v in calls if k == "html"]
    assert texts == [f"1. {hostile} [{hostile}, TXN-1]", "2. second [ALT-0001]"]  # order, text, all citations
    assert [k for k, _ in calls] == ["text", "html", "text", "html"]
    assert [c.count("amlcp-chip") for c in chips] == [2, 1]
    assert "<script>" not in chips[0] and "**bold**" not in chips[0] and "\n" not in chips[0]
    assert theme.safe(hostile) in chips[0]


def _event(seq, alert="ALT-0001", **extra):
    return {"seq": seq, "ts": f"2026-01-01T00:00:0{seq}Z", "event_type": "INVESTIGATION",
            "actor": "copilot", "alert_id": alert, "hash": "abcdef0123456789" * 4, **extra}


def test_p14_audit_timeline_rows_each_event_once_in_order_with_short_hash():
    """Feature: ui-modernization, Property 14: Audit timeline shows every event once, in order."""
    events = [_event(1), _event(2, alert="ALT-0002"), _event(3), _event(4)]
    rows = audit_timeline_rows(events, "ALT-0001")
    assert [r["seq"] for r in rows] == [1, 3, 4]
    assert all(r["hash"] == "abcdef012345" and len(r["hash"]) == 12 for r in rows)
    assert (rows[0]["ts"], rows[0]["actor"], rows[0]["event_type"]) == ("2026-01-01T00:00:01Z", "copilot", "INVESTIGATION")


def test_p14_audit_timeline_rows_skip_none_and_non_dict_events():
    events = [None, _event(1), "text", 5, [], _event(2)]
    assert [r["seq"] for r in audit_timeline_rows(events, "ALT-0001")] == [1, 2]
    assert audit_timeline_rows([], "ALT-0001") == []
    assert audit_timeline_rows(None, "ALT-0001") == []


def test_p14_audit_timeline_rows_missing_hash_gives_empty_string():
    assert audit_timeline_rows([{"alert_id": "A", "seq": 1}], "A")[0]["hash"] == ""


def test_p14_audit_timeline_rows_keep_input_order_without_resorting():
    """Design 'same order as the input': out-of-order seq input is not re-sorted."""
    events = [_event(3), _event(1), _event(2)]
    assert [r["seq"] for r in audit_timeline_rows(events, "ALT-0001")] == [3, 1, 2]


def test_audit_timeline_draws_html_then_table_in_expander(monkeypatch):
    calls = []
    monkeypatch.setattr(components, "render_html", lambda s: calls.append(("html", s)))
    monkeypatch.setattr(components.st, "expander", lambda label: __import__("contextlib").nullcontext())
    monkeypatch.setattr(components.st, "dataframe", lambda df, **kw: calls.append(("table", list(df["seq"]))))
    components.audit_timeline([_event(1, actor="<i>x</i>"), _event(2)], "ALT-0001")
    assert [c[0] for c in calls] == ["html", "table"]
    assert "<i>" not in calls[0][1] and calls[0][1].count("amlcp-card ") == 2
    assert calls[1][1] == [1, 2]


def test_audit_timeline_empty_shows_existing_info(monkeypatch):
    infos = []
    monkeypatch.setattr(components.st, "info", infos.append)
    components.audit_timeline([_event(1, alert="ALT-0002")], "ALT-0001")
    assert infos == ["No audit events for this alert yet."]


def test_hero_contains_tagline_and_config_chips(monkeypatch):
    snippets = []
    monkeypatch.setattr(components, "render_html", snippets.append)
    components.hero({"llm_provider": "<mock>", "backend": "local"}, "mock-template")
    out = snippets[0]
    assert "Cited, explainable AML triage with a human in the loop" in out
    assert "Model: mock-template" in out and "Backend: local" in out
    assert "<mock>" not in out and "&lt;mock&gt;" in out


def test_sidebar_principles_names_the_four_principles(monkeypatch):
    snippets = []
    monkeypatch.setattr(components, "render_html", snippets.append)
    components.sidebar_principles()
    for name in ("Cites every fact", "Recall first", "Human decides", "Tamper-evident audit"):
        assert name in snippets[0]


@pytest.mark.parametrize("recommendation,other", [("ESCALATE", "CLOSE"), ("CLOSE", "ESCALATE")])
def test_decision_panel_states_override_rule_and_calls_controls(monkeypatch, recommendation, other):
    import contextlib
    captions, drawn = [], []
    monkeypatch.setattr(components.st, "container", lambda **kw: contextlib.nullcontext())
    monkeypatch.setattr(components.st, "subheader", lambda *a, **k: None)
    monkeypatch.setattr(components.st, "caption", captions.append)
    components.decision_panel({"recommendation": recommendation}, None, lambda: drawn.append(1))
    assert captions == [
        f"The copilot recommends {recommendation}. Approving {other} overrides it and needs a reason."
    ]
    assert drawn == [1]


def test_decision_panel_shows_existing_decision_lines(monkeypatch):
    import contextlib
    texts = []
    monkeypatch.setattr(components.st, "container", lambda **kw: contextlib.nullcontext())
    monkeypatch.setattr(components.st, "subheader", lambda *a, **k: None)
    monkeypatch.setattr(components.st, "caption", lambda *a, **k: None)
    monkeypatch.setattr(components.st, "text", texts.append)
    monkeypatch.setattr(components, "render_html", lambda s: None)
    state = {"decision": {"actor": "analyst:jdoe", "ts": "T", "payload": {
        "decision": "CLOSE", "agrees_with_copilot": False, "reason": "<b>why</b>"}}}
    components.decision_panel({"recommendation": "ESCALATE"}, state, lambda: None)
    assert texts == ["Decided CLOSE by analyst:jdoe at T; overrides the copilot.", "Reason: <b>why</b>"]


def test_audit_banner_reproduces_existing_text(monkeypatch):
    ok, bad = [], []
    monkeypatch.setattr(components.st, "success", ok.append)
    monkeypatch.setattr(components.st, "error", bad.append)
    components.audit_banner(True, 2, None, "")
    components.audit_banner(False, 5, 3, "hash mismatch")
    assert ok == ["Audit chain OK: 2 events"]
    assert bad == ["Audit chain BROKEN at seq 3: hash mismatch"]


def test_investigate_progress_reraises_and_marks_error(monkeypatch):
    import contextlib

    class FakeStatus(contextlib.nullcontext):
        def __init__(self):
            super().__init__()
            self.updates = []

        def update(self, **kw):
            self.updates.append(kw["state"])

    fake = FakeStatus()
    monkeypatch.setattr(components.st, "status", lambda *a, **k: fake)
    monkeypatch.setattr(components.st, "text", lambda *a, **k: None)
    with pytest.raises(ValueError):
        with components.investigate_progress("ALT-0001"):
            raise ValueError("boom")
    with components.investigate_progress("ALT-0001"):
        pass
    assert fake.updates == ["error", "complete"]


def test_media_badge_kind_follows_strongest_open_strength():
    from app.components import media_badge_kind
    assert media_badge_kind("Media: 2 open, strongest id (strong)") == "crimson"
    assert media_badge_kind("Media: 1 open, strongest possible (moderate)") == "amber"
    assert media_badge_kind("Media: 1 open, strongest exact (weak)") == "muted"
    assert media_badge_kind("Media: none") == "muted"
    assert media_badge_kind("Media: 0 open, 2 reviewed") == "muted"
    assert media_badge_kind("Media: unavailable") == "muted"
    assert media_badge_kind(None) == "muted"
