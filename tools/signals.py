"""The eight AML signals. Each function takes the alert context and returns a signal dict or None.

A signal is emitted only when its value reaches its threshold. Descriptions are factual, one sentence
and never contain the customer's name. record_ids point at the supporting transactions.
"""
from __future__ import annotations

from datetime import timedelta

import pandas as pd

from tools import constants as C


class Context:
    """Everything a signal needs for one alert."""

    def __init__(self, customer: dict, all_txns: pd.DataFrame, window_start: str, window_end: str,
                 lookback_days: int):
        self.customer = customer
        self.window_start = pd.Timestamp(window_start, tz="UTC")
        self.window_end = pd.Timestamp(window_end, tz="UTC") + pd.Timedelta(days=1)  # exclusive
        self.window_days = max((self.window_end - self.window_start).days, 1)
        self.lookback_days = lookback_days
        mine = all_txns[all_txns["customer_id"] == customer["customer_id"]]
        self.window = mine[(mine["ts"] >= self.window_start) & (mine["ts"] < self.window_end)].sort_values(["ts", "txn_id"])
        base_start = self.window_start - pd.Timedelta(days=lookback_days)
        data_start = all_txns["ts"].min().normalize()
        self.baseline_start = max(base_start, data_start)
        self.baseline = mine[(mine["ts"] >= self.baseline_start) & (mine["ts"] < self.window_start)]


def _money(x: float) -> str:
    return f"{x:,.2f}"


def _signal(name, value, threshold, description, ids, severity=None, high_factor=2.0):
    value = round(float(value), 2)
    if severity is None:
        severity = "high" if value >= threshold * high_factor else "medium" if value >= threshold * 1.5 else "low"
    return {
        "signal": name,
        "severity": severity,
        "value": value,
        "threshold": float(threshold),
        "description": description,
        "record_ids": list(ids)[: C.MAX_RECORD_IDS],
    }


def sub_threshold_cash(ctx: Context):
    d = ctx.window[(ctx.window["channel"] == "cash") & (ctx.window["direction"] == "in")
                   & (ctx.window["amount"] >= C.SUB_THRESHOLD_CASH_MIN)
                   & (ctx.window["amount"] <= C.SUB_THRESHOLD_CASH_MAX)]
    if len(d) < C.SUB_THRESHOLD_CASH_COUNT:
        return None
    rows = list(d.itertuples())
    best: list = []
    lo = 0
    span = pd.Timedelta(days=C.SUB_THRESHOLD_CASH_DAYS)
    for hi in range(len(rows)):
        while rows[hi].ts - rows[lo].ts > span:
            lo += 1
        if hi - lo + 1 > len(best):
            best = rows[lo:hi + 1]
    if len(best) < C.SUB_THRESHOLD_CASH_COUNT:
        return None
    total = sum(r.amount for r in best)
    days = (best[-1].ts - best[0].ts).days + 1
    desc = (f"{len(best)} cash deposits between {_money(min(r.amount for r in best))} and "
            f"{_money(max(r.amount for r in best))} USD within {days} days, each under the "
            f"{_money(C.CASH_REPORTING_THRESHOLD)} USD threshold, totalling {_money(total)} USD.")
    return _signal("sub_threshold_cash", len(best), C.SUB_THRESHOLD_CASH_COUNT, desc, [r.txn_id for r in best])


def round_amounts(ctx: Context):
    w = ctx.window
    cents = (w["amount"] * 100).round().astype("int64")
    d = w[(w["amount"] >= C.ROUND_AMOUNT_MIN) & (cents % (C.ROUND_AMOUNT_UNIT * 100) == 0)]
    if len(d) < C.ROUND_AMOUNTS_COUNT:
        return None
    desc = (f"{len(d)} transactions in whole multiples of {C.ROUND_AMOUNT_UNIT:,} USD, "
            f"totalling {_money(d['amount'].sum())} USD.")
    return _signal("round_amounts", len(d), C.ROUND_AMOUNTS_COUNT, desc, d["txn_id"].tolist())


def velocity_spike(ctx: Context):
    baseline_days = (ctx.window_start - ctx.baseline_start).days
    if baseline_days < C.VELOCITY_MIN_BASELINE_DAYS or ctx.window.empty:
        return None
    window_daily = ctx.window["amount"].sum() / ctx.window_days
    base_daily = max(ctx.baseline["amount"].sum() / baseline_days, C.VELOCITY_BASELINE_FLOOR)
    ratio = window_daily / base_daily
    if ratio < C.VELOCITY_RATIO:
        return None
    top = ctx.window.nlargest(5, "amount")["txn_id"].tolist()
    desc = (f"Average daily volume in the window was {_money(window_daily)} USD, "
            f"{ratio:.1f} times the {_money(base_daily)} USD per day of the prior {baseline_days} days.")
    return _signal("velocity_spike", ratio, C.VELOCITY_RATIO, desc, top)


def pass_through(ctx: Context):
    w = ctx.window
    movers = ("wire", "ach")
    ins = w[(w["direction"] == "in") & (w["channel"].isin(movers)) & (w["amount"] >= C.PASS_THROUGH_MIN_AMOUNT)]
    outs = w[(w["direction"] == "out") & (w["channel"].isin(movers))]
    if ins.empty or outs.empty:
        return None
    remaining = {r.txn_id: r.amount for r in outs.itertuples()}
    out_rows = list(outs.itertuples())
    horizon = pd.Timedelta(hours=C.PASS_THROUGH_HOURS)
    best_ratio, best_ids = 0.0, []
    for r in ins.itertuples():
        need, got, ids = r.amount, 0.0, [r.txn_id]
        for o in out_rows:
            if o.ts < r.ts or o.ts - r.ts > horizon or remaining[o.txn_id] <= 0:
                continue
            take = min(remaining[o.txn_id], need - got)
            if take <= 0:
                break
            remaining[o.txn_id] -= take
            got += take
            ids.append(o.txn_id)
        ratio = got / need
        if ratio > best_ratio:
            best_ratio, best_ids = ratio, ids
    if best_ratio < C.PASS_THROUGH_RATIO:
        return None
    desc = (f"{best_ratio * 100:.0f}% of an inbound credit was sent out again within "
            f"{C.PASS_THROUGH_HOURS} hours across {len(best_ids) - 1} outbound payment(s).")
    sev = "high" if best_ratio >= 0.95 else "medium"
    return _signal("pass_through", best_ratio, C.PASS_THROUGH_RATIO, desc, best_ids, severity=sev)


def _fan(ctx: Context, direction: str, threshold: int, name: str):
    d = ctx.window[(ctx.window["direction"] == direction) & ctx.window["counterparty_id"].notna()]
    n = d["counterparty_id"].nunique()
    if n < threshold:
        return None
    word = "received funds from" if direction == "in" else "sent funds to"
    desc = f"The account {word} {n} different counterparties in the window, totalling {_money(d['amount'].sum())} USD."
    return _signal(name, n, threshold, desc, d["txn_id"].tolist())


def fan_in(ctx: Context):
    return _fan(ctx, "in", C.FAN_IN_COUNT, "fan_in")


def fan_out(ctx: Context):
    return _fan(ctx, "out", C.FAN_OUT_COUNT, "fan_out")


def high_risk_country(ctx: Context):
    w = ctx.window
    d = w[(w["channel"] == "wire") & (w["country"].isin(C.HIGH_RISK_COUNTRIES))]
    if len(d) < C.HIGH_RISK_COUNTRY_COUNT:
        return None
    countries = ", ".join(sorted(d["country"].unique()))
    desc = (f"{len(d)} wire transfers totalling {_money(d['amount'].sum())} USD involved "
            f"high-risk countries ({countries}).")
    return _signal("high_risk_country", len(d), C.HIGH_RISK_COUNTRY_COUNT, desc, d["txn_id"].tolist())


def income_mismatch(ctx: Context):
    income = float(ctx.customer.get("declared_income") or 0)
    if income <= 0:
        return None
    monthly = income / 12.0
    inbound = ctx.window[ctx.window["direction"] == "in"]
    ratio = inbound["amount"].sum() / monthly
    if ratio < C.INCOME_MISMATCH_RATIO:
        return None
    top = inbound.nlargest(10, "amount")["txn_id"].tolist()
    desc = (f"Inbound turnover of {_money(inbound['amount'].sum())} USD in the window is {ratio:.1f} times "
            f"the monthly declared income of {_money(monthly)} USD.")
    return _signal("income_mismatch", ratio, C.INCOME_MISMATCH_RATIO, desc, top)


ALL_SIGNALS = (sub_threshold_cash, round_amounts, velocity_spike, pass_through, fan_in, fan_out,
               high_risk_country, income_mismatch)


def compute_all(ctx: Context) -> list[dict]:
    return [s for s in (fn(ctx) for fn in ALL_SIGNALS) if s is not None]
