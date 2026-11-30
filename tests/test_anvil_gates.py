"""모루 관문 — 경계값(기준 직전/직후), 순현금 자동 통과, 판정 불가 사유, 금융 트랙 (사양서 §4.3)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from anvil_hammer.anvil.gates import NA, PASS, STATUS_FAIL, STATUS_NA, STATUS_PASS, evaluate
from anvil_hammer.config import load_config

NAN = float("nan")

GOOD = {
    "roe_mean": 0.20,
    "roe_std": 0.01,
    "loss_years": 0.0,
    "net_debt": 100.0,
    "ebitda": 100.0,
    "net_debt_to_ebitda": 1.0,
    "interest_coverage": 10.0,
    "ocf_to_ni": 1.0,
    "owner_earnings": 1e9,
    "share_change": 0.0,
    "pbr": 1.0,
    "div_streak": 5.0,
}


def run(rules, overrides: dict, track="general", why=None):
    rec = {"ticker": "000010", **GOOD, **overrides}
    metrics = pd.DataFrame([rec])
    tracks = pd.Series({"000010": track})
    why_df = pd.DataFrame(why or [], columns=["ticker", "column", "reason"])
    summary, detail = evaluate(metrics, tracks, why_df, rules)
    return summary.iloc[0], detail.set_index("gate")


@pytest.fixture
def rules(project):
    return load_config(project).anvil_rules


def test_all_good_passes(rules):
    s, d = run(rules, {})
    assert s["gate_status"] == STATUS_PASS
    assert (d["result"] == PASS).all()
    assert len(d) == 7  # 일반 트랙 관문 7개


@pytest.mark.parametrize(
    ("column", "at", "just_bad", "gate"),
    [
        ("roe_mean", 0.12, 0.12 - 1e-6, "roe_mean_min"),
        ("loss_years", 0.0, 1.0, "loss_years_max"),
        ("net_debt_to_ebitda", 2.0, 2.0 + 1e-6, "net_debt_to_ebitda_max"),
        ("interest_coverage", 5.0, 5.0 - 1e-6, "interest_coverage_min"),
        ("ocf_to_ni", 0.8, 0.8 - 1e-6, "ocf_to_ni_min"),
        ("share_change", 0.10, 0.10 + 1e-6, "share_dilution_max"),
    ],
)
def test_boundaries_inclusive(rules, column, at, just_bad, gate):
    s, d = run(rules, {column: at})
    assert d.loc[gate, "result"] == PASS, d.loc[gate, "reason"]
    assert s["gate_status"] == STATUS_PASS
    s, d = run(rules, {column: just_bad})
    assert d.loc[gate, "result"] == "fail"
    assert s["gate_status"] == STATUS_FAIL
    assert d.loc[gate, "code"] in s["gates_failed"].split(",")


def test_computed_boundary_roe_passes_despite_float_error(rules):
    roe = float(
        np.mean([0.01, 0.06, 0.09, 0.15, 0.29])
    )  # = 0.12 인데 부동소수로 0.11999999999999997
    assert roe < 0.12
    _, d = run(rules, {"roe_mean": roe})
    assert d.loc["roe_mean_min", "result"] == PASS


def test_owner_earnings_must_be_strictly_positive(rules):
    _, d = run(rules, {"owner_earnings": 0.0})
    assert d.loc["owner_earnings_positive", "result"] == "fail"
    _, d = run(rules, {"owner_earnings": 1.0})
    assert d.loc["owner_earnings_positive", "result"] == PASS


def test_net_cash_auto_passes_f1(rules):
    _, d = run(rules, {"net_debt": -50.0, "net_debt_to_ebitda": NAN, "ebitda": -10.0})
    assert d.loc["net_debt_to_ebitda_max", "result"] == PASS
    assert "순현금" in d.loc["net_debt_to_ebitda_max", "reason"]


def test_net_debt_with_negative_ebitda_fails_f1(rules):
    _, d = run(rules, {"net_debt": 50.0, "ebitda": -10.0, "net_debt_to_ebitda": NAN})
    assert d.loc["net_debt_to_ebitda_max", "result"] == "fail"
    assert "EBITDA ≤ 0" in d.loc["net_debt_to_ebitda_max", "reason"]


def test_missing_metric_is_na_with_reason(rules):
    why = [{"ticker": "000010", "column": "interest_coverage", "reason": "이자비용 결측"}]
    s, d = run(rules, {"interest_coverage": NAN}, why=why)
    assert d.loc["interest_coverage_min", "result"] == NA
    assert "이자비용 결측" in d.loc["interest_coverage_min", "reason"]
    assert s["gate_status"] == STATUS_NA and s["gates_na"] == "F2"


def test_fail_dominates_na(rules):
    s, _ = run(rules, {"interest_coverage": NAN, "roe_mean": 0.01})
    assert s["gate_status"] == STATUS_FAIL
    assert s["gates_failed"] == "Q1" and s["gates_na"] == "F2"


def test_failure_reason_is_readable(rules):
    _, d = run(rules, {"roe_mean": 0.098})
    assert d.loc["roe_mean_min", "reason"] == "평균 ROE 9.8% < 12.0%"


def test_financial_track_gates(rules):
    s, d = run(
        rules, {"roe_mean": 0.08, "roe_std": 0.04, "pbr": 1.5, "div_streak": 3.0}, "financial"
    )
    assert set(d.index) == {
        "fin_roe_mean_min",
        "fin_roe_std_max",
        "fin_pbr_max",
        "fin_dividend_streak_min",
    }
    assert s["gate_status"] == STATUS_PASS
    s, d = run(rules, {"pbr": 1.5 + 1e-6, "div_streak": 2.0}, "financial")
    assert s["gate_status"] == STATUS_FAIL
    assert s["gates_failed"] == "V3,M3"
    # 일반 트랙 지표(이자보상배율 등)가 결측이어도 금융 트랙 판정에는 영향 없음
    s, _ = run(rules, {"interest_coverage": NAN, "ocf_to_ni": NAN}, "financial")
    assert s["gate_status"] == STATUS_PASS


def test_owner_earnings_gate_can_be_disabled(project):
    cfg = load_config(project)
    rules = cfg.anvil_rules.model_copy(
        update={
            "gates": cfg.anvil_rules.gates.model_copy(update={"owner_earnings_positive": False})
        }
    )
    _, d = run(rules, {"owner_earnings": -1.0})
    assert "owner_earnings_positive" not in d.index
    assert not math.isnan(d.loc["roe_mean_min", "threshold"])
