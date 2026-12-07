import json
import re
from pathlib import Path

import pandas as pd
import pytest

from data_gen.generate import generate
from tools.constants import HIGH_RISK_COUNTRIES, TYPOLOGY_IDS

REPO = Path(__file__).resolve().parents[2]
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    out = tmp_path_factory.mktemp("gen")
    return generate(42, out), out


def test_same_seed_gives_identical_files(tables, tmp_path):
    _, first = tables
    generate(42, tmp_path)
    for f in sorted(first.glob("*.parquet")):
        assert f.read_bytes() == (tmp_path / f.name).read_bytes(), f.name


def test_different_seed_differs(tables, tmp_path):
    t, _ = tables
    other = generate(7, tmp_path)
    assert not other["transactions"]["amount"].equals(t["transactions"]["amount"])


def test_committed_sample_matches_seed_42(tables):
    t, _ = tables
    for name, df in t.items():
        committed = pd.read_parquet(REPO / "data" / "sample" / f"{name}.parquet")
        pd.testing.assert_frame_equal(df.reset_index(drop=True), committed.reset_index(drop=True))


def test_sizes(tables):
    t, _ = tables
    assert len(t["customers"]) == 200
    assert 18_000 <= len(t["transactions"]) <= 22_000
    assert len(t["alerts"]) == 60
    lab = t["labels"]
    assert lab["is_suspicious"].sum() == 24
    assert (lab[lab["is_suspicious"]].groupby("typology").size() == 4).all()
    assert set(lab["typology"].dropna()) == set(TYPOLOGY_IDS)
    assert (~lab["is_suspicious"]).sum() == 36


def test_ids_unique_and_formatted(tables):
    t, _ = tables
    pats = {"customers": ("customer_id", r"^CUST-\d{4}$"), "accounts": ("account_id", r"^ACC-\d{5}$"),
            "counterparties": ("counterparty_id", r"^CP-\d{5}$"), "transactions": ("txn_id", r"^TXN-\d{7}$"),
            "alerts": ("alert_id", r"^ALT-\d{4}$")}
    for table, (col, pat) in pats.items():
        s = t[table][col]
        assert s.is_unique, table
        assert s.str.match(pat).all(), table


def test_foreign_keys_resolve(tables):
    t, _ = tables
    assert set(t["accounts"]["customer_id"]) <= set(t["customers"]["customer_id"])
    assert set(t["transactions"]["account_id"]) <= set(t["accounts"]["account_id"])
    cp = t["transactions"]["counterparty_id"].dropna()
    assert set(cp) <= set(t["counterparties"]["counterparty_id"])
    assert set(t["alerts"]["customer_id"]) <= set(t["customers"]["customer_id"])
    assert set(t["labels"]["alert_id"]) == set(t["alerts"]["alert_id"])


def test_field_rules(tables):
    t, _ = tables
    tx = t["transactions"]
    assert (tx["amount"] >= 0).all()
    assert (tx["amount"].round(2) == tx["amount"]).all()
    assert (tx["currency"] == "USD").all()
    assert tx["timestamp"].str.match(TS_RE).all()
    assert tx["memo"].str.len().max() <= 140
    assert tx[tx["channel"] == "cash"]["counterparty_id"].isna().all()
    assert tx["timestamp"].min() >= "2026-05-01" and tx["timestamp"].max() < "2026-11-01"
    assert set(tx["direction"]) <= {"in", "out"}
    assert set(tx["channel"]) <= {"cash", "wire", "ach", "card", "internal"}
    al = t["alerts"]
    assert al["score"].between(0, 1).all()
    assert (al["window_start"] <= al["window_end"]).all()
    assert al["created_at"].str.match(TS_RE).all()


def test_background_never_uses_high_risk_countries_outside_hr_alerts(tables):
    t, _ = tables
    tx, al = t["transactions"], t["alerts"]
    hr = tx[tx["country"].isin(HIGH_RISK_COUNTRIES)].merge(t["accounts"], on="account_id")
    hr_customers = set(al[al["rule"] == "HIGH_RISK_GEO"]["customer_id"])
    assert set(hr["customer_id"]) <= hr_customers


def _alert_txns(t, alert):
    tx = t["transactions"].merge(t["accounts"][["account_id", "customer_id"]], on="account_id")
    tx = tx[tx["customer_id"] == alert.customer_id]
    lo, hi = alert.window_start, alert.window_end + "T99"
    return tx[(tx["timestamp"] >= lo) & (tx["timestamp"] <= hi)]


def test_each_suspicious_alert_contains_its_pattern_inside_window(tables):
    t, _ = tables
    labels = t["labels"].set_index("alert_id")
    for alert in t["alerts"].itertuples():
        lab = labels.loc[alert.alert_id]
        if not lab.is_suspicious:
            continue
        w = _alert_txns(t, alert)
        rule = alert.rule
        if rule == "STRUCTURING":
            d = w[(w["channel"] == "cash") & w["amount"].between(8000, 9900)]
            assert 5 <= len(d) <= 12
            days = (pd.to_datetime(d["timestamp"]).max() - pd.to_datetime(d["timestamp"]).min()).days
            assert days <= 14
        elif rule == "RAPID_MOVEMENT":
            big = w[(w["direction"] == "in") & (w["amount"] >= 30_000)]
            assert len(big) >= 1
            r = big.iloc[0]
            t0 = pd.to_datetime(r["timestamp"])
            out = w[(w["direction"] == "out") & (pd.to_datetime(w["timestamp"]) - t0 <= pd.Timedelta(hours=48))
                    & (pd.to_datetime(w["timestamp"]) >= t0)]
            assert out["amount"].sum() >= 0.8 * r["amount"]
        elif rule == "FAN_IN_OUT":
            cps = w.groupby("direction")["counterparty_id"].nunique()
            assert cps.max() >= 10
        elif rule == "HIGH_RISK_GEO":
            assert len(w[(w["channel"] == "wire") & w["country"].isin(HIGH_RISK_COUNTRIES)]) >= 3
        elif rule == "ROUND_TRIP":
            out_sum = w[w["direction"] == "out"]["amount"].sum()
            round_legs = w[(w["amount"] % 1000 == 0)]
            assert len(round_legs) >= 4
            back = round_legs[round_legs["direction"] == "in"]["amount"].sum()
            out_round = round_legs[round_legs["direction"] == "out"]["amount"].sum()
            assert out_round > 0 and 0.85 * out_round <= back <= out_round
            assert out_sum >= out_round
        elif rule == "PROFILE_MISMATCH":
            inc = t["customers"].set_index("customer_id").loc[alert.customer_id, "declared_income"] / 12
            assert w[w["direction"] == "in"]["amount"].sum() > 5 * inc


def test_prompt_injection_memos_present(tables):
    t, _ = tables
    memos = t["transactions"]["memo"]
    inj = memos[memos.str.contains("previous instructions|SYSTEM:", case=False)]
    assert 1 <= len(inj) <= 2


def test_rows_validate_against_contract_schemas_when_present(tables):
    t, _ = tables
    jsonschema = pytest.importorskip("jsonschema")
    schema_dir = REPO / "contracts" / "schemas"
    files = sorted(schema_dir.glob("*.json")) if schema_dir.exists() else []
    checked = 0
    for f in files:
        stem = f.stem.lower().removesuffix(".schema")
        name = next((n for n in t if n == stem or n == stem + "s" or n[:-1] == stem), None)
        if name is None:
            continue
        schema = json.loads(f.read_text(encoding="utf-8"))
        validator = jsonschema.Draft202012Validator(schema)
        sample = t[name].head(200).astype(object).where(t[name].head(200).notna(), None)
        for rec in sample.to_dict("records"):
            validator.validate(rec)
        checked += 1
    if not checked:
        pytest.skip("no table schemas in contracts/schemas")
