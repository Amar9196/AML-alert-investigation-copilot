import json

import pandas as pd
import pytest

from eval import run_eval

LABELS = pd.DataFrame([
    {"alert_id": "ALT-0001", "is_suspicious": True, "typology": "TYP-STRUCTURING"},
    {"alert_id": "ALT-0002", "is_suspicious": False, "typology": None},
])


@pytest.fixture
def harness(monkeypatch, tmp_path):
    """Run main() with a tiny label set and a fake agent run; capture the config it received."""
    seen = {}

    def fake_run(config, alert_ids, labels):
        seen["config"] = dict(config)
        res = {"recommendation": "ESCALATE", "confidence": 0.9, "needs_review": False,
               "evidence_ids": ["MEDIA-0001"],
               "narrative": [{"sentence": "s", "citations": ["MEDIA-0001"]}],
               "validation": {"passed": True, "retries": 0, "fallback": False, "errors": []}}
        return [{"alert_id": a, "is_suspicious": bool(labels.set_index("alert_id").loc[a, "is_suspicious"]),
                 "typology": None, "result": res, "latency_s": 0.01} for a in alert_ids]

    monkeypatch.setattr(run_eval, "load_labels", lambda config: LABELS)
    monkeypatch.setattr(run_eval, "run", fake_run)
    return seen, tmp_path


def _report(out_dir):
    files = sorted(out_dir.glob("*.json"))
    assert len(files) == 1
    return files[0], json.loads(files[0].read_text())


def test_defaults_reproduce_v1_baseline(harness):
    seen, tmp = harness
    assert run_eval.main(["--out-dir", str(tmp / "out"), "--audit-dir", str(tmp / "audit")]) == 0
    assert seen["config"]["prompt_version"] == "v1"
    assert seen["config"]["media_screening"] is False
    path, report = _report(tmp / "out")
    assert path.name.endswith("_mock.json")
    assert report["prompt_version"] == "v1" and report["media_screening"] is False


def test_flags_set_config_and_suffix_file(harness):
    seen, tmp = harness
    run_eval.main(["--prompt-version", "v2", "--media", "on",
                   "--out-dir", str(tmp / "out"), "--audit-dir", str(tmp / "audit")])
    assert seen["config"]["prompt_version"] == "v2"
    assert seen["config"]["media_screening"] is True
    assert seen["config"]["audit_dir"] == str(tmp / "audit")
    path, report = _report(tmp / "out")
    assert path.name.endswith("_mock_v2.json")
    assert report["prompt_version"] == "v2" and report["media_screening"] is True
    assert "Prompt version: v2" in path.with_suffix(".md").read_text(encoding="utf-8")


def test_result_stem():
    assert run_eval.result_stem("R", "mock", "v1") == "R_mock"
    assert run_eval.result_stem("R", "gemini", "v2") == "R_gemini_v2"


def test_known_ids_include_media_articles(harness):
    seen, tmp = harness
    config = run_eval.load_config()
    ids = run_eval.known_record_ids(config)
    assert {"MEDIA-0001", "MEDIA-0010"} <= ids
    run_eval.main(["--media", "on", "--out-dir", str(tmp / "out"), "--audit-dir", str(tmp / "audit")])
    _, report = _report(tmp / "out")
    assert report["metrics"]["citation_validity"] == 1.0
