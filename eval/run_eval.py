"""Run the agent over labelled alerts and report metrics.

Usage:
    python -m eval.run_eval --provider mock
    python -m eval.run_eval --provider gemini --sample 20

Writes eval/results/<UTC timestamp>_<provider>.json and .md. With backend aws the two files are also
copied to s3://<eval bucket>/results/. Labels are read here only; tools and the agent never see them.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from eval.metrics import compute_metrics, stratified_sample, targets_met  # noqa: E402
from tools import data as tdata  # noqa: E402


def load_config() -> dict:
    """Use the agent's loader when it exists, otherwise read config.json and apply the env overrides."""
    try:
        from agent.config import load_config as agent_load
        return agent_load()
    except ImportError:
        cfg = json.loads((REPO_ROOT / "config.json").read_text(encoding="utf-8"))
        cfg["backend"] = os.environ.get("AMLCP_BACKEND", cfg.get("backend", "local"))
        cfg["llm_provider"] = os.environ.get("AMLCP_LLM_PROVIDER", cfg.get("llm_provider", "mock"))
        return cfg


def load_labels(config: dict) -> pd.DataFrame:
    if config.get("backend", "local") == "aws":
        import boto3
        cache = tdata.resolve_path(config.get("cache_dir", ".cache")) / "eval"
        cache.mkdir(parents=True, exist_ok=True)
        dest = cache / "labels.parquet"
        boto3.client("s3", region_name=config.get("region")).download_file(config["buckets"]["eval"], "labels.parquet", str(dest))
        return pd.read_parquet(dest)
    return pd.read_parquet(tdata.resolve_path(config.get("data_dir", "data/sample")) / "labels.parquet")


def known_record_ids(config: dict) -> set[str]:
    t = tdata.load_tables(config)
    ids: set[str] = set()
    for table, col in (("transactions", "txn_id"), ("customers", "customer_id"), ("accounts", "account_id"),
                       ("counterparties", "counterparty_id"), ("alerts", "alert_id")):
        ids |= set(t[table][col])
    typ_dir = tdata.typology_directory(config)
    ids |= {p.stem for p in typ_dir.glob("TYP-*.md")}
    ids |= media_article_ids(config)
    return ids


def media_article_ids(config: dict) -> set[str]:
    """Article IDs of the adverse-media corpus, so valid MEDIA- citations count as valid."""
    from tools import media
    corpus = media.load_corpus(tdata.media_directory(config) / media.CORPUS_FILE)
    return {a["article_id"] for a in corpus["articles"]}


def result_stem(run_id: str, provider: str, prompt_version: str) -> str:
    """Result file stem. v1 keeps the original name; other prompt versions get a suffix."""
    stem = f"{run_id}_{provider}"
    return stem if prompt_version == "v1" else f"{stem}_{prompt_version}"


def run(config: dict, alert_ids: list[str], labels: pd.DataFrame) -> list[dict]:
    try:
        from agent import investigate  # imported late so the data-only commands work without the agent
    except ImportError as exc:
        raise SystemExit("agent.investigate is not available: " + str(exc))

    by_id = labels.set_index("alert_id")
    rows = []
    for i, alert_id in enumerate(alert_ids, start=1):
        lab = by_id.loc[alert_id]
        started = time.perf_counter()
        try:
            result = investigate(alert_id, config)
        except Exception as exc:  # noqa: BLE001 - the agent should not raise, but one failure must not stop the run
            result = None
            print(f"  {alert_id}: investigate raised {type(exc).__name__}", file=sys.stderr)
        latency = time.perf_counter() - started
        rows.append({
            "alert_id": alert_id,
            "is_suspicious": bool(lab["is_suspicious"]),
            "typology": lab["typology"] if isinstance(lab["typology"], str) else None,
            "result": result,
            "latency_s": latency,
        })
        rec = result["recommendation"] if result else "ERROR"
        print(f"[{i}/{len(alert_ids)}] {alert_id} -> {rec} ({latency:.2f}s)")
    return rows


def render_markdown(report: dict) -> str:
    m = report["metrics"]
    fmt = lambda v: "n/a" if v is None else (f"{v:.1%}" if isinstance(v, float) and v <= 1 else str(v))  # noqa: E731
    lines = [
        f"# Evaluation {report['run_id']}",
        "",
        f"- Provider: {report['provider']}",
        f"- Prompt version: {report.get('prompt_version', 'v1')}",
        f"- Media screening: {'on' if report.get('media_screening') else 'off'}",
        f"- Backend: {report['backend']}",
        f"- Alerts evaluated: {m['alerts']} ({m['suspicious']} suspicious), errors: {m['errors']}",
        f"- Dataset seed sample: {report['sample']}",
        "",
        "## Metrics",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Escalate recall | {fmt(m['escalate_recall'])} |",
        f"| Escalate precision | {fmt(m['escalate_precision'])} |",
        f"| Citation validity | {fmt(m['citation_validity'])} ({m['citations_total']} citations) |",
        f"| Review-flag rate | {fmt(m['review_flag_rate'])} |",
        f"| Fallback rate | {fmt(m['fallback_rate'])} |",
        f"| Latency p50 | {m['latency_p50_s']} s |",
        f"| Latency p95 | {m['latency_p95_s']} s |",
        "",
        "## Recall per typology",
        "",
        "| Typology | Alerts | Escalated | Recall |",
        "|---|---|---|---|",
    ]
    for typ, v in m["recall_by_typology"].items():
        lines.append(f"| {typ} | {v['alerts']} | {v['escalated']} | {fmt(v['recall'])} |")
    lines += ["", "## Targets", ""]
    for name, ok in report["targets"].items():
        lines.append(f"- {name}: {'met' if ok else 'NOT met'}")
    missed = [r["alert_id"] for r in report["rows"] if r["is_suspicious"] and r["recommendation"] != "ESCALATE"]
    lines += ["", f"Suspicious alerts not escalated: {', '.join(missed) if missed else 'none'}", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", choices=["mock", "gemini", "openrouter"], default="mock")
    ap.add_argument("--sample", type=int, default=0, help="stratified sample size; 0 means all alerts")
    ap.add_argument("--seed", type=int, default=42, help="seed for the stratified sample")
    ap.add_argument("--out-dir", default="eval/results")
    ap.add_argument("--prompt-version", default="v1", help="prompt version; v1 keeps the baseline result file names")
    ap.add_argument("--media", choices=["on", "off"], default="off", help="adverse-media screening; off reproduces the baseline")
    ap.add_argument("--audit-dir", default=None, help="audit directory; use a temporary one for offline runs")
    args = ap.parse_args(argv)

    os.environ["AMLCP_LLM_PROVIDER"] = args.provider
    config = load_config()
    config["llm_provider"] = args.provider
    config["prompt_version"] = args.prompt_version
    config["media_screening"] = args.media == "on"
    if args.audit_dir:
        config["audit_dir"] = args.audit_dir

    labels = load_labels(config)
    label_rows = labels.to_dict("records")
    ids = stratified_sample(label_rows, args.sample, args.seed) if args.sample else sorted(labels["alert_id"])
    print(f"Evaluating {len(ids)} alerts with provider {args.provider}, backend {config.get('backend', 'local')}")

    rows = run(config, ids, labels)
    metrics = compute_metrics(rows, known_record_ids(config))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report = {
        "run_id": result_stem(run_id, args.provider, args.prompt_version),
        "provider": args.provider,
        "prompt_version": args.prompt_version,
        "media_screening": args.media == "on",
        "backend": config.get("backend", "local"),
        "sample": args.sample or "all",
        "metrics": metrics,
        "targets": targets_met(metrics),
        "rows": [{"alert_id": r["alert_id"], "is_suspicious": r["is_suspicious"], "typology": r["typology"],
                  "recommendation": (r["result"] or {}).get("recommendation"),
                  "confidence": (r["result"] or {}).get("confidence"),
                  "needs_review": (r["result"] or {}).get("needs_review"),
                  "latency_s": round(r["latency_s"], 3)} for r in rows],
    }
    out_dir = tdata.resolve_path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{report['run_id']}.json"
    md_path = out_dir / f"{report['run_id']}.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print(f"Wrote {json_path} and {md_path}")

    if config.get("backend", "local") == "aws":
        import boto3
        s3 = boto3.client("s3", region_name=config.get("region"))
        for p in (json_path, md_path):
            s3.upload_file(str(p), config["buckets"]["eval"], f"results/{p.name}")
        print(f"Copied results to s3://{config['buckets']['eval']}/results/")

    print(json.dumps({k: metrics[k] for k in ("escalate_recall", "escalate_precision", "citation_validity")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
