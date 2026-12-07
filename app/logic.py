"""The analyst UI's rules, kept apart from the Streamlit page so each can be read on its own.

- An alert's status comes from the audit log: "new" with no INVESTIGATION event,
  "investigated" once one exists, "decided" once an ANALYST_DECISION follows the
  latest INVESTIGATION.
- An analyst ID matches [a-z0-9._-]+ and acts as "analyst:<id>".
- Approving the copilot's own recommendation agrees with it. Approving the other
  outcome is an override and needs a non-empty reason.
- An evidence row is "cited" exactly when its record ID is a narrative citation.
"""
from __future__ import annotations

import re
from typing import Callable

from contracts import canonical_json, sha256_hex

ANALYST_ID = re.compile(r"[a-z0-9._-]+")
STATUS_FILTERS = ("all", "new", "investigated", "decided")
REVIEW_FILTERS = ("all", "yes", "no")


class DecisionError(ValueError):
    """The decision must not be written. The message names only the two outcomes."""


def actor_for(analyst_id: str | None) -> str | None:
    """"analyst:<id>" when `analyst_id`, without surrounding spaces, matches
    [a-z0-9._-]+; otherwise None."""
    analyst_id = (analyst_id or "").strip()
    return f"analyst:{analyst_id}" if ANALYST_ID.fullmatch(analyst_id) else None


def alert_states(events: list) -> dict[str, dict]:
    """alert_id -> {"status", "result", "decision"} for every alert with an INVESTIGATION event.

    `events` are in chain order, as read_events returns them. "result" is the latest
    INVESTIGATION payload. "decision" is the latest ANALYST_DECISION event after it, or
    None, and status is "decided" or "investigated" to match. Alerts that are absent
    are "new". Damaged lines (None) are skipped; verify_chain reports them.
    """
    states: dict[str, dict] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        alert_id, event_type = event.get("alert_id"), event.get("event_type")
        if event_type == "INVESTIGATION":
            states[alert_id] = {"status": "investigated", "result": event.get("payload"), "decision": None}
        elif event_type == "ANALYST_DECISION" and alert_id in states:
            states[alert_id].update(status="decided", decision=event)
    return states


MIN_SAMPLE = 5  # decisions a rule needs before its feedback nudge applies
NUDGE_MAX = 0.05  # largest absolute feedback nudge
NUDGED_TIERS = {0, 1, 2, 4}  # tiers that take a nudge; new (3) and decided (5) do not


def rule_nudge(decisions: int, overrides: int) -> float:
    """NUDGE_MAX * (1 - 2 * overrides / decisions) once decisions >= MIN_SAMPLE, else 0.0."""
    if decisions < MIN_SAMPLE:
        return 0.0
    return NUDGE_MAX * (1 - 2 * overrides / decisions)


def rule_nudges(override_rows: list[dict]) -> dict[str, float]:
    """rule -> feedback nudge, from the rows override_rate_by_rule returns."""
    return {row["rule"]: rule_nudge(row["decisions"], row["overrides"]) for row in override_rows}


def priority(row: dict, nudges: dict[str, float] | None = None) -> tuple:
    """Sort key for a queue row; lower sorts first.
    Tiers: 0 ESCALATE with needs review, 1 ESCALATE, 2 CLOSE with needs review,
    3 new, 4 CLOSE, 5 decided. Within a tier: higher confidence, higher score, then alert ID.
    `nudges` (rule -> feedback nudge) is added to the confidence term for tiers in
    NUDGED_TIERS only; without it the order is the S2 order."""
    tier = _tier(row)
    nudge = (nudges or {}).get(row.get("rule"), 0.0) if tier in NUDGED_TIERS else 0.0
    return (tier, -(float(row.get("confidence") or 0) + nudge), -float(row.get("score") or 0), row["alert_id"])


def _tier(row: dict) -> int:
    if row["status"] == "decided":
        return 5
    if row["status"] == "new":
        return 3
    review = row["needs_review"] == "yes"
    if row["recommendation"] == "ESCALATE":
        return 0 if review else 1
    return 2 if review else 4


def _priority_reason(row: dict, nudge: float = 0.0, counts: tuple[int, int] | None = None) -> str:
    """The S2 reason text; with a non-zero `nudge`, ", feedback: <rule> <up|down>
    (<overrides>/<decisions> overrides)" is appended. `counts` is (overrides, decisions)."""
    tier = _tier(row)
    if tier == 5:
        return "decided"
    if tier == 3:
        return "new, not investigated"
    text = f"{row['recommendation']}, needs review" if row["needs_review"] == "yes" else row["recommendation"]
    if nudge != 0:
        direction = "up" if nudge > 0 else "down"
        detail = f" ({counts[0]}/{counts[1]} overrides)" if counts else ""
        text += f", feedback: {row['rule']} {direction}{detail}"
    return text


def queue_rows(
    alerts: list[dict],
    states: dict[str, dict],
    nudges: dict[str, float] | None = None,
    override_rows: list[dict] | None = None,
) -> list[dict]:
    """One queue row per alert in priority order: the alert's ID, customer, rule and
    score, its status, and the latest result's recommendation, confidence and
    needs_review ("yes" or "no"; "" for a new alert, confidence 0.0). Each row has
    "priority" (rank 1..N) and "priority_reason" (for example "ESCALATE, needs review"),
    placed first. `nudges` (rule -> feedback nudge), or `override_rows` from which they are
    built when `nudges` is None, reorder alerts inside a tier only; without either the order
    is the S2 order."""
    if nudges is None:
        nudges = rule_nudges(override_rows) if override_rows is not None else {}
    counts = {r["rule"]: (r["overrides"], r["decisions"]) for r in (override_rows or [])}
    rows = []
    for alert in alerts:
        state = states.get(alert["alert_id"])
        result = state["result"] if state and isinstance(state["result"], dict) else None
        rows.append({
            "alert_id": alert["alert_id"],
            "customer_id": alert["customer_id"],
            "rule": alert["rule"],
            "score": alert["score"],
            "status": state["status"] if state else "new",
            "recommendation": str(result.get("recommendation", "")) if result else "",
            "confidence": _number(result.get("confidence")) if result else 0.0,
            "needs_review": ("yes" if result.get("needs_review") else "no") if result else "",
        })
    rows.sort(key=lambda row: priority(row, nudges))
    return [
        {
            "priority": rank,
            "priority_reason": _priority_reason(
                row,
                nudges.get(row["rule"], 0.0) if _tier(row) in NUDGED_TIERS else 0.0,
                counts.get(row["rule"]),
            ),
            **row,
        }
        for rank, row in enumerate(rows, start=1)
    ]


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def triage(alert_ids: list[str], run: Callable[[str], object], on_progress: Callable[[int, int], object]) -> dict:
    """Run `run(alert_id)` for each alert, one at a time. Any exception is caught and only
    the alert ID is recorded, as on_investigate does. Calls on_progress(i, total) after each
    alert, i from 1. Returns {"done": successful runs, "failed": [failed IDs]}."""
    total = len(alert_ids)
    done, failed = 0, []
    for i, alert_id in enumerate(alert_ids, start=1):
        try:
            run(alert_id)
        except Exception:  # messages may quote evidence, so none is kept
            failed.append(alert_id)
        else:
            done += 1
        on_progress(i, total)
    return {"done": done, "failed": failed}


def filter_queue(rows: list[dict], status: str = "all", needs_review: str = "all") -> list[dict]:
    """The rows whose status and needs_review match the filters; "all" matches every row.
    A new alert has no result, so a "yes" or "no" needs_review filter leaves it out."""
    return [
        row for row in rows
        if status in ("all", row["status"]) and needs_review in ("all", row["needs_review"])
    ]


def build_decision(result: dict, decision: str, reason: str | None) -> dict:
    """The AnalystDecision payload for the analyst's `decision` on `result`.

    agrees_with_copilot is whether `decision` equals the copilot's recommendation.
    investigation_hash is sha256_hex(canonical_json(result)), the payload_hash of the
    INVESTIGATION event that holds `result`. The reason is stripped and kept when not
    empty; the contract allows no empty reason, so an agreeing decision without one
    has no reason field.

    Raises DecisionError for an override (the other outcome) without a reason.
    """
    recommendation = result["recommendation"]
    agrees = decision == recommendation
    reason = (reason or "").strip()
    if not agrees and not reason:
        raise DecisionError(
            f"Approving {decision} overrides the copilot's {recommendation} recommendation, so it needs a reason."
        )
    payload = {
        "alert_id": result["alert_id"],
        "decision": decision,
        "agrees_with_copilot": agrees,
        "investigation_hash": sha256_hex(canonical_json(result)),
    }
    if reason:
        payload["reason"] = reason
    return payload


def cited_ids(result: dict | None) -> set[str]:
    """Every record ID cited by the result's narrative; empty without a result."""
    if result is None:
        return set()
    return {record_id for item in result["narrative"] for record_id in item["citations"]}


def mark_cited(rows: list[dict], id_key: str, cited: set[str]) -> list[dict]:
    """Copies of `rows` with a leading "cited" column: True exactly when row[id_key] is in `cited`."""
    return [{"cited": row[id_key] in cited, **row} for row in rows]


def override_rate_by_rule(events: list, rules: dict[str, str]) -> list[dict]:
    """Per alert rule, how often analysts disagreed with the copilot.
    `events` are audit events in chain order; `rules` maps alert_id to its rule (from
    the alerts table, since decision events carry no rule). Only ANALYST_DECISION
    events count; damaged lines (None) and decisions for alerts missing from `rules`
    are skipped. Returns one row per rule in `rules`, sorted by rule:
    {"rule", "decisions", "overrides", "rate"}, where overrides are the decisions whose
    agrees_with_copilot is false and rate is overrides / decisions, or None with no
    decisions. Read-only: it never changes a recommendation.
    """
    counts = {rule: [0, 0] for rule in set(rules.values())}
    for event in events:
        if not isinstance(event, dict) or event.get("event_type") != "ANALYST_DECISION":
            continue
        rule = rules.get(event.get("alert_id"))
        payload = event.get("payload")
        if rule is None or not isinstance(payload, dict):
            continue
        counts[rule][0] += 1
        if payload.get("agrees_with_copilot") is False:
            counts[rule][1] += 1
    return [
        {"rule": rule, "decisions": total, "overrides": over, "rate": over / total if total else None}
        for rule, (total, over) in sorted(counts.items())
    ]


def overrides_panel_rows(override_rows: list[dict]) -> list[dict]:
    """Rows for the Analyst overrides panel: each override_rate_by_rule row plus "effect".
    "none (needs 5 decisions)" below MIN_SAMPLE; otherwise "rises" for a positive
    feedback nudge, "sinks" for a negative one and "none" when the nudge is 0.
    """
    rows = []
    for row in override_rows:
        if row["decisions"] < MIN_SAMPLE:
            effect = f"none (needs {MIN_SAMPLE} decisions)"
        else:
            nudge = rule_nudge(row["decisions"], row["overrides"])
            effect = "rises" if nudge > 0 else "sinks" if nudge < 0 else "none"
        rows.append({**row, "effect": effect})
    return rows
