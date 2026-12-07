"""Streamlit drawing functions for the analyst workspace.

Pure data helpers sit apart from the ``st.*`` calls so tests can reach them without a
Streamlit session. Free text is never drawn as HTML: every snippet comes from
``app.theme`` helpers and goes out through ``theme.render_html``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pandas as pd
import streamlit as st

from app.charts import confidence_gauge, severity_summary, typology_bars
from app.logic import actor_for
from app.theme import (
    TOKENS,
    Html,
    badge,
    card,
    chip,
    kpi_card,
    outcome_badge,
    render_html,
    review_chip,
    safe,
    severity_badge,
    status_badge,
    tile_row,
)

# --- Task 4: KPI strip, queue and evidence helpers --------------------------------

KPI_KEYS = ("total", "new", "investigated", "decided", "needs_review")
_KPI_LABELS = {
    "total": ("Total alerts", "blue"),
    "new": ("New", "muted"),
    "investigated": ("Investigated", "violet"),
    "decided": ("Decided", "teal"),
    "needs_review": ("Needs review", "amber"),
}


def kpi_counts(rows: list[dict]) -> dict[str, int]:
    """Counts from queue rows only: total, one per status, and rows with needs_review "yes"."""
    counts = {key: 0 for key in KPI_KEYS}
    counts["total"] = len(rows)
    for row in rows:
        status = row.get("status")
        if status in ("new", "investigated", "decided"):
            counts[status] += 1
        if row.get("needs_review") == "yes":
            counts["needs_review"] += 1
    return counts


def kpi_strip(rows: list[dict]) -> None:
    """Draw the five counts as cards above the queue."""
    counts = kpi_counts(rows)
    render_html(tile_row([kpi_card(_KPI_LABELS[k][0], counts[k], _KPI_LABELS[k][1]) for k in KPI_KEYS]))


def queue_column_config() -> dict:
    """Labels only. Keys are the underlying queue_rows column names."""
    return {
        "priority": st.column_config.NumberColumn("Priority", format="%d"),
        "priority_reason": st.column_config.TextColumn("Priority reason"),
        "alert_id": st.column_config.TextColumn("Alert"),
        "customer_id": st.column_config.TextColumn("Customer"),
        "rule": st.column_config.TextColumn("Rule"),
        "score": st.column_config.ProgressColumn("Score", min_value=0.0, max_value=1.0, format="%.2f"),
        "status": st.column_config.TextColumn("Status"),
        "recommendation": st.column_config.TextColumn("Copilot"),
        "needs_review": st.column_config.TextColumn("Needs review"),
        "media": st.column_config.TextColumn("Media"),
    }


def evidence_column_config() -> dict:
    """Show the boolean `cited` column as a check mark. Values and names stay as they are."""
    return {"cited": st.column_config.CheckboxColumn("Cited", disabled=True)}


def evidence_counts(rows: list[dict], id_key: str, cited: set[str]) -> dict[str, int]:
    """{"rows": number of rows, "cited": rows whose id_key value is in `cited`}."""
    return {"rows": len(rows), "cited": sum(1 for row in rows if row.get(id_key) in cited)}


def evidence_summary(rows: list[dict], id_key: str, cited: set[str], noun: str) -> None:
    """Draw chips with the row count and the cited count above an evidence table."""
    counts = evidence_counts(rows, id_key, cited)
    render_html(tile_row([
        chip(f"{counts['rows']} {noun}", "blue"),
        chip(f"{counts['cited']} cited", "violet"),
    ]))


# --- Task 5: card, signal, narrative and audit drawing helpers --------------------

TAGLINE = "Cited, explainable AML triage with a human in the loop"
PRINCIPLES = ("Cites every fact", "Recall first", "Human decides", "Tamper-evident audit")
PROGRESS_STEPS = (
    "Gather evidence", "Compute signals", "Match typologies", "Draft", "Validate", "Audit",
)
HASH_PREFIX = 12
_ALERT_ID = re.compile(r"ALT-\d+")
BR = Html("<br>")
_EVENT_KIND = {"INVESTIGATION": "violet", "ANALYST_DECISION": "teal", "MEDIA_DISPOSITION": "amber"}


def _html(*parts: object) -> Html:
    """Join snippets into one single-line Html. Non-Html parts are escaped by `safe`."""
    return Html("".join(safe(part) for part in parts))


def _chips(texts: list, kind: str = "violet") -> Html:
    return _html(*[chip(text, kind) for text in texts])


def _as_list(value: object) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _num(value: object, digits: int = 2) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    return f"{value:.{digits}f}"


def _rows(items: object) -> list[dict]:
    return [item for item in _as_list(items) if isinstance(item, dict)]


def empty_state(kind: str, message: str) -> None:
    """A styled info or error note. `message` must be fixed text, not record text."""
    if kind == "error":
        st.error(message)
    else:
        st.info(message)


# --- Hero and sidebar ---------------------------------------------------------------

def hero(config: dict, model_id: str) -> None:
    """Gradient header: product name, tagline, and provider, model and backend chips."""
    chips = _chips(
        [
            f"Provider: {config.get('llm_provider', 'mock')}",
            f"Model: {model_id}",
            f"Backend: {config.get('backend', 'local')}",
        ],
        "blue",
    )
    style = (
        f"background:linear-gradient(135deg,{TOKENS['surface_raised']},{TOKENS['bg_end']});"
        f"border:1px solid {TOKENS['border']};border-radius:14px;padding:18px 22px;margin-bottom:10px;"
    )
    render_html(Html(
        f'<div style="{style}">'
        f'<div style="font-size:1.7rem;font-weight:700;color:{TOKENS["text"]};">AML alert investigation copilot</div>'
        f'<div style="color:{TOKENS["text_muted"]};margin:4px 0 8px 0;">{safe(TAGLINE)}</div>'
        f"{chips}</div>"
    ))


def sidebar_analyst_card(analyst_id: str) -> str | None:
    """Show who the analyst acts as, or the existing error for an invalid ID. Returns the actor.

    The analyst_id text input stays in app/main.py; its value is passed in.
    """
    actor = actor_for(analyst_id)
    if actor is not None:
        render_html(chip(f"Acting as {actor}", "teal"))
    elif (analyst_id or "").strip():
        st.error("Use only lowercase letters, digits, `.`, `_` and `-` in the analyst ID.")
    return actor


def sidebar_copilot_card(config: dict, model_id: str) -> None:
    st.header("Copilot")
    st.text(f"Provider: {config.get('llm_provider', 'mock')}")
    st.text(f"Model: {model_id}")
    st.text(f"Backend: {config.get('backend', 'local')}")


def sidebar_principles() -> None:
    body = Html("<br>".join(f"{safe('✔')} {safe(name)}" for name in PRINCIPLES))
    render_html(card("Principles", body, "violet"))


# --- Alert header and progress ------------------------------------------------------

def media_badge_kind(media_text: str | None) -> str:
    """Badge colour from the fixed queue text: crimson for an open strong hit, amber for moderate, else muted."""
    text = media_text or ""
    if " open, strongest " not in text or text.split(" open, ", 1)[0].rsplit(" ", 1)[-1] == "0":
        return "muted"
    if text.endswith("(strong)"):
        return "crimson"
    return "amber" if text.endswith("(moderate)") else "muted"


def alert_header(alert: dict, status: str, media_text: str | None = None) -> None:
    """Card with the alert's ID, rule, score, customer, status, window and optional Media badge.

    `media_text` is fixed text built from counts and words (see app.media_view.badge_text).
    Keeps st.metric Status."""
    media = _html(" ", badge(media_text, media_badge_kind(media_text), "⚑")) if media_text else ""
    body = _html(
        chip(alert.get("alert_id", ""), "violet"), " ",
        chip(f"Rule: {alert.get('rule', '')}", "blue"), " ",
        chip(f"Score: {_num(alert.get('score'))}", "amber"), " ",
        chip(f"Customer: {alert.get('customer_id', '')}", "muted"), " ",
        status_badge(status), media, BR,
        f"Window {alert.get('window_start', '')} to {alert.get('window_end', '')}, "
        f"created {alert.get('created_at', '')}",
    )
    render_html(card("Alert", body, "violet"))
    st.metric("Status", status)


@contextmanager
def investigate_progress(alert_id: str) -> Iterator[None]:
    """Show a status element with the pipeline stages while the wrapped call runs.

    The stages are a fixed list: investigate() has no progress hook. Exceptions are
    re-raised unchanged after the status is marked failed.
    """
    name = alert_id if isinstance(alert_id, str) and _ALERT_ID.fullmatch(alert_id) else "alert"
    status = st.status(f"Investigating {name}", expanded=True)
    with status:
        for step in PROGRESS_STEPS:
            st.text(f"• {step}")
    try:
        yield
    except BaseException:
        status.update(label=f"Investigation of {name} failed", state="error")
        raise
    status.update(label=f"Investigation of {name} complete", state="complete", expanded=False)


# --- Investigation tab --------------------------------------------------------------

def recommendation_banner(result: dict) -> None:
    """Outcome banner, confidence gauge, review badges and the existing metric trio."""
    recommendation = result.get("recommendation")
    review = bool(result.get("needs_review"))
    reasons = _as_list(result.get("review_reasons"))
    review_badge = badge("Needs review: yes", "amber", "⚑") if review else badge("Needs review: no", "muted", "✔")
    body = _html(outcome_badge(recommendation), " ", review_badge, BR, *[review_chip(r) for r in reasons])
    accent = {"ESCALATE": "red", "CLOSE": "teal"}.get(recommendation, "muted")
    left, right = st.columns([3, 1])
    with left:
        render_html(card("Copilot recommendation", body, accent))
    with right:
        st.altair_chart(confidence_gauge(result.get("confidence"), recommendation))
    first, second, third = st.columns(3)
    first.metric("Recommendation", str(recommendation))
    second.metric("Confidence", _num(result.get("confidence")))
    third.metric("Needs review", "yes" if review else "no")
    st.text(
        f"Investigated {result.get('created_at')} by {result.get('provider')} ({result.get('model_id')}), "
        f"prompt {result.get('prompt_version')}"
    )


def signal_card_data(signals: list[dict]) -> list[dict]:
    """One plain dict per signal, in input order. Text is raw: escaping happens in signal_card_html."""
    return [
        {
            "signal": item.get("signal", ""),
            "severity": item.get("severity", ""),
            "value": item.get("value"),
            "threshold": item.get("threshold"),
            "description": item.get("description", ""),
            "record_ids": [str(r) for r in _as_list(item.get("record_ids"))],
        }
        for item in _rows(signals)
    ]


def signal_card_html(data: dict) -> Html:
    body = _html(
        severity_badge(data["severity"]), " ",
        f"value {_num(data['value'])} against threshold {_num(data['threshold'])}", BR,
        data["description"], BR,
        _chips(data["record_ids"]),
    )
    return card(data["signal"], body, {"high": "red", "medium": "amber", "low": "blue"}.get(data["severity"], "muted"))


def signal_cards(signals: list[dict]) -> None:
    data = signal_card_data(signals)
    if not data:
        empty_state("info", "No signals were computed for this alert.")
        return
    render_html(tile_row([signal_card_html(item) for item in data]))
    st.altair_chart(severity_summary(signals), width="stretch")


def typology_section(typologies: list[dict]) -> None:
    if not _rows(typologies):
        empty_state("info", "No typologies matched this alert.")
        return
    st.altair_chart(typology_bars(typologies), width="stretch")


def narrative_card_rows(narrative: list[dict]) -> list[dict]:
    """{"position", "sentence", "citations", "line"} per item, in input order. `line` is the st.text form."""
    rows = []
    for position, item in enumerate(_rows(narrative), start=1):
        sentence = item.get("sentence", "")
        citations = [str(c) for c in _as_list(item.get("citations"))]
        rows.append({
            "position": position, "sentence": sentence, "citations": citations,
            "line": f"{position}. {sentence} [{', '.join(citations)}]",
        })
    return rows


def narrative_cards(narrative: list[dict]) -> None:
    for row in narrative_card_rows(narrative):
        with st.container(border=True):
            st.text(row["line"])
            if row["citations"]:
                render_html(_chips(row["citations"]))


def validation_strip(validation: dict) -> None:
    passed, fallback = bool(validation.get("passed")), bool(validation.get("fallback"))
    render_html(_html(
        badge(f"Passed: {'yes' if passed else 'no'}", "teal" if passed else "red", "✔" if passed else "✖"),
        badge(f"Retries: {_num(validation.get('retries'), 0)}", "blue", "↻"),
        badge(f"Fallback: {'yes' if fallback else 'no'}", "amber" if fallback else "muted", "⚑" if fallback else "○"),
    ))
    for error in _as_list(validation.get("errors")):
        st.text(f"Error: {error}")


def override_rule_text(recommendation: str) -> str:
    other = "CLOSE" if recommendation == "ESCALATE" else "ESCALATE"
    return f"The copilot recommends {recommendation}. Approving {other} overrides it and needs a reason."


def decision_panel(result: dict, state: dict | None, controls: Callable[[], None]) -> None:
    """Highlighted decision card. `controls` draws the keyed widgets and note (they stay in main.py)."""
    with st.container(border=True):
        st.subheader("Analyst decision")
        st.caption(override_rule_text(str(result.get("recommendation"))))
        controls()
        decision = state.get("decision") if state else None
        if decision is not None:
            payload = decision.get("payload") if isinstance(decision.get("payload"), dict) else {}
            verdict = "agrees with" if payload.get("agrees_with_copilot") else "overrides"
            render_html(_html(status_badge("decided"), chip(decision.get("actor"), "teal"), chip(decision.get("ts"), "muted")))
            st.text(
                f"Decided {payload.get('decision')} by {decision.get('actor')} at {decision.get('ts')}; "
                f"{verdict} the copilot."
            )
            if payload.get("reason"):
                st.text(f"Reason: {payload['reason']}")


# --- Audit tab ----------------------------------------------------------------------

def audit_banner(ok: bool, count: int, bad_seq: object, reason: object) -> None:
    if ok:
        st.success(f"Audit chain OK: {count} events")
    else:
        st.error(f"Audit chain BROKEN at seq {bad_seq}: {reason}")


def audit_timeline_rows(events: list, alert_id: str) -> list[dict]:
    """The alert's events in input order, as seq, ts, event_type, actor and a 12-character hash."""
    return [
        {
            "seq": event.get("seq"),
            "ts": event.get("ts"),
            "event_type": event.get("event_type"),
            "actor": event.get("actor"),
            "hash": str(event.get("hash", ""))[:HASH_PREFIX],
        }
        for event in _as_list(events)
        if isinstance(event, dict) and event.get("alert_id") == alert_id
    ]


def audit_timeline(events: list, alert_id: str) -> None:
    rows = audit_timeline_rows(events, alert_id)
    if not rows:
        empty_state("info", "No audit events for this alert yet.")
        return
    items = []
    for row in rows:
        body = _html(
            badge(row["event_type"], _EVENT_KIND.get(row["event_type"], "muted")), " ",
            chip(row["actor"], "blue"), " ", chip(row["hash"], "muted"),
        )
        items.append(card(f"#{row['seq']}  {row['ts']}", body, _EVENT_KIND.get(row["event_type"], "muted")))
    render_html(_html(*items))
    with st.expander("Events table"):
        st.dataframe(pd.DataFrame(rows), hide_index=True)


# --- Media tab (advisory adverse-media screening) ------------------------------------

MEDIA_COLUMNS = (
    "party_kind", "party_id", "article_id", "match_type", "strength", "reason", "country_check",
    "source", "published", "category", "headline", "disposition",
)
MEDIA_DISCLAIMER = (
    "Advisory only. This screening uses a small synthetic mock news corpus. "
    "It does not affect the recommendation, the confidence or the queue ranking."
)


def media_disclaimer() -> None:
    """Fixed advisory label. Chips go through theme helpers; the sentence is fixed text."""
    render_html(_html(badge("Advisory", "amber", "⚑"), " ", chip("Mock corpus", "muted")))
    st.caption(MEDIA_DISCLAIMER)


def media_rows(matches: list[dict]) -> list[dict]:
    """One dict per match with exactly MEDIA_COLUMNS, in that order. Missing keys become "".

    Pure data for st.dataframe, so article text is never drawn as HTML or Markdown.
    """
    rows = []
    for match in _rows(matches):
        row = {}
        for column in MEDIA_COLUMNS:
            value = match.get(column)
            row[column] = "" if value is None else value
        rows.append(row)
    return rows
