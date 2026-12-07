"""Streamlit analyst workspace for the AML alert investigation copilot (B5).

    streamlit run app/main.py

Configuration comes from load_config(os.environ.get("AMLCP_CONFIG")): config.json at
the repo root unless AMLCP_CONFIG names another file.

- Sidebar: the analyst ID (actor "analyst:<id>"), the provider, model and backend,
  and the queue filters (status and needs_review).
- Queue: every alert in tools.data.load_tables(config)["alerts"], with its status
  from the audit log. Labels are never read or shown.
- Alert view: Investigate runs agent.investigate(alert_id, config), which records an
  INVESTIGATION event. The Investigation tab shows the alert's latest INVESTIGATION
  payload from the audit log and the decision controls. The Customer, Transactions
  and Counterparties tabs show the evidence from the tool client, with a "cited"
  column. The Audit tab shows the chain status and the alert's events.

The audit log is the only store. Every rerun reads it again, so what the page shows
survives reruns and new sessions. Investigate and the decision buttons run as
callbacks, before the page is drawn, so the queue and the views already reflect
them. The message a callback leaves in st.session_state is shown once, next to its
controls, and dropped at the end of that run.

Model and record text (narrative sentences, validation errors, memos, reasons) is
drawn with st.text and st.dataframe, never as Markdown. Log lines on the amlcp.app
logger carry alert IDs and audit seq numbers only.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:  # `streamlit run app/main.py` puts only app/ on sys.path
    sys.path.insert(0, str(REPO_ROOT))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402
from jsonschema import ValidationError  # noqa: E402

from agent import InvestigationError, investigate  # noqa: E402
from agent.config import load_config  # noqa: E402
from agent.pipeline import LOOKBACK_DAYS  # noqa: E402
from agent.pipeline import _model_id as model_id_for  # noqa: E402  (the model_id the pipeline records)
from agent.tool_client import ToolError, get_tools  # noqa: E402
from tools.media import corpus_fingerprint  # noqa: E402
from app.graph import build_graph, filter_view, to_dot, to_pyvis_html  # noqa: E402
from app.graph import findings as graph_findings  # noqa: E402
from app.logic import (  # noqa: E402
    REVIEW_FILTERS,
    STATUS_FILTERS,
    DecisionError,
    actor_for,
    alert_states,
    build_decision,
    cited_ids,
    filter_queue,
    mark_cited,
    override_rate_by_rule,
    overrides_panel_rows,
    queue_rows,
    triage,
)
from audit.dispositions import disposition_refs  # noqa: E402
from audit.log import AuditError, append, read_events, verify_chain  # noqa: E402
from contracts import validate  # noqa: E402
from tools.data import load_tables  # noqa: E402

from app import components, media_view  # noqa: E402
from app.theme import inject_css  # noqa: E402

from streamlit.components.v1 import html as components_html  # noqa: E402

logger = logging.getLogger("amlcp.app")
NETWORK_HEIGHT = 620  # px, matches the pyvis canvas height

TABS = ("Investigation", "Customer", "Transactions", "Counterparties", "Network", "Media", "Audit")
OUTCOMES = ("ESCALATE", "CLOSE")
# st.session_state keys where the callbacks leave their message for the next draw.
INVESTIGATE_NOTE = "investigate_note"
DECISION_NOTE = "decision_note"
MEDIA_NOTE = "media_note"


def main() -> None:
    st.set_page_config(page_title="AML Copilot", layout="wide")
    inject_css()
    config = load_config(os.environ.get("AMLCP_CONFIG"))
    components.hero(config, model_id_for(config))
    status_filter, review_filter = sidebar(config)
    events = read_events(config)
    states = alert_states(events)
    alert_id = alert_queue(config, states, status_filter, review_filter, events)
    if alert_id is not None:
        alert_view(config, alert_id, events, states.get(alert_id))
    # A message whose controls were not drawn this run (another alert is selected now) is dropped.
    for key in (INVESTIGATE_NOTE, DECISION_NOTE, MEDIA_NOTE):
        st.session_state.pop(key, None)


def sidebar(config: dict) -> tuple[str, str]:
    """Draw the sidebar and return the (status, needs_review) queue filters."""
    with st.sidebar:
        st.header("Analyst")
        analyst_id = st.text_input(
            "Analyst ID", key="analyst_id", placeholder="jdoe",
            help="Lowercase letters, digits, '.', '_' and '-'. Needed to record a decision.",
        )
        components.sidebar_analyst_card(analyst_id)
        components.sidebar_copilot_card(config, model_id_for(config))
        st.header("Queue filters")
        status = st.selectbox("Status", STATUS_FILTERS, key="status_filter")
        needs_review = st.selectbox("Needs review", REVIEW_FILTERS, key="review_filter")
        triage_all(config)
        show_overrides(config)
        components.sidebar_principles()
    return status, needs_review


def show_overrides(config: dict) -> None:
    """Sidebar table of analyst override counts, rates and ranking effect per alert rule (read-only)."""
    st.header("Analyst overrides")
    alerts = load_tables(config)["alerts"][["alert_id", "rule"]]
    rows = override_rate_by_rule(read_events(config), dict(zip(alerts["alert_id"], alerts["rule"])))
    st.dataframe(pd.DataFrame(overrides_panel_rows(rows)), hide_index=True)


def triage_all(config: dict) -> None:
    """Triage button: investigate every alert still "new", with a progress bar and a summary.
    Runs inline, before the queue is read, so the queue already shows the results."""
    if st.button("Triage all new alerts", key="triage_all"):
        states = alert_states(read_events(config))
        new_ids = [a for a in load_tables(config)["alerts"]["alert_id"] if a not in states]
        bar = st.progress(0.0)
        outcome = triage(
            new_ids,
            run=lambda a: investigate(a, config),
            on_progress=lambda i, total: bar.progress(i / total),
        )
        bar.empty()
        logger.info("step=triage done=%d failed=%d", outcome["done"], len(outcome["failed"]))
        st.session_state["triage_result"] = outcome
    outcome = st.session_state.get("triage_result")
    if outcome is not None:
        st.text(f"Triaged {outcome['done']} alerts, {len(outcome['failed'])} failed")
        if outcome["failed"]:
            st.text("Failed: " + ", ".join(outcome["failed"]))


def alert_queue(
    config: dict, states: dict, status_filter: str, review_filter: str, events: list | None = None,
) -> str | None:
    """Draw the alert queue and return the selected alert ID, or None when no alert matches."""
    st.subheader("Alert queue")
    alerts = load_tables(config)["alerts"][["alert_id", "customer_id", "rule", "score"]]
    refs = disposition_refs(events if events is not None else read_events(config))
    rule_map = dict(zip(alerts["alert_id"], alerts["rule"]))
    override_rows = override_rate_by_rule(read_events(config), rule_map)
    rows = queue_rows(alerts.to_dict("records"), states, override_rows=override_rows)
    components.kpi_strip(rows)
    shown = filter_queue(rows, status_filter, review_filter)
    for row in shown:  # display only: added after queue_rows, so it cannot change order or priority
        row["media"] = media_view.queue_text(summary_of(media_for_alert(config, row["alert_id"], refs)))
    st.caption(f"{len(shown)} of {len(rows)} alerts")
    if not shown:
        components.empty_state("info", "No alerts match the filters.")
        return None
    # priority and priority_reason lead; confidence is only a sort helper.
    st.dataframe(
        pd.DataFrame(shown).drop(columns="confidence"), hide_index=True,
        column_config=components.queue_column_config(),
    )
    return st.selectbox("Alert", [row["alert_id"] for row in shown], key="alert_id")


def alert_view(config: dict, alert_id: str, events: list, state: dict | None) -> None:
    """Draw the selected alert: header, Investigate button and the five tabs."""
    tools = get_tools(config)
    try:
        alert = tools.call("get_alert", {"alert_id": alert_id})
    except ToolError as exc:  # its message names only the code and the record
        st.error(f"Alert {alert_id} could not be loaded: {exc}")
        return
    st.divider()
    matches = media_for_alert(config, alert_id, disposition_refs(events))
    components.alert_header(alert, state["status"] if state else "new", media_view.badge_text(summary_of(matches)))
    st.button("Investigate", key="investigate", type="primary", on_click=on_investigate, args=(config, alert_id))
    show_note(INVESTIGATE_NOTE)

    result = latest_result(state)
    (
        investigation_tab, customer_tab, transactions_tab, counterparties_tab, network_tab, media_tab, audit_tab,
    ) = st.tabs(TABS)
    with investigation_tab:
        show_investigation(config, result, state)
    show_evidence(
        tools, alert, cited_ids(result), customer_tab, transactions_tab, counterparties_tab, network_tab, media_tab,
        matches, config,
    )
    with audit_tab:
        show_audit(events, alert_id)


def latest_result(state: dict | None) -> dict | None:
    """The alert's latest INVESTIGATION payload, when it meets the InvestigationResult contract."""
    if state is None:
        return None
    try:
        validate("InvestigationResult", state["result"])
    except ValidationError:
        st.error("The latest INVESTIGATION event for this alert holds no valid result. See the Audit tab.")
        return None
    return state["result"]


def show_investigation(config: dict, result: dict | None, state: dict | None) -> None:
    if result is None:
        st.info("Not investigated yet. Press Investigate to run the copilot.")
        return
    components.recommendation_banner(result)
    st.markdown("**Typologies**")
    components.typology_section(result["typologies"])
    st.markdown("**Signals**")
    components.signal_cards(result["signals"])
    st.markdown("**Narrative**")
    components.narrative_cards(result["narrative"])
    st.markdown("**Validation**")
    components.validation_strip(result["validation"])

    show_decision(config, result, state)


def show_decision(config: dict, result: dict, state: dict | None) -> None:
    def controls() -> None:
        st.text_area("Reason (required to override)", key="override_reason")
        for column, outcome in zip(st.columns(2), OUTCOMES):
            column.button(
                f"Approve {outcome}", key=f"approve_{outcome.lower()}", on_click=on_decide,
                args=(config, result, outcome),
            )
        show_note(DECISION_NOTE)

    components.decision_panel(result, state, controls)


def show_evidence(
    tools, alert: dict, cited: set[str], customer_tab, transactions_tab, counterparties_tab, network_tab, media_tab,
    matches: list[dict] | None = None, config: dict | None = None,
) -> None:
    """Fill the evidence tabs from the tool client, marking each row "cited" when the narrative cites its ID."""
    customer = {"customer_id": alert["customer_id"]}
    window = {
        **customer,
        "window_start": alert["window_start"],
        "window_end": alert["window_end"],
        "lookback_days": LOOKBACK_DAYS,  # the evidence the pipeline gathers
    }
    try:
        customer_data = tools.call("get_customer", customer)
        transactions = tools.call("get_transactions", dict(window))
        counterparties = tools.call("get_counterparties", dict(window))
    except ToolError as exc:
        for tab in (customer_tab, transactions_tab, counterparties_tab, network_tab, media_tab):
            tab.error(f"The evidence could not be loaded: {exc}")
        return
    with customer_tab:
        show_table(mark_cited([customer_data["customer"]], "customer_id", cited))
        st.markdown("**Accounts**")
        components.evidence_summary(customer_data["accounts"], "account_id", cited, "accounts")
        show_table(mark_cited(customer_data["accounts"], "account_id", cited))
    with transactions_tab:
        if transactions["truncated"]:
            st.caption("The tool returned only the newest transactions in the window.")
        components.evidence_summary(transactions["transactions"], "txn_id", cited, "transactions")
        show_table(mark_cited(transactions["transactions"], "txn_id", cited))
    with counterparties_tab:
        components.evidence_summary(counterparties["counterparties"], "counterparty_id", cited, "counterparties")
        show_table(mark_cited(counterparties["counterparties"], "counterparty_id", cited))
    with network_tab:
        graph = build_graph(alert["customer_id"], counterparties)
        found = graph_findings(graph)  # always on the full graph; the controls only change the drawing
        counts = {
            label: filter_view(graph, found, direction=value).number_of_nodes() - 1
            for label, value in NETWORK_DIRECTIONS.items()
        }
        direction, top_n, flagged_only = network_controls(alert["alert_id"], counts)
        view = filter_view(graph, found, direction=direction, top_n=top_n, flagged_only=flagged_only)
        marks = media_view.party_marks(matches) if matches else None
        if view.number_of_nodes() <= 1:  # only the customer is left: nothing to draw
            st.info(empty_view_message(direction, flagged_only))
        else:
            try:
                html = to_pyvis_html(view, found, cited, height=f"{NETWORK_HEIGHT}px", media=marks)
                components_html(html, height=NETWORK_HEIGHT + 20, scrolling=False)
            except Exception:  # pyvis missing or rendering failed: draw the static chart
                logger.warning("alert=%s step=network_fallback", alert["alert_id"])
                st.graphviz_chart(to_dot(view, found, cited, media=marks))
        st.caption(
            "Click a node to highlight it in the graph. Pick a counterparty below to see its transactions "
            "(the graph cannot send clicks back to this page)."
        )
        if found:
            show_table([{"finding": f["kind"], "counterparties": ", ".join(f["counterparty_ids"])} for f in found])
        else:
            st.caption("No fan-in, fan-out or two-way flow found.")
        show_counterparty_transactions(alert["alert_id"], view, transactions["transactions"], cited)
    with media_tab:
        show_media(matches, config, alert["alert_id"])


NETWORK_DIRECTIONS = {"All": "all", "Money in": "in", "Money out": "out", "Two-way": "two_way"}


def empty_view_message(direction: str, flagged_only: bool) -> str:
    """What is missing when the filtered view has no counterparties."""
    what = {
        "all": "counterparties", "in": "money-in counterparties",
        "out": "money-out counterparties", "two_way": "two-way counterparties",
    }[direction]
    if flagged_only:
        what = f"flagged {what}"
    return f"No {what} for this alert."


def network_controls(alert_id: str, counts: dict[str, int]) -> tuple[str, int | None, bool]:
    """Draw the Network tab view controls. Returns (direction, top_n, flagged_only).

    The slider needs at least two counterparties (Streamlit rejects min == max), so with fewer
    it is not drawn and top_n is None (no limit).
    """
    counterparty_count = counts["All"]
    label = st.radio(
        "Show", list(NETWORK_DIRECTIONS), horizontal=True, key=f"net_dir_{alert_id}",
        format_func=lambda option: f"{option} ({counts[option]})",
    )
    top_n = None
    if counterparty_count >= 2:
        top_n = st.slider(
            "Top counterparties by amount", 1, counterparty_count, min(10, counterparty_count),
            key=f"net_top_{alert_id}",
        )
    flagged_only = st.checkbox("Flagged only", key=f"net_flagged_{alert_id}")
    return NETWORK_DIRECTIONS[label], top_n, flagged_only


def show_counterparty_transactions(alert_id: str, view, transactions: list[dict], cited: set[str]) -> None:
    """Selectbox of the counterparties in the current view; shows their transactions from the fetched reply."""
    customer_id = view.graph["customer_id"]
    options = [""] + sorted(n for n in view.nodes if n != customer_id)
    chosen = st.selectbox(
        "Counterparty", options, index=0, key=f"net_cp_{alert_id}",
        format_func=lambda value: value or "Select a counterparty",
    )
    if not chosen:
        return
    txn_ids = set()
    for u, v, data in view.edges(data=True):
        if chosen in (u, v):
            txn_ids.update(data.get("txn_ids", []))
    show_table(mark_cited([t for t in transactions if t["txn_id"] in txn_ids], "txn_id", cited))


@st.cache_data(show_spinner=False)
def _screen_media(
    _config: dict, alert_id: str, fingerprint: str, data_dir: str, refs: tuple = (),
) -> list[dict]:
    """Cached tool call, keyed on (alert, corpus fingerprint, data dir, dispositions).
    Errors are raised, so never cached. `refs` is a tuple of (party_id, article_id, verdict)."""
    params = {"alert_id": alert_id, "lookback_days": LOOKBACK_DAYS}
    if refs:
        params["dispositions"] = [
            {"party_id": p, "article_id": a, "disposition": d} for p, a, d in refs
        ]
    return get_tools(_config).call("screen_media", params)["matches"]


MAX_DISPOSITION_REFS = 500  # the screen_media tool rejects more


def relevant_refs(config: dict, alert_id: str, refs: list[dict] | None) -> list[dict]:
    """Only the refs whose party is the alert's customer or one of that customer's counterparties.

    Uses the in-memory tables the app already loads, so no tool call. The counterparties are
    every one the customer has transacted with, a superset of the screened window, so a
    disposition that can apply is never dropped. If more than MAX_DISPOSITION_REFS remain,
    the last ones in `refs` order are kept (refs are sorted by ID and carry no sequence number,
    so this cap is deterministic but not strictly by recency).
    """
    if not refs:
        return []
    tables = load_tables(config)
    alerts = tables["alerts"]
    rows = alerts[alerts["alert_id"] == alert_id]
    if rows.empty:
        return []
    customer_id = rows.iloc[0]["customer_id"]
    txns = tables["transactions"]
    parties = {customer_id}
    parties.update(txns.loc[txns["customer_id"] == customer_id, "counterparty_id"].dropna().unique())
    return [r for r in refs if r["party_id"] in parties][-MAX_DISPOSITION_REFS:]


def media_for_alert(config: dict, alert_id: str, refs: list[dict] | None = None) -> list[dict] | None:
    """The alert's media matches with the analyst dispositions applied, or None when the
    screen_media tool failed. Advisory only. `refs` come from audit.dispositions.disposition_refs;
    only those for this alert's parties are sent and keyed, so a relevant new disposition
    re-screens the alert once and an unrelated one does not."""
    try:
        used = relevant_refs(config, alert_id, refs)
        key = tuple((r["party_id"], r["article_id"], r["disposition"]) for r in used)
        fingerprint = corpus_fingerprint(config)
        return _screen_media(config, alert_id, fingerprint, str(config.get("data_dir", "")), key)
    except Exception:  # ToolError, or a corpus/backend problem; the log names the alert only
        logger.warning("alert=%s step=media failed", alert_id)
        return None


def summary_of(matches: list[dict] | None) -> dict | None:
    """Summary of the matches, or None (the error state) when the tool failed."""
    return None if matches is None else media_view.summarize(matches)


def show_media(matches: list[dict] | None, config: dict | None = None, alert_id: str | None = None) -> None:
    """Advisory screening of the alert's parties against the mock media corpus.

    Draws only what the screen_media tool returned. It does not touch the queue order,
    the recommendation or the audit log.
    """
    components.media_disclaimer()
    if matches is None:
        st.error("The mock media corpus could not be loaded.")
        return
    if not matches:
        st.caption("No mock media found.")
        return
    st.dataframe(pd.DataFrame(media_view.display_rows(matches)), hide_index=True)
    if config is not None and alert_id is not None:
        show_disposition_controls(config, alert_id, matches)


def show_disposition_controls(config: dict, alert_id: str, matches: list[dict]) -> None:
    """Pick a hit, a verdict and a reason; the button records a MEDIA_DISPOSITION event."""
    st.markdown("**Record a disposition**")
    st.selectbox(
        "Hit", media_view.hit_choices(matches), key=f"media_hit_{alert_id}",
        format_func=lambda pair: f"{pair[0]} / {pair[1]}",
    )
    st.radio(
        "Verdict", media_view.VERDICTS, key=f"media_verdict_{alert_id}", horizontal=True,
        format_func=lambda v: media_view.DISPOSITION_LABELS[v],
    )
    st.text_area("Reason (required)", key=f"media_reason_{alert_id}", max_chars=media_view.MAX_REASON)
    st.button(
        "Record disposition", key=f"media_record_{alert_id}", on_click=on_disposition, args=(config, alert_id),
    )
    show_note(MEDIA_NOTE)


def show_audit(events: list, alert_id: str) -> None:
    ok, bad_seq, reason = verify_chain(events)
    components.audit_banner(ok, len(events), bad_seq, reason)
    components.audit_timeline(events, alert_id)


def show_table(rows: list[dict]) -> None:
    if not rows:
        components.empty_state("info", "No rows to show.")
        return
    st.dataframe(pd.DataFrame(rows), hide_index=True, column_config=components.evidence_column_config())


def on_investigate(config: dict, alert_id: str) -> None:
    """Investigate button callback: run the copilot, which records the INVESTIGATION event."""
    try:
        with components.investigate_progress(alert_id):
            investigate(alert_id, config)
    # AlertNotFound is an InvestigationError. These messages name only actions, codes, IDs and seq numbers.
    except (InvestigationError, AuditError) as exc:
        message = f"Investigation failed: {exc}"
    except Exception as exc:  # any other message may quote evidence, so only the type is shown
        message = f"Investigation of {alert_id} failed ({type(exc).__name__})."
    else:
        logger.info("alert=%s step=investigate", alert_id)
        set_note(INVESTIGATE_NOTE, "success", f"Investigation of {alert_id} recorded in the audit log.")
        return
    logger.warning("alert=%s step=investigate failed", alert_id)
    set_note(INVESTIGATE_NOTE, "error", message)


def on_decide(config: dict, result: dict, outcome: str) -> None:
    """Approve button callback: record the analyst's `outcome` on `result` as an ANALYST_DECISION event.

    The analyst ID and the reason are read from st.session_state, so they are the
    values the analyst sees when pressing the button.
    """
    alert_id = result["alert_id"]
    actor = actor_for(st.session_state.get("analyst_id"))
    if actor is None:
        set_note(DECISION_NOTE, "error", "Enter a valid analyst ID in the sidebar before recording a decision.")
        return
    try:
        payload = build_decision(result, outcome, st.session_state.get("override_reason"))
    except DecisionError as exc:
        set_note(DECISION_NOTE, "error", str(exc))
        return
    try:
        event = append(
            "ANALYST_DECISION", alert_id, actor, payload, config,
            prompt_version=result["prompt_version"], model_id=result["model_id"],
        )
    except AuditError as exc:  # its message names only seq numbers and checks
        logger.warning("alert=%s step=decision failed", alert_id)
        set_note(DECISION_NOTE, "error", f"Audit log error: {exc}")
        return
    logger.info("alert=%s step=decision seq=%d", alert_id, event["seq"])
    st.session_state["override_reason"] = ""
    set_note(DECISION_NOTE, "success", f"Decision {outcome} on {alert_id} recorded as audit event {event['seq']}.")


def on_disposition(config: dict, alert_id: str) -> None:
    """Record disposition button callback: write a MEDIA_DISPOSITION event for the chosen hit.

    Dispositions are advisory. They never start an investigation and never touch the
    recommendation, the ranking or the alert status. Failures write nothing.
    """
    actor = actor_for(st.session_state.get("analyst_id"))
    if actor is None:
        set_note(MEDIA_NOTE, "error", "Enter a valid analyst ID in the sidebar before recording a disposition.")
        return
    pair = st.session_state.get(f"media_hit_{alert_id}")
    matches = media_for_alert(config, alert_id, disposition_refs(read_events(config)))
    match = None
    for candidate in matches or []:
        if pair is not None and (candidate["party_id"], candidate["article_id"]) == tuple(pair):
            match = candidate
            break
    if match is None:
        set_note(MEDIA_NOTE, "error", "Choose one of the listed hits.")
        return
    try:
        payload = media_view.build_disposition(
            alert_id, match, st.session_state.get(f"media_verdict_{alert_id}"),
            st.session_state.get(f"media_reason_{alert_id}"),
        )
    except media_view.DispositionError as exc:  # its messages hold no user text
        set_note(MEDIA_NOTE, "error", f"Disposition not recorded: {exc}.")
        return
    try:
        event = append(
            "MEDIA_DISPOSITION", alert_id, actor, payload, config, prompt_version="n/a", model_id="n/a",
        )
    except AuditError as exc:  # its message names only seq numbers and checks
        logger.warning("alert=%s step=media_disposition failed", alert_id)
        set_note(MEDIA_NOTE, "error", f"Audit log error: {exc}")
        return
    logger.info("alert=%s step=media_disposition seq=%d", alert_id, event["seq"])
    st.session_state[f"media_reason_{alert_id}"] = ""
    set_note(
        MEDIA_NOTE, "success",
        f"Disposition for {payload['party_id']} / {payload['article_id']} recorded as audit event {event['seq']}.",
    )


def set_note(key: str, kind: str, message: str) -> None:
    st.session_state[key] = (kind, message)


def show_note(key: str) -> None:
    """Show, once, the message a callback left under `key`."""
    kind, message = st.session_state.pop(key, (None, None))
    if kind == "success":
        st.success(message)
    elif kind == "error":
        st.error(message)


if __name__ == "__main__":
    main()
