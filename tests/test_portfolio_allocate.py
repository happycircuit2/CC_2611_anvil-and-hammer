"""포트폴리오 배분 (§6.1) — 현금·망치·모루 순서, 종목·업종 상한, 최소 종목 수, 감액, 회전율 억제."""

from __future__ import annotations

import pandas as pd
import pytest

from anvil_hammer.config import load_config
from anvil_hammer.portfolio.allocate import UNKNOWN_SECTOR, allocate, fill_with_caps
from conftest import REPO

CFG = load_config(REPO)


def cands(rows):
    base = {
        "market": "KOSPI", "qualitative_status": "완료", "qualitative_complete": True,
        "sell_trigger_count": 0,
    }  # fmt: skip
    return pd.DataFrame([{**base, **r} for r in rows])


def row(i, sector, score=60.0, mos=0.2, **kw):
    return {
        "rank": i, "ticker": f"{i:06d}", "name": f"종목{i}", "industry": sector,
        "anvil_score": score, "margin_of_safety": mos, **kw,
    }  # fmt: skip


def hammer(label="Neutral", weight=0.0):
    return {"regime": {"label": label, "label_for_allocation": label}, "proposed_weight": weight}


def test_cash_and_hammer_then_anvil_budget():
    df = cands([row(i, f"업종{i}") for i in range(1, 13)])
    for label, cash in (("Risk-On", 0.05), ("Neutral", 0.10), ("Risk-Off", 0.20)):
        a = allocate(df, hammer(label, 0.08), CFG, set())
        assert a.cash_target == cash and a.hammer_weight == 0.08
        assert a.anvil_budget == pytest.approx(1 - cash - 0.08)
        assert a.anvil_weight + a.hammer_weight + a.cash_weight == pytest.approx(1.0)


def test_hammer_is_clipped_to_leave_cash():
    a = allocate(cands([row(1, "A")]), hammer("Risk-Off", 0.95), CFG, set())
    assert a.hammer_weight == pytest.approx(0.80)
    assert any("줄임" in n for n in a.notes)


def test_missing_regime_uses_neutral():
    a = allocate(
        cands([row(1, "A")]), {"regime": {"label": None, "label_for_allocation": None}}, CFG, set()
    )
    assert a.cash_target == 0.10 and any("판정 불가" in n for n in a.notes)


def test_stock_and_sector_caps_hold():
    rows = [row(1, "반도체", 90, 0.5), row(2, "반도체", 80, 0.5), row(3, "반도체", 70, 0.5)]
    rows += [row(i, f"업종{i}", 40, 0.1) for i in range(4, 14)]
    a = allocate(cands(rows), hammer("Neutral"), CFG, set())
    assert all(p.weight <= 0.15 + 1e-9 for p in a.positions)
    assert a.sector_weights["반도체"] <= 0.30 + 1e-9
    assert a.anvil_weight + a.unallocated == pytest.approx(a.anvil_budget)
    top = next(p for p in a.positions if p.ticker == "000001")
    assert top.binding in ("종목 상한", "업종 상한")


def test_unallocated_goes_to_cash_when_caps_bind():
    a = allocate(cands([row(i, "같은업종") for i in range(1, 9)]), hammer("Neutral"), CFG, set())
    assert a.sector_weights["같은업종"] == pytest.approx(0.30)
    assert a.cash_weight == pytest.approx(1 - 0.30)
    assert a.unallocated == pytest.approx(a.anvil_budget - 0.30)


def test_unknown_sector_shares_one_bucket():
    a = allocate(cands([row(i, None) for i in range(1, 9)]), hammer("Neutral"), CFG, set())
    assert set(a.sector_weights) == {UNKNOWN_SECTOR}
    assert a.sector_weights[UNKNOWN_SECTOR] <= 0.30 + 1e-9
    assert any("업종 미상" in n for n in a.notes)


def test_filters_negative_mos_missing_and_sell_trigger():
    df = cands(
        [
            row(1, "A"), row(2, "B", mos=-0.01), row(3, "C", mos=None),
            row(4, "D", sell_trigger_count=1), row(5, "E", score=None), row(6, "F", mos=0.0),
        ]
    )  # fmt: skip
    a = allocate(df, hammer(), CFG, set())
    kept = {p.ticker for p in a.positions}
    assert kept == {"000001", "000006"}  # 안전마진 0 은 경계값 포함
    reasons = {e["ticker"]: e["reason"] for e in a.excluded}
    assert "< 0" in reasons["000002"] and "결측" in reasons["000003"]
    assert "매도 조건" in reasons["000004"] and "AnvilScore" in reasons["000005"]
    assert not a.min_holdings_met and any("최소 종목 수" in n for n in a.notes)


def test_unreviewed_qualitative_is_haircut_not_excluded():
    df = cands(
        [row(1, "A", 30, 0.2), row(2, "B", 30, 0.2, qualitative_status="정성 검토 미완료", qualitative_complete=False)]
        + [row(i, f"업종{i}", 30, 0.1) for i in range(3, 12)]
    )  # fmt: skip
    a = allocate(df, hammer(), CFG, set())
    w = {p.ticker: p for p in a.positions}
    assert w["000002"].haircut and not w["000001"].haircut
    assert w["000002"].weight == pytest.approx(w["000001"].weight * 0.5)


def test_llm_judged_qualitative_has_smaller_haircut():
    """사람 미검토 LLM 판정은 25%, 미완료는 50% 감액 (ADR-0009)."""
    df = cands(
        [row(1, "A", 30, 0.2),
         row(2, "B", 30, 0.2, qualitative_status="LLM 판정", qualitative_complete=True),
         row(3, "C", 30, 0.2, qualitative_status="정성 검토 미완료", qualitative_complete=False)]
        + [row(i, f"업종{i}", 30, 0.1) for i in range(4, 12)]
    )  # fmt: skip
    a = allocate(df, hammer(), CFG, set())
    w = {p.ticker: p for p in a.positions}
    assert CFG.settings.anvil.llm_qualitative_haircut == 0.25
    assert w["000002"].haircut and not w["000001"].haircut
    assert w["000002"].weight == pytest.approx(w["000001"].weight * 0.75)
    assert w["000003"].weight == pytest.approx(w["000001"].weight * 0.5)


def test_min_holdings_fills_beyond_top_n():
    cfg = load_config(REPO, **{})
    rows = [row(i, f"업종{i}", 60 - i, 0.2) for i in range(1, 31)]
    a = allocate(cands(rows), hammer(), cfg, set())
    assert len(a.positions) == 20  # top_n
    few = cands([row(i, f"업종{i}") for i in (1, 25, 26, 27, 28, 29, 30, 31, 32)])
    b = allocate(few, hammer(), cfg, set())
    assert len(b.positions) >= 8  # 순위 밖이어도 최소 8종목까지 채운다
    assert b.min_holdings_met


def test_rotation_suppression_keeps_held_within_1_5x_top_n():
    rows = [row(i, f"업종{i}", 70 - i, 0.2) for i in range(1, 41)]
    held = {"000025", "000031"}  # 25위(≤30) 유지, 31위(>30) 제외
    a = allocate(cands(rows), hammer(), CFG, held)
    kept = {p.ticker: p for p in a.positions}
    assert "000025" in kept and kept["000025"].retained
    assert "000031" not in kept and "000021" not in kept


def test_empty_candidates_all_cash():
    a = allocate(pd.DataFrame(), hammer("Neutral", 0.05), CFG, set())
    assert a.positions == [] and a.cash_weight == pytest.approx(0.95)
    b = allocate(None, hammer(), CFG, set())
    assert b.positions == []


def test_deterministic():
    df = cands([row(i, f"업종{i % 5}", 50 + i % 7, 0.1 + i % 3 / 10) for i in range(1, 25)])
    one = [
        (p.ticker, p.weight) for p in allocate(df, hammer("Risk-On", 0.05), CFG, set()).positions
    ]
    two = [
        (p.ticker, p.weight)
        for p in allocate(df.copy(), hammer("Risk-On", 0.05), CFG, set()).positions
    ]
    assert one == two


def test_fill_with_caps_water_filling():
    raw = {"a": 10.0, "b": 1.0, "c": 1.0, "d": 1.0}
    sec = {"a": "X", "b": "Y", "c": "Z", "d": "W"}
    w, binding, un = fill_with_caps(raw, sec, 0.65, 0.15, 0.30)
    assert w["a"] == pytest.approx(0.15) and binding["a"] == "종목 상한"
    assert sum(w.values()) + un == pytest.approx(0.65)
    assert un == pytest.approx(0.65 - 0.15 * 4)  # 4종목 × 15% = 60% 가 한계 → 5%p 미배정
