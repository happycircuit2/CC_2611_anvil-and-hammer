"""모루 점수 — 백분위·방향·업종 중립·그룹 가중 합산 (사양서 §4.4)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import anvil_data as D
from anvil_hammer.anvil.scoring import METRIC_SPECS, check_groups, percentile, score
from anvil_hammer.anvil.stage import screen
from anvil_hammer.config import load_config
from anvil_hammer.errors import ConfigError


def test_percentile_midrank_and_direction():
    s = pd.Series([10.0, 20.0, 30.0, np.nan])
    up = percentile(s, True)
    assert up.iloc[:3].tolist() == pytest.approx([100 / 6, 50.0, 500 / 6])
    assert np.isnan(up.iloc[3])
    down = percentile(s, False)
    assert down.iloc[:3].tolist() == pytest.approx([500 / 6, 50.0, 100 / 6])
    ties = percentile(pd.Series([1.0, 1.0]), True)
    assert ties.tolist() == [50.0, 50.0]


def test_every_spec_declares_direction():
    lower = {s.column for s in METRIC_SPECS if not s.higher_is_better}
    assert lower == {
        "roe_std",
        "loss_years",
        "gpm_std",
        "capex_to_sales",
        "capex_to_dep",
        "net_debt_to_ebitda",
        "share_change",
        "ev_ebit",
        "pbr",
    }


def test_unknown_metric_code_is_config_error(project):
    rules = load_config(project).anvil_rules
    bad = rules.model_copy(update={"metric_groups": {**rules.metric_groups, "value": ["V9"]}})
    with pytest.raises(ConfigError):
        check_groups(bad)


def _frame(n: int, industry=None):
    rng = np.arange(n, dtype=float)
    cols = {s.column: rng for s in METRIC_SPECS}
    df = pd.DataFrame({"ticker": [f"{i:06d}" for i in range(n)], **cols})
    df["track"] = "general"
    df["industry"] = industry if industry is not None else None
    return df


def test_anvil_score_is_weighted_group_sum(project):
    rules = load_config(project).anvil_rules
    df = _frame(5)
    passed = pd.Series(True, index=df["ticker"])
    out, _ = score(df, passed, rules, sector_neutral=False)
    w = rules.weights.model_dump()
    for _, r in out.iterrows():
        expected = sum(w[g] * r[f"score_{g}"] for g in w)
        assert r["anvil_score"] == pytest.approx(expected)


def test_score_only_for_gate_passers(project):
    rules = load_config(project).anvil_rules
    df = _frame(3)
    passed = pd.Series([True, False, True], index=df["ticker"])
    out, _ = score(df, passed, rules, sector_neutral=False)
    assert np.isnan(out.loc[1, "anvil_score"]) and not np.isnan(out.loc[0, "anvil_score"])
    assert not np.isnan(out.loc[1, "score_quality"])  # 백분위 모집단에는 포함


def test_missing_group_gets_neutral_and_note(project):
    rules = load_config(project).anvil_rules
    df = _frame(3)
    for c in ("net_debt_to_ebitda", "interest_coverage"):
        df.loc[0, c] = np.nan
    out, _ = score(df, pd.Series(True, index=df["ticker"]), rules, sector_neutral=False)
    assert out.loc[0, "score_safety"] == 50.0
    assert "safety" in out.loc[0, "score_note"]


def test_sector_neutral_falls_back_when_group_small(project):
    rules = load_config(project).anvil_rules  # sector_min_group 5
    df = _frame(7)
    df["industry"] = ["A"] * 5 + ["B"] * 2
    out, info = score(df, pd.Series(True, index=df["ticker"]), rules, sector_neutral=True)
    assert out["peer_group"].tolist() == ["general|A"] * 5 + ["general"] * 2
    assert info["sector_neutral_effective"]
    # A 업종 안에서는 0..4 → 최고값 index 4 가 90 백분위 (roe_mean 높을수록 좋음)
    assert out.loc[4, "pct_roe_mean"] == pytest.approx(90.0)
    # B 업종 2종목은 트랙 전체(7종목) 기준
    assert out.loc[6, "pct_roe_mean"] == pytest.approx(100 * 6.5 / 7)


def test_fixture_financial_track_renormalizes(project):
    res = screen(D.all_data(), D.ASOF, load_config(project), {})
    bank = res.full.set_index("ticker").loc["300000"]
    assert np.isnan(bank["score_cash"]) and np.isnan(bank["score_safety"])
    w = load_config(project).anvil_rules.weights
    groups = {"quality": w.quality, "steward": w.steward, "value": w.value}
    expected = sum(wt * bank[f"score_{g}"] for g, wt in groups.items()) / sum(groups.values())
    assert bank["anvil_score"] == pytest.approx(expected)
