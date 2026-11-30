"""가설 카드 평가 (§5.5) — R(long/short), 상태 제안 우선순위, 경과·손익, review_log, 초안."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest
import yaml

from anvil_hammer.config import ReviewLogEntry, ThesisCard
from anvil_hammer.errors import ConfigError
from anvil_hammer.hammer import theses as th
from anvil_hammer.hammer.indicators import IndicatorRow, MacroPanel
from anvil_hammer.hammer.reflexivity import StageEstimate
from anvil_hammer.hammer.rules import RuleSyntaxError
from hammer_data import ASOF, bdays, macro_frame, repo_rules, series

RULES = repo_rules()


def card(**kw) -> ThesisCard:
    data = {
        "id": "H-T1",
        "title": "t",
        "created": ASOF - timedelta(weeks=4),
        "status": "active",
        "direction": "long",
        "theme": "usdkrw",
        "hypothesis": "h",
        "falsification": [{"metric": "usdkrw", "rule": "close < 1350 for 5 days"}],
        "entry_ref": 1430,
        "target": 1520,
        "stop": 1395,
        "conviction": 2,
        "max_holding_weeks": 26,
    }
    data.update(kw)
    return ThesisCard.model_validate(data)


def usd_panel(last: float, n: int = 300) -> MacroPanel:
    vals = np.full(n, 1420.0)
    vals[-1] = last
    return MacroPanel(macro_frame({"usdkrw": series(bdays(n), vals)}), ASOF, RULES, 10, 1.0)


def evaluate(c, p):
    return th.evaluate_card(c, p, RULES.stages, ASOF, 8)


# --------------------------------------------------------------------------- R
@pytest.mark.parametrize(
    "direction, current, target, stop, R, stop_hit, target_hit",
    [
        ("long", 1430, 1520, 1395, 90 / 35, False, False),
        ("long", 1500, 1520, 1395, 20 / 105, False, False),
        ("long", 1395, 1520, 1395, None, True, False),  # 손절선 정확히 도달
        ("long", 1380, 1520, 1395, None, True, False),
        ("long", 1520, 1520, 1395, 0.0, False, True),  # 목표 정확히 도달
        ("short", 100, 80, 110, 2.0, False, False),  # (100−80)/(110−100)
        ("short", 105, 80, 110, 5.0, False, False),
        ("short", 112, 80, 110, None, True, False),
        ("short", 78, 80, 110, 0.0, False, True),
        ("long", None, 1520, 1395, None, None, None),
    ],
)
def test_compute_r(direction, current, target, stop, R, stop_hit, target_hit):
    got = th.compute_r(direction, current, target, stop)
    assert got[1:] == (stop_hit, target_hit)
    assert got[0] == (None if R is None else pytest.approx(R))


def test_short_sign_reversal_equals_generic_formula():
    # short: reward = current − target, risk = stop − current → (target − current)/(current − stop) 와 같다
    for cur in (85.0, 95.0, 108.0):
        assert th.compute_r("short", cur, 80, 110)[0] == pytest.approx((80 - cur) / (cur - 110))


# --------------------------------------------------------------------------- 평가·상태 제안
def test_maintain_with_hand_calculated_values():
    ev = evaluate(card(), usd_panel(1450))
    assert ev.ref_metric == "usdkrw" and ev.ref_source == "theme"
    assert ev.current == 1450
    assert pytest.approx((1520 - 1450) / (1450 - 1395)) == ev.R
    assert ev.pnl == pytest.approx(1450 / 1430 - 1)
    assert ev.falsified is False
    assert ev.elapsed_weeks == 4.0
    assert ev.suggestion == "maintain"


def test_short_pnl_and_holding_cap():
    c = card(
        direction="short",
        entry_ref=1430,
        target=1300,
        stop=1480,
        created=ASOF - timedelta(weeks=10),
        falsification=[{"metric": "usdkrw", "rule": "close > 1500"}],
    )
    ev = evaluate(c, usd_panel(1400))
    assert ev.pnl == pytest.approx(-(1400 / 1430 - 1))
    assert ev.max_weeks == 8  # 인버스(일일 재조정) → min(26, 8)
    assert ev.over_holding and ev.suggestion == "exit-review"
    assert any("8주로 단축" in n for n in ev.notes)


def test_falsified_rule_triggers_exit_review():
    vals = np.full(300, 1420.0)
    vals[-5:] = 1349.0
    p = MacroPanel(macro_frame({"usdkrw": series(bdays(300), vals)}), ASOF, RULES, 10, 1.0)
    ev = evaluate(card(stop=1300, entry_ref=1400), p)
    assert ev.falsified is True and ev.suggestion == "exit-review"
    assert "반증 조건 충족" in ev.reasons[0]


def test_stop_hit_exit_review_and_target_close():
    assert evaluate(card(), usd_panel(1390)).suggestion == "exit-review"
    ev = evaluate(card(), usd_panel(1530))
    assert ev.target_hit and ev.suggestion == "close"


def test_exit_review_has_priority_over_target():
    c = card(created=ASOF - timedelta(weeks=30))
    assert evaluate(c, usd_panel(1530)).suggestion == "exit-review"


def test_closed_card_is_close():
    assert evaluate(card(status="closed"), usd_panel(1450)).suggestion == "close"


def test_reduce_for_stage_two_and_low_R(monkeypatch):
    stage2 = StageEstimate("usdkrw", 1, 2, "low")
    monkeypatch.setattr(th, "estimate_stage", lambda *a, **k: stage2)
    ev = evaluate(card(), usd_panel(1450))
    assert ev.suggestion == "reduce" and "단계 2" in ev.reasons[0]
    monkeypatch.undo()
    ev = evaluate(card(), usd_panel(1500))  # R = 20/105 < 1
    assert ev.suggestion == "reduce" and "R 0.19" in ev.reasons[0]


def test_unknown_rule_evaluation_is_dash_not_false():
    c = card(falsification=[{"metric": "dxy", "rule": "close > 200"}])
    ev = evaluate(c, usd_panel(1450))
    assert ev.falsified is None and ev.suggestion == "maintain"
    assert any("평가 불가" in n for n in ev.notes)


# --------------------------------------------------------------------------- 기준 지표
def test_ref_metric_resolution_order():
    p = usd_panel(1450)
    known = p.known_ids()
    c = card(ref_metric="dxy")
    assert th.resolve_ref_metric(c, th.parse_card_rules(c), known) == ("dxy", "ref_metric")
    c = card(theme="fx_theme")
    assert th.resolve_ref_metric(c, th.parse_card_rules(c), known) == ("usdkrw", "falsification")
    c = card(theme="fx_theme", falsification=[{"metric": "usdkrw", "rule": "z > 3"}])
    assert th.resolve_ref_metric(c, th.parse_card_rules(c), known) == (None, "")
    ev = evaluate(c, p)
    assert ev.R is None and ev.pnl is None and "ref_metric 지정 필요" in ev.notes[0]


def test_unknown_metric_and_bad_rule_are_config_errors():
    with pytest.raises(ConfigError, match="알 수 없는 지표"):
        evaluate(card(falsification=[{"metric": "usdkrv", "rule": "close < 1"}]), usd_panel(1450))
    with pytest.raises(ConfigError, match="알 수 없는 지표"):
        evaluate(card(ref_metric="nope"), usd_panel(1450))
    with pytest.raises(RuleSyntaxError, match=r"가설 H-T1 falsification\[0\]"):
        evaluate(card(falsification=[{"metric": "usdkrw", "rule": "close << 1"}]), usd_panel(1450))


# --------------------------------------------------------------------------- review_log
def test_review_log_entry_matches_card_model():
    ev = evaluate(card(), usd_panel(1450))
    entry = th.review_log_entry(ev, ASOF, 0.05)
    parsed = ReviewLogEntry.model_validate(entry)
    assert parsed.date == ASOF and parsed.status == "maintain"
    assert entry["R"] == round(70 / 55, 4) and entry["weight"] == 0.05
    c = card(review_log=[entry])  # 카드에 그대로 붙일 수 있다
    assert c.review_log[0].status == "maintain"


# --------------------------------------------------------------------------- 초안
def row(z: float, level: float, mean: float = 100.0, std: float = 10.0, sid: str = "usdkrw"):
    return IndicatorRow(
        "fx", sid, "원/달러", "source", "ecos", "", "D", level=level, z=z, z_mean=mean, z_std=std,
        imbalance=abs(z) >= 2, status="ok",
    )  # fmt: skip


def test_draft_from_positive_imbalance():
    d = th.draft_from_imbalance(row(2.5, 125.0), ASOF, {"usdkrw"})
    assert d.status == "draft" and d.conviction == 0 and d.direction == "short"
    assert (d.entry_ref, d.target, d.stop) == (125.0, 110.0, 130.0)
    assert d.falsification[0].rule == "z >= 3.5"
    assert d.theme == "usdkrw" and d.instrument_candidates == ["usdkrw"]
    R, _, _ = th.compute_r(d.direction, d.entry_ref, d.target, d.stop)
    assert pytest.approx(2 * (2.5 - 1)) == R


def test_draft_from_negative_imbalance_and_unmapped_theme():
    d = th.draft_from_imbalance(row(-3.0, 70.0, sid="copper"), ASOF, {"usdkrw"})
    assert d.direction == "long" and (d.target, d.stop) == (90.0, 65.0)
    assert d.theme == "unassigned" and d.instrument_candidates == []
    assert d.falsification[0].rule == "z <= -4.0"


def test_no_draft_without_flag_and_skip_covered_metrics():
    assert th.draft_from_imbalance(row(1.5, 115.0), ASOF, set()) is None
    rows = [row(2.5, 125.0), row(2.5, 125.0, sid="dxy")]
    drafts = th.drafts_for(rows, [card()], ASOF, {"usdkrw"})  # usdkrw 는 기존 카드가 사용
    assert [d.id for d in drafts] == ["D-20261130-dxy"]


def test_card_yaml_round_trip():
    d = th.draft_from_imbalance(row(2.5, 125.0), ASOF, {"usdkrw"})
    text = th.card_yaml(d)
    assert text.startswith("# 자동 생성 가설 초안") and "매매 권유가 아님" in text
    assert ThesisCard.model_validate(yaml.safe_load(text)) == d


def test_hedge_draft():
    p = MacroPanel(macro_frame({"kospi": series(bdays(5), [5000.0] * 5)}), ASOF, RULES, 10, 1.0)
    h = th.hedge_draft(p, ASOF, 8, {"kospi_beta"})
    assert h.direction == "short" and h.theme == "kospi_beta" and h.status == "draft"
    assert (h.entry_ref, h.target, h.stop) == (5000.0, 4500.0, 5250.0)
    assert h.max_holding_weeks == 8 and h.conviction == 0
    assert h.falsification[0].rule == "close > 5250 for 5 days"
    assert th.hedge_draft(usd_panel(1450), ASOF, 8, set()) is None  # KOSPI 결측


def test_created_after_asof_is_noted():
    ev = evaluate(card(created=date(2026, 12, 15)), usd_panel(1450))
    assert ev.elapsed_weeks < 0 and any("created" in n for n in ev.notes)


# --------------------------------------------------------------------------- 리뷰 반영 회귀 테스트
def rate_panel(gap_last: float) -> MacroPanel:
    idx = bdays(300)
    fed = series(idx, np.full(300, 3.0))
    bok_vals = np.full(300, 3.0)
    bok_vals[-1] = 3.0 - gap_last
    return MacroPanel(
        macro_frame({"fed_funds": fed, "bok_base_rate": series(idx, bok_vals)}),
        ASOF,
        RULES,
        10,
        1.0,
    )


def test_zero_or_negative_entry_ref_does_not_crash_and_pnl_is_points():
    c = card(
        theme="usdkrw",
        ref_metric="us_kr_rate_gap",
        entry_ref=0.0,
        stop=-0.5,
        target=1.0,
        falsification=[{"metric": "us_kr_rate_gap", "rule": "close < -0.5"}],
    )
    ev = evaluate(c, rate_panel(0.25))
    assert ev.pnl is None and ev.pnl_points == pytest.approx(0.25)
    assert any("손익률" in n for n in ev.notes)
    c = card(
        ref_metric="us_kr_rate_gap",
        entry_ref=-1.0,
        stop=-2.0,
        target=1.0,
        falsification=[{"metric": "us_kr_rate_gap", "rule": "close < -2"}],
    )
    ev = evaluate(c, rate_panel(-1.367))  # 지표 하락 → 롱 가설 손실
    assert ev.pnl is None and ev.pnl_points == pytest.approx(-0.367)


def ktb_panel(last: float) -> MacroPanel:
    vals = np.full(300, 3.6)
    vals[-1] = last
    return MacroPanel(macro_frame({"ktb_10y": series(bdays(300), vals)}), ASOF, RULES, 10, 1.0)


def test_inverse_priced_ref_requires_ref_sign_and_evaluates_consistently():
    base = {
        "theme": "kr_duration",
        "ref_metric": "ktb_10y",
        "falsification": [{"metric": "ktb_10y", "rule": "close > 3.8 for 5 days"}],
        "instrument_candidates": ["kr_duration"],
    }
    # 금리로 표시한 채권 롱 가설인데 ref_sign 을 빠뜨리면 → 설정 오류 (모순 방지)
    with pytest.raises(ConfigError, match="ref_sign: -1"):
        evaluate(card(**base, entry_ref=3.5, target=3.6, stop=3.4), ktb_panel(3.5))
    c = card(**base, ref_sign=-1, entry_ref=3.5, target=3.0, stop=3.7)
    assert c.ref_direction == -1
    ev = evaluate(c, ktb_panel(3.4))
    assert pytest.approx((3.4 - 3.0) / (3.7 - 3.4)) == ev.R  # 금리 하락이 이익
    assert ev.pnl == pytest.approx(-(3.4 / 3.5 - 1)) and ev.pnl > 0
    assert ev.stage.direction == 1  # 단계·수단은 카드 방향(채권 롱) 기준
    assert evaluate(c, ktb_panel(3.75)).stop_hit is True


def test_ref_sign_validator_order():
    with pytest.raises(ValueError, match="target < entry_ref < stop"):
        card(ref_sign=-1, entry_ref=3.5, target=3.6, stop=3.4)


def test_unknown_instrument_candidate_is_config_error():
    with pytest.raises(ConfigError, match="ETF_USD_FUT"):
        th.evaluate_card(
            card(instrument_candidates=["ETF_USD_FUT"]),
            usd_panel(1450),
            RULES.stages,
            ASOF,
            8,
            theme_keys={"usdkrw"},
        )
    ev = th.evaluate_card(
        card(theme="unassigned"), usd_panel(1450), RULES.stages, ASOF, 8, theme_keys={"usdkrw"}
    )
    assert any("instruments.yaml 에 없음" in n for n in ev.notes)


def test_leveraged_only_picks_shorten_holding_for_long_thesis():
    c = card(created=ASOF - timedelta(weeks=10))
    ev = th.evaluate_card(c, usd_panel(1450), RULES.stages, ASOF, 8, leveraged_only=True)
    assert ev.max_weeks == 8 and ev.suggestion == "exit-review"
    assert any("1배 후보 없음" in n for n in ev.notes)
    assert evaluate(c, usd_panel(1450)).suggestion == "maintain"


def test_stale_or_short_history_drafts():
    stale = row(2.5, 125.0)
    stale.stale = True
    assert th.draft_from_imbalance(stale, ASOF, set()) is None
    short = row(2.5, 125.0)
    short.z_years, short.short_history = 1.06, True
    d = th.draft_from_imbalance(short, ASOF, set())
    assert "최근 1.06년 평균" in d.hypothesis and "Z 창보다 짧음" in d.hypothesis
