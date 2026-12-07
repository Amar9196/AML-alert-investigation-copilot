import json
from pathlib import Path

import pytest

from eval import run_eval
from eval.metrics import compute_metrics, percentile, stratified_sample, targets_met

REPO = Path(__file__).resolve().parents[2]


def res(rec, cites=(), evidence=("TXN-0000001", "TXN-0000002"), review=False, fallback=False):
    return {"recommendation": rec, "needs_review": review, "evidence_ids": list(evidence),
            "narrative": [{"sentence": "s", "citations": list(cites)}],
            "validation": {"passed": not fallback, "retries": 0, "fallback": fallback, "errors": []}}


def row(aid, susp, typ, result, lat):
    return {"alert_id": aid, "is_suspicious": susp, "typology": typ, "result": result, "latency_s": lat}


@pytest.fixture
def rows():
    return [
        row("A1", True, "TYP-STRUCTURING", res("ESCALATE", ["TXN-0000001"]), 1.0),                    # TP
        row("A2", True, "TYP-STRUCTURING", res("CLOSE", ["TXN-0000002"], review=True), 2.0),          # FN
        row("A3", True, "TYP-ROUND_TRIP", res("ESCALATE", ["TXN-0000001", "TXN-0000009"]), 3.0),      # TP, one citation not in evidence
        row("A4", False, None, res("ESCALATE", [], fallback=True, review=True), 4.0),                 # FP
        row("A5", False, None, res("CLOSE", ["TXN-0000001"]), 5.0),                                   # TN
        row("A6", True, "TYP-ROUND_TRIP", None, 6.0),                                                 # call failed -> FN
    ]


def test_escalate_precision_and_recall(rows):
    m = compute_metrics(rows)
    assert (m["true_positives"], m["false_positives"], m["false_negatives"]) == (2, 1, 2)
    assert m["escalate_recall"] == 0.5
    assert m["escalate_precision"] == round(2 / 3, 4)
    assert m["alerts"] == 6 and m["suspicious"] == 4 and m["errors"] == 1


def test_recall_per_typology(rows):
    m = compute_metrics(rows)["recall_by_typology"]
    assert m["TYP-STRUCTURING"] == {"alerts": 2, "escalated": 1, "recall": 0.5}
    assert m["TYP-ROUND_TRIP"] == {"alerts": 2, "escalated": 1, "recall": 0.5}


def test_citation_validity(rows):
    m = compute_metrics(rows)
    assert m["citations_total"] == 5
    assert m["citation_validity"] == 0.8  # TXN-0000009 is not in evidence_ids
    known = {"TXN-0000001", "TXN-0000002", "TXN-0000009"}
    assert compute_metrics(rows, known)["citation_validity"] == 0.8
    assert compute_metrics(rows, {"TXN-0000002"})["citation_validity"] == 0.2


def test_review_and_fallback_rates(rows):
    m = compute_metrics(rows)
    assert m["review_flag_rate"] == round(2 / 5, 4)  # five results, failed call excluded
    assert m["fallback_rate"] == round(1 / 5, 4)


def test_latency_percentiles(rows):
    m = compute_metrics(rows)
    assert m["latency_p50_s"] == 3.0 and m["latency_p95_s"] == 6.0
    assert percentile([], 50) is None
    assert percentile([5], 95) == 5
    assert percentile(list(range(1, 101)), 95) == 95


def test_empty_and_no_positive_cases():
    m = compute_metrics([row("A", False, None, res("CLOSE"), 1.0)])
    assert m["escalate_recall"] is None and m["escalate_precision"] is None
    assert m["citation_validity"] is None
    assert targets_met(m) == {"recall_ge_0.95": False, "citation_validity_100pct": False}


def test_targets():
    assert targets_met({"escalate_recall": 0.96, "citation_validity": 1.0}) == {
        "recall_ge_0.95": True, "citation_validity_100pct": True}
    assert targets_met({"escalate_recall": 0.9, "citation_validity": 0.99})["citation_validity_100pct"] is False


def test_stratified_sample_covers_all_groups():
    import pandas as pd
    labels = pd.read_parquet(REPO / "data" / "sample" / "labels.parquet").to_dict("records")
    ids = stratified_sample(labels, 20, seed=1)
    assert len(ids) == 20 and len(set(ids)) == 20
    by = {r["alert_id"]: r for r in labels}
    typs = {by[i]["typology"] for i in ids if by[i]["is_suspicious"]}
    assert len(typs) == 6
    assert any(not by[i]["is_suspicious"] for i in ids)
    assert stratified_sample(labels, 20, seed=1) == ids
    assert len(stratified_sample(labels, 500, seed=1)) == 60


def test_markdown_render_and_known_ids():
    m = compute_metrics([row("A1", True, "TYP-STRUCTURING", res("ESCALATE", ["TXN-0000001"]), 1.0)])
    report = {"run_id": "x_mock", "provider": "mock", "backend": "local", "sample": "all", "metrics": m,
              "targets": targets_met(m),
              "rows": [{"alert_id": "A1", "is_suspicious": True, "recommendation": "ESCALATE"}]}
    md = run_eval.render_markdown(report)
    assert "Escalate recall | 100.0%" in md and "TYP-STRUCTURING" in md
    json.dumps(report)
    ids = run_eval.known_record_ids({"backend": "local", "data_dir": "data/sample", "typology_dir": "typology"})
    assert "ALT-0001" in ids and "TYP-STRUCTURING" in ids


def test_sample_result_file_when_present():
    path = REPO / "contracts" / "samples" / "investigation_result.json"
    if not path.exists():
        pytest.skip("contracts/samples/investigation_result.json not available yet")
    sample = json.loads(path.read_text(encoding="utf-8"))
    m = compute_metrics([row(sample["alert_id"], True, "TYP-STRUCTURING", sample, 1.0)])
    assert m["alerts"] == 1 and m["errors"] == 0
