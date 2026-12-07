"""Pure display helpers for adverse-media screening. No Streamlit import.

Every text is built from counts and fixed words only. Names and headlines
are never put into badge, queue or mark text.
"""
from __future__ import annotations

from tools.media import MATCH_RANK, STRENGTH_RANK, apply_dispositions, summarize

__all__ = [
    "DISPOSITION_LABELS", "DispositionError", "VERDICTS", "build_disposition",
    "DISPLAY_COLUMNS", "UNAVAILABLE", "apply_dispositions", "badge_text",
    "display_rows", "hit_choices", "party_marks", "queue_text", "summarize",
]

DISPLAY_COLUMNS = ("party_kind", "party_id", "article_id", "match_type", "strength",
                   "reason", "country_check", "source", "published", "category",
                   "headline", "disposition")
UNAVAILABLE = "unavailable"
VERDICTS = ("true_match", "false_positive")
DISPOSITION_LABELS = {None: "open", "true_match": "true match", "false_positive": "false positive"}
MAX_REASON = 500


class DispositionError(ValueError):
    """The verdict or reason is not acceptable. The message holds no user text."""


def build_disposition(alert_id: str, match: dict, verdict: str, reason: str) -> dict:
    """Build a MediaDisposition payload for one Match."""
    if verdict not in VERDICTS:
        raise DispositionError("unknown verdict")
    if not isinstance(reason, str) or not reason.strip():
        raise DispositionError("reason is empty")
    if len(reason) > MAX_REASON:
        raise DispositionError("reason is too long")
    return {
        "alert_id": alert_id,
        "party_id": match["party_id"],
        "article_id": match["article_id"],
        "disposition": verdict,
        "reason": reason,
        "match_type": match["match_type"],
        "strength": match["strength"],
    }


def queue_text(summary: dict | None) -> str:
    """Queue cell text. None means the tool failed."""
    if summary is None:
        return UNAVAILABLE
    total = summary.get("total", 0)
    if not total:
        return "none"
    open_hits = summary.get("open", 0)
    if not open_hits:
        return f"0 open, {total} reviewed"
    return f"{open_hits} open, strongest {summary['strongest_match_type']} ({summary['strongest_strength']})"


def badge_text(summary: dict | None) -> str:
    """Alert header badge text: "Media: " plus the queue text."""
    return f"Media: {queue_text(summary)}"


def _sort_key(match: dict) -> tuple:
    return (STRENGTH_RANK[match["strength"]], MATCH_RANK[match["match_type"]])


def party_marks(matches: list[dict] | None) -> dict[str, dict]:
    """party_id -> {hits, open, strongest_match_type, strongest_strength}.

    `strongest_*` describe Open_Hits and are None when none is open."""
    marks: dict[str, dict] = {}
    for party_id in sorted({m["party_id"] for m in matches or []}):
        own = [m for m in matches if m["party_id"] == party_id]
        summary = summarize(own)
        marks[party_id] = {
            "hits": summary["total"],
            "open": summary["open"],
            "strongest_match_type": summary["strongest_match_type"],
            "strongest_strength": summary["strongest_strength"],
        }
    return marks


def display_rows(matches: list[dict] | None) -> list[dict]:
    """One dict per match with exactly DISPLAY_COLUMNS, in order. None becomes "".
    The disposition column shows "open", "true match" or "false positive"."""
    rows = []
    for match in matches or []:
        row = {}
        for column in DISPLAY_COLUMNS:
            value = match.get(column)
            if column == "disposition":
                value = DISPOSITION_LABELS.get(value, value)
            row[column] = "" if value is None else value
        rows.append(row)
    return rows


def hit_choices(matches: list[dict] | None) -> list[tuple[str, str]]:
    """(party_id, article_id) pairs in display order, without duplicates."""
    seen: list[tuple[str, str]] = []
    for match in matches or []:
        pair = (match["party_id"], match["article_id"])
        if pair not in seen:
            seen.append(pair)
    return seen
