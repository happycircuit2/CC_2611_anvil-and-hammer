"""사이징 (§5.6) — 공식 수기 계산, 한도 잘림, R<1→0, 단계2→0, 같은 테마·전체 합산 상한."""

from __future__ import annotations

import pytest

from anvil_hammer.config import RiskPreset
from anvil_hammer.hammer.sizing import SizingInput, asym_mult, risk_cap, size_all, size_one
from hammer_data import repo_rules

RULES = repo_rules().sizing
BAL = RULES.presets["balanced"]  # base 5%, 가설 8%, 손실 1%, 망치 20%, ±2배 5%, 같은 테마 12%


def x(id_="H1", theme="t1", R=3.0, stage=1, conviction=2, current=100.0, stop=90.0, **kw):
    return SizingInput(
        id_,
        theme,
        kw.get("card_status", "active"),
        kw.get("suggestion", "maintain"),
        conviction,
        R,
        stage,
        current,
        stop,
    )


@pytest.mark.parametrize(
    "R, mult",
    [(None, 0.0), (0.0, 0.0), (0.99, 0.0), (1.0, 1 / 3), (1.5, 0.5), (3.0, 1.0), (9.0, 1.0)],
)
def test_asym_mult(R, mult):
    assert asym_mult(R, 3.0) == pytest.approx(mult)


def test_risk_cap_formula():
    assert risk_cap(0.01, 100.0, 90.0) == pytest.approx(0.01 / 10 * 100)
    assert risk_cap(0.01, 1430.0, 1395.0) == pytest.approx(0.01 / 35 * 1430)
    assert risk_cap(0.01, 100.0, 100.0) == 0.0
    assert risk_cap(0.01, None, 90.0) is None


def test_formula_hand_calculation():
    s = size_one(x(R=1.5, conviction=3, stage=3), BAL, RULES)
    # 0.05 × 1.5 × 0.5 × 0.5
    assert s.raw == pytest.approx(0.05 * 1.5 * 0.5 * 0.5)
    assert s.capped == pytest.approx(0.01875) and s.binding == "formula"


def test_risk_cap_binds():
    s = size_one(x(R=3.0, conviction=3, current=100.0, stop=80.0), BAL, RULES)
    # 공식 0.075 vs risk_cap 0.01/20×100 = 0.05 vs 가설 상한 0.08
    assert s.capped == pytest.approx(0.05) and s.binding == "risk_cap"


def test_per_thesis_cap_truncates():
    big = RiskPreset(
        base=0.10,
        per_thesis_cap=0.08,
        loss_per_thesis=0.05,
        hammer_total_cap=0.5,
        leveraged_cap=0.0,
        correlated_cap=0.5,
    )
    s = size_one(x(R=3.0, conviction=3), big, RULES)  # 공식 0.15
    assert s.raw == pytest.approx(0.15)
    assert s.capped == pytest.approx(0.08) and s.binding == "per_thesis_cap"


def test_r_below_one_is_zero_and_stage_two_is_zero():
    s = size_one(x(R=0.99), BAL, RULES)
    assert s.capped == 0 and any("비대칭 조건 미충족" in r for r in s.reasons)
    s = size_one(x(stage=2), BAL, RULES)
    assert s.capped == 0 and any("신규 제안 비중 0" in r for r in s.reasons)


def test_unknown_stage_uses_multiplier_one_with_note():
    s = size_one(x(stage=None), BAL, RULES)
    assert s.stage_mult == 1.0 and s.capped == pytest.approx(0.05)
    assert any("단계 미확인" in r for r in s.reasons)


@pytest.mark.parametrize(
    "kw, reason",
    [
        ({"card_status": "draft"}, "draft"),
        ({"card_status": "closed"}, "closed"),
        ({"suggestion": "exit-review"}, "exit-review"),
        ({"suggestion": "close"}, "close"),
        ({"conviction": 0}, "확신도 0"),
        ({"current": None}, "현재값 결측"),
    ],
)
def test_zero_weight_cases(kw, reason):
    conv = kw.pop("conviction", 2)
    cur = kw.pop("current", 100.0)
    s = size_one(x(conviction=conv, current=cur, **kw), BAL, RULES)
    assert s.capped == 0 and any(reason in r for r in s.reasons)


def test_same_theme_cap_scales_proportionally():
    rows, summary = size_all([x("A", "fx"), x("B", "fx"), x("C", "fx", R=1.5)], BAL, RULES)
    w = {r.id: r.weight for r in rows}
    pre = 0.05 + 0.05 + 0.025  # 0.125 > 0.12
    k = 0.12 / pre
    assert w == pytest.approx({"A": 0.05 * k, "B": 0.05 * k, "C": 0.025 * k}, abs=1e-6)
    assert summary["by_theme"]["fx"] == pytest.approx(0.12, abs=1e-6)
    assert summary["theme_scaled"] == ["fx"]
    assert all(r.binding == "correlated_cap" for r in rows)


def test_total_cap_scales_after_theme_cap():
    inputs = [x(f"H{i}", f"t{i}") for i in range(5)]  # 5 × 0.05 = 0.25 > 0.20
    rows, summary = size_all(inputs, BAL, RULES)
    assert [r.weight for r in rows] == pytest.approx([0.04] * 5)
    assert summary["total_weight"] == pytest.approx(0.20)
    assert summary["pre_cap_total"] == pytest.approx(0.25)
    assert all(r.binding == "hammer_total_cap" for r in rows)


def test_within_caps_unchanged_and_sorted():
    rows, summary = size_all([x("B", "t2"), x("A", "t1", R=1.5)], BAL, RULES)
    assert [r.id for r in rows] == ["A", "B"]
    assert [r.weight for r in rows] == pytest.approx([0.025, 0.05])
    assert summary["total_scale"] == 1.0 and summary["leveraged_cap"] == 0.05


def test_hammer_disabled_gives_zero():
    rows, summary = size_all([x("A")], BAL, RULES, enabled=False)
    assert rows[0].weight == 0 and rows[0].binding == "hammer_disabled"
    assert summary["hammer_total_cap"] == 0.0 and summary["total_weight"] == 0.0


def test_conservative_preset_limits():
    cons = RULES.presets["conservative"]
    rows, summary = size_all([x("A", conviction=3)], cons, RULES)
    assert rows[0].weight == pytest.approx(0.045)  # 0.03 × 1.5 (< 가설 상한 5%)
    assert summary["leveraged_cap"] == 0.0


def test_non_positive_reference_uses_per_thesis_cap_not_missing():
    s = size_one(x(current=-0.5, stop=-1.0), BAL, RULES)
    assert s.risk_cap is None and s.binding == "formula" and s.capped == pytest.approx(0.05)
    assert any("risk_cap 계산 불가" in r for r in s.reasons)
    assert not any("결측" in r for r in s.reasons)


def test_rounded_total_never_exceeds_cap():
    inputs = [x(f"H{i}", f"t{i}", conviction=3) for i in range(3)]  # 3 × 0.075 → 0.2/0.225 축소
    rows, summary = size_all(inputs, BAL, RULES)
    assert summary["total_weight"] <= BAL.hammer_total_cap
    assert sum(r.weight for r in rows) <= BAL.hammer_total_cap
    assert rows[0].weight == 0.066666


def test_asym_divisor_override():
    rows, summary = size_all([x(R=2.0)], BAL, RULES, asym_divisor=2.0)
    assert rows[0].asym_mult == 1.0 and summary["asym_divisor"] == 2.0
    rows, _ = size_all([x(R=2.0)], BAL, RULES)
    assert rows[0].asym_mult == pytest.approx(2 / 3)
