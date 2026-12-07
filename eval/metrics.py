"""Evaluation metrics. Pure functions, no I/O.

A row describes one evaluated alert:
    {"alert_id", "is_suspicious" (bool), "typology" (TYP id or None),
     "result" (InvestigationResult dict or None when the call failed), "latency_s" (float)}

Definitions
- Positive class: is_suspicious == True. Predicted positive: result["recommendation"] == "ESCALATE".
  A failed call (result None) counts as not escalated.
- recall_by_typology: share of the alerts of that typology that were escalated.
- citation_validity: share of narrative citations that appear in the result's evidence_ids and, when
  known_ids is given, in the set of record IDs that exist in the data. 1.0 means every citation is real.
- review_flag_rate: share of results with needs_review true.
- fallback_rate: share of results with validation.fallback true.
- latency percentiles use the nearest-rank method.
"""
from __future__ import annotations

import math
import random
from typing import Iterable


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(math.ceil(p / 100.0 * len(ordered)), 1)
    return ordered[rank - 1]


def _ratio(num: float, den: float) -> float | None:
    return round(num / den, 4) if den else None


def _escalated(row: dict) -> bool:
    r = row.get("result")
    return bool(r) and r.get("recommendation") == "ESCALATE"


def citation_counts(rows: Iterable[dict], known_ids: set[str] | None = None) -> tuple[int, int]:
    valid = total = 0
    for row in rows:
        r = row.get("result")
        if not r:
            continue
        evidence = set(r.get("evidence_ids") or [])
        for sentence in r.get("narrative") or []:
            for cite in sentence.get("citations") or []:
                total += 1
                if cite in evidence and (known_ids is None or cite in known_ids):
                    valid += 1
    return valid, total


def compute_metrics(rows: list[dict], known_ids: set[str] | None = None) -> dict:
    tp = sum(1 for r in rows if r["is_suspicious"] and _escalated(r))
    fp = sum(1 for r in rows if not r["is_suspicious"] and _escalated(r))
    fn = sum(1 for r in rows if r["is_suspicious"] and not _escalated(r))
    results = [r["result"] for r in rows if r.get("result")]

    by_typology: dict[str, dict] = {}
    for typ in sorted({r["typology"] for r in rows if r["is_suspicious"] and r.get("typology")}):
        group = [r for r in rows if r["is_suspicious"] and r.get("typology") == typ]
        hit = sum(1 for r in group if _escalated(r))
        by_typology[typ] = {"alerts": len(group), "escalated": hit, "recall": _ratio(hit, len(group))}

    valid, total = citation_counts(rows, known_ids)
    latencies = [r["latency_s"] for r in rows if r.get("latency_s") is not None]
    return {
        "alerts": len(rows),
        "suspicious": tp + fn,
        "errors": sum(1 for r in rows if not r.get("result")),
        "escalate_recall": _ratio(tp, tp + fn),
        "escalate_precision": _ratio(tp, tp + fp),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "recall_by_typology": by_typology,
        "citations_total": total,
        "citation_validity": _ratio(valid, total),
        "review_flag_rate": _ratio(sum(1 for r in results if r.get("needs_review")), len(results)),
        "fallback_rate": _ratio(sum(1 for r in results if (r.get("validation") or {}).get("fallback")), len(results)),
        "latency_p50_s": _round(percentile(latencies, 50)),
        "latency_p95_s": _round(percentile(latencies, 95)),
    }


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 3)


def stratified_sample(labels: list[dict], n: int, seed: int = 42) -> list[str]:
    """Pick n alert IDs covering every typology and the false positives.

    labels: [{"alert_id", "is_suspicious", "typology"}]. Groups are the typologies plus one group for
    false positives. Slots are spread round-robin so no group is empty while n allows it. Sorted output.
    """
    groups: dict[str, list[str]] = {}
    for row in sorted(labels, key=lambda r: r["alert_id"]):
        key = row["typology"] if row["is_suspicious"] and row.get("typology") else "FALSE_POSITIVE"
        groups.setdefault(key, []).append(row["alert_id"])
    total = sum(len(v) for v in groups.values())
    if n >= total:
        return sorted(a for v in groups.values() for a in v)
    rng = random.Random(seed)
    for v in groups.values():
        rng.shuffle(v)
    # false positives get a share proportional to their size, typologies split the rest evenly
    fp_quota = min(round(n * len(groups.get("FALSE_POSITIVE", [])) / total), len(groups.get("FALSE_POSITIVE", [])))
    typ_keys = sorted(k for k in groups if k != "FALSE_POSITIVE")
    quotas = {k: 0 for k in groups}
    quotas["FALSE_POSITIVE"] = fp_quota
    remaining = n - fp_quota
    while remaining > 0 and typ_keys:
        progressed = False
        for k in typ_keys:
            if remaining and quotas[k] < len(groups[k]):
                quotas[k] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    picked = [a for k, q in quotas.items() for a in groups[k][:q]]
    return sorted(picked)


def targets_met(metrics: dict, recall_target: float = 0.95) -> dict:
    recall = metrics.get("escalate_recall")
    cite = metrics.get("citation_validity")
    return {
        "recall_ge_0.95": recall is not None and recall >= recall_target,
        "citation_validity_100pct": cite is not None and cite >= 1.0,
    }
